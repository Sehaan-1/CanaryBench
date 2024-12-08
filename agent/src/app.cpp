#include "app.hpp"

#include <CLI/CLI.hpp>

#include <iomanip>
#include <iostream>
#include <sstream>

namespace cb {
namespace {
struct Options {
    std::string ring{"canary"};
    std::string endpoint;
    std::string queue;
    bool dry_run{};
    bool once{};
    bool watch{};
    bool flush{};
};

std::optional<Options> parse(int argc, char** argv) {
    Options options;
    CLI::App app{"Capture Windows fleet telemetry. Offline unless --endpoint is supplied.",
                 "canarybench-agent"};
    app.option_defaults()->disable_flag_override();
    app.add_option("--ring", options.ring, "Rollout ring (default: canary)")
        ->check(CLI::IsMember({"canary", "beta", "release"}));
    const auto queue = app.add_option("--queue", options.queue, "Local SQLite file");
    const auto endpoint =
        app.add_option("--endpoint", options.endpoint, "Full /v1/telemetry/batch URL");
    auto* mode = app.add_option_group("Mode");
    mode->require_option(0, 1);
    mode->add_flag("--dry-run", options.dry_run, "Print one sample without storage or network")
        ->excludes(endpoint);
    mode->add_flag("--once", options.once, "Capture and enqueue once (default)");
    mode->add_flag("--watch", options.watch, "Capture every minute until Ctrl+C");
    mode->add_flag("--flush", options.flush, "Send queued samples without collecting")
        ->needs(endpoint);
    try {
        app.parse(argc, app.ensure_utf8(argv));
        if ((endpoint->count() && options.endpoint.empty()) ||
            (queue->count() && options.queue.empty())) {
            throw Failure("cli.empty_option");
        }
    } catch (const CLI::CallForHelp&) {
        std::cout << app.help();
        return std::nullopt;
    } catch (const CLI::ParseError& error) {
        // CLI11's default diagnostics can echo credentials embedded in a rejected URL.
        throw Failure("cli.invalid_arguments", error.get_exit_code());
    }
    return options;
}

std::string trace_id(std::mt19937& random) {
    std::ostringstream id;
    id << std::hex << std::setfill('0') << std::setw(8) << random() << std::setw(8) << random();
    return id.str();
}

int loop(const Options& options, const Platform& platform, Log& log, std::mt19937& random) {
    using namespace std::chrono;
    const Post post = options.endpoint.empty() ? Post{} : http_sender(options.endpoint);
    const auto file =
        options.queue.empty() ? platform.default_queue() : CLI::to_path(options.queue);
    Outbox queue(file);
    auto next = steady_clock::now();
    for (;;) {
        bool failed = false;
        if (!options.flush) {
            try {
                const auto reading = platform.collect(options.ring, log);
                log.readings(reading.diagnostics);
                const auto result = queue.enqueue(reading.sample);
                if (result.evicted) {
                    log.event("queue.evicted", 0, result.evicted);
                }
                log.event(result.inserted ? "queue.enqueued" : "queue.duplicate", 0, queue.size());
            } catch (const Failure& error) {
                // A temporarily unavailable counter must not block older, committed observations.
                log.event(error.what(), error.code);
                failed = true;
            }
        }
        const bool delivered = !post || drain(queue, post, platform.wait, random, log);
        const int status = failed ? 1 : (delivered ? 0 : 2);
        if (!options.watch) {
            return status;
        }
        next += observation_window;
        const auto now = steady_clock::now();
        if (next <= now) {
            next = now + observation_window;
        }
        if (!platform.wait(ceil<milliseconds>(next - now))) {
            return status;
        }
        log.trace_id = trace_id(random);
    }
}
} // namespace

int run(int argc, char** argv, const Platform& platform) {
    Log log{std::cerr, "startup"};
    try {
        std::mt19937 random{std::random_device{}()};
        log.trace_id = trace_id(random);
        const auto options = parse(argc, argv);
        if (!options) {
            return 0;
        }
        if (options->dry_run) {
            const auto reading = platform.collect(options->ring, log);
            log.readings(reading.diagnostics);
            std::cout << encode(reading.sample) << '\n' << std::flush;
            if (!std::cout) {
                throw Failure("cli.output");
            }
            return 0;
        }
        return loop(*options, platform, log, random);
    } catch (const Failure& error) {
        log.event(error.what(), error.code);
    } catch (const std::exception&) {
        log.event("agent.unexpected_error");
    }
    return 1;
}
} // namespace cb
