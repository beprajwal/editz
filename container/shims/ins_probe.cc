// ins-probe <file>[,<file2>] ... : GetMediaFileInfo per source, one JSON result on stdout.
// A comma joins the streams of one recording (e.g. _00_ and _10_ files); editz never
// passes paths containing ',' (runtime.Mount rejects them).
#include <filesystem>

#include <ins_stitcher.h>

#include "mediasdk_names.h"
#include "shim_common.h"

static const char* TOOL = "ins-probe";

int main(int argc, char** argv) {
    shim::init_stdout();
    ins::SetLogLevel(ins::InsLogLevel::ERR);
    if (argc == 2 && std::string(argv[1]) == "--version") {
        ins::InitEnv();
        shim::emit({{"name", TOOL}, {"version", EDITZ_SHIM_VERSION}, {"sdk", ins::GetVersion()}});
        return 0;
    }
    if (argc < 2) {
        shim::log(TOOL, "usage: ins-probe <file>[,<file2>] ...");
        shim::emit(shim::error_result("E_USAGE", "no input files"));
        return 2;
    }
    ins::InitEnv();

    shim::json results = shim::json::array();
    bool all_ok = true;
    for (int i = 1; i < argc; ++i) {
        std::vector<std::string> inputs = shim::split(argv[i], ',');
        shim::json r = {{"inputs", inputs}};
        std::string missing;
        for (const auto& p : inputs) {
            if (!std::filesystem::exists(p)) missing += (missing.empty() ? "" : ", ") + p;
        }
        if (inputs.empty() || !missing.empty()) {
            r.update(shim::error_result(shim::sdk_error_name(static_cast<int>(ins::SDKErrorCode::E_OPEN_FILE)),
                                        "file not found: " + missing));
            all_ok = false;
            results.push_back(r);
            continue;
        }
        ins::MediaFileInfo info{};
        if (!ins::GetMediaFileInfo(inputs, info)) {
            r.update(shim::error_result(shim::sdk_error_name(static_cast<int>(ins::SDKErrorCode::E_PARSE_METADATA)),
                                        "GetMediaFileInfo returned false"));
            all_ok = false;
        } else {
            r["ok"] = true;
            r["media_type"] = {{"name", shim::media_type_name(info.media_type)},
                               {"value", static_cast<int>(info.media_type)}};
            r["width"] = info.width;
            r["height"] = info.height;
            r["fps"] = info.fps;
            r["bitrate"] = info.bitrate;
            r["duration_ms"] = info.duration_ms;
            // Photos come back all-zero (seen on an X5 .insp); flag it so editz can fall back to ffprobe.
            r["empty"] = info.width == 0 && info.height == 0 && info.duration_ms == 0;
        }
        shim::log(TOOL, std::string(argv[i]) + (r["ok"].get<bool>() ? ": ok" : ": failed"));
        results.push_back(r);
    }
    shim::emit({{"ok", all_ok}, {"results", results}});
    return all_ok ? 0 : 1;
}
