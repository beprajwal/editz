// ins-stitch-frames --job <file|-> : stitch selected frames of an Insta360 recording to a
// JPG/PNG sequence (VideoStitcher + SetExportFrameSequence), or a .insp photo to one image.
// stdout: {"progress":N} lines, then one final {"ok":...} object. SIGTERM/SIGINT -> CancelStitch().
#include <signal.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <filesystem>
#include <fstream>
#include <memory>
#include <set>
#include <stdexcept>
#include <unistd.h>

#include <ins_stitcher.h>

#include "mediasdk_names.h"
#include "shim_common.h"

static const char* TOOL = "ins-stitch-frames";
namespace fs = std::filesystem;
using shim::json;

static std::atomic<int> g_signal{0};

extern "C" void on_signal(int sig) { g_signal = sig; }

struct Color {
    int exposure = 0, highlights = 0, shadows = 0, contrast = 0, brightness = 0, blackpoint = 0;
    int saturation = 0, vibrance = 0, warmth = 0, tint = 0, definition = 0;
};

struct Job {
    std::vector<std::string> inputs;
    std::string output_dir;
    std::vector<uint64_t> frames;  // sorted, unique (built from a std::set)
    ins::IMAGE_TYPE image_type = ins::IMAGE_TYPE::JPEG;
    std::string image_ext = "jpg";
    int width = 0, height = 0;
    ins::STITCH_TYPE stitch_type = ins::STITCH_TYPE::DYNAMICSTITCH;
    bool flowstate = false, direction_lock = false, denoise = false, deflicker = false, defringe = false;
    bool colorplus = false, cooling_shell = false, stitch_fusion = false;
    float colorplus_strength = 1.0f;
    ins::CameraAccessoryType accessory = ins::CameraAccessoryType::kNormal;
    Color color;
    bool disable_cuda = true, soft_encode = true, soft_decode = true;
    ins::ImageProcessingAccel accel = ins::ImageProcessingAccel::kCPU;
    std::string model_root_dir = "/opt/MediaSDK-3.1.5-linux/bin/models/";
};

static void require_keys(const json& j, const std::set<std::string>& allowed, const std::string& where) {
    if (!j.is_object()) throw std::runtime_error(where + " must be an object");
    for (auto it = j.begin(); it != j.end(); ++it) {
        if (!allowed.count(it.key())) throw std::runtime_error("unknown key in " + where + ": " + it.key());
    }
}

// Integer fields must be JSON integers: 1.5 or "3" is a bad job, not silently truncated/zeroed.
static int64_t as_int(const json& v, const std::string& what) {
    if (!v.is_number_integer()) throw std::runtime_error(what + " must be an integer");
    return v.get<int64_t>();
}

static int color_value(const json& c, const char* key, int lo, int hi) {
    int v = 0;
    if (c.contains(key)) v = static_cast<int>(as_int(c.at(key), std::string("color.") + key));
    if (v < lo || v > hi) {
        throw std::runtime_error(std::string("color.") + key + " out of range [" + std::to_string(lo) + "," +
                                 std::to_string(hi) + "]");
    }
    return v;
}

