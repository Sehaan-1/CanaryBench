#pragma once

#include "telemetry.hpp"

namespace cb::test {
inline Sample sample() {
    Sample value;
    value.device_id_hash = std::string(64, 'a');
    value.ring = "canary";
    value.os_build = "26100.2";
    value.oem_model = "Test \"Notebook\" 14";
    value.bios_version = "1.0.2";
    value.gpu_driver_version = "31.0.101.1";
    value.boot_duration_ms = 12345;
    value.app_crash_count = 2;
    value.idle_cpu_pct = 91.3;
    value.working_set_mb = 1004.5;
    value.captured_at = "2026-04-01T10:00:01.012Z";
    return value;
}
} // namespace cb::test
