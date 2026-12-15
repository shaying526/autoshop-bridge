"""Lexical LiteST variable positions and explicit operand roles."""

from bisect import bisect_right
import re

from autoshop_bridge.formats.st import lexical_spans


IDENT = re.compile(r"[^\W\d]\w*", re.UNICODE)
TOKEN = re.compile(r"[^\W\d]\w*|[0-9][A-Za-z0-9_]*|:=|=>|\S", re.UNICODE)
CONTROL_WORDS = frozenset("""
    IF THEN ELSIF ELSE END_IF WHILE DO END_WHILE REPEAT UNTIL END_REPEAT
    CASE OF END_CASE FOR TO BY END_FOR EXIT CONTINUE RETURN
    AND OR XOR NOT MOD TRUE FALSE ON OFF NULL
    PROGRAM END_PROGRAM FUNCTION END_FUNCTION FUNCTION_BLOCK END_FUNCTION_BLOCK
""".split())
VARIABLE_SECTIONS = frozenset("VAR VAR_INPUT VAR_OUTPUT VAR_IN_OUT VAR_TEMP VAR_GLOBAL VAR_EXTERNAL VAR_STAT".split())
VALUE_OPERATORS = frozenset({'+', '-', '*', '/', '**', '=', '<', '>', 'AND', 'OR', 'XOR', 'MOD', 'NOT'})
VALUE_START = frozenset({':=', 'IF', 'ELSIF', 'WHILE', 'UNTIL', 'CASE', 'RETURN', 'TO', 'BY'})
VALUE_END = frozenset({';', 'THEN', 'ELSE', 'DO', 'OF', 'END_IF', 'END_WHILE', 'END_REPEAT', 'END_FOR', 'END_CASE'})


def masked_source(text):
    """Blank comments and quoted literals while preserving source positions."""
    chars = list(text)
    for _, start, end, _ in lexical_spans(text):
        for offset in range(start, end):
            if chars[offset] not in '\r\n':
                chars[offset] = ' '
    return ''.join(chars)


def _delimiters(values):
    parents, closes, commas, operators, stack = [], {}, {}, {}, []
    for index, value in enumerate(values):
        parent = stack[-1] if stack else None
        parents.append(parent)
        if value in ('(', '['):
            stack.append(index)
        elif value in (')', ']'):
            if parent is None or values[parent] != {')': '(', ']': '['}[value]:
                return parents, {}, {}, {}, False
            closes[stack.pop()] = index
        elif value == ',' and parent is not None:
            commas.setdefault(parent, []).append(index)
        elif value.upper() in VALUE_OPERATORS and parent is not None:
            operators.setdefault(parent, []).append(index)
    return parents, closes, commas, operators, not stack


def _chains(values, closes):
    in_declarations = False
    for index, value in enumerate(values):
        upper = value.upper()
        if upper in VARIABLE_SECTIONS:
            in_declarations = True
        elif upper == 'END_VAR':
            in_declarations = False
        if (in_declarations or upper == 'END_VAR' or upper in CONTROL_WORDS or not IDENT.fullmatch(value)
                or (index and values[index - 1] in ('.', '#'))):
            continue
        names, cursor = [value], index + 1
        while cursor < len(values):
            if values[cursor] == '[' and cursor in closes:
                cursor = closes[cursor] + 1
            elif (values[cursor] == '.' and cursor + 1 < len(values) and IDENT.fullmatch(values[cursor + 1])):
                names.append(values[cursor + 1])
                cursor += 2
            else:
                break
        if cursor < len(values) and values[cursor] == '#':
            continue
        yield index, cursor, names


def _argument_role(argument, index, end):
    start, stop, callee, mode, parameter, expression = argument
    if index < start:
        return None  # Formal label rather than an operand.
    direct = index == start and end == stop
    details = dict(callee=callee, parameter=parameter, direct_lvalue=direct)
    if mode == '=>':
        if direct:
            return dict(access='write', access_evidence='st_named_output_destination', **details)
        return dict(access='unresolved', access_evidence='st_unqualified_output_destination', **details)
    if expression:
        return dict(access='read', access_evidence='st_argument_value_expression', **details)
    return dict(access='unresolved', access_evidence='st_argument_direction_unresolved', **details)


