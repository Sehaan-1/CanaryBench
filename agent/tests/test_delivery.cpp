#include "delivery.hpp"
#include "fixture.hpp"

#include <doctest/doctest.h>
#include <sqlite3.h>

#include <sstream>
#include <vector>

using namespace cb;
using namespace std::chrono_literals;

namespace {
struct TempQueue {
    std::filesystem::path root = std::filesystem::temp_directory_path() /
                                 ("canarybench-" + std::to_string(std::random_device{}()));
    std::filesystem::path path = root / "test.sqlite3";
    TempQueue() {
        if (!std::filesystem::create_directory(root)) {
            throw Failure("test.temp_directory");
        }
    }
    ~TempQueue() {
        std::error_code ec;
        std::filesystem::remove_all(root, ec);
        CHECK_FALSE(ec);
    }
    auto connection() const {
        sqlite3* raw = nullptr;
        const auto utf8 = path.u8string();
        const int result = sqlite3_open(reinterpret_cast<const char*>(utf8.c_str()), &raw);
        std::unique_ptr<sqlite3, decltype(&sqlite3_close)> db(raw, sqlite3_close);
        if (result != SQLITE_OK) {
            throw Failure("test.sqlite_open", result);
        }
        return db;
    }
};

Sample at(int seconds) {
    auto sample = test::sample();
    sample.captured_at = utc(Clock::time_point{} + std::chrono::seconds{seconds});
    return sample;
}
} // namespace

TEST_CASE("bounded FIFO keeps the newest distinct observations across restarts") {
    TempQueue tmp;
    {
        Outbox queue(tmp.path, 2);
        CHECK(queue.enqueue(at(1)).inserted);
        CHECK_FALSE(queue.enqueue(at(1)).inserted);
        CHECK(queue.enqueue(at(2)).evicted == 0);
        CHECK(queue.enqueue(at(3)).evicted == 1);
        auto invalid = at(4);
        invalid.ring = "other";
        CHECK_THROWS_AS(queue.enqueue(invalid), Failure);
    }
    Outbox reopened(tmp.path, 2);
    CHECK(reopened.size() == 2);
    const auto sent = reopened.front();
    REQUIRE(sent.has_value());
    CHECK(sent->body.find(at(1).captured_at) == std::string::npos);
    CHECK(sent->body.find(at(2).captured_at) < sent->body.find(at(3).captured_at));
    reopened.acknowledge(*sent);
    CHECK_FALSE(reopened.front());
    reopened.enqueue(at(4));
    reopened.acknowledge(*sent);
    CHECK(reopened.size() == 1);
}

TEST_CASE("a transaction cannot partially evict on write failure") {
    TempQueue tmp;
    Outbox queue(tmp.path, 1);
    queue.enqueue(at(1));
    auto db = tmp.connection();
    REQUIRE(sqlite3_exec(db.get(),
                         "CREATE TRIGGER test_fault BEFORE DELETE ON outbox "
                         "BEGIN SELECT RAISE(ABORT, 'failed'); END",
                         nullptr, nullptr, nullptr) == SQLITE_OK);
    CHECK_THROWS_AS(queue.enqueue(at(2)), Failure);
    CHECK(queue.size() == 1);
    CHECK(queue.front().value().body.find(at(1).captured_at) != std::string::npos);
}

TEST_CASE("a busy writer times out without changing the queue") {
    TempQueue tmp;
    Outbox queue(tmp.path);
    auto db = tmp.connection();
    REQUIRE(sqlite3_exec(db.get(), "BEGIN IMMEDIATE", nullptr, nullptr, nullptr) == SQLITE_OK);
    CHECK_THROWS_AS(queue.enqueue(at(1)), Failure);
    REQUIRE(sqlite3_exec(db.get(), "ROLLBACK", nullptr, nullptr, nullptr) == SQLITE_OK);
    CHECK(queue.size() == 0);
    CHECK(queue.enqueue(at(1)).inserted);
}

TEST_CASE("corrupt payloads and unrelated files are never uploaded or overwritten") {
    TempQueue tmp;
    SUBCASE("not an outbox") {
        auto db = tmp.connection();
        REQUIRE(sqlite3_exec(db.get(), "CREATE TABLE private_data(x TEXT)", nullptr, nullptr,
                             nullptr) == SQLITE_OK);
        CHECK_THROWS_AS(Outbox{tmp.path}, Failure);
    }
    SUBCASE("schema violation on disk") {
        Outbox queue(tmp.path);
        queue.enqueue(at(1));
        auto db = tmp.connection();
        REQUIRE(sqlite3_exec(db.get(), "UPDATE outbox SET payload='{}'", nullptr, nullptr,
                             nullptr) == SQLITE_OK);
        CHECK_THROWS_AS(queue.front(), Failure);
        CHECK(queue.size() == 1);
    }
}

