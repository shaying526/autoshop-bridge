"""Match original source coordinates printed on the AutoShop compile pane."""

import struct
import zlib
from pathlib import Path

from autoshop_bridge.formats.compile_panel import (
    _CELL_WIDTH, _decode_bitmap, _digits, _MAROON, _row, _STATISTICS_CLOSE, _STATISTICS_OPEN, _timestamp, _WHITE,
)
from autoshop_bridge.storage import sha256


MAX_DIAGNOSTIC_COLUMNS = 768
MAX_DECLARATION_PANE_ROWS = 128


def _number_after(columns, font, prefix):
    start = font.measure(prefix)
    if start + 6 > len(columns) or columns[:start - 1] != font.columns(prefix)[:start - 1]:
        return None
    value = _digits(columns, start)
    return int(value) if value and not value.startswith('0') else None


def _match_location(columns, font, prefix, message):
    line = _number_after(columns, font, prefix)
    if line is None:
        return None
    lead = f'{prefix}{line}】: 错误:'
    # Match all the visible portion of the original diagnostic. The margin
    # includes enough message text to separate a location from a mere label.
    width = min(len(columns), font.measure(lead + message))
    message_ink = font.measure(message)
    if width - font.measure(lead) < min(message_ink, 36):
        return None
    expected = font.columns(lead + message)
    if columns[:width] != expected[:width]:
        return None
    if width < len(columns) and any(columns[width + 1:]):
        return None
    return line


def _ladder_errors(columns, font, ladder_files, ladder_element):
    for relative in ladder_files:
        prefix = f'错误  {Path(relative).name} ,【行'
        grid_row = _number_after(columns, font, prefix)
        if grid_row is None:
            continue
        column_prefix = f'{prefix}{grid_row}，列'
        grid_column = _number_after(columns, font, column_prefix)
        if grid_column is None:
            continue
        # Standalone ladder diagnostics use one-based display coordinates.
        # The renderer also has to match the operand from that exact element.
        location = ladder_element(relative, grid_row - 1, grid_column - 1)
        if location is None:
            continue
        message = location['operand'] + ':未定义变量'
        label = f'{column_prefix}{grid_column}】: {message}'
        width = font.measure(label)
        if (width <= len(columns) and columns[:width] == font.columns(label)[:width]
                and not any(columns[width:])):
            yield ('ladder_element', relative, location['element_id']), dict(location,
                grid_row=grid_row, grid_column=grid_column, pane_message=message)


