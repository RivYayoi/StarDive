"""Two no-activate Win32 canvases. Each accepts text only after its own patch was clicked."""

import ctypes as c
from ctypes import wintypes as w
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from native import k, u

side, x, y, width, height = map(int, sys.argv[1:])
if side and u.GetDpiForSystem() != 96:
    # The second window emulates a legacy DPI-unaware application.
    scale = u.GetDpiForSystem() / 96
    u.SetThreadDpiAwarenessContext.restype = w.HANDLE
    assert u.SetThreadDpiAwarenessContext(c.c_void_p(-1))
    x, y, width, height = (round(v / scale) for v in (x, y, width, height))
    assert u.GetDpiForSystem() == 96
g = c.windll.gdi32
proc = c.WINFUNCTYPE(c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
u.DefWindowProcW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
u.DefWindowProcW.restype = c.c_ssize_t
u.CreateWindowExW.restype = w.HWND
k.GetModuleHandleW.restype = w.HANDLE
g.CreateSolidBrush.restype = w.HANDLE
u.GetDC.restype = w.HDC
u.BeginPaint.restype = w.HDC
instance = w.HANDLE(k.GetModuleHandleW(None))
name = "VisionSample" + str(side)
goal = ("ALPHA7", "BETA9")[side]
color = (0x3040ED, 0xED6020)[side]
left = random.randint(45, width - 260)
top = random.randint(130, height - 130)
box = w.RECT(left, top, left + 195, top + 68)
active = False
typed = ""


class Class(c.Structure):
    _fields_ = [
        ("style", w.UINT),
        ("proc", proc),
        ("ce", c.c_int),
        ("we", c.c_int),
        ("instance", w.HANDLE),
        ("icon", w.HANDLE),
        ("cursor", w.HANDLE),
        ("brush", w.HANDLE),
        ("menu", w.LPCWSTR),
        ("name", w.LPCWSTR),
    ]


@proc
def handler(raw, msg, wp, lp):
    global active, typed
    hwnd = w.HWND(raw)
    if msg == 15:
        paint = c.create_string_buffer(128)
        dc = w.HDC(u.BeginPaint(hwnd, paint))
        for rect, rgb in [
            (w.RECT(0, 0, width, height), (0x34261D, 0x413328)[side]),
            (box, 0x4DCA24 if typed == goal else color),
        ]:
            brush = w.HANDLE(g.CreateSolidBrush(rgb))
            u.FillRect(dc, c.byref(rect), brush)
            g.DeleteObject(brush)
        g.SetBkMode(dc, 1)
        g.SetTextColor(dc, 0xFFFFFF)
        label = "StarDive  /  Local test " + ("A", "B")[side] + "    " + typed
        g.TextOutW(dc, 52, 75, label, len(label))
        u.EndPaint(hwnd, paint)
        return 0
    if msg == 0x202:
        active = box.left <= lp & 65535 < box.right and box.top <= lp >> 16 < box.bottom
        print("click", active, flush=True)
        if not active:
            print("client", lp & 65535, (lp >> 16) & 65535, "box", box.left, box.top, box.right, box.bottom, flush=True)
        return 0
    if msg == 0x102 and active:
        typed += chr(wp)
        u.InvalidateRect(hwnd, None, False)
        if typed == goal:
            print("typed", goal, flush=True)
        return 0
    if msg in (0x113, 0x10, 2):
        u.PostQuitMessage(0)
        return 0
    return u.DefWindowProcW(hwnd, msg, wp, lp)


wc = Class(0, handler, 0, 0, instance, None, None, None, None, name)
assert u.RegisterClassW(c.byref(wc))
hwnd = w.HWND(u.CreateWindowExW(8, name, name, 0x80000000, x, y, width, height, None, None, instance, None))
assert hwnd
u.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE. WGC rejects WS_EX_NOACTIVATE windows.
u.SetTimer(hwnd, 1, 14500, None)
u.UpdateWindow(hwnd)
print("ready", flush=True)
m = w.MSG()
while u.GetMessageW(c.byref(m), None, 0, 0) > 0:
    u.TranslateMessage(c.byref(m))
    u.DispatchMessageW(c.byref(m))
