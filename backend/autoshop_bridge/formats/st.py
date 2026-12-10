"""Sample-driven ST container recognition, not a full AutoShop parser.

Evidence: 08_data/autoshop_format_probe and the project format study.
Unknown prefix and per-line fields must remain byte-for-byte unchanged.
"""

import struct
from dataclasses import dataclass

from autoshop_bridge.errors import BridgeError

KEY = b"SclSoftware"
PROFILE = "autoshop-st-line-table-v1-experimental"
MAX_NATIVE_SIZE = 16 * 1024 * 1024
# User-reported AutoShop V4.11.0.5 program-body limit; not a table-row limit.
MAX_PROGRAM_LINES = 1000
# V4.12.0.3 saves the embedded and standalone ST archive as version 6.2.
# Preserve the observed trailer verbatim. Its contents are opaque to the writer.
ARCHIVE_VERSION_OFFSET = 20
ARCHIVE_62_VERSION = b"6.2\0"
ARCHIVE_62_TRAILER = b"\xff\xfe\xff\0"

# AutoShop V4.12.0.3 uses the same header and four default local-variable
# categories for standalone LiteST and LD subprogram archives.
PROGRAM_ARCHIVE_62_PREFIX = (
    b"AutoShop" + bytes(12) + ARCHIVE_62_VERSION + b"\x006.0\0\0\0clQobtqa" + bytes(96)
    + bytes.fromhex(
        "0400ffff01000800434c56544974656d0000000001000000000000000000000180"
        "0100000001000000000000000000000180020000000100000000000000000000"
        "0180020000000100000000000000000000"
    )
)
_BLANK_ROUTINE_62 = PROGRAM_ARCHIVE_62_PREFIX + bytes(12) + ARCHIVE_62_TRAILER


def is_archive_62(raw: bytes) -> bool:
    return raw[ARCHIVE_VERSION_OFFSET:ARCHIVE_VERSION_OFFSET + 4] == ARCHIVE_62_VERSION


def matches_saved_archive_upgrade(before: bytes, after: bytes) -> bool:
    """Match the observed 6.1 to 6.2 embedded ST save conversion exactly."""
    start = ARCHIVE_VERSION_OFFSET
    end = start + len(ARCHIVE_62_VERSION)
    return before[start:end] == b"6.1\0" and after == (
        before[:start] + ARCHIVE_62_VERSION + before[end:] + ARCHIVE_62_TRAILER
    )


def decode(payload: bytes) -> bytes:
    return bytes(
        (((value ^ (i & 255)) if i % 2 == 0 else value) - KEY[(i + 1) % len(KEY)]) & 255
        for i, value in enumerate(payload)
    )


def encode(source: bytes) -> bytes:
    return bytes(
        ((value + KEY[(i + 1) % len(KEY)]) & 255) ^ ((i & 255) if i % 2 == 0 else 0)
        for i, value in enumerate(source)
    )


def validate_text(source: bytes) -> None:
    try:
        text = source.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BridgeError("Source must be strict UTF-8.") from exc
    if text.startswith("\ufeff"):
        raise BridgeError("Source must be UTF-8 without BOM.")
    if any(ord(char) < 32 and char not in "\t\r\n" for char in text):
        raise BridgeError("Source contains unsupported control characters.")
    if b"\r" in source.replace(b"\r\n", b""):
        raise BridgeError("Lone CR is unsupported; use LF or CRLF.")


def line_column_offset(row: bytes, column: int) -> int:
    """Map a one-based Unicode code-point column to the byte offset in one line."""
    text = row.rstrip(b"\r").decode("utf-8")
    if type(column) is not int or not 1 <= column <= len(text) + 1:
        raise BridgeError("Requested column is outside the selected line.")
    return len(text[:column - 1].encode("utf-8"))


def lexical_spans(text):
    """Yield comment and quoted-text spans, including unterminated constructs."""
    i = 0
    size = len(text)
    while i < size:
        start = i
        if text.startswith("//", i):
            line_end = text.find("\n", i)
            i = size if line_end < 0 else line_end
            yield "line_comment", start, i, True
        elif text.startswith("(*", i):
            i, depth = i + 2, 1
            while i < size and depth:
                if text.startswith("(*", i):
                    depth, i = depth + 1, i + 2
                elif text.startswith("*)", i):
                    depth, i = depth - 1, i + 2
                else:
                    i += 1
            yield "block_comment", start, i, depth == 0
        elif text[i] in "'\"":
            quote, i = text[i], i + 1
            closed = False
            while i < size:
                if text[i] == "$" or text.startswith(quote * 2, i):
                    i += 2
                elif text[i] == quote:
                    i += 1
                    closed = True
                    break
                else:
                    i += 1
            yield "quoted_text", start, min(i, size), closed
        else:
            i += 1


def validate_program_edit(source: bytes) -> None:
    """Editor edits need no invented native row metadata; retain body limits."""
    validate_text(source)
    if len(source) > MAX_NATIVE_SIZE:
        raise BridgeError("Source exceeds the supported size limit.")
    if source.count(b"\n") + 1 > MAX_PROGRAM_LINES:
        raise BridgeError("Program body exceeds the 1000-line AutoShop limit.")