static Job parse_job(const json& j) {
    require_keys(j, {"inputs", "output_dir", "frame_ranges", "image_type", "output_size", "stitch_type",
                     "flowstate", "direction_lock", "denoise", "deflicker", "defringe", "colorplus",
                     "colorplus_strength", "cooling_shell", "stitch_fusion", "accessory", "color", "cpu",
                     "model_root_dir"},
                 "job");
    Job job;
    job.inputs = j.at("inputs").get<std::vector<std::string>>();
    if (job.inputs.empty()) throw std::runtime_error("inputs is empty");
    job.output_dir = j.at("output_dir").get<std::string>();
    constexpr int64_t kMaxFrames = 1000000;
    std::set<uint64_t> frame_set;
    for (const auto& r : j.at("frame_ranges")) {
        auto start = as_int(r.at(0), "frame range start");
        auto end = as_int(r.at(1), "frame range end");  // exclusive
        if (start < 0 || end < start) throw std::runtime_error("bad frame range [" + r.dump() + "]");
        if (end - start > kMaxFrames) throw std::runtime_error("frame range too large [" + r.dump() + "]");
        for (int64_t f = start; f < end; ++f) frame_set.insert(static_cast<uint64_t>(f));
        if (static_cast<int64_t>(frame_set.size()) > kMaxFrames) {
            throw std::runtime_error("more than 1000000 frames selected");
        }
    }
    job.frames.assign(frame_set.begin(), frame_set.end());
    if (job.frames.empty()) throw std::runtime_error("frame_ranges selects no frames");
    std::string it = j.value("image_type", "jpg");
    if (it == "jpg") {
        job.image_type = ins::IMAGE_TYPE::JPEG;
    } else if (it == "png") {
        job.image_type = ins::IMAGE_TYPE::PNG;
    } else {
        throw std::runtime_error("image_type must be jpg or png");
    }
    job.image_ext = it;
    auto size = j.at("output_size");
    job.width = static_cast<int>(as_int(size.at(0), "output_size width"));
    job.height = static_cast<int>(as_int(size.at(1), "output_size height"));
    if (job.width <= 0 || job.height <= 0) throw std::runtime_error("output_size must be positive");
    auto st = shim::stitch_type_from_name(j.value("stitch_type", "dynamicstitch"));
    if (!st) throw std::runtime_error("unknown stitch_type " + j.value("stitch_type", ""));
    job.stitch_type = *st;
    job.flowstate = j.value("flowstate", false);
    job.direction_lock = j.value("direction_lock", false);
    job.denoise = j.value("denoise", false);
    job.deflicker = j.value("deflicker", false);
    job.defringe = j.value("defringe", false);
    job.colorplus = j.value("colorplus", false);
    if (j.contains("colorplus_strength")) {
        if (!j.at("colorplus_strength").is_number()) throw std::runtime_error("colorplus_strength must be a number");
        job.colorplus_strength = j.at("colorplus_strength").get<float>();
    }
    // The SDK headers document no range for the strength (defaults 1.0 for images, 0.3 for video); 0..1 is assumed.
    if (job.colorplus_strength < 0.0f || job.colorplus_strength > 1.0f) {
        throw std::runtime_error("colorplus_strength out of range [0,1]");
    }
    job.cooling_shell = j.value("cooling_shell", false);
    job.stitch_fusion = j.value("stitch_fusion", false);
    auto acc = shim::accessory_from_name(j.value("accessory", "normal"));
    if (!acc) throw std::runtime_error("unknown accessory " + j.value("accessory", ""));
    job.accessory = *acc;
    json c = j.value("color", json::object());
    require_keys(c, {"exposure", "highlights", "shadows", "contrast", "brightness", "blackpoint", "saturation",
                     "vibrance", "warmth", "tint", "definition"},
                 "color");
    job.color.exposure = color_value(c, "exposure", -100, 100);
    job.color.highlights = color_value(c, "highlights", -100, 100);
    job.color.shadows = color_value(c, "shadows", -100, 100);
    job.color.contrast = color_value(c, "contrast", -100, 100);
    job.color.brightness = color_value(c, "brightness", -100, 100);
    job.color.blackpoint = color_value(c, "blackpoint", -100, 100);
    job.color.saturation = color_value(c, "saturation", -100, 100);
    job.color.vibrance = color_value(c, "vibrance", -100, 100);
    job.color.warmth = color_value(c, "warmth", -100, 100);
    job.color.tint = color_value(c, "tint", -100, 100);
    job.color.definition = color_value(c, "definition", 0, 100);
    json cpu = j.value("cpu", json::object());
    require_keys(cpu, {"disable_cuda", "soft_encode", "soft_decode", "accel"}, "cpu");
    job.disable_cuda = cpu.value("disable_cuda", true);
    job.soft_encode = cpu.value("soft_encode", true);
    job.soft_decode = cpu.value("soft_decode", true);
    std::string accel = cpu.value("accel", "cpu");
    if (accel == "cpu") {
        job.accel = ins::ImageProcessingAccel::kCPU;
    } else if (accel == "auto") {
        job.accel = ins::ImageProcessingAccel::kAuto;
    } else {
        throw std::runtime_error("cpu.accel must be cpu or auto");
    }
    job.model_root_dir = j.value("model_root_dir", job.model_root_dir);
    if (job.model_root_dir.empty() || job.model_root_dir.back() != '/') job.model_root_dir += '/';
    return job;
}

