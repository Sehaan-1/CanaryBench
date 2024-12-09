// This executable only substitutes OS probes and waits. Storage and HTTP are production code.
#include "app.hpp"
#include "fixture.hpp"

namespace {
cb::Reading collect(const std::string& ring, const cb::Log&) {
    auto value = cb::test::sample();
    value.ring = ring;
    return {value, {567.8, true, "unavailable"}};
}
} // namespace

int main(int argc, char** argv) {
    return cb::run(
        argc, argv,
        {collect,
         []() -> std::filesystem::path { throw cb::Failure("test.unexpected_default_queue"); },
         [](std::chrono::milliseconds duration) { return duration <= std::chrono::seconds{2}; }});
}
