"""Drag between two currently visible and independently identified tree nodes."""

import ctypes
from ctypes import wintypes
import time

from autoshop_bridge.errors import BridgeError


def drag(source, destination, tree, source_id, destination_id, guard):
    user = source.user
    user.GetForegroundWindow.restype = wintypes.HWND
    user.WindowFromPoint.argtypes = [wintypes.POINT]
    user.WindowFromPoint.restype = wintypes.HWND
    user.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user.mouse_event.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]

    def reveal(adapter, expected):
        handle = adapter.window_message(tree, 0x112a, expected)  # TVM_MAPACCIDTOHTREEITEM
        if not handle:
            raise BridgeError('The observed project tree item no longer has a native handle.')
        adapter.window_message(tree, 0x1114, 0, handle)  # TVM_ENSUREVISIBLE

    if source.main != destination.main or source.pid != destination.pid:
        raise BridgeError('Tree drag endpoints belong to different AutoShop windows.')
    for adapter, identity in ((source, source_id), (destination, destination_id)):
        reveal(adapter, identity)
    # Re-read both bounds after EnsureVisible for the second node.
    points = []
    for adapter, identity in ((source, source_id), (destination, destination_id)):
        bounds = adapter.accessible('tree_item_bounds', tree, variable=str(identity))
        if bounds['accessibility_id'] != identity:
            raise BridgeError('Visible tree item identity differs from the planned endpoint.')
        location = wintypes.POINT(bounds['x'] + min(bounds['width'] // 2, 24), bounds['y'] + bounds['height'] // 2)
        if user.WindowFromPoint(location) != tree:
            raise BridgeError('A tree drag endpoint is covered or outside the current tree viewport.')
        points.append(location)
    start, end = points
    if (start.x, start.y) == (end.x, end.y):
        raise BridgeError('Project tree drag endpoints overlap.')
    guard()
    if user.GetForegroundWindow() != source.main or user.GetAsyncKeyState(1) & 0x8000:
        raise BridgeError('Tree dragging needs a foreground AutoShop window and no held left mouse button.')

    def cursor_at(location):
        observed = wintypes.POINT()
        return user.GetCursorPos(ctypes.byref(observed)) and (observed.x, observed.y) == (location.x, location.y)

    original = wintypes.POINT()
    if not user.GetCursorPos(ctypes.byref(original)) or not user.SetCursorPos(start.x, start.y):
        raise BridgeError('Cannot position the mouse for the planned tree drag.')
    time.sleep(.08)
    if not cursor_at(start) or user.GetForegroundWindow() != source.main or user.GetAsyncKeyState(1) & 0x8000:
        raise BridgeError('Mouse or focus changed before pressing the project tree item.')
    prior = start
    user.mouse_event(2, 0, 0, 0, 0)
    try:
        time.sleep(.08)
        if source.window_message(tree, 0x110a, 9) != source.window_message(tree, 0x112a, source_id):
            raise BridgeError('Native mouse-down selected a different project tree item.')
        for step in range(1, 9):
            if user.GetForegroundWindow() != source.main or not cursor_at(prior):
                raise BridgeError('The foreground window or pointer changed during the native tree drag.')
            prior = wintypes.POINT(start.x + (end.x - start.x) * step // 8,
                                    start.y + (end.y - start.y) * step // 8)
            if not user.SetCursorPos(prior.x, prior.y):
                raise BridgeError('Cannot move the mouse to the planned tree drag position.')
            time.sleep(.06)
        time.sleep(.3)
        if not cursor_at(end) or user.GetForegroundWindow() != source.main or user.WindowFromPoint(end) != tree:
            raise BridgeError('The native tree drop target changed before release.')
        highlighted = destination.window_message(tree, 0x110a, 8)
        if highlighted and highlighted != destination.window_message(tree, 0x112a, destination_id):
            raise BridgeError('The native tree highlights a different drop target.')
    except BaseException:
        if user.GetForegroundWindow() == source.main and cursor_at(prior) and user.WindowFromPoint(start) == tree:
            user.SetCursorPos(start.x, start.y)
            prior = start
        raise
    finally:
        user.mouse_event(4, 0, 0, 0, 0)
        time.sleep(.15)  # Keep the cursor at the drop point while MFC handles button-up.
        if cursor_at(prior):
            user.SetCursorPos(original.x, original.y)
