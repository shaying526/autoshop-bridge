"""Verify the selected network in the observed AutoShop ladder canvas."""

import struct
import zlib

from autoshop_bridge.formats.compile_panel import _bitmap, _mask


_GUTTER = bytes((220, 220, 220))
_RAIL = bytes((0, 0, 0))
_HEADER = bytes((220, 230, 230))
_SELECTED = bytes((230, 245, 255))
_DIGIT_WIDTH = 9
_INK_HEIGHT = 17
_NETWORK_LABEL = _mask(
    "0 0 fffe 0 0 140 1c0 610 0 0 240 1c0 230 4400 c002 2 0 0 "
    "0 2020 2620 1224 1261 230 0 0 fe00 10e 20 c0 a0 4110 7f04 100 0 0"
)
_DIGITS = {
    _mask("0 fc0 3030 4008 4008 4008 3030 fc0 0"): "0",
    _mask("0 0 4010 4010 7ff0 4000 4000 0 0"): "1",
    _mask("0 6060 5000 4808 4408 4208 4190 1000 0"): "2",
    _mask("0 3030 4008 4008 4108 4188 2270 1800 0"): "3",
    _mask("0 800 900 880 4820 7ff8 4800 4800 0"): "4",
    _mask("0 3000 4108 4088 4088 4088 2108 c00 0"): "5",
    _mask("0 1fc0 2110 4088 4088 4088 2118 1e00 0"): "6",
    _mask("0 10 8 7008 7e08 88 28 8 0"): "7",
    _mask("0 3c60 4290 4108 4108 4308 2690 1820 0"): "8",
    _mask("0 3e0 6610 4408 4408 2208 1b30 7c0 0"): "9",
}


def _selected_headers(rgb, rail, height):
    """Find headers followed by the full-row highlight, excluding a cell caret."""
    top = 0
    while top < height:
        if rgb(rail + 5, top) != _HEADER:
            top += 1
            continue
        end = top + 1
        while end < height and rgb(rail + 5, end) == _HEADER:
            end += 1
        if (end + 5 < height and any(
                all(rgb(x, y + dy) == _SELECTED for x in (rail + 5, rail + 190) for dy in range(3))
                for y in range(end, end + 4))):
            yield top, end
        top = end


def _network_number(rgb, left, top, end):
    def ink(x, y):
        return max(rgb(x, y)) < 160

    start = next((y for y in range(top, min(top + 35, end - _INK_HEIGHT + 1))
                  if any(ink(x, y) for x in range(left, left + len(_NETWORK_LABEL)))), None)
    if start is None:
        return None

    def columns(x, width):
        return tuple(sum(1 << dy for dy in range(_INK_HEIGHT) if ink(i, start + dy))
                     for i in range(x, x + width))

    if columns(left, len(_NETWORK_LABEL)) != _NETWORK_LABEL:
        return None
    digits = ""
    left += len(_NETWORK_LABEL)
    for x in range(left, left + 6 * _DIGIT_WIDTH, _DIGIT_WIDTH):
        mask = columns(x, _DIGIT_WIDTH)
        if not any(mask):
            return int(digits) if digits and digits[0] != "0" else None
        digit = _DIGITS.get(mask)
        if digit is None:
            return None
        digits += digit
    return None


def _selected_network_frame(path):
    try:
        pixels, stride, height = _bitmap(path)
    except (OSError, ValueError, struct.error, zlib.error):
        return None
    width = (stride - 1) // 3

    def rgb(x, y):
        offset = y * stride + 1 + x * 3
        return pixels[offset:offset + 3]

    rails = [x for x in range(1, min(width - 191, 251))
             if all(rgb(x - 1, y) == _GUTTER and rgb(x, y) == rgb(x + 1, y) == _RAIL
                    for y in (12, height // 2, height - 12))]
    if len(rails) != 1:
        return None
    rail = rails[0]
    headers = list(_selected_headers(rgb, rail, height))
    if len(headers) != 1:
        return None
    top, end = headers[0]
    number = _network_number(rgb, rail + 12, top, end)
    return (number, rail, end, width, height) if number is not None else None


def selected_network(path):
    """Return the selected visible ordinal, or None for unverified canvas layouts."""
    frame = _selected_network_frame(path)
    return frame[0] if frame is not None else None


def selected_execute_editor(path, viewport, network):
    """Find the first-rung, column-one EXECUTE in the observed 4.12 viewport."""
    frame = _selected_network_frame(path)
    if frame is None:
        return None
    selected, rail, end, width, height = frame
    if (selected, width, height) != (network, viewport["width"], viewport["height"]):
        return None
    editors = []
    for item in viewport["editors"]:
        left, top, _, _ = item["window_rect_in_canvas"]
        # These offsets are relative to the detected left rail and selected
        # network header. The first header can be clipped by one pixel.
        if item["intersects_canvas"] and left == rail + 189 and top - end in (70, 71):
            editors.append(item["editor"])
    return editors[0] if len(editors) == 1 else None
