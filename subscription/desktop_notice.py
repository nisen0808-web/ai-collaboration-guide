"""Optional Windows status notice. No task text, links, sounds or click actions."""
from __future__ import annotations

import ctypes as ct
import sys
import time


_NAMES = {"claude": "Claude", "grok": "Grok"}
_TEXT = {
    "succeeded": "任务已完成，请核对结果。",
    "incomplete": "任务未完整完成，请检查原结果。",
    "failed": "任务失败，请检查原记录。",
    "refused": "客户端返回拒答，请检查原记录。",
    "not_submitted": "任务未提交。",
    "submission_uncertain": "提交状态未确认，请查原任务，勿重复提交。",
}
_ADD, _DELETE = 0, 2
_NIF_ICON, _NIF_INFO = 0x02, 0x10
_NIIF_INFO, _NIIF_NOSOUND, _NIIF_RESPECT_QUIET_TIME = 1, 0x10, 0x80


def _apis():
    # Keep all Windows-only type imports out of non-Windows startup.
    from ctypes import wintypes as wt

    class Icon(ct.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT),
            ("uFlags", wt.UINT), ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON),
            ("szTip", wt.WCHAR * 128), ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD),
            ("szInfo", wt.WCHAR * 256), ("uTimeout", wt.UINT),
            ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
            ("guidItem", ct.c_byte * 16), ("hBalloonIcon", wt.HICON),
        ]

    user = ct.WinDLL("user32")
    create = user.CreateWindowExW
    create.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ct.c_int, ct.c_int,
                       ct.c_int, ct.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
    create.restype = wt.HWND
    load = user.LoadIconW
    load.argtypes, load.restype = [wt.HINSTANCE, wt.LPVOID], wt.HICON
    destroy = user.DestroyWindow
    destroy.argtypes, destroy.restype = [wt.HWND], wt.BOOL
    notify = ct.WinDLL("shell32").Shell_NotifyIconW
    notify.argtypes, notify.restype = [wt.DWORD, ct.POINTER(Icon)], wt.BOOL
    return Icon(), create, load, destroy, notify


def show(provider: str, status: str) -> bool:
    """Call only from a worker after commit. API acceptance cannot prove display."""
    if (sys.platform != "win32" or type(provider) is not str or type(status) is not str
            or provider not in _NAMES or status not in _TEXT):
        return False
    try:
        data, create, load, destroy, notify = _apis()
        data.cbSize, data.uID = ct.sizeof(data), 1
        data.hIcon = load(None, 32516)  # Shared IDI_INFORMATION, owned by Windows.
        if not data.hIcon:
            return False
        data.uFlags = _NIF_ICON | _NIF_INFO
        data.dwInfoFlags = _NIIF_INFO | _NIIF_NOSOUND | _NIIF_RESPECT_QUIET_TIME
        data.szInfoTitle, data.szInfo = _NAMES[provider], _TEXT[status]
        # HWND_MESSAGE (-3) gives each worker a hidden, nonactivating owner.
        data.hWnd = create(0, "STATIC", "", 0, 0, 0, 0, 0, -3, None, None, None)
        if not data.hWnd:
            return False
        try:
            if not notify(_ADD, ct.byref(data)):
                return False
            try:
                time.sleep(5)
                return True
            finally:
                notify(_DELETE, ct.byref(data))
        finally:
            destroy(data.hWnd)
    except Exception:
        return False
