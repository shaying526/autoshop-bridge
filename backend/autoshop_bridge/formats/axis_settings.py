"""Easy522 linear axis records, station copies and scaled startup entries."""
import math
import struct
import zlib

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.projects.ethercat_pdo import _axis_regions, _offsets


# Axis record tag, data format, station record tag, data format.
FIELDS = {
    "positive_limit": (0x0c, "d", 0x11, "f"),
    "negative_limit": (0x0d, "d", 0x12, "f"),
    "max_speed": (0x13, "f", 0x1a, "f"),
    "pulses_per_rev": (0x1b, "I", 0x28, "I"),
    "travel_per_rev": (0x1c, "d", 0x29, "f"),
    "gear_numerator": (0x20, "I", 0x2a, "I"),
    "gear_denominator": (0x21, "I", 0x2b, "I"),
    "jog_speed": (0x2e, "f", 0x3e, "f"),
    "max_acceleration": (0x2f, "f", 0x3f, "f"),
}


def check(ok, reason):
    if not ok:
        raise BridgeError("Axis settings: " + reason)


def _unique(raw, tag, size):
    locations = [offset + 8 for offset in _offsets(raw, tag)
                 if raw[offset+4:offset+8] == struct.pack("<I", size) and offset+8+size <= len(raw)-4]
    check(len(locations) == 1, f"missing or ambiguous linked field {tag:x}")
    return locations[0]


def _scaled(value, info):
    value *= info["pulses_per_rev"]
    if info["gear_enabled"]:
        value *= info["gear_numerator"]
        value /= info["gear_denominator"]
    value /= info["travel_per_rev"]
    check(0 <= value < 2**32, "scaled startup value outside UINT32")
    return int(value)


def _record(raw, name, anchor):
    start = raw.rfind(struct.pack("<II", 0x80000101, 4), 0, anchor)
    check(start >= 0, "missing axis prefix")
    pos, offsets = start, {}
    for index in range(1, 0x30):
        check(pos + 8 <= len(raw)-4, "truncated axis")
        tag, size = struct.unpack_from("<II", raw, pos)
        check(tag == 0x80000100 + index and pos + 8 + size <= len(raw)-4, "unknown axis sequence")
        offsets[index] = (pos+8, size)
        pos += 8 + size
    check(offsets[0x29][0] == anchor+8, "name anchor differs")

    def field(key, fmt):
        offset, size = offsets[key]
        check(size == struct.calcsize("<"+fmt), "unexpected field length")
        return struct.unpack_from("<"+fmt, raw, offset)[0]

    axis_id = field(3, "I")
    check(axis_id == field(4, "I") and axis_id < 255, "unobserved axis index")
    station = 0x19000100 + 256 * axis_id
    check(field(1, "I") == struct.unpack_from("<I", raw, _unique(raw, station+3, 4))[0],
          "station reference differs")
    addr, size = offsets[7]
    try:
        device = raw[addr:addr+size].decode("utf8")
    except UnicodeError as exc:
        raise BridgeError("Invalid axis device name.") from exc
    enabled = field(0x1a, "I")
    flag = _unique(raw, station+0x27, 1)
    check(device and field(0x18, "I") == 1 and field(0x19, "I") == 0 and field(0x22, "I") == 1
          and enabled in (0, 1) and raw[flag] == enabled, "unsupported unit or gearing layout")
    info = dict(name=name, axis_id=axis_id, output_device=device, station_reference_raw=field(1, "I"),
                unit="mm", software_limits_enabled=bool(field(0xb, "I")))
    info["gear_enabled"] = bool(enabled)
    locations = {"gear_enabled": [(offsets[0x1a][0], "I"), (flag, "B")]}
    for key, (tag, fmt, secondary, wire) in FIELDS.items():
        if enabled and key == "travel_per_rev":
            tag = 0x1e
        value = field(tag, fmt)
        copy = _unique(raw, station+secondary, 4)
        check(math.isfinite(value) and raw[copy:copy+4] == struct.pack("<"+wire, value),
              "station copy differs for " + key)
        info[key] = value
        locations[key] = [(offsets[tag][0], fmt), (copy, wire)]
    travel = info["travel_per_rev"]
    check(travel > 0 and info["pulses_per_rev"] > 0 and info["gear_numerator"] > 0
          and info["gear_denominator"] > 0, "invalid scaling parameters")
    for index in (0x1d, 0x1f):
        pos, size = offsets[index]
        distance = field(index-1, "d")
        text = raw[pos:pos+size]
        check(distance > 0 and math.isfinite(distance), "invalid travel")
        if text != format(distance, ".15g").encode("ascii"):
            # F7 copies active travel into the inactive double but retains its old display text.
            check(enabled and index == 0x1d and distance == travel and 0 < size <= 15
                  and text.replace(b".", b"", 1).isdigit() and float(text) > 0
                  and format(float(text), ".15g").encode("ascii") == text, "unobserved travel text")
            locations["normalized_inactive"] = [(offsets[index-1][0], "d")]
        locations[index-1] = [(offsets[index-1][0], "d"), (pos, f"{size}s")]
    # Follow the indexed startup records and verify the original conversion before editing.
    scaled = []
    for signature, factor in ((b"\x99\x60\x01\x04", 0x25), (b"\x9a\x60\x00\x04", 0x26),
                              (b"\x99\x60\x02\x04", 0x27), (b"\x7f\x60\x00\x04", None)):
        prefix = 0x100c0200 + (axis_id << 19)
        matches = []
        cursor = 0
        needle = struct.pack("<I", 18) + signature
        while True:
            pos = raw.find(needle, cursor, start)
            if pos < 0:
                break
            cursor = pos + 1
            if pos >= 4 and struct.unpack_from("<I", raw, pos-4)[0] & 0xffffff00 == prefix:
                matches.append(pos+8)
        check(len(matches) == 1, "unqualified startup mapping")
        value = field(factor, "f") if factor else info["max_speed"]
        check(math.isfinite(value) and 0 <= value <= 1e12, "invalid startup value")
        check(_scaled(value, info) == struct.unpack_from("<I", raw, matches[0])[0],
              "startup scaling differs")
        scaled.append((matches[0], value if factor else None))
    return info, locations, scaled


