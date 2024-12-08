#include "probes.hpp"

#include <bcrypt.h>

#include <algorithm>
#include <array>
#include <cwchar>

namespace cb::win {
namespace {
constexpr auto version_key = LR"(SOFTWARE\Microsoft\Windows NT\CurrentVersion)";
constexpr auto bios_key = LR"(HARDWARE\DESCRIPTION\System\BIOS)";

std::string registry_label(const wchar_t* key, const wchar_t* name, const char* operation) {
    std::array<wchar_t, 512> raw{};
    DWORD bytes = sizeof(raw);
    const auto result =
        RegGetValueW(HKEY_LOCAL_MACHINE, key, name, RRF_RT_REG_SZ | RRF_SUBKEY_WOW6464KEY, nullptr,
                     raw.data(), &bytes);
    if (result != ERROR_SUCCESS) {
        throw Failure(operation, result);
    }
    // Firmware strings are often padded. Normalize before forming a cohort key.
    const std::wstring_view text(raw.data());
    constexpr auto spaces = L" \t\r\n\v\f";
    const auto start = text.find_first_not_of(spaces);
    if (start == std::wstring_view::npos) {
        throw Failure(operation, ERROR_INVALID_DATA);
    }
    const auto label = text.substr(start, text.find_last_not_of(spaces) + 1 - start);
    if (label.size() > 128 ||
        std::any_of(label.begin(), label.end(), [](wchar_t ch) { return ch < 32 || ch == 127; })) {
        throw Failure(operation, ERROR_INVALID_DATA);
    }
    std::array<char, 512> utf8{};
    const int count = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, label.data(),
                                          static_cast<int>(label.size()), utf8.data(),
                                          static_cast<int>(utf8.size()), nullptr, nullptr);
    if (!count) {
        throw Failure(operation, GetLastError());
    }
    return {utf8.data(), static_cast<std::size_t>(count)};
}

std::string device_digest() {
    std::string material = "canarybench.device.v1:";
    material +=
        registry_label(LR"(SOFTWARE\Microsoft\Cryptography)", L"MachineGuid", "inventory.identity");
    std::array<UCHAR, 32> digest{};
    const auto result = BCryptHash(
        BCRYPT_SHA256_ALG_HANDLE, nullptr, 0, reinterpret_cast<PUCHAR>(material.data()),
        static_cast<ULONG>(material.size()), digest.data(), static_cast<ULONG>(digest.size()));
    SecureZeroMemory(material.data(), material.size());
    if (result < 0) {
        throw Failure("inventory.hash", result);
    }
    constexpr char hex[] = "0123456789abcdef";
    std::string encoded;
    encoded.reserve(digest.size() * 2);
    for (const auto byte : digest) {
        encoded.push_back(hex[byte >> 4]);
        encoded.push_back(hex[byte & 15]);
    }
    return encoded;
}

std::string primary_driver() {
    constexpr std::wstring_view prefix = LR"(\Registry\Machine\)";
    for (DWORD index = 0; index < 64; ++index) {
        DISPLAY_DEVICEW adapter{};
        adapter.cb = sizeof(adapter);
        if (!EnumDisplayDevicesW(nullptr, index, &adapter, 0)) {
            break;
        }
        if ((adapter.StateFlags & DISPLAY_DEVICE_PRIMARY_DEVICE) == 0) {
            continue;
        }
        if (_wcsnicmp(adapter.DeviceKey, prefix.data(), prefix.size()) != 0) {
            break;
        }
        return registry_label(adapter.DeviceKey + prefix.size(), L"DriverVersion", "inventory.gpu");
    }
    throw Failure("inventory.gpu", ERROR_NOT_FOUND);
}
} // namespace

void inventory(Sample& sample, const Log& log) {
    sample.device_id_hash = device_digest();
    sample.os_build = registry_label(version_key, L"CurrentBuildNumber", "inventory.build");
    DWORD revision{};
    DWORD bytes = sizeof(revision);
    const auto result =
        RegGetValueW(HKEY_LOCAL_MACHINE, version_key, L"UBR",
                     RRF_RT_REG_DWORD | RRF_SUBKEY_WOW6464KEY, nullptr, &revision, &bytes);
    if (result == ERROR_SUCCESS) {
        sample.os_build += "." + std::to_string(revision);
    } else {
        log.event("inventory.revision", result);
    }
    sample.oem_model = registry_label(bios_key, L"SystemProductName", "inventory.oem");
    optional_probe(log, [&] {
        sample.bios_version = registry_label(bios_key, L"BIOSVersion", "inventory.bios");
    });
    optional_probe(log, [&] { sample.gpu_driver_version = primary_driver(); });
}
} // namespace cb::win