def _pane_frames(capture):
    frames = {}
    try:
        for page in capture['pages']:
            data = Path(page['path']).read_bytes()
            if sha256(data) != page['sha256']:
                return {}
            bitmap = _decode_bitmap(data)
            columns = min(MAX_DIAGNOSTIC_COLUMNS, (bitmap[1] - 1) // 3 - 20)
            for index in range(page['visible_rows']):
                row = _row(bitmap, index, columns)
                absolute = page['start'] + index
                if absolute in frames and row != frames[absolute][0]:
                    return {}
                frames[absolute] = (row, page['sha256'])
    except (OSError, KeyError, ValueError, struct.error, zlib.error):
        return {}
    return frames


def _declaration_statistics(frames, count):
    final, _ = frames.get(count - 1, (None, None))
    if final is None:
        return False
    # The early-abort statistics line uses one dash and a white background.
    statistics = _STATISTICS_OPEN[:24] + _STATISTICS_OPEN[30:]
    columns, color = final
    errors = _digits(columns, len(statistics))
    length = len(statistics) + len(errors) * _CELL_WIDTH
    tail = length + len(_STATISTICS_CLOSE)
    return (color == _WHITE and columns[:len(statistics)] == statistics and errors == str(count - 4)
            and columns[length:tail] == _STATISTICS_CLOSE and not any(columns[tail:]))


def needs_full_declaration_pane(capture):
    count = capture['row_count']
    return 8 < count <= MAX_DECLARATION_PANE_ROWS and _declaration_statistics(_pane_frames(capture), count)


def declaration_abort(capture, font, load_tables=None):
    """Recognize a complete compilation stopped during variable address allocation."""
    count = capture['row_count']
    if not 5 <= count <= MAX_DECLARATION_PANE_ROWS:
        return None
    frames = _pane_frames(capture)
    if set(frames) != set(range(count)) or any(frames[index][0] is None for index in range(1, count)):
        return None
    if not _declaration_statistics(frames, count):
        return None
    try:
        started = _timestamp(frames[1][0], font.columns('  开始编译')[:-1])
        allocation = _timestamp(frames[2][0], font.columns('  >>>开始变量地址分配')[:-1])
    except ValueError:
        return None
    if started is None or allocation is None or allocation < started:
        return None

    error_prefix = '错误  '
    prefix_width = font.measure(error_prefix) - 1
    error_ink = font.columns(error_prefix)[:prefix_width]
    error_rows = {index: frames[index] for index in range(3, count - 1)}
    if any(color != _MAROON or columns[:prefix_width] != error_ink for (columns, color), _ in error_rows.values()):
        return None
    summary = dict(source='autoshop_compile_declaration_abort_bitmap', phase='variable_address_allocation',
                   started_at_local=started.isoformat(), phase_started_at_local=allocation.isoformat(),
                   whole_project_error_count=count - 4, footer_row_index=count - 1)
    locations = []
    if load_tables is not None:
        tables = load_tables()
        for index, ((columns, _), digest) in error_rows.items():
            matches = []
            for relative, (native_sha256, declarations) in tables.items():
                prefix = f'{error_prefix}{Path(relative).name} ,【行'
                number = _number_after(columns, font, prefix)
                if number is None or number > len(declarations):
                    continue
                name, type_name, type_code = declarations[number - 1]
                if type_code != 64 or not type_name or not type_name.isidentifier():
                    continue
                message = f'数据类型"{type_name}"不存在'
                label = f'{prefix}{number}】: {message}'
                if font.measure(label) >= len(columns):
                    continue
                rendered = font.columns(label)
                if columns[:len(rendered)] == rendered and not any(columns[len(rendered):]):
                    matches.append(dict(kind='declaration', declaration_kind='gvt', declaration=name,
                                        declaration_ordinal=number, declared_type=type_name,
                                        program=Path(relative).stem, native_file=relative, native_sha256=native_sha256,
                                        pane_row_index=index, pane_image_sha256=digest, pane_message=message,
                                        native_diagnostic_indices=[],
                                        evidence='matching_live_compile_pane_and_native_declaration'))
            if len(matches) == 1:
                locations.append(matches[0])
    return summary, locations


def source_locations(capture, candidates, font, *, expected_errors=None, ladder_files=(), ladder_element=None):
    """Join matching, unambiguous pane rows and native diagnostics, by index."""
    if not candidates and not ladder_files:
        return {}
    frames = _pane_frames(capture)
    error_prefix = '错误  '
    prefix_width = font.measure(error_prefix) - 1
    error_ink = font.columns(error_prefix)[:prefix_width]
    error_rows = {index: (row[0], digest) for index, (row, digest) in frames.items()
                  if row is not None and row[1] == _MAROON and row[0][:prefix_width] == error_ink}
    if expected_errors is not None and len(error_rows) != expected_errors:
        return {}
    matches = []
    for absolute, (columns, digest) in error_rows.items():
        for index, prefix, message, location in candidates:
            line = _match_location(columns, font, prefix, message)
            if line is not None and line <= location['source_line_count']:
                matches.append((index, absolute, dict(location, line=line, pane_row_index=absolute,
                                                      pane_image_sha256=digest)))
        for index, location in _ladder_errors(columns, font, ladder_files, ladder_element):
            matches.append((index, absolute, dict(location, pane_row_index=absolute, pane_image_sha256=digest)))
    # Do not infer an order when a unit has repeated diagnostics with identical
    # text. The compiler's generated-line order may differ from the pane.
    native_counts, pane_counts = {}, {}
    for index, absolute, _ in matches:
        native_counts[index] = native_counts.get(index, 0) + 1
        pane_counts[absolute] = pane_counts.get(absolute, 0) + 1
    return {index: location for index, absolute, location in matches
            if native_counts[index] == pane_counts[absolute] == 1}
