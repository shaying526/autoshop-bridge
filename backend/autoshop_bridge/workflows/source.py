"""Bounded source reads and explicit local patches; never mutate a PLC project."""

import difflib
import os
import re
import uuid
from bisect import bisect_right
from itertools import accumulate
from pathlib import Path

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.formats.st import (
    MAX_NATIVE_SIZE,
    lexical_spans,
    line_column_offset,
    validate_program_edit,
    validate_text,
)
from autoshop_bridge.storage import (
    assert_hash,
    create_backup,
    read_json,
    regular_file,
    sha256,
    target_lock,
    write_json_new,
    write_new,
)

LITERAL_REGIONS = ('all', 'code', 'comments', 'strings')


def bounded_int(value, low, high, label):
    if type(value) is not int or not low <= value <= high:
        raise BridgeError("{} must be in {}..{}.".format(label, low, high))
    return value


def clipped(text, maximum=1200):
    return dict(text=text[:maximum], truncated=len(text) > maximum)


def source_read(
    workspace, start=1, end=None, search=None, context=2, limit=20, expected=None
):
    from autoshop_bridge.service import load_workspace

    _, _, source = load_workspace(workspace)
    digest = sha256(source)
    if expected is not None and digest != expected:
        raise BridgeError("Source baseline changed; read again before patching.")
    bounded_int(context, 0, 20, "context")
    bounded_int(limit, 1, 100, "limit")
    lines = source.decode("utf-8").split("\n")
    bounded_int(start, 1, len(lines), "start")
    if end is not None:
        bounded_int(end, start, len(lines), "end")
    if search is not None:
        if not isinstance(search, str) or not search or len(search) > 512:
            raise BridgeError("Search must contain 1..512 literal characters.")
        hits = [i for i in range(start - 1, end or len(lines)) if search in lines[i]]
        selected = sorted(
            {
                j
                for i in hits[:limit]
                for j in range(max(0, i - context), min(len(lines), i + context + 1))
            }
        )
        more = len(hits) > limit or len(selected) > 200
        selected = selected[:200]
        total = len(hits)
    else:
        stop = end or min(len(lines), start + limit - 1)
        selected = list(range(start - 1, stop))[:100]
        total, more = stop - start + 1, stop - start + 1 > 100
    return dict(
        status="source_read",
        workspace=str(Path(workspace).resolve()),
        source_sha256=digest,
        total_lines=len(lines),
        total_matches=total,
        truncated=more,
        rows=[dict(line=i + 1, **clipped(lines[i].rstrip("\r"))) for i in selected],
    )


def _literal_occurrences(text, pattern, region):
    spans = iter(lexical_spans(text)) if region != 'all' else iter(())
    current = next(spans, None)
    line_start = 0
    for row, line in enumerate(text.split('\n'), 1):
        display = line.rstrip('\r')
        cursor = 0
        while (match := pattern.search(display, cursor)) is not None:
            if region == 'all':
                yield row, match
                cursor = match.end()
                continue
            start = line_start + match.start()
            end = line_start + match.end()
            while current is not None and current[2] <= start:
                current = next(spans, None)
            if current is None or current[1] >= end:
                actual = 'code'
            elif current[1] <= start and end <= current[2]:
                actual = 'strings' if current[0] == 'quoted_text' else 'comments'
            else:
                actual = None
            if region == actual:
                yield row, match
                cursor = match.end()
            else:
                cursor = match.start() + 1
        line_start += len(line) + 1


