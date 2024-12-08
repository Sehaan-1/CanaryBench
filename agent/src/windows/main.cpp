#include "app.hpp"
#include "probes.hpp"

#include <shlobj.h>

#include <iostream>
#include <memory>

namespace {
HANDLE stop_signal = nullptr;

BOOL WINAPI interrupt(DWORD event) {
    if (event == CTRL_C_EVENT || event == CTRL_BREAK_EVENT) {
        return SetEvent(stop_signal);
    }
    return FALSE;
}

bool wait_for(std::chrono::milliseconds delay) {
    const auto result = WaitForSingleObject(stop_signal, static_cast<DWORD>(delay.count()));
    if (result == WAIT_FAILED) {
        throw cb::Failure("control.wait", GetLastError());
    }
    return result == WAIT_TIMEOUT;
}

std::filesystem::path default_queue() {
    PWSTR directory{};
    const auto status = SHGetKnownFolderPath(FOLDERID_LocalAppData, 0, nullptr, &directory);
    const std::unique_ptr<wchar_t, decltype(&CoTaskMemFree)> owner(directory, CoTaskMemFree);
    if (FAILED(status) || !directory) {
        throw cb::Failure("queue.local_app_data", status);
    }
    return std::filesystem::path(directory) / L"CanaryBench" / L"telemetry.sqlite3";
}

cb::Reading collect(const std::string& ring, const cb::Log& log) {
    cb::Reading reading;
    reading.sample.ring = ring;
    cb::win::inventory(reading.sample, log);
    cb::win::counters(reading, log);
    const auto end = cb::Clock::now();
    reading.sample.captured_at = cb::utc(end);
    cb::win::events(reading.sample, end, log);
    cb::win::optional_probe(log, [&] { cb::win::power(reading, log); });
    return reading;
}
} // namespace

int main(int argc, char** argv) {
    const std::unique_ptr<void, decltype(&CloseHandle)> stop(
        CreateEventW(nullptr, TRUE, FALSE, nullptr), CloseHandle);
    const cb::Log startup{std::cerr, "startup"};
    if (!stop) {
        startup.event("control.create", GetLastError());
        return 1;
    }
    stop_signal = stop.get();
    const bool registered = SetConsoleCtrlHandler(interrupt, TRUE) != FALSE;
    if (!registered) {
        startup.event("control.unavailable", GetLastError());
    }
    const int result = cb::run(argc, argv, {collect, default_queue, wait_for});
    if (registered) {
        SetConsoleCtrlHandler(interrupt, FALSE);
    }
    return result;
}
