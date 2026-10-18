// ins-telemetry <file> <out_dir> : InsMetaDataSDK -> gyro.csv, gps.csv, exposure.csv,
// timelapse.csv in out_dir, plus one summary JSON object on stdout.
// Timestamps are written exactly as the SDK reports them (units differ per stream; see metaData.h).
#include <cstdio>
#include <filesystem>
#include <memory>

#include <metaData.h>

#include "shim_common.h"

static const char* TOOL = "ins-telemetry";
namespace fs = std::filesystem;

struct FileCloser {
    void operator()(FILE* f) const {
        if (f) std::fclose(f);
    }
};
using File = std::unique_ptr<FILE, FileCloser>;  // closed on every return path

static File open_csv(const fs::path& p, const char* header) {
    File f(std::fopen(p.c_str(), "w"));
    if (f) std::fprintf(f.get(), "%s\n", header);
    return f;
}

static const char* hemisphere(char c) {
    switch (c) {
        case 'N': return "N";
        case 'S': return "S";
        case 'E': return "E";
        case 'W': return "W";
    }
    return "";
}

int main(int argc, char** argv) {
    shim::init_stdout();
    if (argc == 2 && std::string(argv[1]) == "--version") {
        shim::emit({{"name", TOOL}, {"version", EDITZ_SHIM_VERSION}});
        return 0;
    }
    if (argc != 3) {
        shim::log(TOOL, "usage: ins-telemetry <file> <out_dir>");
        shim::emit(shim::error_result("E_USAGE", "expected <file> <out_dir>"));
        return 2;
    }
    const std::string file = argv[1];
    const fs::path out = argv[2];
    if (!fs::exists(file)) {
        shim::emit(shim::error_result("E_OPEN_FILE", "file not found: " + file));
        return 1;
    }
    std::error_code ec;
    fs::create_directories(out, ec);
    if (ec) {
        shim::emit(shim::error_result("E_OUTPUT_DIR", "cannot create " + out.string() + ": " + ec.message()));
        return 1;
    }

    ins_metadata::MetaDataParser parser;
    if (!parser.Parse(file)) {
        shim::emit(shim::error_result("E_PARSE_METADATA", "MetaDataParser::Parse failed for " + file));
        return 1;
    }
    std::vector<GyroDataItem_t> gyro;
    std::vector<GpsDataItem_t> gps;
    std::vector<ExposureDataItem_t> exposure;
    std::vector<RawTimelapseItem_t> timelapse;
    parser.GetGyroData(gyro);  // false/empty simply means the stream is absent
    parser.GetGPSData(gps);
    parser.GetExposureData(exposure);
    parser.GetTimelapsePtsData(timelapse);

    File f = open_csv(out / "gyro.csv", "timestamp,ax,ay,az,gx,gy,gz");
    File g = open_csv(out / "gps.csv", "timestamp,latitude,north_south,longitude,east_west,altitude");
    File e = open_csv(out / "exposure.csv", "timestamp,shutter_speed_s");
    File t = open_csv(out / "timelapse.csv", "timestamp");
    if (!f || !g || !e || !t) {
        shim::emit(shim::error_result("E_OUTPUT_DIR", "cannot write CSV files in " + out.string()));
        return 1;
    }
    for (const auto& x : gyro) {
        std::fprintf(f.get(), "%lld,%.17g,%.17g,%.17g,%.17g,%.17g,%.17g\n", static_cast<long long>(x.timestamp),
                     x.acceleration[0], x.acceleration[1], x.acceleration[2],
                     x.rotation[0], x.rotation[1], x.rotation[2]);
    }
    for (const auto& x : gps) {
        std::fprintf(g.get(), "%lld,%.17g,%s,%.17g,%s,%.17g\n", static_cast<long long>(x.timestampMs), x.latitude,
                     hemisphere(x.north_south), x.longitude, hemisphere(x.east_west), x.altitude);
    }
    for (const auto& x : exposure) {
        std::fprintf(e.get(), "%lld,%.17g\n", static_cast<long long>(x.timestamp), x.shutter_speed_s);
    }
    for (const auto& x : timelapse) {
        std::fprintf(t.get(), "%lld\n", static_cast<long long>(x.timestamp));
    }
    f.reset();
    g.reset();
    e.reset();
    t.reset();

    shim::log(TOOL, file + ": gyro=" + std::to_string(gyro.size()) + " gps=" + std::to_string(gps.size()));
    shim::emit({
        {"ok", true},
        {"camera_type", parser.GetCameraType()},
        {"firmware", parser.GetFireWareVersion()},
        {"serial", parser.GetSerialNumber()},
        {"first_timestamp", parser.GetFirstTimeStamp()},
        {"counts", {{"gyro", gyro.size()}, {"gps", gps.size()}, {"exposure", exposure.size()},
                    {"timelapse", timelapse.size()}}},
        {"files", {{"gyro", "gyro.csv"}, {"gps", "gps.csv"}, {"exposure", "exposure.csv"},
                   {"timelapse", "timelapse.csv"}}},
    });
    return 0;
}
