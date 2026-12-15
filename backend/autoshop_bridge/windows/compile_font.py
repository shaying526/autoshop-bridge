"""Render expected compile-pane text into a local, monochrome GDI bitmap."""

import ctypes
from ctypes import wintypes as w
from functools import lru_cache

from autoshop_bridge.errors import BridgeError
from autoshop_bridge.formats.compile_panel import _GLYPH_HEIGHT


class BitmapHeader(ctypes.Structure):
    _fields_ = [
        ('size', w.DWORD), ('width', w.LONG), ('height', w.LONG),
        ('planes', w.WORD), ('bits', w.WORD), ('compression', w.DWORD),
        ('image', w.DWORD), ('x_density', w.LONG), ('y_density', w.LONG),
        ('colors', w.DWORD), ('important_colors', w.DWORD),
    ]


class CompileFont:
    """GDI probe for the observed 12-pixel SimSun profile. No renderer fallback."""

    width = 1537
    height = _GLYPH_HEIGHT + 1

    def __init__(self):
        dll = ctypes.WinDLL('gdi32', use_last_error=True)
        for name, result, args in (
            ('CreateCompatibleDC', w.HDC, [w.HDC]),
            ('CreateDIBSection', w.HBITMAP,
             [w.HDC, ctypes.POINTER(BitmapHeader), w.UINT, ctypes.POINTER(ctypes.c_void_p), w.HANDLE, w.DWORD]),
            ('CreateFontW', w.HFONT, [ctypes.c_int] * 5 + [w.DWORD] * 8 + [w.LPCWSTR]),
            ('SelectObject', w.HGDIOBJ, [w.HDC, w.HGDIOBJ]),
            ('DeleteObject', w.BOOL, [w.HGDIOBJ]),
            ('DeleteDC', w.BOOL, [w.HDC]),
            ('SetTextColor', w.DWORD, [w.HDC, w.DWORD]),
            ('SetBkMode', ctypes.c_int, [w.HDC, ctypes.c_int]),
            ('TextOutW', w.BOOL, [w.HDC, ctypes.c_int, ctypes.c_int, w.LPCWSTR, ctypes.c_int]),
            ('GetTextExtentPoint32W', w.BOOL, [w.HDC, w.LPCWSTR, ctypes.c_int, ctypes.POINTER(w.SIZE)]),
            ('GdiFlush', w.BOOL, []),
        ):
            call = getattr(dll, name)
            call.restype, call.argtypes = result, args
        self.gdi = dll
        self.measure = lru_cache(maxsize=512)(self._measure)
        self.columns = lru_cache(maxsize=512)(self._columns)
        self.error_glyphs = lru_cache(maxsize=1)(self._error_glyphs)

    def __enter__(self):
        self.old_bitmap = self.old_font = self.bitmap = self.font = None
        self.dc = self.gdi.CreateCompatibleDC(None)
        self.address = ctypes.c_void_p()
        try:
            if not self.dc:
                raise BridgeError('Cannot create the local compile diagnostic rendering DC.')
            info = BitmapHeader(ctypes.sizeof(BitmapHeader), self.width, -self.height, 1, 32)
            self.bitmap = self.gdi.CreateDIBSection(self.dc, ctypes.byref(info), 0, ctypes.byref(self.address), None, 0)
            self.font = self.gdi.CreateFontW(-12, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 3, 0, 'SimSun')
            if not self.bitmap or not self.address.value or not self.font:
                raise BridgeError('Cannot create the local compile diagnostic bitmap or font.')
            self.old_bitmap = self.gdi.SelectObject(self.dc, self.bitmap)
            self.old_font = self.gdi.SelectObject(self.dc, self.font)
            if not self.old_font or not self.old_bitmap or not self.gdi.SetBkMode(self.dc, 1):
                raise BridgeError('Cannot configure the local compile diagnostic bitmap.')
            self.gdi.SetTextColor(self.dc, 0)
            return self
        except BaseException:
            self.__exit__()
            raise

    def __exit__(self, *_):
        self.measure.cache_clear()
        self.columns.cache_clear()
        self.error_glyphs.cache_clear()
        if self.dc:
            if self.old_font:
                self.gdi.SelectObject(self.dc, self.old_font)
            if self.old_bitmap:
                self.gdi.SelectObject(self.dc, self.old_bitmap)
            self.gdi.DeleteDC(self.dc)
        for handle in (self.font, self.bitmap):
            if handle:
                self.gdi.DeleteObject(handle)

    @staticmethod
    def _length(value):
        return len(value.encode('utf-16-le')) // 2

    def _measure(self, value):
        size = w.SIZE()
        if not self.gdi.GetTextExtentPoint32W(self.dc, value, self._length(value), ctypes.byref(size)):
            raise BridgeError('Cannot measure the compile diagnostic glyphs.')
        return size.cx

    def _columns(self, value):
        size = self.width * self.height * 4
        ctypes.memset(self.address, 255, size)
        if not self.gdi.TextOutW(self.dc, 0, 1, value, self._length(value)) or not self.gdi.GdiFlush():
            raise BridgeError('Cannot render the expected compile diagnostic glyphs.')
        pixels = ctypes.string_at(self.address, size)
        return tuple(sum(1 << y for y in range(_GLYPH_HEIGHT)
                         if not pixels[(self.width * y + x) * 4])
                     for x in range(min(self.width - 1, self.measure(value) + 1)))

    def _error_glyphs(self):
        # SimSun uses six or twelve columns in the observed pane. Render
        # with a leading space to retain the one-column overhang of 'M'.
        alphabet = {chr(value) for value in range(32, 127)}
        for lead in range(0x81, 0xff):
            for trail in range(0x40, 0xff):
                try:
                    alphabet.add(bytes((lead, trail)).decode('gbk'))
                except UnicodeDecodeError:
                    continue
        glyphs = {}
        for character in sorted(alphabet):
            width = self.measure(character)
            if width not in (6, 12):
                continue
            mask = self.columns(' ' + character + ' ')
            body = mask[6:6 + width]
            if any(mask[:5]) or any(mask[6 + width:]) or (not any(body) and character != ' '):
                continue
            glyphs.setdefault(body[:-1], []).append((character, mask[5], body[-1]))
        return glyphs