def _named_binding(values, start, stop):
    if start + 1 < stop and IDENT.fullmatch(values[start]) and values[start + 1] in (':=', '=>'):
        return values[start], values[start + 1]
    return None, None


def named_call_arguments(text):
    """Index named arguments by the caller's 1-based source line and column."""
    tokens = list(TOKEN.finditer(masked_source(text)))
    values = [token.group() for token in tokens]
    _, closes, commas, _, valid = _delimiters(values)
    if not valid:
        return {}
    newlines = [-1, *(match.start() for match in re.finditer('\n', text))]

    def coordinates(offset):
        line = bisect_right(newlines, offset) - 1
        return line + 1, offset - newlines[line]

    calls = {}
    for index, opening, _ in _chains(values, closes):
        if opening not in closes or values[opening] != '(':
            continue
        boundaries = [opening, *commas.get(opening, ()), closes[opening]]
        arguments = []
        for left, stop in zip(boundaries, boundaries[1:]):
            label, binding = _named_binding(values, left + 1, stop)
            if label is None:
                continue
            line, column = coordinates(tokens[left + 1].start())
            actual = text[tokens[left + 2].end():tokens[stop].start()].strip()
            arguments.append(dict(name=label, binding=binding, actual=actual, line=line, column=column))
        calls[coordinates(tokens[index].start())] = arguments
    return calls


def source_accesses(text):
    """Return lexical roles, leaving undecidable argument directions unresolved."""
    tokens = list(TOKEN.finditer(masked_source(text)))
    values = [token.group() for token in tokens]
    parents, closes, commas, operators, valid = _delimiters(values)
    chains = list(_chains(values, closes))
    callees = {end: names for _, end, names in chains if end in closes and values[end] == '('}
    arguments = {}
    for opening, callee in callees.items():
        boundaries = [opening, *commas.get(opening, ()), closes[opening]]
        frames = []
        for left, stop in zip(boundaries, boundaries[1:]):
            start = left + 1
            parameter, mode = _named_binding(values, start, stop)
            if parameter is not None:
                start += 2
            value_operators = operators.get(opening, ())
            expression = bisect_right(value_operators, stop - 1) > bisect_right(value_operators, start - 1)
            frames.append((start, stop, callee, mode, parameter, expression))
        arguments[opening] = boundaries, frames

    value_context, operand_frame, in_expression = [], [], False
    if valid:
        for value, parent in zip(values, parents):
            value_context.append(in_expression)
            operand_frame.append(parent if parent is None or values[parent] == '[' or parent in callees
                                 else operand_frame[parent])
            if parent is None:
                upper = value.upper()
                if upper in VALUE_START:
                    in_expression = True
                elif upper in VALUE_END:
                    in_expression = False

    newlines = [match.start() for match in re.finditer('\n', text)]
    for index, end, names in chains:
        parent = operand_frame[index] if valid else None
        if not valid:
            role = dict(access='unresolved', access_evidence='st_unbalanced_delimiters')
        elif end in callees:
            role = dict(access='unresolved', access_evidence='st_callee_access_unresolved')
        elif parent in callees:
            boundaries, frames = arguments[parent]
            role = _argument_role(frames[bisect_right(boundaries, index) - 1], index, end)
            if role is None:
                continue
        elif parent is not None:
            role = dict(access='read', access_evidence='st_array_index_expression')
        elif end < len(values) and values[end] == ':=' and parents[index] is None:
            role = dict(access='write', access_evidence='st_assignment_destination')
        elif end < len(values) and values[end] in (':=', '=>'):
            role = dict(access='unresolved', access_evidence='st_unqualified_assignment')
        elif value_context[index]:
            role = dict(access='read', access_evidence='st_value_expression')
        else:
            role = dict(access='unresolved', access_evidence='st_value_context_unresolved')
        offset = tokens[index].start()
        line_index = bisect_right(newlines, offset)
        line_start = newlines[line_index - 1] + 1 if line_index else 0
        yield dict(names=names, line=line_index + 1, column=offset - line_start + 1,
                   operand=text[offset:tokens[end - 1].end()], call=end in callees, **role)
