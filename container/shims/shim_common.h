// Shared helpers for the editz shims: clean JSON on stdout, logs on stderr.
#pragma once

#include <unistd.h>

#include <cstdio>
#include <iostream>
#include <mutex>
#include <sstream>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#ifndef EDITZ_SHIM_VERSION
#define EDITZ_SHIM_VERSION "0.0.0"
#endif

namespace shim {

using json = nlohmann::json;

inline FILE*& json_stream() {
    static FILE* f = stdout;
    return f;
}

inline std::mutex& emit_mutex() {
    static std::mutex m;
    return m;
}

// The SDKs print their own chatter to stdout. Keep a private handle to the real stdout for
// our JSON, and point fd 1 at stderr so everything else lands in the log stream.
inline void init_stdout() {
    int fd = dup(STDOUT_FILENO);
    if (fd < 0) return;
    dup2(STDERR_FILENO, STDOUT_FILENO);
    FILE* f = fdopen(fd, "w");
    if (f) json_stream() = f;
}

// One JSON object per line. Invalid UTF-8 from the SDK (camera strings) is replaced, not fatal.
inline void emit(const json& j) {
    std::lock_guard<std::mutex> lock(emit_mutex());
    std::string s = j.dump(-1, ' ', false, json::error_handler_t::replace);
    std::fputs(s.c_str(), json_stream());
    std::fputc('\n', json_stream());
    std::fflush(json_stream());
}

inline void log(const char* tool, const std::string& msg) {
    std::cerr << "[" << tool << "] " << msg << std::endl;
}

inline std::vector<std::string> split(const std::string& s, char sep) {
    std::vector<std::string> out;
    std::stringstream ss(s);
    std::string item;
    while (std::getline(ss, item, sep)) {
        if (!item.empty()) out.push_back(item);
    }
    return out;
}

inline json error_result(const std::string& error, const std::string& message) {
    return json{{"ok", false}, {"error", error}, {"message", message}};
}

}  // namespace shim
