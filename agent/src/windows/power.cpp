#include "probes.hpp"
#include "reports.hpp"

#include <powerbase.h>

#include <array>
#include <bit>
#include <filesystem>
#include <fstream>
#include <memory>

namespace cb::win {
namespace {
using Handle = std::unique_ptr<void, decltype(&CloseHandle)>;

// The report contains host identifiers. Never forward its text or retain its path in logs.
class TemporaryReport {
  public:
    explicit TemporaryReport(const Log& log) : log_(log) {
        std::array<wchar_t, MAX_PATH + 1> directory{};
        const auto size = GetTempPathW(static_cast<DWORD>(directory.size()), directory.data());
        if (!size || size >= directory.size() || directory[0] == L'\\' ||
            !GetTempFileNameW(directory.data(), L"cbt", 0, path_.data())) {
            throw Failure("powercfg.temp_file", GetLastError());
        }
    }
    TemporaryReport(const TemporaryReport&) = delete;
    TemporaryReport& operator=(const TemporaryReport&) = delete;
    ~TemporaryReport() {
        if (!DeleteFileW(path_.data())) {
            log_.event("powercfg.cleanup", GetLastError());
        }
    }
    const wchar_t* path() const {
        return path_.data();
    }

  private:
    const Log& log_;
    std::array<wchar_t, MAX_PATH + 1> path_{};
};

void battery_report(const wchar_t* output) {
    std::array<wchar_t, MAX_PATH + 1> directory{};
    const auto count = GetSystemDirectoryW(directory.data(), static_cast<UINT>(directory.size()));
    if (!count || count >= directory.size()) {
        throw Failure("powercfg.system_directory", GetLastError());
    }
    const auto executable = std::wstring(directory.data()) + L"\\powercfg.exe";
    auto command = L"\"" + executable + L"\" /batteryreport /output \"" + output + L"\" /xml";
    STARTUPINFOW startup{};
    startup.cb = sizeof(startup);
    PROCESS_INFORMATION child{};
    if (!CreateProcessW(executable.c_str(), command.data(), nullptr, nullptr, FALSE,
                        CREATE_NO_WINDOW, nullptr, directory.data(), &startup, &child)) {
        throw Failure("powercfg.start", GetLastError());
    }
    const Handle process(child.hProcess, CloseHandle);
    const Handle thread(child.hThread, CloseHandle);
    const DWORD result = WaitForSingleObject(process.get(), 5000);
    if (result != WAIT_OBJECT_0) {
        const auto code = result == WAIT_TIMEOUT ? ERROR_TIMEOUT : GetLastError();
        TerminateProcess(process.get(), ERROR_TIMEOUT);
        WaitForSingleObject(process.get(), 1000);
        throw Failure("powercfg.wait", code);
    }
    DWORD exit_code{};
    if (!GetExitCodeProcess(process.get(), &exit_code) || exit_code != 0) {
        throw Failure("powercfg.exit", exit_code);
    }
}

std::uint32_t read_capacity(const Log& log) {
    const TemporaryReport report(log);
    battery_report(report.path());
    std::ifstream input(std::filesystem::path(report.path()), std::ios::binary | std::ios::ate);
    const std::streamoff length = input.tellg();
    if (length <= 0 || length > 1024 * 1024) {
        throw Failure("powercfg.report_size");
    }
    std::string xml(static_cast<std::size_t>(length), '\0');
    if (!input.seekg(0).read(xml.data(), static_cast<std::streamsize>(length))) {
        throw Failure("powercfg.read");
    }
    return full_charge_mwh(xml);
}

std::optional<std::uint32_t> cached_capacity(const Log& log) {
    // An unsupported report must not spawn a new process every minute.
    static const auto cached = [&log] {
        std::optional<std::uint32_t> value;
        optional_probe(log, [&] { value = read_capacity(log); });
        return value;
    }();
    return cached;
}
} // namespace

void power(Reading& reading, const Log& log) {
    SYSTEM_POWER_STATUS status{};
    if (!GetSystemPowerStatus(&status)) {
        throw Failure("power.status", GetLastError());
    }
    if (status.ACLineStatus <= 1) {
        reading.diagnostics.ac_online = status.ACLineStatus == 1;
    }
    if (status.ACLineStatus != 0 || status.BatteryFlag == 255 ||
        (status.BatteryFlag & (BATTERY_FLAG_NO_BATTERY | BATTERY_FLAG_CHARGING)) != 0) {
        return;
    }

    SYSTEM_BATTERY_STATE battery{};
    const auto result =
        CallNtPowerInformation(SystemBatteryState, nullptr, 0, &battery, sizeof(battery));
    if (result == 0) {
        if (battery.AcOnLine || !battery.BatteryPresent || battery.Charging) {
            return;
        }
        if (battery.Discharging) {
            // Rate is stored as an unsigned DWORD but represents signed milliwatts.
            reading.sample.battery_drain_mw_hr =
                drain_from_rate(std::bit_cast<std::int32_t>(battery.Rate));
            if (reading.sample.battery_drain_mw_hr) {
                reading.diagnostics.battery_source = "discharge_rate";
                return;
            }
        }
    } else {
        log.event("power.rate", result);
    }
    if (status.BatteryLifePercent > 100 || !status.BatteryLifePercent ||
        status.BatteryLifeTime == BATTERY_LIFE_UNKNOWN || !status.BatteryLifeTime) {
        return;
    }
    if (const auto full = cached_capacity(log)) {
        reading.sample.battery_drain_mw_hr =
            drain_from_lifetime(*full, status.BatteryLifePercent, status.BatteryLifeTime);
        reading.diagnostics.battery_source = "powercfg_lifetime";
    }
}
} // namespace cb::win
