"""Win32 API 封装（ctypes）。

只放最底层的调用，业务逻辑不要写在这里。
"""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes as w

# ---------------------------------------------------------------- 常量
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

# 窗口样式
GWL_EXSTYLE = -20
GWL_STYLE = -16
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOPMOST = 0x00000008
WS_EX_APPWINDOW = 0x00040000

SW_SHOW = 5
SW_RESTORE = 9

PW_CLIENTONLY = 0x00000001
PW_RENDERFULLCONTENT = 0x00000002

DIB_RGB_COLORS = 0
BI_RGB = 0

# 输入
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
KEYEVENTF_UNICODE = 0x0004

# 鼠标虚拟键（GetAsyncKeyState 用）
VK_LBUTTON = 0x01
VK_RBUTTON = 0x02
VK_MBUTTON = 0x04
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_LWIN = 0x5B
VK_RWIN = 0x5C

# ---------------------------------------------------------------- 结构体
LRESULT = ctypes.c_ssize_t
HHOOK = ctypes.c_void_p
HWND = w.HWND
HDC = w.HDC
HBITMAP = w.HBITMAP
HGDIOBJ = w.HGDIOBJ


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top

    def as_tuple(self) -> tuple[int, int, int, int]:
        return self.left, self.top, self.right, self.bottom


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", w.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", w.WORD),
        ("biBitCount", w.WORD),
        ("biCompression", w.DWORD),
        ("biSizeImage", w.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", w.DWORD),
        ("biClrImportant", w.DWORD),
    ]


