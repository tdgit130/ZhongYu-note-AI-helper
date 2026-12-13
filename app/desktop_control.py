"""控制文件夹使用的 Windows 截屏、点击和按键能力。"""
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import time

from PIL import ImageGrab


user32 = ctypes.WinDLL('user32', use_last_error=True)

SW_RESTORE = 9
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
KEYEVENTF_KEYUP = 0x0002

EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

user32.EnumWindows.argtypes = (EnumWindowsProc, wintypes.LPARAM)
user32.EnumWindows.restype = wintypes.BOOL
user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.GetWindowTextW.restype = ctypes.c_int
user32.IsWindowVisible.argtypes = (wintypes.HWND,)
user32.IsWindowVisible.restype = wintypes.BOOL
user32.IsIconic.argtypes = (wintypes.HWND,)
user32.IsIconic.restype = wintypes.BOOL
user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
user32.ShowWindow.restype = wintypes.BOOL
user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.BringWindowToTop.argtypes = (wintypes.HWND,)
user32.BringWindowToTop.restype = wintypes.BOOL
user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
user32.GetWindowRect.restype = wintypes.BOOL
user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
user32.GetWindowLongW.restype = ctypes.c_long
user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
user32.GetSystemMetrics.restype = ctypes.c_int
user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
user32.SetCursorPos.restype = wintypes.BOOL
user32.mouse_event.argtypes = (
    wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p)
user32.keybd_event.argtypes = (
    wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_void_p)


@dataclass(frozen=True)
class WindowInfo:
    handle: int
    title: str
    left: int
    top: int
    width: int
    height: int

    @property
    def short_id(self):
        return f'{self.handle:08x}'


@dataclass(frozen=True)
class Capture:
    image: object
    label: str
    width: int
    height: int


def _dpi_aware():
    try:
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.WinDLL('shcore').SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        pass


def list_windows():
    """返回当前可见、带标题的顶层窗口。"""
    windows = []

    def collect(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        if user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        title = buffer.value.strip()
        if not title:
            return True
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return True
        width, height = rect.right - rect.left, rect.bottom - rect.top
        if width <= 0 or height <= 0:
            return True
        windows.append(WindowInfo(hwnd, title, rect.left, rect.top, width, height))
        return True

    callback = EnumWindowsProc(collect)
    if not user32.EnumWindows(callback, 0):
        raise OSError(ctypes.get_last_error(), '无法枚举窗口')
    return windows


def find_window(token):
    token = str(token or '').strip()
    if not token:
        raise ValueError('缺少窗口 ID 或标题关键词')
    windows = list_windows()
    lowered = token.casefold()
    if all(char in '0123456789abcdef' for char in lowered) and 4 <= len(lowered) <= 8:
        matches = [window for window in windows if window.short_id.startswith(lowered)]
    else:
        matches = [window for window in windows if lowered in window.title.casefold()]
    if not matches:
        raise ValueError(f'找不到窗口：{token}')
    if len(matches) > 1:
        listing = '、'.join(f'{window.short_id} {window.title}' for window in matches[:5])
        raise ValueError(f'窗口不唯一：{listing}')
    return matches[0]


def _activate(window):
    if user32.IsIconic(window.handle):
        user32.ShowWindow(window.handle, SW_RESTORE)
    user32.SetForegroundWindow(window.handle)
    user32.BringWindowToTop(window.handle)
    time.sleep(0.25)


def capture_screen(target=''):
    """截取全部屏幕，或激活并截取指定窗口。"""
    _dpi_aware()
    if str(target or '').strip():
        window = find_window(target)
        _activate(window)
        bbox = (window.left, window.top, window.left + window.width, window.top + window.height)
        image = ImageGrab.grab(bbox=bbox, all_screens=True)
        label = window.title
    else:
        image = ImageGrab.grab(all_screens=True)
        label = '全部屏幕'
    image.load()
    return Capture(image.convert('RGB'), label, image.width, image.height)


def _button_flags(button):
    button = str(button or 'left').strip().lower()
    if button in ('左', '左键', 'left'):
        return MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
    if button in ('右', '右键', 'right'):
        return MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
    if button in ('中', '中键', 'middle'):
        return MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
    raise ValueError('鼠标键只能是左键、右键或中键')


def click(x, y, *, button='left', double=False, target=''):
    """点击虚拟屏幕坐标，或窗口截图内的相对坐标。"""
    _dpi_aware()
    x, y = int(x), int(y)
    label = '屏幕'
    if str(target or '').strip():
        window = find_window(target)
        _activate(window)
        x, y = window.left + x, window.top + y
        label = f'窗口 {window.short_id}'
    left = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    top = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    width = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    height = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    if not (left <= x < left + width and top <= y < top + height):
        raise ValueError(f'坐标超出屏幕范围：({x}, {y})')
    down, up = _button_flags(button)
    repeats = 2 if double else 1
    for index in range(repeats):
        if not user32.SetCursorPos(x, y):
            raise OSError(ctypes.get_last_error(), '无法移动鼠标')
        user32.mouse_event(down, 0, 0, 0, None)
        user32.mouse_event(up, 0, 0, 0, None)
        if index + 1 < repeats:
            time.sleep(0.12)
    time.sleep(0.2)
    suffix = '双击' if double else '单击'
    return f'已在{label}坐标 ({x}, {y}) 执行{suffix}。'


_KEYS = {
    'ctrl': 0x11, 'control': 0x11, 'shift': 0x10, 'alt': 0x12, 'win': 0x5B,
    'enter': 0x0D, 'return': 0x0D, 'tab': 0x09, 'esc': 0x1B, 'escape': 0x1B,
    'space': 0x20, 'backspace': 0x08, 'delete': 0x2E, 'del': 0x2E,
    'up': 0x26, 'down': 0x28, 'left': 0x25, 'right': 0x27,
    'home': 0x24, 'end': 0x23, 'pgup': 0x21, 'pgdn': 0x22,
}
_KEYS.update({f'f{index}': 0x6F + index for index in range(1, 13)})


def _key_code(name):
    key = str(name or '').strip().lower()
    if key in _KEYS:
        return _KEYS[key]
    if len(key) == 1 and key.isascii() and key.isalnum():
        return ord(key.upper())
    raise ValueError(f'不认识的按键：{name}')


def press_keys(combo):
    """发送组合键，例如 ctrl+s、alt+tab、enter。"""
    _dpi_aware()
    parts = [part.strip() for part in str(combo or '').split('+') if part.strip()]
    if not parts or len(parts) > 4:
        raise ValueError('组合键格式应类似 ctrl+s')
    codes = [_key_code(part) for part in parts]
    for code in codes[:-1]:
        user32.keybd_event(code, 0, 0, None)
    user32.keybd_event(codes[-1], 0, 0, None)
    user32.keybd_event(codes[-1], 0, KEYEVENTF_KEYUP, None)
    for code in reversed(codes[:-1]):
        user32.keybd_event(code, 0, KEYEVENTF_KEYUP, None)
    time.sleep(0.2)
    return f'已发送按键 {"+".join(parts)}。'
