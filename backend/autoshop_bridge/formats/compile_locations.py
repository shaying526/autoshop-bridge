"""Match original source coordinates printed on the AutoShop compile pane."""

import struct
import zlib
from pathlib import Path

from autoshop_bridge.formats.compile_panel import (
    _CELL_WIDTH, _decode_bitmap, _digits, _MAROON, _NAVY, _row, _STATISTICS_CLOSE, _STATISTICS_OPEN, _timestamp, _WHITE,
)
from autoshop_bridge.storage import sha256


MAX_DIAGNOSTIC_COLUMNS = 768
MAX_DIAGNOSTIC_TEXT_COLUMNS = 1536
MAX_DECLARATION_PANE_ROWS = 128
_NONRETAINED_CAPACITY_FAILURE = '非掉电保持型变量超出内存限制，地址分配失败'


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
        resolved = ladder_element(relative, grid_row - 1, grid_column - 1)
        if resolved is None:
            continue
        for location in resolved if isinstance(resolved, tuple) else (resolved,):
            message = location['operand'] + ':未定义变量'
            label = f'{column_prefix}{grid_column}】: {message}'
            width = font.measure(label)
            if (width <= len(columns) and columns[:width] == font.columns(label)[:width]
                    and not any(columns[width:])):
                key = ('ladder_element', relative, location['element_id'])
                if 'pin_index' in location:
                    key += (location['pin_index'],)
                yield key, dict(location, grid_row=grid_row, grid_column=grid_column, pane_message=message)


