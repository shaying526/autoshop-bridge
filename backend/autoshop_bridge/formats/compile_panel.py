"""Recognize the observed V4.12 Chinese Compile All footer without guessing glyphs."""

from datetime import datetime, timedelta
import struct
import zlib
from pathlib import Path


_INK_COLUMNS = 222
_GLYPH_HEIGHT = 13
_ROW_HEIGHT = 15
_CLIENT_BORDER = 3
_CELL_WIDTH = 6
_MAX_IMAGE_PIXELS = 20_000_000
_BLACK, _WHITE, _MAROON, _NAVY = b"\0\0\0", b"\xff\xff\xff", b"\x80\0\0", b"\0\0\x80"

# Column masks for the bitmap font observed in AutoShop's own compile pane.
# Match exact colors and pixels. Other fonts, themes or DPI stay visual-only.
_CHARACTERS = {
    (1008, 1032, 1032, 1032, 1008, 0): "0",
    (0, 1040, 2040, 1024, 0, 0): "1",
    (1584, 1288, 1160, 1096, 1072, 0): "2",
    (528, 1032, 1096, 1096, 944, 0): "3",
    (384, 320, 1328, 2040, 1280, 0): "4",
    (760, 1096, 1096, 1096, 904, 0): "5",
    (992, 1168, 1096, 1096, 912, 0): "6",
    (0, 8, 1928, 104, 24, 0): "7",
    (944, 1096, 1096, 1096, 944, 0): "8",
    (624, 1160, 1160, 584, 496, 0): "9",
    (2048, 1536, 384, 96, 24, 4): "/",
    (0, 0, 1056, 0, 0, 0): ":",
    (0,) * _CELL_WIDTH: " ",
}


def _mask(columns):
    return tuple(int(column, 16) for column in columns.split())


_STATISTICS_OPEN = _mask(
    "0930 09a8 0566 0510 1000 08c8 07a8 009a 0f8c 10a8 19c8 0000 0020 "
    "0022 0fe4 0400 0240 0040 0040 1ffe 0040 0040 0040 0000 0000 0000 "
    "0000 0000 0000 0000 0040 0040 0040 0040 0040 0040 0000 0000 0000 "
    "0000 0000 0000 0000 0000 01f0 060c 0802 0000 "
)
_STATISTICS_CLOSE = _mask(
    "0000 0802 060c 01f0 0000 0000 0130 1fee 0928 0508 0020 1fa8 0abe "
    "0aa8 0aa8 0abe 1fa8 0000 0022 0fe4 0500 1140 095e 0552 03d2 0552 "
    "095e 1140 1100 0000 "
)
_SOURCE_LINES_PREFIX = _mask(
    "1000 0cf8 008a 0c8c 1088 1288 1488 108c 188a 02f8 0c00 0000 0090 "
    "0048 1fe4 0012 0020 0024 1024 1024 1fe4 0024 0020 0000 1290 1654 "
    "0b30 0afe 1650 0094 1020 0bde 0410 0bf0 1010 0000 0000 0000 0660 "
    "0660 0000 0000 0000 0000 0000 0000 0000 0000 "
)
_PROGRAM_FINISHED = _mask(
    "0000 0000 0000 0000 0000 0000 0000 0000 0000 0000 0000 0000 110c "
    "1104 0924 0724 0124 0126 0124 0f24 1124 1104 190c 0000 1000 0ff8 "
    "0048 0448 17c8 0808 05fe 0208 050a 08cc 1e08 0000 0224 01a4 1ffc "
    "00a2 1100 125e 1252 1fd2 1252 125e 1000 0000 1000 0ffc 0104 0114 "
    "0154 1154 1f96 0154 0134 0514 0304 0000 09b8 0966 0410 0100 1ffc "
    "0254 0fd4 0256 0fd4 1254 1fdc 0000 0020 0fe2 0404 0200 0442 0546 "
    "052a 1fd2 052a 0546 0440 0000 "
)
_COMPILE_FINISHED = _mask(
    "0000 0000 0000 0000 0000 0000 0000 0000 0000 0000 0000 0000 110c "
    "1104 0924 0724 0124 0126 0124 0f24 1124 1104 190c 0000 1000 0ff8 "
    "0048 0448 17c8 0808 05fe 0208 050a 08cc 1e08 0000 09b8 0966 0410 "
    "0100 1ffc 0254 0fd4 0256 0fd4 1254 1fdc 0000 0020 0fe2 0404 0200 "
    "0442 0546 052a 1fd2 052a 0546 0440 0000 "
)


def _bitmap(path):
    return _decode_bitmap(path.read_bytes())


def _decode_bitmap(png):
    """Decode only the three-chunk unfiltered RGB PNG emitted by capture_png."""
    if png[:16] != b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" or len(png) < 57:
        raise ValueError("Unknown compile image header.")
    width, height, depth, color, method, filtering, interlace = struct.unpack_from(">IIBBBBB", png, 16)
    if ((depth, color, method, filtering, interlace) != (8, 2, 0, 0, 0)
            or width < _INK_COLUMNS + 2 * _CLIENT_BORDER
            or height < _CLIENT_BORDER + _GLYPH_HEIGHT or width * height > _MAX_IMAGE_PIXELS):
        raise ValueError("Unknown compile image layout.")
    count, kind = struct.unpack_from(">I4s", png, 33)
    if kind != b"IDAT" or 45 + count + 12 != len(png) or png[-12:-4] != b"\0\0\0\0IEND":
        raise ValueError("Unknown compile image chunks.")
    stride = width * 3 + 1
    decoder = zlib.decompressobj()
    pixels = decoder.decompress(png[41:41 + count], stride * height + 1)
    if (not decoder.eof or decoder.unused_data or len(pixels) != stride * height
            or any(pixels[::stride])):
        raise ValueError("Unknown compile image scanlines.")
    return pixels, stride, height


