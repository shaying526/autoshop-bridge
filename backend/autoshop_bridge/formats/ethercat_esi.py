"""Read EtherCAT station identities and ESI device records from qualified layouts."""

import re
import struct

from autoshop_bridge.errors import BridgeError, FormatRejection
from autoshop_bridge.formats.system_variables import field, xml_root


_FRAME = struct.Struct("<II")
_MASTER_TAG = 0x10000001
_STATION_MASK = 0xfff80000
_ESI_TAG = re.compile(rb"<(?:[\w.-]+:)?EtherCATInfo\b")


def _invalid(offset, reason):
    raise FormatRejection("Unsupported EtherCAT station identity layout: " + reason,
                          code="ethercat_station_layout_unobserved", context=dict(offset=offset, reason=reason))


def _frame(raw, offset):
    if offset + _FRAME.size > len(raw):
        _invalid(offset, "truncated record header")
    tag, size = _FRAME.unpack_from(raw, offset)
    end = offset + _FRAME.size + size
    if end > len(raw):
        _invalid(offset, "record exceeds the native file")
    return tag, raw[offset+_FRAME.size:end], end


def _fields(raw, offset, tags, sizes):
    values = []
    for tag, size in zip(tags, sizes):
        actual, value, end = _frame(raw, offset)
        if actual != tag or len(value) != size:
            _invalid(offset, "unexpected field tag or size")
        values.append(value)
        offset = end
    return values, offset


def stations(raw):
    """Read the ordered master station frames and cross-check both stored counts."""
    header, cursor = _fields(raw, 0, (0x00271001,), (4,))
    if header[0] not in (b"\x47\0\0\0", b"\x5b\0\0\0"):
        _invalid(0, "unobserved master archive header")
    master, cursor = _fields(raw, cursor, range(_MASTER_TAG, _MASTER_TAG+13),
                             (1, 4, 4, 1, 1, 1, 4, 4, 1, 1, 4, 1, 1))
    if master[10] != header[0]:
        _invalid(cursor, "master archive identity differs")
    if _frame(raw, cursor)[0] == 0x10000064:
        _, cursor = _fields(raw, cursor, range(0x10000064, 0x10000067), (1, 4, 4))
    count = master[8][0]
    result = []
    for station in range(1, count+1):
        base = 0x10000000 + (station << 19)
        if base >= 0x18000000:
            _invalid(cursor, "station index exceeds the observed tag namespace")
        offset = cursor
        samples, cursor = _fields(raw, cursor, (base+1, base+2), (1, 2))
        if int.from_bytes(samples[1], "little") != station-1:
            _invalid(offset, "station order differs from its declared index")
        identity_tags = [base+15, base+16, base+17]
        identity = {}
        while True:
            tag, value, end = _frame(raw, cursor)
            if tag & _STATION_MASK != base:
                break
            if tag in identity_tags:
                if tag in identity or tag != identity_tags[len(identity)] or len(value) != 4:
                    _invalid(cursor, "station identity fields are ambiguous or out of order")
                identity[tag] = int.from_bytes(value, "little")
            elif tag in (base+1, base+2):
                _invalid(cursor, "duplicate station header")
            cursor = end
        if len(identity) != 3:
            _invalid(offset, "station identity fields are incomplete")
        result.append(dict(station=station, station_index_raw=station-1, record_offset=offset,
                           **dict(zip(("vendor_id", "product_code", "revision"), identity.values()))))
    total, _ = _fields(raw, cursor, (0x19000002,), (2,))
    if int.from_bytes(total[0], "little") != count:
        _invalid(cursor, "the station counts differ")
    return result


def _u32(text):
    text = (text or "").strip()
    if re.fullmatch(r"(?:#x|0x)[0-9a-f]{1,8}", text, re.I):
        return int(text[2:], 16)
    if re.fullmatch(r"[0-9]{1,10}", text) and int(text) <= 0xffffffff:
        return int(text)
    raise BridgeError("Invalid ESI identity number.")


def devices(raw):
    """Return None for other XML resources in the same installation directory."""
    if not _ESI_TAG.search(raw.replace(b"\0", b"")):
        return None
    # Native nine-axis ESI catalogs can contain over 100,000 PDO/SDO nodes.
    root = xml_root(raw, "EtherCATInfo", node_limit=250000)
    vendor = root.findall("./Vendor")
    if len(vendor) != 1:
        raise BridgeError("Expected one ESI Vendor definition.")
    vendor_id = _u32(field(vendor[0], "Id", required=True))
    result = []
    for index, entry in enumerate(root.findall("./Descriptions/Devices/Device"), 1):
        types = entry.findall("Type")
        if len(types) != 1:
            raise BridgeError("Expected one ESI Type per device.")
        kind = types[0]
        name = next((node.text.strip() for node in entry.findall("Name") if node.text and node.text.strip()), None)
        result.append(dict(device_index=index, vendor_id=vendor_id, product_code=_u32(kind.get("ProductCode")),
                           revision=_u32(kind.get("RevisionNo")), type=(kind.text or "").strip(), name=name))
    if not result:
        raise BridgeError("No ESI device identity was found.")
    return result
