#include "delivery.hpp"

namespace cb {
Result classify(long status, std::string_view body, std::size_t sent) {
    if (status == 204 || (status == 200 && accepted_count(body, sent))) {
        return {Outcome::accepted, status};
    }
    if (status == 408 || status == 429 || (status >= 500 && status < 600)) {
        return {Outcome::retry, status};
    }
    return {Outcome::rejected, status};
}

bool drain(Outbox& queue, const Post& post, const Wait& wait, std::mt19937& random,
           const Log& log) {
    constexpr int max_batches = 4;
    constexpr int max_attempts = 3;
    for (int sent = 0; sent < max_batches; ++sent) {
        const auto batch = queue.front();
        if (!batch) {
            return true;
        }
        // Retry the same byte sequence. A lost reply does not imply a failed commit upstream.
        for (int attempt = 0; attempt < max_attempts; ++attempt) {
            const auto result = post(*batch, log.trace_id);
            if (result.outcome == Outcome::accepted) {
                queue.acknowledge(*batch);
                log.event("upload.acknowledged", result.code, batch->count);
                break;
            }
            if (result.outcome == Outcome::rejected || attempt + 1 == max_attempts) {
                log.event("upload.pending", result.code, batch->count);
                return false;
            }
            log.event("upload.retry", result.code, batch->count);
            const int ceiling = 1000 << attempt;
            const auto delay = std::uniform_int_distribution<int>{ceiling / 2, ceiling}(random);
            if (!wait(std::chrono::milliseconds{delay})) {
                return false;
            }
        }
    }
    const auto remaining = queue.size();
    if (remaining > 0) {
        log.event("upload.backlog", 0, remaining);
    }
    return remaining == 0;
}
} // namespace cb
