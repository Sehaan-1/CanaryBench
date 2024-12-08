#pragma once

#include "telemetry.hpp"

#include <windows.h>

namespace cb::win {
void inventory(Sample& sample, const Log& log);
void counters(Reading& reading, const Log& log);
void events(Sample& sample, Clock::time_point end, const Log& log);
void power(Reading& reading, const Log& log);

template <class Probe> void optional_probe(const Log& log, Probe probe) {
    try {
        probe();
    } catch (const Failure& error) {
        log.event(error.what(), error.code);
    }
}
} // namespace cb::win
