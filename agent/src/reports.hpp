#pragma once

#include <cstdint>
#include <optional>
#include <string_view>

namespace cb {
std::uint32_t boot_time_ms(std::string_view event_xml);
std::uint32_t full_charge_mwh(std::string_view report_xml);
std::optional<double> drain_from_rate(std::int32_t signed_mw);
std::optional<double> drain_from_lifetime(std::uint32_t full_mwh, std::uint8_t percent,
                                          std::uint32_t seconds_left);
} // namespace cb