TEST_CASE("the network never runs inside a transaction or acknowledges newer rows") {
    TempQueue tmp;
    Outbox queue(tmp.path);
    for (int i = 0; i < 65; ++i) {
        queue.enqueue(at(i));
    }
    std::mt19937 rng{1};
    std::ostringstream logs;
    std::vector<std::size_t> sizes;
    const Post send = [&](const Batch& batch, const std::string&) {
        sizes.push_back(batch.count);
        if (sizes.size() == 1) {
            Outbox other(tmp.path);
            other.enqueue(at(66));
            return Result{Outcome::accepted, 204};
        }
        return Result{Outcome::rejected, 400};
    };
    CHECK_FALSE(drain(queue, send, {}, rng, {logs, "abc"}));
    CHECK(sizes == std::vector<std::size_t>{64, 2});
    CHECK(queue.size() == 2);
    CHECK(logs.str().find(at(1).device_id_hash) == std::string::npos);
}

TEST_CASE("loss, rejection and interrupted backoff keep a replayable batch") {
    TempQueue tmp;
    Outbox queue(tmp.path);
    queue.enqueue(at(1));
    std::ostringstream logs;
    std::mt19937 rng{1};
    std::vector<std::chrono::milliseconds> sleeps;
    const auto original = queue.front().value().body;
    int attempts = 0;
    bool cancel = false;
    bool recover = false;
    bool reject = false;
    const Wait wait = [&](std::chrono::milliseconds delay) {
        sleeps.push_back(delay);
        return !cancel;
    };
    const Post post = [&](const Batch& batch, const std::string& trace) {
        ++attempts;
        CHECK(trace == "abc");
        CHECK(batch.body == original);
        if (reject) {
            return classify(403, "", 1);
        }
        if (recover && attempts == 3) {
            return classify(200, R"({"accepted":1})", 1);
        }
        return Result{Outcome::retry, -28};
    };
    SUBCASE("retry budget exhausted") {}
    SUBCASE("eventual success") {
        recover = true;
    }
    SUBCASE("permanent rejection") {
        reject = true;
    }
    SUBCASE("cancelled wait") {
        cancel = true;
    }
    const bool drained = drain(queue, post, wait, rng, {logs, "abc"});
    CHECK(drained == recover);
    CHECK(queue.size() == (recover ? 0U : 1U));
    if (reject || cancel) {
        CHECK(attempts == 1);
        CHECK(sleeps.size() == (cancel ? 1U : 0U));
    } else {
        CHECK(attempts == 3);
        REQUIRE(sleeps.size() == 2);
        CHECK(sleeps[0] >= 500ms);
        CHECK(sleeps[0] <= 1000ms);
        CHECK(sleeps[1] >= 1000ms);
        CHECK(sleeps[1] <= 2000ms);
    }
}

TEST_CASE("a recovery pass yields after four full batches") {
    TempQueue tmp;
    Outbox queue(tmp.path);
    for (int i = 0; i < 257; ++i) {
        queue.enqueue(at(i));
    }
    const Post post = [](const Batch&, const std::string&) {
        return Result{Outcome::accepted, 204};
    };
    std::mt19937 rng{1};
    std::ostringstream logs;
    CHECK_FALSE(drain(queue, post, {}, rng, {logs, "abc"}));
    CHECK(queue.size() == 1);
    CHECK(logs.str().find("upload.backlog") != std::string::npos);
    CHECK(drain(queue, post, {}, rng, {logs, "def"}));
    CHECK(queue.size() == 0);
}

TEST_CASE("only a full acknowledgement is final") {
    CHECK(classify(204, "", 2).outcome == Outcome::accepted);
    CHECK(classify(200, R"({"accepted":2})", 2).outcome == Outcome::accepted);
    for (const auto* response : {"", "<html>", "{}", R"({"accepted":1})", R"({"accepted":"2"})"}) {
        CHECK(classify(200, response, 2).outcome == Outcome::rejected);
    }
    for (long status : {408L, 429L, 500L, 503L}) {
        CHECK(classify(status, "", 1).outcome == Outcome::retry);
    }
    for (long status : {202L, 301L, 400L, 401L, 403L, 422L}) {
        CHECK(classify(status, "", 1).outcome == Outcome::rejected);
    }
}

TEST_CASE("only explicit HTTPS and loopback HTTP ingestion endpoints are accepted") {
    CHECK_NOTHROW(http_sender("https://example.org/v1/telemetry/batch"));
    CHECK_NOTHROW(http_sender("http://127.0.0.1:8000/v1/telemetry/batch"));
    for (const auto* url :
         {"http://example.org/v1/telemetry/batch", "file:///v1/telemetry/batch",
          "http://localhost:8000/elsewhere", "https://u:p@example.org/v1/telemetry/batch",
          "https://example.org/v1/telemetry/batch?token=secret"}) {
        CHECK_THROWS_AS(http_sender(url), Failure);
    }
}