def _records(raw):
    check(len(raw) >= 16 and raw[:8] == bytes.fromhex("0110270004000000")
          and zlib.crc32(raw[:-4]) == struct.unpack_from("<I", raw, len(raw)-4)[0], "invalid header or CRC")
    regions = _axis_regions(raw)
    check(len(regions) <= 64, "unsupported axis count")
    records = [_record(raw, name, pos) for name, (pos, _) in regions.items()]
    check(len({r[0]["axis_id"] for r in records}) == len(records), "duplicate axis index")
    return records


def decode(raw):
    return [info for info, _, _ in _records(raw)]


def rebuild(raw, request):
    check(request.keys() == {"axis", "set"} and isinstance(request["set"], dict) and request["set"]
          and request["set"].keys() <= (FIELDS.keys() | {"gear_enabled"}), "expected axis and supported set fields")
    records = _records(raw)
    selected = [r for r in records if r[0]["name"] == request["axis"]]
    check(len(selected) == 1, "expected one exact axis name")
    old, locations, scaled = selected[0]
    new = dict(old, **request["set"])
    candidate = bytearray(raw)
    resized = []
    changes = request["set"]
    check(type(new["gear_enabled"]) is bool, "expected boolean gear_enabled")
    if new["gear_enabled"] != old["gear_enabled"]:
        check("travel_per_rev" in changes, "specify active travel when changing gear mode")
    if not new["gear_enabled"]:
        check(not {"gear_numerator", "gear_denominator"}.intersection(changes), "gear mode is disabled")
    locations["travel_per_rev"] = [locations["travel_per_rev"][1]] + locations[0x1e]
    if not new["gear_enabled"]:
        locations["travel_per_rev"] += locations[0x1c]
    elif "normalized_inactive" in locations:
        locations["travel_per_rev"] += locations["normalized_inactive"]
    for key, value in changes.items():
        if key == "gear_enabled":
            value = int(value)
        check(type(value) in (int, float) and -1e12 < value < 1e12, "expected finite numeric value")
        if key in ("pulses_per_rev", "gear_numerator", "gear_denominator"):
            check(type(value) is int and 0 < value <= 0xffffffff, "expected positive UINT32")
        for pos, fmt in locations[key]:
            item = value
            if fmt.endswith("s"):
                item = format(value, ".15g").encode("ascii")
                check(not b"e" in item and len(item) <= 15, "unsupported travel text")
                resized.append((pos, int(fmt[:-1]), item))
                continue
            struct.pack_into("<"+fmt, candidate, pos, item)
    check(new["negative_limit"] < new["positive_limit"] and new["travel_per_rev"] > 0
          and new["max_acceleration"] > 0 and 0 <= new["jog_speed"] <= new["max_speed"], "inconsistent axis settings")
    speed = struct.unpack_from("<f", candidate, locations["max_speed"][0][0])[0]
    for pos, factor in scaled:
        struct.pack_into("<I", candidate, pos, _scaled(speed if factor is None else factor, new))
    for pos, length, text in sorted(resized, reverse=True):
        candidate[pos-4:pos+length] = struct.pack("<I", len(text)) + text
    struct.pack_into("<I", candidate, len(candidate)-4, zlib.crc32(candidate[:-4]))
    result = bytes(candidate)
    for before, after in zip(records, decode(result)):
        expected = new if before[0] is old else before[0]
        check(all(math.isclose(v, after[k], rel_tol=1e-6) if type(v) in (float, int) else v == after[k]
                  for k, v in expected.items()), "axis readback differs")
    return result