def _pane_frames(capture, max_columns=MAX_DIAGNOSTIC_COLUMNS, right_margin=20, *, allow_warning=False):
    frames = {}
    try:
        for page in capture['pages']:
            data = Path(page['path']).read_bytes()
            if sha256(data) != page['sha256']:
                return {}
            bitmap = _decode_bitmap(data)
            columns = min(max_columns, (bitmap[1] - 1) // 3 - right_margin)
            for index in range(page['visible_rows']):
                row = _row(bitmap, index, columns, allow_warning=allow_warning)
                absolute = page['start'] + index
                if absolute in frames and row != frames[absolute][0]:
                    return {}
                frames[absolute] = (row, page['sha256'])
    except (OSError, KeyError, ValueError, struct.error, zlib.error):
        return {}
    return frames


def _error_text(columns, font, prefix):
    width = font.measure(prefix)
    prefix_ink = font.columns(prefix)[:width]
    last_ink = max((index for index, value in enumerate(columns) if value), default=0)
    if columns[:width - 1] != prefix_ink[:-1] or not width <= last_ink < len(columns) - 12:
        return None
    glyphs = font.error_glyphs()
    end = (last_ink // _CELL_WIDTH + 1) * _CELL_WIDTH
    suffixes = {end: {0: {''}}, end + _CELL_WIDTH: {0: {''}}}
    for position in range(end, width - 1, -_CELL_WIDTH):
        for size in (_CELL_WIDTH, 2 * _CELL_WIDTH):
            stop = position + size
            if stop not in suffixes:
                continue
            keys = glyphs.get(columns[position:stop - 1], ())
            for char, leading_ink, trailing_ink in keys:
                for next_ink, tails in suffixes[stop].items():
                    if trailing_ink | next_ink != columns[stop - 1]:
                        continue
                    found = suffixes.setdefault(position, {}).setdefault(leading_ink, set())
                    for tail in tails:
                        if (char != ' ' or tail) and len(found) < 2:
                            found.add(char + tail)
    matching = {prefix + suffix for leading_ink, candidates in suffixes.get(width, {}).items()
                if prefix_ink[-1] | leading_ink == columns[width - 1] for suffix in candidates}
    if len(matching) != 1:
        return None
    text = matching.pop()
    rendered = font.columns(text)
    return text if columns[:len(rendered)] == rendered and not any(columns[len(rendered):]) else None


def _pane_object_diagnostic(columns, font, prefix, registered, messages, local_messages=None):
    anchors = []
    for relative, has_program_body in registered:
        name = Path(relative).name
        if has_program_body:
            lead = f'{prefix}{Path(name).stem}, 【行号:'
            line = _number_after(columns, font, lead)
            if line is not None:
                anchors.append((f'{lead}{line}】: {prefix.strip()}:', dict(registered_object=relative, pane_line=line)))
        lead = f'{prefix}{name} ,【行'
        line = _number_after(columns, font, lead)
        if line is not None:
            field = f'{lead}{line}，列'
            column = _number_after(columns, font, field)
            if column is not None:
                anchors.append((f'{field}{column}】: ', dict(registered_object=relative,
                                                              pane_line=line, pane_column=column)))
            else:
                anchors.append((f'{lead}{line}】: ', dict(registered_object=relative, pane_line=line)))
    matches = []
    for lead, location in anchors:
        scoped = local_messages(location) if local_messages is not None else {}
        verified = []
        for message in dict.fromkeys((*messages, *scoped)):
            candidate = lead + message
            width = font.measure(candidate)
            if width >= len(columns) - 12:
                continue
            mask = font.columns(candidate)
            if columns[:len(mask)] == mask and not any(columns[len(mask):]):
                verified.append(candidate)
        if len(verified) > 1:
            continue
        text = verified[0] if verified else _error_text(columns, font, lead)
        if text is not None:
            message = text[len(lead):]
            matched = dict(location, text=text, message=message)
            if message in scoped:
                matched['source_location'] = scoped[message]
            matches.append(matched)
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        return None
    text = _error_text(columns, font, prefix)
    return dict(text=text, message=text[len(prefix):]) if text is not None else None


def _current_pane_rows(frames, font, dispatched_second, completed, footer_row):
    header = font.columns('  开始编译')[:-1]
    starts = []
    for index, (row, _) in frames.items():
        if row is None or index >= footer_row:
            continue
        try:
            started = _timestamp(row, header)
        except ValueError:
            continue
        if started is not None and dispatched_second <= started <= completed:
            starts.append(index)
    if len(starts) != 1 or not all(index in frames for index in range(starts[0], footer_row)):
        return ()
    return range(starts[0], footer_row)


def pane_errors(capture, font, dispatched_second, completed, *, footer_row, expected_errors,
                registered=(), messages=(), ladder_locations=()):
    """Recover exact visible error text inside a current, completely observed pane interval."""
    frames = _pane_frames(capture, MAX_DIAGNOSTIC_TEXT_COLUMNS, right_margin=30)
    rows = _current_pane_rows(frames, font, dispatched_second, completed, footer_row)
    if not rows:
        return [], False
    prefix = '错误  '
    ink = font.columns(prefix)[:font.measure(prefix) - 1]
    errors = []
    seen_rows = 0
    for index in rows:
        row, digest = frames[index]
        if row is None or row[1] != _MAROON or row[0][:len(ink)] != ink:
            continue
        seen_rows += 1
        # An operand can contain indistinguishable glyphs (O/0). Only
        # offer a candidate already bound to this exact image and cell.
        def local_messages(anchor):
            return {item['pane_message']: item for item in ladder_locations
                    if item['pane_row_index'] == index and item['pane_image_sha256'] == digest
                    and item['native_file'] == anchor['registered_object']
                    and item['grid_row'] == anchor['pane_line']
                    and item['grid_column'] == anchor.get('pane_column')}

        matched = _pane_object_diagnostic(row[0], font, prefix, registered, messages, local_messages)
        if matched is not None:
            errors.append(dict(matched, severity='error', pane_row_index=index, pane_image_sha256=digest))
    return errors, len(errors) == seen_rows == expected_errors


def pane_warnings(capture, font, dispatched_second, completed, *, footer_row, registered=(), messages=(),
                  ladder_coil=None):
    """Count warnings only across the complete interval of the identified compile."""
    frames = _pane_frames(capture, MAX_DIAGNOSTIC_TEXT_COLUMNS, right_margin=30, allow_warning=True)
    rows = _current_pane_rows(frames, font, dispatched_second, completed, footer_row)
    if not rows:
        return [], None
    prefix = '警告  '
    ink = font.columns(prefix)[:font.measure(prefix) - 1]
    warnings = []
    count = 0
    complete = True

    def coil_messages(location):
        if ladder_coil is None or 'pane_column' not in location:
            return {}
        coil = ladder_coil(location['registered_object'], location['pane_line'] - 1, location['pane_column'] - 1)
        if coil is None:
            return {}
        suffix = ':双线圈输出，程序可能无法正常运行'
        operand = coil['operand']
        return {name + suffix: coil for name in (operand, f"{coil['program']}::{operand}")}

    for index in rows:
        row, digest = frames[index]
        if row is None:
            complete = False
            continue
        columns, color = row
        has_prefix = columns[:len(ink)] == ink
        if (color == _NAVY) != has_prefix:
            complete = False
            continue
        if not has_prefix:
            continue
        count += 1
        matched = _pane_object_diagnostic(columns, font, prefix, registered, messages, coil_messages)
        if matched is not None:
            warnings.append(dict(matched, severity='warning', pane_row_index=index, pane_image_sha256=digest))
    return warnings, count if complete else None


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


def _allocation_timestamps(frames, font):
    try:
        started = _timestamp(frames[1][0], font.columns('  开始编译')[:-1])
        allocation = _timestamp(frames[2][0], font.columns('  >>>开始变量地址分配')[:-1])
    except ValueError:
        return None
    if started is None or allocation is None or allocation < started:
        return None
    return started, allocation


def allocation_progress(capture, font):
    """Recognize the observed startup-only pane without inferring an outcome."""
    if capture['row_count'] != 3:
        return None
    frames = _pane_frames(capture)
    if set(frames) != {0, 1, 2} or any(frames[index][0] is None for index in (1, 2)):
        return None
    times = _allocation_timestamps(frames, font)
    if times is None:
        return None
    started, allocation = times
    return dict(source='autoshop_compile_allocation_progress_bitmap', phase='variable_address_allocation',
                started_at_local=started.isoformat(), phase_started_at_local=allocation.isoformat(),
                pane_row_index=2, pane_image_sha256=frames[2][1])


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
    times = _allocation_timestamps(frames, font)
    if times is None:
        return None
    started, allocation = times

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
                row = declarations[number - 1]
                kind = Path(relative).suffix[1:].lower()
                if kind == 'fbi':
                    name, code, type_text = row['name'], row['type_code'], row['type_text_raw']
                else:
                    name, code, type_text = row.name, row.type_code, row.type_text
                messages = []
                if type_text.isidentifier():
                    if kind in ('stru', 'fb', 'fc') and code == 64:
                        messages.append(f'结构体"{type_text}"不存在')
                    elif (kind == 'fbi' and code == 256) or (kind == 'gvt' and code == 64):
                        messages.append(f'数据类型"{type_text}"不存在')
                if kind == 'gvt' and row.gvt_retention() is False:
                    messages.append(_NONRETAINED_CAPACITY_FAILURE)
                for message in messages:
                    label = f'{prefix}{number}】: {message}'
                    if font.measure(label) >= len(columns):
                        continue
                    rendered = font.columns(label)
                    if columns[:len(rendered)] == rendered and not any(columns[len(rendered):]):
                        declared = row.document()['data_type'] if kind == 'gvt' else type_text
                        matches.append(dict(kind='declaration', declaration_kind=kind, declaration=name,
                                            declaration_ordinal=number, declared_type=declared,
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