def new_subprogram(source: bytes) -> bytes:
    """Create the observed 6.2 subprogram archive, with optional initial text."""
    validate_program_edit(source)
    count = source.count(b"\n") + 1 if source else 0
    raw = (PROGRAM_ARCHIVE_62_PREFIX + struct.pack("<I", len(source)) + encode(source)
           + struct.pack("<II", 0, count)
           + b"".join(struct.pack("<IIII", index, 0, 0, 0) for index in range(count))
           + ARCHIVE_62_TRAILER)
    observed = parse(raw)
    if observed.source != source or observed.line_table_count != count:
        raise BridgeError("New ST subprogram archive failed complete readback.")
    return raw


@dataclass(frozen=True)
class Container:
    raw: bytes
    length_offset: int
    payload_offset: int
    payload_length: int
    source: bytes
    line_count: int

    @property
    def line_table_count(self):
        return self.line_count

    @property
    def line_table_end(self):
        return self.payload_offset + self.payload_length + 8 + 16 * self.line_table_count

    def rebuild(self, source: bytes) -> bytes:
        validate_text(source)
        if source == self.source:
            return self.raw
        if self.source.count(b"\n") + 1 != self.line_table_count:
            raise BridgeError(
                "Stored line table differs from source; native file edits are blocked."
            )
        if source.count(b"\n") + 1 > MAX_PROGRAM_LINES:
            raise BridgeError("Program body exceeds the 1000-line AutoShop limit.")
        if source.count(b"\n") + 1 != self.line_count:
            raise BridgeError(
                "Line count changed. AutoShop line metadata is not understood; "
                "adding/removing lines is blocked."
            )
        if len(source) > MAX_NATIVE_SIZE:
            raise BridgeError("Source exceeds the supported size limit.")
        result = (
            self.raw[: self.length_offset]
            + struct.pack("<I", len(source))
            + encode(source)
            + self.raw[self.payload_offset + self.payload_length :]
        )
        if len(result) > MAX_NATIVE_SIZE:
            raise BridgeError("Result exceeds the supported size limit.")
        rebuilt = parse(result)
        if rebuilt.source != source or rebuilt.payload_offset != self.payload_offset:
            raise BridgeError("Rebuilt container failed structural verification.")
        return result


def matches_saved_zero_line_refresh(before: Container, after: Container, *, verified_body_change=False) -> bool:
    """Match a normal save that refreshes only the observed all-zero line records."""
    def start(obj):
        offset = obj.payload_offset + obj.payload_length
        count = obj.line_table_count
        expected = struct.pack("<II", 0, count) + b"".join(
            struct.pack("<IIII", index, 0, 0, 0) for index in range(count)
        )
        if obj.raw[offset:obj.line_table_end] != expected:
            raise BridgeError("Unknown nonzero embedded ST line metadata changed during save.")
        return offset

    old_start, new_start = start(before), start(after)
    if verified_body_change:
        old_start, new_start = before.length_offset, after.length_offset
    return (
        before.line_table_count != after.line_table_count
        and after.line_table_count == after.source.count(b"\n") + 1
        and before.raw[:old_start] == after.raw[:new_start]
        and before.raw[before.line_table_end:] == after.raw[after.line_table_end:]
    )


def parse(raw: bytes, *, allow_line_count_mismatch=False) -> Container:
    """Find exactly one UTF-8 payload followed by the observed row structure.

    Offsets and program names are discovered. The trailing structure is used as
    a discriminator, not as proof of compatibility with untested versions.
    FB envelopes independently validate the object boundary and may opt into
    observed stale row counts. Row structure/indices remain mandatory, and
    rebuild refuses edits when that count differs from the decoded source.
    """
    if raw == _BLANK_ROUTINE_62:
        offset = len(PROGRAM_ARCHIVE_62_PREFIX)
        return Container(raw, offset, offset + 4, 0, b"", 0)
    if len(raw) > MAX_NATIVE_SIZE or not raw.startswith(b"AutoShop"):
        raise BridgeError("Unsupported AutoShop container or size (limit 16 MiB).")
    table_end = len(raw)
    if is_archive_62(raw):
        if not raw.endswith(ARCHIVE_62_TRAILER):
            raise BridgeError("Unsupported ST 6.2 archive trailer.")
        table_end -= len(ARCHIVE_62_TRAILER)
    found = []
    for offset in range(8, table_end - 11):
        length = struct.unpack_from("<I", raw, offset)[0]
        payload_offset = offset + 4
        end = payload_offset + length
        remaining = table_end - end
        if remaining < 24 or (remaining - 8) % 16:
            continue
        zero, count = struct.unpack_from("<II", raw, end)
        if zero != 0 or count != (remaining - 8) // 16:
            continue
        if any(
            struct.unpack_from("<I", raw, end + 8 + i * 16)[0] != i
            for i in range(count)
        ):
            continue
        source = decode(raw[payload_offset:end])
        try:
            validate_text(source)
        except BridgeError:
            continue
        if source.count(b"\n") + 1 != count and not allow_line_count_mismatch:
            continue
        found.append(Container(raw, offset, payload_offset, length, source, count))
        if len(found) > 1:
            raise BridgeError("Ambiguous source regions; refusing to guess.")
    if not found:
        raise BridgeError("Unsupported ST layout: no unique source/line-table match.")
    return found[0]
