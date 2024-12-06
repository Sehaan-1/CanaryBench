#include "delivery.hpp"

#include <curl/curl.h>

#include <array>
#include <cstring>
#include <memory>

namespace cb {
namespace {
void check(CURLcode result) {
    if (result != CURLE_OK) {
        throw Failure("http.configure", result);
    }
}

struct CurlRuntime {
    CurlRuntime() {
        check(curl_global_init(CURL_GLOBAL_DEFAULT));
    }
    ~CurlRuntime() {
        curl_global_cleanup();
    }
};

std::string part(CURLU* url, CURLUPart field) {
    char* value = nullptr;
    const auto code = curl_url_get(url, field, &value, 0);
    const std::unique_ptr<char, decltype(&curl_free)> owned(value, curl_free);
    if (code != CURLUE_OK || !owned) {
        throw Failure("http.invalid_endpoint", code);
    }
    return owned.get();
}

std::string validate_endpoint(const std::string& endpoint) {
    const std::unique_ptr<CURLU, decltype(&curl_url_cleanup)> url(curl_url(), curl_url_cleanup);
    if (!url || endpoint.size() > 2048 ||
        endpoint.find_first_of("?#\\ \t\r\n") != std::string::npos ||
        endpoint.find('\0') != std::string::npos ||
        curl_url_set(url.get(), CURLUPART_URL, endpoint.c_str(), CURLU_DISALLOW_USER) !=
            CURLUE_OK) {
        throw Failure("http.invalid_endpoint");
    }
    const auto scheme = part(url.get(), CURLUPART_SCHEME);
    const auto host = part(url.get(), CURLUPART_HOST);
    const bool loopback = host == "127.0.0.1" || host == "localhost" || host == "[::1]";
    if ((scheme != "https" && !(scheme == "http" && loopback)) ||
        part(url.get(), CURLUPART_PATH) != "/v1/telemetry/batch") {
        throw Failure("http.invalid_endpoint");
    }
    return part(url.get(), CURLUPART_URL);
}

struct Response {
    std::array<char, 4096> buffer{};
    std::size_t used = 0;
};

std::size_t receive(char* data, std::size_t size, std::size_t count, void* context) noexcept {
    auto& reply = *static_cast<Response*>(context);
    if (size == 0 || count > (reply.buffer.size() - reply.used) / size) {
        return 0;
    }
    std::memcpy(reply.buffer.data() + reply.used, data, size * count);
    reply.used += size * count;
    return size * count;
}

bool transient(CURLcode code) {
    switch (code) {
    case CURLE_OPERATION_TIMEDOUT:
    case CURLE_COULDNT_RESOLVE_HOST:
    case CURLE_COULDNT_RESOLVE_PROXY:
    case CURLE_COULDNT_CONNECT:
    case CURLE_SEND_ERROR:
    case CURLE_RECV_ERROR:
    case CURLE_GOT_NOTHING:
    case CURLE_PARTIAL_FILE:
        return true;
    default:
        return false;
    }
}

Result send(const std::string& endpoint, const Batch& batch, const std::string& trace) {
    if (trace.size() > 64 || trace.find_first_not_of("0123456789abcdef-") != std::string::npos) {
        throw Failure("http.invalid_trace");
    }
    Response response;
    const std::unique_ptr<curl_slist, decltype(&curl_slist_free_all)> headers(
        curl_slist_append(nullptr, "Content-Type: application/json"), curl_slist_free_all);
    const std::string correlation = "X-CanaryBench-Trace-Id: " + trace;
    if (!headers || !curl_slist_append(headers.get(), correlation.c_str())) {
        throw Failure("http.headers");
    }
    const std::unique_ptr<CURL, decltype(&curl_easy_cleanup)> request(curl_easy_init(),
                                                                      curl_easy_cleanup);
    auto* handle = request.get();
    if (!handle) {
        throw Failure("http.init");
    }
    check(curl_easy_setopt(handle, CURLOPT_URL, endpoint.c_str()));
    check(curl_easy_setopt(handle, CURLOPT_PROTOCOLS_STR, "http,https"));
    check(curl_easy_setopt(handle, CURLOPT_FOLLOWLOCATION, 0L));
    if (endpoint.starts_with("http:")) {
        // A configured corporate proxy must never receive a loopback-only payload.
        check(curl_easy_setopt(handle, CURLOPT_NOPROXY, "*"));
    }
    check(curl_easy_setopt(handle, CURLOPT_SSL_VERIFYPEER, 1L));
    check(curl_easy_setopt(handle, CURLOPT_SSL_VERIFYHOST, 2L));
    check(curl_easy_setopt(handle, CURLOPT_CONNECTTIMEOUT_MS, 2000L));
    check(curl_easy_setopt(handle, CURLOPT_TIMEOUT_MS, 5000L));
    check(curl_easy_setopt(handle, CURLOPT_NOSIGNAL, 1L));
    check(curl_easy_setopt(handle, CURLOPT_HTTPHEADER, headers.get()));
    check(curl_easy_setopt(handle, CURLOPT_POSTFIELDSIZE, static_cast<long>(batch.body.size())));
    check(curl_easy_setopt(handle, CURLOPT_POSTFIELDS, batch.body.data()));
    check(curl_easy_setopt(handle, CURLOPT_WRITEFUNCTION, receive));
    check(curl_easy_setopt(handle, CURLOPT_WRITEDATA, &response));
    const auto result = curl_easy_perform(handle);
    if (result != CURLE_OK) {
        return {transient(result) ? Outcome::retry : Outcome::rejected, -static_cast<long>(result)};
    }
    long status = 0;
    check(curl_easy_getinfo(handle, CURLINFO_RESPONSE_CODE, &status));
    return classify(status, {response.buffer.data(), response.used}, batch.count);
}
} // namespace

Post http_sender(const std::string& endpoint) {
    static const CurlRuntime runtime;
    return [url = validate_endpoint(endpoint)](const Batch& batch, const std::string& trace) {
        return send(url, batch, trace);
    };
}
} // namespace cb
