#include "probes.hpp"

#include <pdh.h>
#include <pdhmsg.h>

#include <cmath>
#include <memory>
#include <thread>

namespace cb::win {
namespace {
void check(PDH_STATUS status, const char* operation) {
    if (status != ERROR_SUCCESS) {
        throw Failure(operation, status);
    }
}

PDH_HCOUNTER add(PDH_HQUERY query, const wchar_t* path, const char* operation) {
    PDH_HCOUNTER counter = nullptr;
    check(PdhAddEnglishCounterW(query, path, 0, &counter), operation);
    return counter;
}

double read(PDH_HCOUNTER counter, const char* operation) {
    PDH_FMT_COUNTERVALUE value{};
    check(PdhGetFormattedCounterValue(counter, PDH_FMT_DOUBLE | PDH_FMT_NOCAP100, nullptr, &value),
          operation);
    if (value.CStatus != PDH_CSTATUS_VALID_DATA && value.CStatus != PDH_CSTATUS_NEW_DATA) {
        throw Failure(operation, value.CStatus);
    }
    if (!std::isfinite(value.doubleValue) || value.doubleValue < 0) {
        throw Failure(operation, ERROR_INVALID_DATA);
    }
    return value.doubleValue;
}
} // namespace

void counters(Reading& reading, const Log& log) {
    PDH_HQUERY raw{};
    check(PdhOpenQueryW(nullptr, 0, &raw), "pdh.open");
    const std::unique_ptr<void, decltype(&PdhCloseQuery)> query(raw, PdhCloseQuery);
    const auto idle = add(query.get(), LR"(\Processor(_Total)\% Idle Time)", "pdh.idle");
    const auto memory = add(query.get(), LR"(\Process(_Total)\Working Set)", "pdh.memory");
    PDH_HCOUNTER disk = nullptr;
    optional_probe(log, [&] {
        disk = add(query.get(), LR"(\PhysicalDisk(_Total)\Disk Bytes/sec)", "pdh.disk");
    });

    // Rate counters need two snapshots of the same query, including on the first dry-run.
    check(PdhCollectQueryData(query.get()), "pdh.prime");
    std::this_thread::sleep_for(std::chrono::seconds{1});
    check(PdhCollectQueryData(query.get()), "pdh.collect");
    reading.sample.idle_cpu_pct = read(idle, "pdh.idle");
    reading.sample.working_set_mb = read(memory, "pdh.memory") / (1024.0 * 1024.0);
    if (disk) {
        optional_probe(log,
                       [&] { reading.diagnostics.disk_bytes_per_sec = read(disk, "pdh.disk"); });
    }
}
} // namespace cb::win
