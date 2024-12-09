#define DOCTEST_CONFIG_IMPLEMENT_WITH_MAIN
#include <doctest/doctest.h>

#include "fixture.hpp"
#include "reports.hpp"

#include <array>
#include <limits>
#include <sstream>

using namespace cb;

TEST_CASE("v1 schema validation protects the encoder and the queue reader") {
    auto value = test::sample();
    const std::string payload = encode(value);
    CHECK(payload.find(R"("battery_drain_mw_hr":null)") != std::string::npos);
    CHECK(batch_body(std::array{payload}) == "{\"records\":[" + payload + "]}");
    CHECK_THROWS_AS(batch_body(std::array{std::string{"{"}}), Failure);
    CHECK_THROWS_AS(batch_body(std::array{std::string{"{}"}}), Failure);
    CHECK_THROWS_AS(batch_body(std::array{std::string(4097, 'x')}), Failure);
    SUBCASE("hash") {
        value.device_id_hash = "host-name";
    }
    SUBCASE("ring") {
        value.ring = "other";
    }
    SUBCASE("build") {
        value.os_build = "wrong";
    }
    SUBCASE("CPU") {
        value.idle_cpu_pct = 101;
    }
    SUBCASE("label") {
        value.oem_model = "\t";
    }
    SUBCASE("non-finite") {
        value.battery_drain_mw_hr = std::numeric_limits<double>::infinity();
    }
    SUBCASE("not a date") {
        value.captured_at = "2026-02-30T10:00:00Z";
    }
    CHECK_THROWS_AS(encode(value), Failure);
}

TEST_CASE("event window and wire timestamps agree across UTC midnight") {
    using namespace std::chrono;
    const auto day = sys_days{2026y / April / 1} + 12ms;
    CHECK(utc(day) == "2026-04-01T00:00:00.012Z");
    CHECK(utc(day - observation_window) == "2026-03-31T23:59:00.012Z");
}

TEST_CASE("event 100 uses BootTime, not a localized message or another field") {
    CHECK(boot_time_ms(R"(<Event xmlns="urn:event"><EventData><Data Name="Other">900</Data>
        <Data Name="BootTime">14253</Data></EventData></Event>)") == 14253);
    CHECK_THROWS_AS(boot_time_ms("<Event/>"), Failure);
    CHECK_THROWS_AS(boot_time_ms(R"(<Event><EventData><Data Name="BootTime">1ms</Data>
        </EventData></Event>)"),
                    Failure);
}

TEST_CASE("the event reader accepts the null-terminated UTF-16 XML returned by EvtRender") {
    constexpr char16_t event[] =
        uR"(<Event><EventData><Data Name="BootTime">7910</Data></EventData></Event>)";
    CHECK(boot_time_ms({reinterpret_cast<const char*>(event), sizeof(event)}) == 7910);
}

TEST_CASE("powercfg sums actual full capacities, never design capacity") {
    CHECK(full_charge_mwh(R"(<BatteryReport><Batteries>
        <Battery><DesignCapacity>70000</DesignCapacity><FullChargeCapacity>54000</FullChargeCapacity></Battery>
        <Battery><FullChargeCapacity>21000</FullChargeCapacity></Battery>
        </Batteries></BatteryReport>)") == 75000);
    CHECK_THROWS_AS(full_charge_mwh("<BatteryReport/>"), Failure);
    CHECK_THROWS_AS(full_charge_mwh("not XML"), Failure);
    CHECK_THROWS_AS(full_charge_mwh(R"(<BatteryReport><Batteries><Battery>
        <FullChargeCapacity>-1</FullChargeCapacity></Battery></Batteries></BatteryReport>)"),
                    Failure);
}

TEST_CASE("window energy is mWh, not signed mW or a percentage") {
    CHECK(drain_from_rate(-6000) == 100.0);
    CHECK_FALSE(drain_from_rate(6000));
    CHECK_FALSE(drain_from_rate(std::numeric_limits<std::int32_t>::min()));
    CHECK(drain_from_lifetime(60000, 50, 7200) == 250.0);
    CHECK_FALSE(drain_from_lifetime(60000, 255, 3600));
    CHECK_FALSE(drain_from_lifetime(60000, 50, UINT32_MAX));
    CHECK_FALSE(drain_from_lifetime(60000, 50, 0));
}

TEST_CASE("diagnostics stay out of the v1 payload and contain no identifiers") {
    std::ostringstream sink;
    const Log log{sink, "trace-123"};
    log.readings({456.0, false, "rate"});
    CHECK(sink.str().find("trace-123") != std::string::npos);
    CHECK(sink.str().find("disk_bytes_per_sec") != std::string::npos);
    CHECK(sink.str().find("device_id_hash") == std::string::npos);
    CHECK(encode(test::sample()).find("disk_bytes_per_sec") == std::string::npos);
}