def find_literal(source, search, *, ignore_case=False, whole_word=False, region='all', offset=0, limit=20,
                 replacement=None, selected=(), replace_all=False):
    validate_text(source)
    if not isinstance(search, str) or not 1 <= len(search) <= 512 or '\r' in search or '\n' in search:
        raise BridgeError('Search must contain 1..512 literal characters on one line.')
    if region not in LITERAL_REGIONS:
        raise BridgeError('Search region must be all, code, comments or strings.')
    bounded_int(offset, 0, MAX_NATIVE_SIZE, 'offset')
    bounded_int(limit, 1, 100, 'limit')
    if any(type(i) is not int or i < 1 for i in selected) or len(set(selected)) != len(selected):
        raise BridgeError('Replacement match numbers must be positive and unique.')
    if (replacement is None and (selected or replace_all)
            or replacement is not None and bool(selected) == bool(replace_all)):
        raise BridgeError('Replacement requires either explicit match numbers or --all.')
    if len(selected) > 100:
        raise BridgeError('A patch supports at most 100 replacements.')

    literal = re.escape(search)
    pattern = re.compile(r'(?<!\w)' + literal + r'(?!\w)' if whole_word else literal,
                         re.IGNORECASE if ignore_case else 0)
    total = 0
    hits, edits = [], []
    selected = set(selected)
    for total, (row, match) in enumerate(_literal_occurrences(source.decode('utf-8'), pattern, region), 1):
        start = dict(line=row, column=match.start() + 1)
        end = dict(line=row, column=match.end() + 1)
        if offset < total <= offset + limit:
            hits.append(dict(match=total, start=start, end=end, text=match.group()))
        if replace_all or total in selected:
            if len(edits) == 100:
                raise BridgeError('A patch supports at most 100 replacements. Select specific match numbers.')
            edits.append(dict(start=start, end=end, old=match.group(), new=replacement))

    digest = sha256(source)
    result = dict(source_sha256=digest, search=search, whole_word=whole_word, ignore_case=ignore_case, region=region,
                  total_matches=total, offset=offset, limit=limit, matches=hits, more=offset + len(hits) < total)
    patch = None
    if replacement is not None:
        if not edits or selected and len(edits) != len(selected):
            raise BridgeError('Requested replacement matches are absent from the verified source.')
        patch = dict(schema=2, source_sha256=digest, operations=edits)
        _, result['replacement_preview'] = plan_patch(source, patch)
    return result, patch


def _patch_bytes(op):
    try:
        return op["old"].encode("utf-8"), op["new"].encode("utf-8")
    except UnicodeError as exc:
        raise BridgeError("Patch strings must be valid UTF-8 Unicode.") from exc


def _unique_patches(source, ops):
    changed = source
    for op in ops:
        if (
            not isinstance(op, dict)
            or set(op) != {"old", "new"}
            or not isinstance(op["old"], str)
            or not op["old"]
            or not isinstance(op["new"], str)
        ):
            raise BridgeError("Each patch operation needs nonempty old and string new.")
        old, new = _patch_bytes(op)
        position = changed.find(old)
        if position < 0 or changed.find(old, position + 1) >= 0:
            raise BridgeError(
                "Patch old text must match exactly once; include more context."
            )
        changed = changed[:position] + new + changed[position + len(old):]
    return changed


def _range_point(lines, point):
    if not isinstance(point, dict) or set(point) != {"line", "column"}:
        raise BridgeError("Range endpoint requires one-based line and column.")
    row = bounded_int(point["line"], 1, len(lines), "line") - 1
    return row, line_column_offset(lines[row], point["column"])


def _range_patches(source, ops):
    validate_text(source)
    lines = source.split(b"\n")
    offsets = list(accumulate((len(line) + 1 for line in lines), initial=0))
    edits, evidence = [], []

    def byte_position(point):
        row, column = _range_point(lines, point)
        return offsets[row] + column

    for ordinal, op in enumerate(ops, 1):
        if (not isinstance(op, dict) or set(op) != {"start", "end", "old", "new"}
                or not isinstance(op["old"], str) or not isinstance(op["new"], str)):
            raise BridgeError("Range patch operation {} requires start, end, old and new.".format(ordinal))
        try:
            start, end = byte_position(op["start"]), byte_position(op["end"])
            old, new = _patch_bytes(op)
        except BridgeError as exc:
            raise BridgeError("Range patch operation {}: {}".format(ordinal, exc)) from exc
        if start > end:
            raise BridgeError("Range patch operation {} ends before its start.".format(ordinal))
        if source[start:end] != old:
            raise BridgeError("Range patch operation {} old text differs from the captured range.".format(ordinal))
        edits.append((start, end, ordinal, new))
        evidence.append(dict(operation=ordinal, start=op["start"], end=op["end"],
                             start_byte=start, end_byte=end, old_sha256=sha256(old), new_sha256=sha256(new)))

    chunks, cursor, previous_start = [], 0, None
    for start, end, ordinal, new in sorted(edits):
        if start < cursor or start == previous_start:
            raise BridgeError("Range patch operation {} overlaps or shares a start with another operation.".format(ordinal))
        chunks.extend((source[cursor:start], new))
        cursor, previous_start = end, start
    chunks.append(source[cursor:])
    return b"".join(chunks), evidence


