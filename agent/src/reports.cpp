#include "reports.hpp"
#include "telemetry.hpp"

#include <pugixml.hpp>

#include <algorithm>
#include <charconv>
#include <limits>

namespace cb {
namespace {
std::uint32_t number(const pugi::xml_node& field) {
    const std::string_view text{field.child_value()};
    std::uint32_t result{};
    const auto end = text.data() + text.size();
    const auto parsed = std::from_chars(text.data(), end, result);
    if (parsed.ec != std::errc{} || parsed.ptr != end) {
        throw Failure("probe.invalid_number");
    }
    return result;
}
} // namespace

std::uint32_t boot_time_ms(std::string_view event_xml) {
    pugi::xml_document doc;
    if (event_xml.size() > 65536 || !doc.load_buffer(event_xml.data(), event_xml.size())) {
        throw Failure("boot.invalid_xml");
    }
    const auto data = doc.child("Event").child("EventData");
    return number(data.find_child_by_attribute("Data", "Name", "BootTime"));
}

std::uint32_t full_charge_mwh(std::string_view report_xml) {
    pugi::xml_document doc;
    if (report_xml.size() > 1024 * 1024 || !doc.load_buffer(report_xml.data(), report_xml.size())) {
        throw Failure("powercfg.invalid_xml");
    }
    const auto batteries = doc.child("BatteryReport").child("Batteries");
    std::uint64_t total{};
    for (const auto& battery : batteries.children("Battery")) {
        const auto capacity = number(battery.child("FullChargeCapacity"));
        if (capacity == 0) {
            throw Failure("powercfg.unknown_capacity");
        }
        total += capacity;
    }
    if (total == 0 || total >= std::numeric_limits<std::uint32_t>::max()) {
        throw Failure("powercfg.unknown_capacity");
    }
    return static_cast<std::uint32_t>(total);
}

std::optional<double> drain_from_rate(std::int32_t signed_mw) {
    // Windows encodes the signed discharge rate in an ULONG, including BATTERY_UNKNOWN_RATE.
    if (signed_mw >= 0 || signed_mw == std::numeric_limits<std::int32_t>::min()) {
        return std::nullopt;
    }
    return -static_cast<double>(signed_mw) * observation_window.count() / 3600.0;
}

std::optional<double> drain_from_lifetime(std::uint32_t full_mwh, std::uint8_t percent,
                                          std::uint32_t seconds_left) {
    if (full_mwh == 0 || percent == 0 || percent > 100 || seconds_left == 0 ||
        seconds_left == std::numeric_limits<std::uint32_t>::max()) {
        return std::nullopt;
    }
    const double remaining_mwh = full_mwh * (percent / 100.0);
    return remaining_mwh * std::min(1.0, double(observation_window.count()) / seconds_left);
}
} // namespace cb
