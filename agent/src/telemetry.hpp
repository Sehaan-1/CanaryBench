#pragma once

#include <chrono>
#include <cstdint>
#include <iosfwd>
#include <optional>
#include <span>
#include <stdexcept>
#include <string>
#include <string_view>

namespace cb {
using Clock = std::chrono::system_clock;
inline constexpr auto observation_window = std::chrono::seconds{60};
inline constexpr std::size_t max_payload_bytes = 4096;
inline constexpr std::size_t max_batch_rows = 64;

// Only fixed operation names and numeric error codes may cross the log boundary.
struct Failure final : std::runtime_error {
    explicit Failure(const char* operation, std::int64_t status = 0)
        : std::runtime_error(operation), code(status) {}
    std::int64_t code;
};

struct Sample {
    std::string device_id_hash;
    std::string ring;
    std::string os_build;
    std::string oem_model;
    std::optional<std::string> bios_version;
    std::optional<std::string> gpu_driver_version;
    std::optional<std::uint32_t> boot_duration_ms;
    std::optional<double> battery_drain_mw_hr;
    std::uint32_t app_hang_count{};
    std::uint32_t app_crash_count{};
    double idle_cpu_pct{};
    double working_set_mb{};
    std::string captured_at;
};

struct Diagnostics {
    std::optional<double> disk_bytes_per_sec;
    std::optional<bool> ac_online;
    std::string battery_source{"unavailable"};
};

struct Reading {
    Sample sample;
    Diagnostics diagnostics;
};

struct Log {
    std::ostream& output;
    std::string trace_id;
    void event(std::string_view operation, std::int64_t code = 0, std::size_t rows = 0) const;
    void readings(const Diagnostics& values) const;
};

std::string utc(Clock::time_point at);
std::string encode(const Sample& sample);
std::string batch_body(std::span<const std::string> rows);
bool accepted_count(std::string_view response, std::size_t expected);
} // namespace cb
