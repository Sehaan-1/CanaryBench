#include "telemetry.hpp"
#include "schema.hpp"

#include <jsoncons/json.hpp>
#include <jsoncons_ext/jsonschema/jsonschema.hpp>

#include <cmath>
#include <iomanip>
#include <sstream>

namespace cb {
namespace {
using jsoncons::json;

void validate(const json& value) {
    namespace schema = jsoncons::jsonschema;
    static const auto contract = schema::make_json_schema(
        json::parse(v1_schema), schema::evaluation_options{}.require_format_validation(true));
    if (!contract.is_valid(value)) {
        throw Failure("contract.invalid_v1");
    }
}

template <typename T> json nullable(const std::optional<T>& value) {
    return value ? json(*value) : json::null();
}

std::string serialize(const json& value) {
    std::string text;
    value.dump(text);
    return text;
}

json log_record(const std::string& trace, std::string_view operation) {
    json record;
    record["trace_id"] = trace;
    record["at"] = utc(Clock::now());
    record["event"] = std::string(operation);
    return record;
}
} // namespace

std::string utc(Clock::time_point at) {
    using namespace std::chrono;
    const auto day = floor<days>(at);
    const year_month_day date{day};
    const hh_mm_ss time{floor<milliseconds>(at) - day};
    std::ostringstream text;
    text.imbue(std::locale::classic());
    text << std::setfill('0') << std::setw(4) << int(date.year()) << '-' << std::setw(2)
         << unsigned(date.month()) << '-' << std::setw(2) << unsigned(date.day()) << 'T'
         << std::setw(2) << time.hours().count() << ':' << std::setw(2) << time.minutes().count()
         << ':' << std::setw(2) << time.seconds().count() << '.' << std::setw(3)
         << time.subseconds().count() << 'Z';
    return text.str();
}

std::string encode(const Sample& sample) {
    // JSON encoders can turn non-finite numbers into null, hiding a broken counter.
    if (!std::isfinite(sample.working_set_mb) || !std::isfinite(sample.idle_cpu_pct) ||
        (sample.battery_drain_mw_hr && !std::isfinite(*sample.battery_drain_mw_hr))) {
        throw Failure("contract.nonfinite");
    }
    json value;
    value["schema_version"] = "v1";
    value["device_id_hash"] = sample.device_id_hash;
    value["ring"] = sample.ring;
    value["os_build"] = sample.os_build;
    value["oem_model"] = sample.oem_model;
    value["bios_version"] = nullable(sample.bios_version);
    value["gpu_driver_version"] = nullable(sample.gpu_driver_version);
    value["boot_duration_ms"] = nullable(sample.boot_duration_ms);
    value["battery_drain_mw_hr"] = nullable(sample.battery_drain_mw_hr);
    value["app_hang_count"] = sample.app_hang_count;
    value["app_crash_count"] = sample.app_crash_count;
    value["idle_cpu_pct"] = sample.idle_cpu_pct;
    value["working_set_mb"] = sample.working_set_mb;
    value["captured_at"] = sample.captured_at;
    validate(value);
    auto text = serialize(value);
    if (text.size() > max_payload_bytes) {
        throw Failure("contract.oversize");
    }
    return text;
}

std::string batch_body(std::span<const std::string> rows) {
    if (rows.empty() || rows.size() > max_batch_rows) {
        throw Failure("queue.batch_size");
    }
    json records(jsoncons::json_array_arg);
    for (const auto& row : rows) {
        if (row.size() > max_payload_bytes) {
            throw Failure("queue.oversize");
        }
        try {
            auto value = json::parse(row, jsoncons::json_options{}.max_nesting_depth(8));
            validate(value);
            records.push_back(std::move(value));
        } catch (const jsoncons::json_exception&) {
            throw Failure("queue.malformed_json");
        }
    }
    json envelope;
    envelope["records"] = std::move(records);
    return serialize(envelope);
}

bool accepted_count(std::string_view response, std::size_t expected) {
    try {
        const auto ack = json::parse(response, jsoncons::json_options{}.max_nesting_depth(8));
        return ack.is_object() && ack.contains("accepted") && ack.at("accepted").is_uint64() &&
               ack.at("accepted").as<std::uint64_t>() == expected;
    } catch (const jsoncons::json_exception&) {
        return false;
    }
}

void Log::event(std::string_view operation, std::int64_t code, std::size_t rows) const {
    auto record = log_record(trace_id, operation);
    record["code"] = code;
    record["rows"] = rows;
    output << serialize(record) << '\n';
}

void Log::readings(const Diagnostics& values) const {
    auto record = log_record(trace_id, "collector.sampled");
    record["disk_bytes_per_sec"] = nullable(values.disk_bytes_per_sec);
    record["ac_online"] = nullable(values.ac_online);
    record["battery_source"] = values.battery_source;
    output << serialize(record) << '\n';
}
} // namespace cb