def _comment_context(lines, ranges, phase):
    offsets = list(accumulate((len(row) + 1 for row in lines[:-1]), initial=0))
    text = "\n".join(lines)
    ends = offsets + [len(text)]
    boundaries = sorted((ends[index], op["operation"]) for start, stop, op in ranges for index in (start, stop))
    positions = [point for point, _ in boundaries]
    comments = set()
    for kind, start, end, closed in lexical_spans(text):
        if kind == "line_comment":
            comments.add(start)
            continue
        index = bisect_right(positions, start)
        if index < len(boundaries):
            point, ordinal = boundaries[index]
            if start < point < end or (not closed and point == end):
                raise BridgeError("Comment operation {} has a {} boundary inside {}.".format(ordinal, phase, kind))
    return offsets, comments


def _comment_patches(source, ops):
    validate_text(source)
    source_lines = source.split(b"\n")
    ranges, evidence = [], []
    for ordinal, op in enumerate(ops, 1):
        if (not isinstance(op, dict) or set(op) != {"start", "end", "action"}
                or op["action"] not in ("comment", "uncomment")):
            raise BridgeError("Comment operation {} requires start, end and a comment or uncomment action.".format(ordinal))
        try:
            first, start_col = _range_point(source_lines, op["start"])
            last, end_col = _range_point(source_lines, op["end"])
        except BridgeError as exc:
            raise BridgeError("Comment operation {}: {}".format(ordinal, exc)) from exc
        if (first, start_col) > (last, end_col):
            raise BridgeError("Comment operation {} ends before its start.".format(ordinal))
        stop = last if first < last and end_col == 0 else last + 1
        item = dict(op, operation=ordinal, first_line=first + 1, last_line=stop, changed_lines=[])
        evidence.append(item)
        ranges.append((first, stop, item))
    ordered = sorted(ranges, key=lambda item: item[:2])
    for left, right in zip(ordered, ordered[1:]):
        if right[0] < left[1]:
            raise BridgeError("Comment selections overlap after expanding to whole lines.")

    lines = [row.decode("utf-8") for row in source_lines]
    offsets, comments = _comment_context(lines, ranges, "original")
    for start, stop, op in ranges:
        for index in range(start, stop):
            row = lines[index]
            content = row.lstrip(" \t")
            indent = len(row) - len(content)
            if op["action"] == "comment" and content.strip("\r"):
                lines[index] = row[:indent] + "// " + content
            elif op["action"] == "uncomment" and offsets[index] + indent in comments:
                lines[index] = row[:indent] + content[2:].removeprefix(" ")
            if lines[index] != row:
                op["changed_lines"].append(index + 1)
    _comment_context(lines, ranges, "resulting")
    return "\n".join(lines).encode("utf-8"), evidence


def plan_patch(source, document):
    if (
        not isinstance(document, dict)
        or set(document) != {"schema", "source_sha256", "operations"}
        or type(document["schema"]) is not int
        or document["schema"] not in (1, 2, 3)
        or document["source_sha256"] != sha256(source)
    ):
        raise BridgeError("Patch requires schema=1, schema=2 or schema=3 and the exact current source_sha256.")
    ops = document["operations"]
    if not isinstance(ops, list) or not 1 <= len(ops) <= 100:
        raise BridgeError("Patch requires 1..100 operations.")
    details = {}
    if document["schema"] == 2:
        changed, evidence = _range_patches(source, ops)
        details.update(position_basis="original_source", operations=evidence)
    elif document["schema"] == 3:
        changed, evidence = _comment_patches(source, ops)
        details.update(position_basis="original_source", operations=evidence)
    else:
        changed = _unique_patches(source, ops)
    validate_program_edit(changed)
    return changed, dict(preview_patch(source, changed), **details)


