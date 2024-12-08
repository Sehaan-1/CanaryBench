#pragma once

#include "delivery.hpp"

namespace cb {
struct Platform {
    std::function<Reading(const std::string& ring, const Log&)> collect;
    std::function<std::filesystem::path()> default_queue;
    Wait wait;
};

int run(int argc, char** argv, const Platform& platform);
} // namespace cb
