#pragma once

#include "outbox.hpp"

#include <functional>
#include <random>

namespace cb {
enum class Outcome { accepted, retry, rejected };
struct Result {
    Outcome outcome;
    long code; // HTTP status, or negative libcurl error.
};

using Post = std::function<Result(const Batch&, const std::string& trace_id)>;
using Wait = std::function<bool(std::chrono::milliseconds)>;

Result classify(long status, std::string_view body, std::size_t sent);
Post http_sender(const std::string& endpoint);
bool drain(Outbox& queue, const Post& post, const Wait& wait, std::mt19937& random, const Log& log);
} // namespace cb
