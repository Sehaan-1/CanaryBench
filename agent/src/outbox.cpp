#include "outbox.hpp"

#include <sqlite3.h>

#include <vector>

namespace cb {
namespace {
using Statement = std::unique_ptr<sqlite3_stmt, decltype(&sqlite3_finalize)>;

void check(int result, const char* operation) {
    if (result != SQLITE_OK) {
        throw Failure(operation, result);
    }
}

Statement prepare(sqlite3* db, const char* sql) {
    sqlite3_stmt* statement = nullptr;
    check(sqlite3_prepare_v2(db, sql, -1, &statement, nullptr), "queue.prepare");
    return Statement(statement, sqlite3_finalize);
}

bool step(const Statement& statement) {
    const int result = sqlite3_step(statement.get());
    if (result != SQLITE_ROW && result != SQLITE_DONE) {
        throw Failure("queue.step", result);
    }
    return result == SQLITE_ROW;
}

std::int64_t scalar(sqlite3* db, const char* sql) {
    const auto statement = prepare(db, sql);
    if (!step(statement) || sqlite3_column_type(statement.get(), 0) != SQLITE_INTEGER) {
        throw Failure("queue.invalid_scalar");
    }
    return sqlite3_column_int64(statement.get(), 0);
}

void execute(sqlite3* db, const char* sql) {
    check(sqlite3_exec(db, sql, nullptr, nullptr, nullptr), "queue.execute");
}

template <class Operation> void transaction(sqlite3* db, Operation operation) {
    execute(db, "BEGIN IMMEDIATE");
    try {
        operation();
        execute(db, "COMMIT");
    } catch (...) {
        // A full disk may already have triggered SQLite's automatic rollback.
        if (!sqlite3_get_autocommit(db)) {
            execute(db, "ROLLBACK");
        }
        throw;
    }
}

void initialize(sqlite3* db) {
    check(sqlite3_extended_result_codes(db, 1), "queue.result_codes");
    check(sqlite3_busy_timeout(db, 750), "queue.busy_timeout");
    check(sqlite3_db_config(db, SQLITE_DBCONFIG_DEFENSIVE, 1, nullptr), "queue.defensive");
    sqlite3_limit(db, SQLITE_LIMIT_LENGTH, 16384);
    execute(db, "PRAGMA trusted_schema=OFF; PRAGMA page_size=4096; PRAGMA cache_size=-256");
    const auto owner = scalar(db, "PRAGMA application_id");
    const auto version = scalar(db, "PRAGMA user_version");
    const bool fresh =
        owner == 0 && version == 0 && scalar(db, "SELECT count(*) FROM sqlite_schema") == 0;
    if (!fresh && (owner != 0x43423151 || version != 1)) {
        throw Failure("queue.incompatible_database");
    }
    if (scalar(db, "PRAGMA page_size") != 4096 ||
        scalar(db, "PRAGMA max_page_count=3072") != 3072) {
        throw Failure("queue.page_limit");
    }
    execute(db, "PRAGMA journal_mode=DELETE; PRAGMA synchronous=FULL; PRAGMA secure_delete=ON");
    // SQLite can return the previous journal mode instead of switching a busy database.
    if (scalar(db, "SELECT journal_mode = 'delete' FROM pragma_journal_mode") != 1) {
        throw Failure("queue.journal_mode");
    }
    if (fresh) {
        transaction(db, [db] {
            // AUTOINCREMENT prevents a delayed acknowledgement deleting a reused sequence ID.
            execute(db, R"(
                CREATE TABLE outbox (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    identity TEXT NOT NULL UNIQUE,
                    payload TEXT NOT NULL CHECK(length(CAST(payload AS BLOB)) BETWEEN 1 AND 4096)
                ) STRICT;
                PRAGMA application_id=0x43423151;
                PRAGMA user_version=1;
            )");
        });
    }
}
} // namespace

void Outbox::Closer::operator()(sqlite3* db) const noexcept {
    sqlite3_close_v2(db);
}

Outbox::Outbox(const std::filesystem::path& path, std::size_t capacity) : capacity_(capacity) {
    if (path.empty() || !path.has_filename() || capacity == 0 || capacity > max_rows) {
        throw Failure("queue.invalid_configuration");
    }
    std::error_code error;
    const auto file = std::filesystem::absolute(path, error);
    if (!error) {
        std::filesystem::create_directories(file.parent_path(), error);
    }
    if (error) {
        throw Failure("queue.directory", error.value());
    }
    const auto utf8 = file.u8string();
    sqlite3* raw = nullptr;
    const auto flags = SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE | SQLITE_OPEN_NOFOLLOW;
    const int result =
        sqlite3_open_v2(reinterpret_cast<const char*>(utf8.c_str()), &raw, flags, nullptr);
    db_.reset(raw);
    check(result, "queue.open");
    initialize(db_.get());
}

Enqueued Outbox::enqueue(const Sample& value) {
    const auto payload = encode(value);
    const auto key = value.ring + ":" + value.device_id_hash + ":" + value.captured_at;
    auto* db = db_.get();
    Enqueued result{};
    transaction(db, [&] {
        const auto insert = prepare(db, "INSERT INTO outbox(identity,payload) VALUES(?,?) "
                                        "ON CONFLICT(identity) DO NOTHING");
        check(sqlite3_bind_text(insert.get(), 1, key.c_str(), -1, SQLITE_TRANSIENT), "queue.bind");
        check(sqlite3_bind_text(insert.get(), 2, payload.c_str(), -1, SQLITE_TRANSIENT),
              "queue.bind");
        step(insert);
        result.inserted = sqlite3_changes(db) == 1;
        const auto trim =
            prepare(db, "DELETE FROM outbox WHERE seq <= "
                        "(SELECT seq FROM outbox ORDER BY seq DESC LIMIT 1 OFFSET ?)");
        check(sqlite3_bind_int64(trim.get(), 1, static_cast<sqlite3_int64>(capacity_)),
              "queue.bind");
        step(trim);
        result.evicted = static_cast<std::size_t>(sqlite3_changes(db));
    });
    return result;
}

std::optional<Batch> Outbox::front() const {
    const auto statement =
        prepare(db_.get(), "SELECT seq,payload FROM outbox ORDER BY seq LIMIT ?");
    check(sqlite3_bind_int(statement.get(), 1, static_cast<int>(max_batch_rows)), "queue.bind");
    std::vector<std::string> rows;
    std::int64_t last = 0;
    while (step(statement)) {
        last = sqlite3_column_int64(statement.get(), 0);
        const int bytes = sqlite3_column_bytes(statement.get(), 1);
        const auto* text = sqlite3_column_text(statement.get(), 1);
        if (!text || bytes <= 0 || bytes > static_cast<int>(max_payload_bytes)) {
            throw Failure("queue.invalid_record", last);
        }
        rows.emplace_back(reinterpret_cast<const char*>(text), static_cast<std::size_t>(bytes));
    }
    if (rows.empty()) {
        return std::nullopt;
    }
    return Batch{last, rows.size(), batch_body(rows)};
}

void Outbox::acknowledge(const Batch& sent) {
    const auto statement = prepare(db_.get(), "DELETE FROM outbox WHERE seq <= ?");
    check(sqlite3_bind_int64(statement.get(), 1, sent.through_id), "queue.bind");
    step(statement);
}

std::size_t Outbox::size() const {
    return static_cast<std::size_t>(scalar(db_.get(), "SELECT count(*) FROM outbox"));
}
} // namespace cb
