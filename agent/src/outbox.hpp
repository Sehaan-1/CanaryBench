#pragma once

#include "telemetry.hpp"

#include <filesystem>
#include <memory>

struct sqlite3;

namespace cb {
struct Batch {
    std::int64_t through_id;
    std::size_t count;
    std::string body;
};

struct Enqueued {
    bool inserted;
    std::size_t evicted;
};

class Outbox {
  public:
    static constexpr std::size_t max_rows = 1440;
    explicit Outbox(const std::filesystem::path& path, std::size_t capacity = max_rows);
    Enqueued enqueue(const Sample& value);
    std::optional<Batch> front() const;
    void acknowledge(const Batch& sent);
    std::size_t size() const;

  private:
    struct Closer {
        void operator()(sqlite3* db) const noexcept;
    };
    std::unique_ptr<sqlite3, Closer> db_;
    std::size_t capacity_;
};
} // namespace cb
