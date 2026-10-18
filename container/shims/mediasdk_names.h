// Name tables for MediaSDK enums (ins_common.h), so JSON carries names, not bare ints.
#pragma once

#include <map>
#include <optional>
#include <string>

#include <ins_common.h>

namespace shim {

inline std::string sdk_error_name(int code) {
    switch (static_cast<ins::SDKErrorCode>(code)) {
        case ins::SDKErrorCode::E_SUCCESS: return "E_SUCCESS";
        case ins::SDKErrorCode::E_OPEN_FILE: return "E_OPEN_FILE";
        case ins::SDKErrorCode::E_PARSE_METADATA: return "E_PARSE_METADATA";
        case ins::SDKErrorCode::E_CREATE_OFFSCREEN: return "E_CREATE_OFFSCREEN";
        case ins::SDKErrorCode::E_CREATE_RENDER_MODEL: return "E_CREATE_RENDER_MODEL";
        case ins::SDKErrorCode::E_FRAME_PARSE: return "E_FRAME_PARSE";
        case ins::SDKErrorCode::E_CREATE_RENDER_SOURCE: return "E_CREATE_RENDER_SOURCE";
        case ins::SDKErrorCode::E_UPDATE_RENDER_SOURCE: return "E_UPDATE_RENDER_SOURCE";
        case ins::SDKErrorCode::E_RENDER_FRAME: return "E_RENDER_FRAME";
        case ins::SDKErrorCode::E_SAVE_FRAME: return "E_SAVE_FRAME";
        case ins::SDKErrorCode::E_VIDEO_FRAME_EXPORTOR: return "E_VIDEO_FRAME_EXPORTOR";
        case ins::SDKErrorCode::E_FILE_TYPE_UNSUPPORT: return "E_FILE_TYPE_UNSUPPORT";
        case ins::SDKErrorCode::E_INTERNAL_ERROR: return "E_INTERNAL_ERROR";
        case ins::SDKErrorCode::E_UNKNOWN: return "E_UNKNOWN";
    }
    return "E_CODE_" + std::to_string(code);
}

inline std::string media_type_name(ins::MediaFileType t) {
    using M = ins::MediaFileType;
    switch (t) {
        case M::UNDEFINED: return "UNDEFINED";
        case M::VIDEO_NORMAL: return "VIDEO_NORMAL";
        case M::VIDEO_BULLETTIME: return "VIDEO_BULLETTIME";
        case M::VIDEO_TIMELAPSE: return "VIDEO_TIMELAPSE";
        case M::VIDEO_HDR: return "VIDEO_HDR";
        case M::VIDEO_STATIC_TIMELAPSE: return "VIDEO_STATIC_TIMELAPSE";
        case M::VIDEO_TIMESHIFT: return "VIDEO_TIMESHIFT";
        case M::VIDEO_SUPER_NORMAL: return "VIDEO_SUPER_NORMAL";
        case M::VIDEO_LOOPRECORDING: return "VIDEO_LOOPRECORDING";
        case M::VIDEO_FPV: return "VIDEO_FPV";
        case M::VIDEO_MOVIE: return "VIDEO_MOVIE";
        case M::VIDEO_SLOWMOTION: return "VIDEO_SLOWMOTION";
        case M::VIDEO_SELFIE: return "VIDEO_SELFIE";
        case M::VIDEO_PURE: return "VIDEO_PURE";
        case M::VIDEO_STARLAPSE: return "VIDEO_STARLAPSE";
        case M::VIDEO_DASH_CAM: return "VIDEO_DASH_CAM";
        case M::VIDEO_VIR_PTZ: return "VIDEO_VIR_PTZ";
        case M::PHOTO_NORMAL: return "PHOTO_NORMAL";
        case M::PHOTO_HDR: return "PHOTO_HDR";
        case M::PHOTO_INTERVALSHOOTING: return "PHOTO_INTERVALSHOOTING";
        case M::PHOTO_BURST: return "PHOTO_BURST";
        case M::PHOTO_AEB_NIGHT_MODE: return "PHOTO_AEB_NIGHT_MODE";
        case M::PHOTO_STARLAPSE: return "PHOTO_STARLAPSE";
        case M::PHOTO_PANO_MODE: return "PHOTO_PANO_MODE";
        case M::PHOTO_PURESHOTPLUS: return "PHOTO_PURESHOTPLUS";
        case M::PHOTO_STARTRAIL: return "PHOTO_STARTRAIL";
    }
    return "TYPE_" + std::to_string(static_cast<int>(t));
}

inline std::string feature_status_name(int v) {
    switch (v) {
        case -1: return "unknown";
        case 0: return "off";
        case 1: return "on";
        case 2: return "skipped";
        case 3: return "failed";
    }
    return std::to_string(v);
}

inline std::optional<ins::STITCH_TYPE> stitch_type_from_name(const std::string& s) {
    static const std::map<std::string, ins::STITCH_TYPE> m = {
        {"template", ins::STITCH_TYPE::TEMPLATE},
        {"optflow", ins::STITCH_TYPE::OPTFLOW},
        {"dynamicstitch", ins::STITCH_TYPE::DYNAMICSTITCH},
        {"aistitch", ins::STITCH_TYPE::AIFLOW},
    };
    auto it = m.find(s);
    if (it == m.end()) return std::nullopt;
    return it->second;
}

// Accessories relevant to the X5 (editz targets X5 only); names match editz/stitch.py.
inline std::optional<ins::CameraAccessoryType> accessory_from_name(const std::string& s) {
    using A = ins::CameraAccessoryType;
    static const std::map<std::string, A> m = {
        {"auto", A::kAutoDetect},
        {"normal", A::kNormal},
        {"invisible_dive_case_air", A::kInvisibleDiveCaseAir},
        {"invisible_dive_case_water", A::kInvisibleDiveCaseWater},
        {"lens_guard_a", A::kLensGuardA},
        {"lens_guard_s", A::kLensGuardS},
        {"nd16", A::kOnex5ND16},
        {"nd32", A::kOnex5ND32},
        {"nd64", A::kOnex5ND64},
    };
    auto it = m.find(s);
    if (it == m.end()) return std::nullopt;
    return it->second;
}

}  // namespace shim
