"""RFC 8785 JSON and semantic asset hashes; no serializer dependency.

Float repr supplies the shortest round-tripping decimal with ties to even;
ECMAScript's decimal-point/exponent placement is applied separately. Integer
inputs must be exactly interoperable, so unsafe Python integers are rejected.
"""
from collections.abc import Mapping
import hashlib
import hmac
import json
import math
import unicodedata

from .models import MAX_SAFE_INTEGER, Manifest

MAX_PAYLOAD_FILES = 256
MAX_PAYLOAD_FILE_BYTES = 64 * 1024 * 1024
MAX_PAYLOAD_BYTES = 256 * 1024 * 1024
SEMANTIC_FIELDS = frozenset({"kind", "name", "engine", "tier", "params", "requires", "constraints"})


def _string(value: str) -> str:
    if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ValueError("JCS forbids lone surrogate code points")
    return json.dumps(value, ensure_ascii=False)


def _float(value: float) -> str:
    if not math.isfinite(value):
        raise ValueError("JCS requires finite numbers")
    if value == 0:
        return "0"
    sign = "-" if value < 0 else ""
    mantissa, marker, exponent = repr(abs(value)).partition("e")
    decimal_exponent = int(exponent) if marker else 0
    before, dot, after = mantissa.partition(".")
    digits = before + after
    point = len(before) + decimal_exponent
    leading = len(digits) - len(digits.lstrip("0"))
    digits = digits.lstrip("0").rstrip("0")
    point -= leading
    if 0 < point <= 21:
        body = digits[:point] + "." + digits[point:] if point < len(digits) else digits + "0" * (point - len(digits))
    elif -6 < point <= 0:
        body = "0." + "0" * -point + digits
    else:
        body = digits[0] + ("." + digits[1:] if len(digits) > 1 else "")
        power = point - 1
        body += "e" + ("+" if power >= 0 else "-") + str(abs(power))
    return sign + body


def canonical_json(value) -> bytes:
    """Serialize JSON values to RFC 8785 canonical UTF-8 bytes.

    This function accepts already parsed JSON, not JSON text. Object keys must
    be strings; non-JSON types, nonfinite numbers, and invalid Unicode fail.
    """
    def encode(item, depth=0):
        if depth > 64:
            raise ValueError("canonical JSON nesting exceeds 64")
        if item is None:
            return "null"
        if type(item) is bool:
            return "true" if item else "false"
        if type(item) is int:
            if abs(item) > MAX_SAFE_INTEGER:
                raise ValueError("integer exceeds the IEEE 754 safe integer range")
            return str(item)
        if type(item) is float:
            return _float(item)
        if type(item) is str:
            return _string(item)
        if type(item) in (list, tuple):
            return "[" + ",".join(encode(part, depth + 1) for part in item) + "]"
        if isinstance(item, Mapping):
            if any(type(key) is not str for key in item):
                raise ValueError("JSON object keys must be strings")
            for key in item:
                _string(key)
            keys = sorted(item, key=lambda key: key.encode("utf-16-be"))
            return "{" + ",".join(_string(key) + ":" + encode(item[key], depth + 1) for key in keys) + "}"
        raise ValueError(f"unsupported JSON value type: {type(item).__name__}")
    return encode(value).encode("utf-8")


def validate_payload_path(path: str) -> str:
    """Require an already normalized POSIX path relative to payload/."""
    if type(path) is not str or not path or path.startswith("/") or "\\" in path or ":" in path:
        raise ValueError("payload path must be a relative POSIX path")
    if any(unicodedata.category(char) in {"Cc", "Cs"} for char in path):
        raise ValueError("payload path contains a control character or surrogate")
    parts = path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("payload path must not contain empty, dot, or traversal components")
    if len(path.encode("utf-8")) > 4096 or any(len(part.encode("utf-8")) > 255 for part in parts):
        raise ValueError("payload path is too long")
    return path


def validate_payload(payload: Mapping[str, bytes]) -> None:
    """Validate payload paths, byte contents, file conflicts, and size caps."""
    if not isinstance(payload, Mapping):
        raise ValueError("payload must map relative paths to bytes")
    if len(payload) > MAX_PAYLOAD_FILES:
        raise ValueError("payload has too many files")
    total = 0
    for path, data in payload.items():
        validate_payload_path(path)
        if type(data) is not bytes:
            raise ValueError("payload contents must be bytes")
        total += len(data)
        if len(data) > MAX_PAYLOAD_FILE_BYTES or total > MAX_PAYLOAD_BYTES:
            raise ValueError("payload exceeds its size limit")
    # Adjacent paths in component order share every possible colliding prefix.
    # NFD(casefold(NFD(text))) implements canonical caseless matching. These
    # keys are used only to detect aliases, never for storage or hash input.
    paths = []
    for path in payload:
        parts = tuple(path.split("/"))
        keys = tuple(unicodedata.normalize("NFD", unicodedata.normalize("NFD", part).casefold())
                     for part in parts)
        paths.append((keys, parts))
    paths.sort()
    for (left_keys, left_parts), (right_keys, right_parts) in zip(paths, paths[1:]):
        for left_key, right_key, left, right in zip(left_keys, right_keys, left_parts, right_parts):
            if left_key != right_key:
                break
            if left != right:
                raise ValueError("payload paths conflict on a case-insensitive or Unicode-normalizing filesystem")
        else:
            raise ValueError("payload path conflicts with another payload file")


def content_sha256(manifest: Manifest, payload: Mapping[str, bytes]) -> str:
    """Hash manifest semantics, then each path + NUL + length + NUL + bytes.

    Payload paths are relative to the payload directory. Previews, validation,
    and other object files must not be included by the storage caller.
    """
    validate_payload(payload)
    semantic = manifest.model_dump(mode="json", include=SEMANTIC_FIELDS)
    digest = hashlib.sha256(canonical_json(semantic))
    for path in sorted(payload):
        data = payload[path]
        digest.update(path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(len(data)).encode("ascii"))
        digest.update(b"\0")
        digest.update(data)
    return digest.hexdigest()


def verify_content(manifest: Manifest, payload: Mapping[str, bytes]) -> None:
    """Raise ValueError unless the declared hash matches the content."""
    if not hmac.compare_digest(manifest.content_sha256, content_sha256(manifest, payload)):
        raise ValueError("asset content hash mismatch")