template <typename Stitcher>
static void apply_color(Stitcher& s, const Color& c) {
    s.SetExposure(c.exposure);
    s.SetHighlights(c.highlights);
    s.SetShadows(c.shadows);
    s.SetContrast(c.contrast);
    s.SetBrightness(c.brightness);
    s.SetBlackpoint(c.blackpoint);
    s.SetSaturation(c.saturation);
    s.SetVibrance(c.vibrance);
    s.SetWarmth(c.warmth);
    s.SetTint(c.tint);
    s.SetDefinition(c.definition);
}

static double seconds_since(std::chrono::steady_clock::time_point t0) {
    return std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
}

// .insp: ImageStitcher is synchronous and has no frame list, progress or feature map.
static int run_photo(const Job& job) {
    auto t0 = std::chrono::steady_clock::now();
    ins::ImageStitcher s;
    s.SetInputPath(job.inputs);
    s.SetOutputPath((fs::path(job.output_dir) / ("000000." + job.image_ext)).string());
    s.SetOutputSize(job.width, job.height);
    s.SetStitchType(job.stitch_type);
    s.EnableFlowState(job.flowstate);
    s.EnableDenoise(job.denoise);
    s.EnableColorPlus(job.colorplus, job.colorplus_strength);
    s.EnableCuda(!job.disable_cuda);
    s.EnableStitchFusion(job.stitch_fusion);
    s.EnableCoolingShellDetection(job.cooling_shell);
    s.SetCameraAccessoryType(job.accessory);
    s.SetImageProcessingAccelType(job.accel);
    apply_color(s, job.color);
    if (!s.Stitch()) {
        shim::emit(shim::error_result("E_RENDER_FRAME", "ImageStitcher::Stitch returned false"));
        return 1;
    }
    shim::emit({{"progress", 100}});
    shim::emit({{"ok", true}, {"frames", 1}, {"features", json::object()}, {"seconds", seconds_since(t0)}});
    return 0;
}

static json feature_map(const ins::VideoStitcher& s) {
    json out = json::object();
    for (const auto& [name, v] : s.GetFeatureStatusMap()) out[name] = shim::feature_status_name(v);
    return out;
}

// State shared with SDK callbacks. Callbacks hold a shared_ptr BY VALUE, so it outlives the stitcher and
// any late callback; `alive` tells them to stop touching anything once we are done.
struct State {
    std::mutex m;
    std::condition_variable cv;
    bool alive = true;
    bool done = false;
    int error = 0;
    std::string error_info;
    int last = -1;
};

// Flush every stdio stream, then leave without running static destructors: SDK threads may still be running
// and would race them. The final JSON must already have been emitted.
[[noreturn]] static void leave(int code) {
    std::fflush(nullptr);
    _exit(code);
}

static void install_signal_handlers() {
    struct sigaction sa {};
    sa.sa_handler = on_signal;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGTERM, &sa, nullptr);
    sigaction(SIGINT, &sa, nullptr);
}

