"""Type changes shared by the observed LiteST FB and FC declarations."""

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.formats.array_types import descriptor as array_descriptor
from autoshop_bridge.formats.scalar_types import descriptor as scalar_descriptor


def resize_type(expected, value):
    """Qualify capacity changes within the same observed primitive type."""
    if not isinstance(expected, str) or not isinstance(value, str):
        raise BridgeError("Declaration resize requires exact old and new type strings.")
    old, new = scalar_descriptor(expected), scalar_descriptor(value)
    if old is not None and new is not None and old.code == new.code == 2048:
        if old.canonical == expected and new.canonical == value:
            return new
    old, new = array_descriptor(expected), array_descriptor(value)
    if (old is not None and new is not None and old.element_type == new.element_type
            and old.element_type in ("INT", "REAL") and len(old.dimensions) == len(new.dimensions) == 1
            and old.canonical == expected and new.canonical == value):
        return new
    raise BridgeError("Declaration resize requires explicit STRING capacities or the same one-dimensional INT/REAL ARRAY element type.")


def declaration_resize(expected, value, *, category, initial="", host="fb"):
    """FB and FC ports share the observed scalar and one-dimensional resize grammar."""
    new = resize_type(expected, value)
    if category == "VAR":
        return new
    if category not in ("IN", "OUT", "INOUT"):
        raise BridgeError("Expected a recognized declaration category for resize.")
    if initial and (host != "fb" or category == "INOUT" or new.code == 128):
        raise BridgeError("Only FB IN and OUT STRING ports may have initializers during resize.")
    return new


def type_changes(before, after, operations):
    """Show type and initializer effects using the verified native candidate."""
    names = {row.name: index for index, row in enumerate(before.variables)}
    changes = {}
    touched = set()
    for op in operations:
        if op.get("op") == "set" and op.get("field") == "name" and op["name"] in names:
            names[op["value"]] = names.pop(op["name"])
        if op.get("op") == "set" and op.get("field") == "data_type":
            index = names[op["name"]]
            if op["expected"] != op["value"]:
                touched.add(index)
            original_type = changes[index][0] if index in changes else op["expected"]
            changes[index] = (original_type, op["value"])
    report = []
    for index, (expected, value) in changes.items():
        old, new = before.variables[index], after.variables[index]
        old_value, new_value = getattr(old, "initial_raw", None), getattr(new, "initial_raw", None)
        report.append(dict(name=new.name, before=old.type_text or expected, after=new.type_text or value,
                           initial_before=old_value, initial_after=new_value, initializer_cleared=bool(old_value and new_value == "")))
        if old.type_text and old.fields[0] in (1, 2, 3) and index in touched:
            from autoshop_bridge.formats.fb import CATEGORIES
            report[-1].update(interface_category=CATEGORIES[old.fields[0]], automatic_reference_updates=False,
                              review_required="Review callers and instance bindings before compiling.")
            if old_value:
                report[-1]["initializer_warning"] = "Resizing clears the previous interface STRING initializer."
    return report
