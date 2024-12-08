#include "probes.hpp"
#include "reports.hpp"

#include <winevt.h>

#include <array>
#include <memory>
#include <vector>

namespace cb::win {
namespace {
using Event = std::unique_ptr<void, decltype(&EvtClose)>;

std::wstring window(Clock::time_point end) {
    const auto lower = utc(end - observation_window);
    const auto upper = utc(end);
    return L"TimeCreated[@SystemTime >= '" + std::wstring(lower.begin(), lower.end()) +
           L"' and @SystemTime < '" + std::wstring(upper.begin(), upper.end()) + L"']";
}

Event query(const wchar_t* channel, const std::wstring& filter, const char* operation) {
    auto handle =
        EvtQuery(nullptr, channel, filter.c_str(), EvtQueryChannelPath | EvtQueryReverseDirection);
    if (!handle) {
        throw Failure(operation, GetLastError());
    }
    return {handle, EvtClose};
}

DWORD next(EVT_HANDLE result, EVT_HANDLE* events, DWORD capacity) {
    DWORD returned = 0;
    if (!EvtNext(result, capacity, events, 500, 0, &returned)) {
        const auto error = GetLastError();
        if (error != ERROR_NO_MORE_ITEMS) {
            throw Failure("events.next", error);
        }
        return 0;
    }
    return returned;
}

std::uint32_t count(const std::wstring& filter) {
    const auto result = query(L"Application", filter, "events.application");
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds{2};
    std::array<EVT_HANDLE, 32> handles{};
    std::uint32_t total = 0;
    while (const auto n = next(result.get(), handles.data(), static_cast<DWORD>(handles.size()))) {
        // Count handles only; an Application event can contain user paths and command lines.
        for (DWORD i = 0; i < n; ++i) {
            EvtClose(handles[i]);
        }
        total += static_cast<std::uint32_t>(n);
        if (total > 4096 || std::chrono::steady_clock::now() > deadline) {
            throw Failure("events.over_budget", total);
        }
    }
    return total;
}

std::optional<std::uint32_t> boot(const std::wstring& interval) {
    const auto result = query(L"Microsoft-Windows-Diagnostics-Performance/Operational",
                              L"*[System[EventID=100 and " + interval + L"]]", "events.boot");
    EVT_HANDLE raw{};
    if (!next(result.get(), &raw, 1)) {
        return std::nullopt;
    }
    const Event event(raw, EvtClose);
    DWORD needed = 0;
    DWORD properties = 0;
    if (EvtRender(nullptr, event.get(), EvtRenderEventXml, 0, nullptr, &needed, &properties) ||
        GetLastError() != ERROR_INSUFFICIENT_BUFFER || needed == 0 || needed > 65536) {
        throw Failure("events.boot_size");
    }
    std::vector<wchar_t> xml((needed + sizeof(wchar_t) - 1) / sizeof(wchar_t));
    DWORD bytes{};
    if (!EvtRender(nullptr, event.get(), EvtRenderEventXml, needed, xml.data(), &bytes,
                   &properties)) {
        throw Failure("events.boot_render", GetLastError());
    }
    return boot_time_ms({reinterpret_cast<const char*>(xml.data()), bytes});
}
} // namespace

void events(Sample& sample, Clock::time_point end, const Log& log) {
    const auto interval = window(end);
    // Event IDs are scoped to their provider, not unique across the Application channel.
    sample.app_crash_count = count(
        L"*[System[Provider[@Name='Application Error'] and EventID=1000 and " + interval + L"]]");
    sample.app_hang_count = count(
        L"*[System[Provider[@Name='Application Hang'] and EventID=1002 and " + interval + L"]]");
    optional_probe(log, [&] { sample.boot_duration_ms = boot(interval); });
}
} // namespace cb::win