class RGBQUAD(ctypes.Structure):
    _fields_ = [
        ("rgbBlue", ctypes.c_ubyte),
        ("rgbGreen", ctypes.c_ubyte),
        ("rgbRed", ctypes.c_ubyte),
        ("rgbReserved", ctypes.c_ubyte),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", RGBQUAD * 1)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", w.LONG),
        ("dy", w.LONG),
        ("mouseData", w.DWORD),
        ("dwFlags", w.DWORD),
        ("time", w.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", w.WORD),
        ("wScan", w.WORD),
        ("dwFlags", w.DWORD),
        ("time", w.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", w.DWORD),
        ("wParamL", w.WORD),
        ("wParamH", w.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", w.DWORD), ("u", _INPUTUNION)]


# ---------------------------------------------------------------- DLL
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

if sys.platform == "win32":
    try:
        _user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        _user32.SetProcessDpiAwarenessContext.restype = w.BOOL
    except AttributeError:  # pragma: no cover
        pass


def enable_dpi_awareness() -> bool:
    """开启 Per-Monitor-V2 DPI 感知，避免拿到被系统虚拟化的坐标。"""
    for api, flag in (
        ("SetProcessDpiAwarenessContext", ctypes.c_void_p(-4)),  # PER_MONITOR_AWARE_V2
        ("SetProcessDPIAware", None),
    ):
        fn = getattr(_user32, api, None)
        if fn is None:
            continue
        try:
            ok = fn(flag) if flag is not None else fn()
            if ok:
                return True
        except Exception:
            continue
    return False


# ---------------------------------------------------------------- 窗口
def enum_windows() -> list[int]:
    handles: list[int] = []
    proto = ctypes.WINFUNCTYPE(w.BOOL, HWND, w.LPARAM)

    def _cb(hwnd, _lparam):
        handles.append(int(hwnd))
        return True

    _user32.EnumWindows(proto(_cb), 0)
    return handles


def is_window_visible(hwnd: int) -> bool:
    return bool(_user32.IsWindowVisible(hwnd))


def is_iconic(hwnd: int) -> bool:
    return bool(_user32.IsIconic(hwnd))


def window_title(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(512)
    _user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def window_pid(hwnd: int) -> int:
    pid = w.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def process_image_path(pid: int) -> str:
    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = w.DWORD(1024)
        if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value
        return ""
    finally:
        _kernel32.CloseHandle(handle)


def foreground_window() -> int:
    """前台窗口句柄；没有前台窗口（切换瞬间/锁屏）时返回 0，不能抛异常。"""
    handle = _user32.GetForegroundWindow()
    return int(handle) if handle else 0


def set_foreground(hwnd: int) -> bool:
    """把窗口切到前台。

    Windows 有前台锁：后台进程直接 SetForegroundWindow 常常失败。
    这里依次尝试 AttachThreadInput / Alt 键 / SwitchToThisWindow。
    """
    if foreground_window() == hwnd:
        return True
    if is_iconic(hwnd):
        _user32.ShowWindow(hwnd, SW_RESTORE)

    fg = _user32.GetForegroundWindow()
    tid_fg = _user32.GetWindowThreadProcessId(fg, None)
    tid_self = _kernel32.GetCurrentThreadId()
    attached = False
    try:
        attached = bool(_user32.AttachThreadInput(tid_self, tid_fg, True))
        _user32.SetForegroundWindow(hwnd)
    except Exception:
        pass
    finally:
        if attached:
            try:
                _user32.AttachThreadInput(tid_self, tid_fg, False)
            except Exception:
                pass
    if foreground_window() == hwnd:
        return True

    # Alt 键：让系统认为本进程刚有输入，从而获得前台权限
    try:
        scan_alt = _user32.MapVirtualKeyW(0x12, 0)
        send_key(0x12, scan_alt, KEYEVENTF_SCANCODE)
        time.sleep(0.03)
        send_key(0x12, scan_alt, KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP)
        time.sleep(0.03)
    except Exception:
        pass
    _user32.SetForegroundWindow(hwnd)
    _user32.BringWindowToTop(hwnd)
    if foreground_window() == hwnd:
        return True

    try:
        _user32.SwitchToThisWindow(hwnd, True)
    except Exception:
        pass
    for _ in range(3):
        if foreground_window() == hwnd:
            return True
        time.sleep(0.1)
    return foreground_window() == hwnd


def client_rect(hwnd: int) -> RECT:
    r = RECT()
    _user32.GetClientRect(hwnd, ctypes.byref(r))
    return r


def window_rect(hwnd: int) -> RECT:
    r = RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r


def client_to_screen(hwnd: int, x: int, y: int) -> tuple[int, int]:
    pt = POINT(x, y)
    _user32.ClientToScreen(hwnd, ctypes.byref(pt))
    return int(pt.x), int(pt.y)


def dpi_for_window(hwnd: int) -> int:
    try:
        return int(_user32.GetDpiForWindow(hwnd))
    except Exception:  # pragma: no cover
        return 96


def virtual_screen() -> tuple[int, int, int, int]:
    return (
        _user32.GetSystemMetrics(SM_XVIRTUALSCREEN),
        _user32.GetSystemMetrics(SM_YVIRTUALSCREEN),
        _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN),
        _user32.GetSystemMetrics(SM_CYVIRTUALSCREEN),
    )


def get_window_long(hwnd: int, index: int) -> int:
    fn = getattr(_user32, "GetWindowLongPtrW", None) or _user32.GetWindowLongW
    fn.restype = ctypes.c_ssize_t
    return int(fn(hwnd, index))


def set_window_long(hwnd: int, index: int, value: int) -> int:
    fn = getattr(_user32, "SetWindowLongPtrW", None) or _user32.SetWindowLongW
    fn.restype = ctypes.c_ssize_t
    return int(fn(hwnd, index, ctypes.c_ssize_t(value)))


# ---------------------------------------------------------------- 抓帧
_user32.GetDC.restype = HDC
_user32.GetDC.argtypes = [HWND]
_user32.ReleaseDC.argtypes = [HWND, HDC]
_gdi32.CreateCompatibleDC.restype = HDC
_gdi32.CreateCompatibleDC.argtypes = [HDC]
_gdi32.CreateCompatibleBitmap.restype = HBITMAP
_gdi32.CreateCompatibleBitmap.argtypes = [HDC, ctypes.c_int, ctypes.c_int]
_gdi32.SelectObject.restype = HGDIOBJ
_gdi32.SelectObject.argtypes = [HDC, HGDIOBJ]
_gdi32.DeleteObject.argtypes = [HGDIOBJ]
_gdi32.DeleteDC.argtypes = [HDC]
_user32.PrintWindow.argtypes = [HWND, HDC, w.UINT]
_user32.PrintWindow.restype = w.BOOL
_gdi32.GetDIBits.argtypes = [
    HDC,
    HBITMAP,
    w.UINT,
    w.UINT,
    ctypes.c_void_p,
    ctypes.POINTER(BITMAPINFO),
    w.UINT,
]
_gdi32.GetDIBits.restype = ctypes.c_int


class GdiSurface:
    """一块可复用的 DIB 画布，避免每帧重建。"""

    def __init__(self, width: int, height: int) -> None:
        self.width = width
        self.height = height
        self.hdc_screen = _user32.GetDC(None)
        self.hdc_mem = _gdi32.CreateCompatibleDC(self.hdc_screen)
        self.hbitmap = _gdi32.CreateCompatibleBitmap(self.hdc_screen, width, height)
        self.old = _gdi32.SelectObject(self.hdc_mem, self.hbitmap)
        self.bmi = BITMAPINFO()
        self.bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        self.bmi.bmiHeader.biWidth = width
        self.bmi.bmiHeader.biHeight = -height  # 负数 = 自上而下
        self.bmi.bmiHeader.biPlanes = 1
        self.bmi.bmiHeader.biBitCount = 32
        self.bmi.bmiHeader.biCompression = BI_RGB
        self._buf = (ctypes.c_ubyte * (width * height * 4))()

    def print_window(self, hwnd: int, flags: int = PW_RENDERFULLCONTENT) -> bool:
        return bool(_user32.PrintWindow(hwnd, self.hdc_mem, flags))

    def read_buffer(self):
        """返回 (h, w, 4) 的 BGRA ctypes 数组视图。"""
        _gdi32.GetDIBits(
            self.hdc_mem,
            self.hbitmap,
            0,
            self.height,
            self._buf,
            ctypes.byref(self.bmi),
            DIB_RGB_COLORS,
        )
        return self._buf

    def close(self) -> None:
        try:
            _gdi32.SelectObject(self.hdc_mem, self.old)
            _gdi32.DeleteObject(self.hbitmap)
            _gdi32.DeleteDC(self.hdc_mem)
            _user32.ReleaseDC(None, self.hdc_screen)
        except Exception:
            pass


# ---------------------------------------------------------------- 输入
_user32.SendInput.argtypes = [w.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
_user32.SendInput.restype = w.UINT
_user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
_user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
_user32.MapVirtualKeyW.argtypes = [w.UINT, w.UINT]
_user32.MapVirtualKeyW.restype = w.UINT


def send_inputs(inputs: list[INPUT]) -> int:
    if not inputs:
        return 0
    arr = (INPUT * len(inputs))(*inputs)
    return int(_user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)))


def send_mouse(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> int:
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)
    return send_inputs([inp])


def send_key(vk: int, scan: int, flags: int) -> int:
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return send_inputs([inp])


def cursor_pos() -> tuple[int, int]:
    pt = POINT()
    if _user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return 0, 0


def set_cursor_pos(x: int, y: int) -> bool:
    return bool(_user32.SetCursorPos(x, y))


# ---------------------------------------------------------------- 键鼠状态（无钩子）
# 这台机器上 SetWindowsHookExW(WH_MOUSE_LL / WH_KEYBOARD_LL) 直接失败
# （GetLastError 1426 / 1428，系统策略不允许装全局钩子），所以热键和
# "真人是否在操作" 都改成轮询：GetAsyncKeyState + GetLastInputInfo + GetCursorPos。
# 轮询拿不到按键的精确时间戳，但足够用，而且不会被安全策略拦。
class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", w.UINT), ("dwTime", w.DWORD)]


_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.GetAsyncKeyState.restype = ctypes.c_short
_user32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]
_user32.GetLastInputInfo.restype = w.BOOL
_kernel32.GetTickCount.restype = w.DWORD


def key_pressed(vk: int) -> bool:
    """这个虚拟键当前是否按下（全局，和窗口焦点无关）。"""
    return bool(_user32.GetAsyncKeyState(int(vk)) & 0x8000)


def idle_ms() -> int:
    """距离上一次任意键鼠输入过了多少毫秒（系统级，含注入的输入）。"""
    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not _user32.GetLastInputInfo(ctypes.byref(info)):
        return -1
    now = int(_kernel32.GetTickCount())
    elapsed = (now - int(info.dwTime)) & 0xFFFFFFFF
    if elapsed > 0x7FFFFFFF:  # 时间回绕或拿到脏值
        return -1
    return elapsed

# ---------------------------------------------------------------- 签名修正
# 64 位下句柄必须显式声明，否则 ctypes 默认按 32 位 int 截断。
_user32.EnumWindows.argtypes = [ctypes.c_void_p, w.LPARAM]
_user32.EnumWindows.restype = w.BOOL
_user32.IsWindowVisible.argtypes = [HWND]
_user32.IsWindowVisible.restype = w.BOOL
_user32.IsIconic.argtypes = [HWND]
_user32.IsIconic.restype = w.BOOL
_user32.GetWindowTextW.argtypes = [HWND, w.LPWSTR, ctypes.c_int]
_user32.GetWindowTextW.restype = ctypes.c_int
_user32.GetWindowThreadProcessId.argtypes = [HWND, ctypes.POINTER(w.DWORD)]
_user32.GetWindowThreadProcessId.restype = w.DWORD
_user32.GetForegroundWindow.restype = HWND
_user32.SetForegroundWindow.argtypes = [HWND]
_user32.SetForegroundWindow.restype = w.BOOL
_user32.ShowWindow.argtypes = [HWND, ctypes.c_int]
_user32.ShowWindow.restype = w.BOOL
_user32.AttachThreadInput.argtypes = [w.DWORD, w.DWORD, w.BOOL]
_user32.AttachThreadInput.restype = w.BOOL
_user32.BringWindowToTop.argtypes = [HWND]
_user32.BringWindowToTop.restype = w.BOOL
_user32.GetClientRect.argtypes = [HWND, ctypes.POINTER(RECT)]
_user32.GetClientRect.restype = w.BOOL
_user32.GetWindowRect.argtypes = [HWND, ctypes.POINTER(RECT)]
_user32.GetWindowRect.restype = w.BOOL
_user32.ClientToScreen.argtypes = [HWND, ctypes.POINTER(POINT)]
_user32.ClientToScreen.restype = w.BOOL
_user32.GetDpiForWindow.argtypes = [HWND]
_user32.GetDpiForWindow.restype = w.UINT
_user32.GetSystemMetrics.argtypes = [ctypes.c_int]
_user32.GetSystemMetrics.restype = ctypes.c_int

_kernel32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
_kernel32.OpenProcess.restype = w.HANDLE
_kernel32.QueryFullProcessImageNameW.argtypes = [
    w.HANDLE,
    w.DWORD,
    w.LPWSTR,
    ctypes.POINTER(w.DWORD),
]
_kernel32.QueryFullProcessImageNameW.restype = w.BOOL
_kernel32.CloseHandle.argtypes = [w.HANDLE]
_kernel32.CloseHandle.restype = w.BOOL
_kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, w.BOOL, w.LPCWSTR]
_kernel32.CreateMutexW.restype = w.HANDLE

_user32.SwitchToThisWindow.argtypes = [HWND, w.BOOL]
_user32.SwitchToThisWindow.restype = None

_user32.SendInput.argtypes = [w.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
_user32.SendInput.restype = w.UINT
_user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
_user32.SetCursorPos.restype = w.BOOL
_user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
_user32.GetCursorPos.restype = w.BOOL
_user32.MapVirtualKeyW.argtypes = [w.UINT, w.UINT]
_user32.MapVirtualKeyW.restype = w.UINT