def _row(image, index, ink_columns=_INK_COLUMNS, *, allow_focus_border=False, allow_warning=False):
    pixels, stride, height = image
    top = _CLIENT_BORDER + index * _ROW_HEIGHT
    if top + _GLYPH_HEIGHT > height or ink_columns > (stride - 1) // 3 - 2 * _CLIENT_BORDER:
        return None
    left = 1 + _CLIENT_BORDER * 3
    span = ink_columns * 3
    first = top * stride + left
    color = pixels[first:first + 3]
    skip = 0
    if allow_focus_border and color in (_BLACK, _WHITE):
        line = pixels[first:first + span]
        pair = (_BLACK + _WHITE) if color == _BLACK else (_WHITE + _BLACK)
        if line == (pair * ((ink_columns + 1) // 2))[:span]:
            # The focused native list draws one alternating border above
            # the footer glyphs. Only that exact scanline may be omitted.
            color = _WHITE
            skip = 1
    if color not in (_WHITE, _MAROON) and not (allow_warning and color == _NAVY):
        return None
    ink = _BLACK if color == _WHITE else _WHITE
    columns = [0] * ink_columns
    for y in range(skip, _GLYPH_HEIGHT):
        start = (top + y) * stride + left
        line = pixels[start:start + span]
        for x in range(ink_columns):
            rgb = line[x * 3:(x + 1) * 3]
            if rgb == ink:
                columns[x] |= 1 << y
            elif rgb != color:
                return None
    return tuple(columns), color


def _digits(columns, start):
    result = []
    for position in range(start, start + 9 * _CELL_WIDTH, _CELL_WIDTH):
        char = _CHARACTERS.get(columns[position:position + _CELL_WIDTH], "")
        if not char.isdigit():
            break
        result.append(char)
    return "".join(result)


def _timestamp(row, label):
    columns, color = row
    timestamp_end = 19 * _CELL_WIDTH
    label_end = timestamp_end + len(label)
    if (color != _WHITE or columns[timestamp_end:label_end] != label
            or any(columns[label_end:])):
        return None
    display = "".join(_CHARACTERS.get(columns[i:i + _CELL_WIDTH], "?")
                      for i in range(0, timestamp_end, _CELL_WIDTH))
    at = datetime.strptime(display, "%Y/%m/%d %H:%M:%S")
    return at if len(display) == 19 and at.strftime("%Y/%m/%d %H:%M:%S") == display else None


def read_summary(capture):
    """Return a complete recognized four-row footer or None for visual review."""
    count = capture["row_count"]
    if count < 4:
        return None
    required = range(count - 4, count)
    rows = {}
    try:
        for page in capture["pages"]:
            start, visible = page["start"], page["visible_rows"]
            relevant = [index for index in required if start <= index < start + visible]
            if not relevant:
                continue
            frame = _bitmap(Path(page["path"]))
            for index in relevant:
                value = _row(frame, index - start, allow_focus_border=True)
                if value is None or (index in rows and rows[index] != value):
                    return None
                rows[index] = value
        if len(rows) != 4:
            return None
        stat, totals, program, done = (rows[i] for i in required)
        stat_columns, color = stat
        stat_start = len(_STATISTICS_OPEN)
        errors = _digits(stat_columns, stat_start)
        stat_end = stat_start + len(errors) * _CELL_WIDTH
        if (stat_columns[:stat_start] != _STATISTICS_OPEN or not errors
                or (len(errors) > 1 and errors.startswith("0"))
                or stat_columns[stat_end:stat_end + len(_STATISTICS_CLOSE)] != _STATISTICS_CLOSE
                or color != (_WHITE if errors == "0" else _MAROON)):
            return None
        total_columns, total_color = totals
        total_start = len(_SOURCE_LINES_PREFIX)
        total = _digits(total_columns, total_start)
        if (total_color != _WHITE or total_columns[:total_start] != _SOURCE_LINES_PREFIX or not total
                or any(total_columns[total_start + len(total) * _CELL_WIDTH:])):
            return None
        program_completed = _timestamp(program, _PROGRAM_FINISHED)
        completed = _timestamp(done, _COMPILE_FINISHED)
        if program_completed is None or completed is None or not (
                program_completed <= completed <= program_completed + timedelta(seconds=1)):
            return None
    except (OSError, KeyError, ValueError, struct.error, zlib.error):
        return None

    summary = dict(source="autoshop_compile_panel_bitmap", completed_at_local=completed.isoformat(),
                   whole_project_error_count=int(errors), total_lines=int(total), footer_row_index=count - 4)
    if completed != program_completed:
        summary["program_completed_at_local"] = program_completed.isoformat()
    return summary