def preview_patch(source, changed):
    diff = list(
        difflib.unified_diff(
            source.decode("utf-8").splitlines(),
            changed.decode("utf-8").splitlines(),
            fromfile="before/source.st",
            tofile="after/source.st",
            lineterm="",
        )
    )
    preview = "\n".join(diff[:80])
    return dict(
        before_sha256=sha256(source),
        after_sha256=sha256(changed),
        before_lines=source.count(b"\n") + 1,
        after_lines=changed.count(b"\n") + 1,
        edited=source != changed,
        diff=preview[:12000],
        diff_truncated=len(diff) > 80 or len(preview) > 12000,
    )


def source_patch(workspace, patch_file, dry_run=False):
    from autoshop_bridge.service import load_workspace

    workspace = Path(workspace).resolve(strict=True)
    _, _, source = load_workspace(workspace)
    document = read_json(regular_file(patch_file))
    changed, result = plan_patch(source, document)
    result.update(
        status="source_patch_ready",
        workspace=str(workspace),
        native_unchanged=True,
        requires_editor_or_apply=True,
    )
    if dry_run or source == changed:
        return result
    target = regular_file(workspace / "source.st")
    if target.stat().st_nlink != 1:
        raise BridgeError("Refusing to patch a source file with multiple hard links.")
    with target_lock(target):
        assert_hash(target, sha256(source))
        backup = create_backup(
            target, source, workspace / "patch_history", "source_patch", sha256(changed)
        )
        write_json_new(backup / "patch.json", document)
        temporary = workspace / (".source-patch-" + uuid.uuid4().hex)
        try:
            write_new(temporary, changed)
            assert_hash(target, sha256(source))
            os.replace(str(temporary), str(target))
            assert_hash(target, sha256(changed))
        finally:
            if temporary.exists():
                temporary.unlink()
        result.update(status="source_patched", backup=str(backup))
        write_json_new(backup / "result.json", result)
    return result


def source_restore(workspace, saved, expected):
    """Restore local patch history; generic native restore must not parse source."""
    from autoshop_bridge.service import load_workspace

    workspace = Path(workspace).resolve(strict=True)
    _, _, current = load_workspace(workspace)
    target = regular_file(workspace / "source.st")
    saved = Path(saved).resolve(strict=True)
    history = (workspace / "patch_history").resolve(strict=True)
    if history not in saved.parents:
        raise BridgeError(
            "Source restore requires this workspace patch_history backup."
        )
    meta = read_json(regular_file(saved / "backup.json"))
    original = regular_file(saved / "original.native").read_bytes()
    if (
        meta.get("target_path") != str(target)
        or meta.get("sha256") != sha256(original)
        or meta.get("size") != len(original)
        or sha256(current) != expected
    ):
        raise BridgeError("Source restore hash, target or backup integrity differs.")
    validate_text(original)
    if len(original) > MAX_NATIVE_SIZE:
        raise BridgeError("Source backup exceeds size limit.")
    if target.stat().st_nlink != 1:
        raise BridgeError("Refusing source restore to a hard-linked file.")
    with target_lock(target):
        assert_hash(target, expected)
        backup = create_backup(
            target, current, history, "source_restore", sha256(original)
        )
        temporary = workspace / (".source-restore-" + uuid.uuid4().hex)
        try:
            write_new(temporary, original)
            assert_hash(target, expected)
            os.replace(str(temporary), str(target))
            assert_hash(target, sha256(original))
        finally:
            if temporary.exists():
                temporary.unlink()
    return dict(
        status="source_restored",
        source_sha256=sha256(original),
        backup=str(backup),
        native_unchanged=True,
    )