static int run_video(const Job& job) {
    auto t0 = std::chrono::steady_clock::now();
    install_signal_handlers();  // only here: the photo path is synchronous and keeps default handling
    auto st = std::make_shared<State>();
    auto stitcher = std::make_unique<ins::VideoStitcher>();  // destroyed normally on success, see the end
    ins::VideoStitcher& s = *stitcher;
    s.SetInputPath(job.inputs);
    s.SetExportFrameSequence(job.frames);
    s.SetImageSequenceInfo(job.output_dir, job.image_type);
    s.SetOutputSize(job.width, job.height);
    s.SetStitchType(job.stitch_type);
    s.EnableCuda(!job.disable_cuda);
    s.SetSoftwareCodecUsage(job.soft_encode, job.soft_decode);
    s.SetImageProcessingAccelType(job.accel);
    s.EnableFlowState(job.flowstate);
    s.EnableDirectionLock(job.direction_lock);
    s.EnableDenoise(job.denoise);
    s.EnableDeflicker(job.deflicker);
    s.EnableDefringe(job.defringe);
    s.EnableColorPlus(job.colorplus, job.colorplus_strength);
    s.EnableCoolingShellDetection(job.cooling_shell);
    s.EnableStitchFusion(job.stitch_fusion);
    s.SetCameraAccessoryType(job.accessory);
    apply_color(s, job.color);

    s.SetStitchProgressCallback([st](int progress, int /*error*/) {
        std::lock_guard<std::mutex> lock(st->m);
        if (!st->alive) return;
        if (progress != st->last) {
            st->last = progress;
            shim::emit({{"progress", progress}});
        }
        if (progress >= 100) {
            st->done = true;
            st->cv.notify_all();
        }
    });
    s.SetStitchStateCallback([st](int code, const char* info) {
        std::lock_guard<std::mutex> lock(st->m);
        if (!st->alive) return;
        if (code == 0) {
            shim::log(TOOL, std::string("state: ") + (info ? info : ""));
            return;
        }
        st->error = code;
        st->error_info = info ? info : "";
        st->cv.notify_all();
    });

    s.StartStitch();
    bool cancelled = false;
    {
        std::unique_lock<std::mutex> lock(st->m);
        while (!st->done && st->error == 0) {
            st->cv.wait_for(lock, std::chrono::milliseconds(200));
            if (g_signal != 0) {
                cancelled = true;
                break;
            }
        }
    }
    if (cancelled) {
        int sig = g_signal.load();
        shim::log(TOOL, "signal " + std::to_string(sig) + ": cancelling");
        bool cancel_ok = s.CancelStitch();
        {  // give the SDK up to 5 s for a final callback before we report
            std::unique_lock<std::mutex> lock(st->m);
            st->cv.wait_for(lock, std::chrono::seconds(5), [&] { return st->error != 0 || st->done; });
            st->alive = false;
        }
        json r = shim::error_result("E_CANCELLED", "cancelled by signal " + std::to_string(sig));
        r["cancelled"] = cancel_ok;
        r["features"] = feature_map(s);
        shim::emit(r);
        leave(128 + sig);
    }
    {  // progress reached 100 (or an error arrived): let a trailing error callback land before judging
        std::unique_lock<std::mutex> lock(st->m);
        if (st->error == 0) st->cv.wait_for(lock, std::chrono::milliseconds(200), [&] { return st->error != 0; });
        st->alive = false;
    }
    if (st->error != 0) {
        json r = shim::error_result(shim::sdk_error_name(st->error), st->error_info);
        r["code"] = st->error;
        r["features"] = feature_map(s);
        shim::emit(r);
        leave(1);
    }
    // Success: SDK threads are idle (progress hit 100, no error). Destroy the stitcher normally BEFORE the final
    // JSON so a crash in its destructor can't follow a result we already reported; _exit is for cancel/error only.
    json features = feature_map(s);
    stitcher.reset();
    shim::emit({{"ok", true},
                {"frames", job.frames.size()},
                {"features", features},
                {"seconds", seconds_since(t0)}});
    return 0;
}

static std::string lower_ext(const std::string& path) {
    std::string ext = fs::path(path).extension().string();
    std::transform(ext.begin(), ext.end(), ext.begin(), ::tolower);
    return ext;
}

int main(int argc, char** argv) {
    shim::init_stdout();
    ins::SetLogLevel(ins::InsLogLevel::ERR);
    if (argc == 2 && std::string(argv[1]) == "--version") {
        ins::InitEnv();
        shim::emit({{"name", TOOL}, {"version", EDITZ_SHIM_VERSION}, {"sdk", ins::GetVersion()}});
        return 0;
    }
    if (argc != 3 || std::string(argv[1]) != "--job") {
        shim::log(TOOL, "usage: ins-stitch-frames --job <job.json | ->");
        shim::emit(shim::error_result("E_USAGE", "expected --job <file|->"));
        return 2;
    }

    Job job;
    try {
        json j;
        if (std::string(argv[2]) == "-") {
            j = json::parse(std::cin);
        } else {
            std::ifstream in(argv[2]);
            if (!in) throw std::runtime_error(std::string("cannot read ") + argv[2]);
            j = json::parse(in);
        }
        job = parse_job(j);
        for (const auto& p : job.inputs) {
            if (!fs::exists(p)) throw std::runtime_error("input not found: " + p);
        }
        fs::create_directories(job.output_dir);
    } catch (const std::exception& e) {
        shim::emit(shim::error_result("E_BAD_JOB", e.what()));
        return 2;
    }

    ins::InitEnv();
    ins::SetModelFileRootDir(job.model_root_dir);
    shim::log(TOOL, std::to_string(job.frames.size()) + " frame(s) from " + job.inputs[0]);
    if (lower_ext(job.inputs[0]) == ".insp") return run_photo(job);
    return run_video(job);
}
