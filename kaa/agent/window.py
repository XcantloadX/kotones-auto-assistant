import ctypes
import sys
from typing import TypedDict

LOGIC_WIDTH = 720
LOGIC_HEIGHT = 1280
TARGET_ASPECT_RATIO = LOGIC_HEIGHT / LOGIC_WIDTH
ASPECT_TOLERANCE = 0.08


class WindowInfo(TypedDict):
    found: bool
    title: str
    hwnd: int
    pid: int
    visible: bool
    minimized: bool
    client_width: int
    client_height: int
    window_rect: list[int]
    aspect_ratio: float
    is_9_16_compatible: bool
    is_admin: bool
    work_area: list[int]


def is_admin() -> bool:
    if sys.platform != 'win32':
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except OSError:
        return False


def _get_work_area(hwnd: int) -> tuple[int, int, int, int]:
    import win32api
    import win32con

    monitor = win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST)
    info = win32api.GetMonitorInfo(monitor)
    work = info['Work']
    return int(work[0]), int(work[1]), int(work[2]), int(work[3])


def _find_window_hwnd(title: str) -> int:
    import win32gui

    exact = win32gui.FindWindow(None, title)
    if exact:
        return int(exact)

    matches: list[int] = []
    target_lower = title.lower()

    def _enum_cb(hwnd: int, _: int) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        text = win32gui.GetWindowText(hwnd)
        if text and text.lower() == target_lower:
            matches.append(int(hwnd))
        return True

    win32gui.EnumWindows(_enum_cb, 0)
    return matches[0] if matches else 0


def inspect_window(title: str = 'gakumas') -> WindowInfo:
    if sys.platform != 'win32':
        return WindowInfo(
            found=False,
            title=title,
            hwnd=0,
            pid=0,
            visible=False,
            minimized=False,
            client_width=0,
            client_height=0,
            window_rect=[0, 0, 0, 0],
            aspect_ratio=0.0,
            is_9_16_compatible=False,
            is_admin=False,
            work_area=[0, 0, 0, 0],
        )

    import win32gui
    import win32process

    hwnd = _find_window_hwnd(title)
    if not hwnd:
        return WindowInfo(
            found=False,
            title=title,
            hwnd=0,
            pid=0,
            visible=False,
            minimized=False,
            client_width=0,
            client_height=0,
            window_rect=[0, 0, 0, 0],
            aspect_ratio=0.0,
            is_9_16_compatible=False,
            is_admin=is_admin(),
            work_area=[0, 0, 0, 0],
        )

    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    visible = bool(win32gui.IsWindowVisible(hwnd))
    minimized = bool(win32gui.IsIconic(hwnd))
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    _, _, cw, ch = win32gui.GetClientRect(hwnd)
    work = _get_work_area(hwnd)
    ratio = (max(cw, ch) / min(cw, ch)) if cw > 0 and ch > 0 else 0.0
    compatible = cw > 0 and ch > 0 and abs(ratio - TARGET_ASPECT_RATIO) <= ASPECT_TOLERANCE

    return WindowInfo(
        found=True,
        title=win32gui.GetWindowText(hwnd) or title,
        hwnd=hwnd,
        pid=int(pid),
        visible=visible,
        minimized=minimized,
        client_width=int(cw),
        client_height=int(ch),
        window_rect=[int(left), int(top), int(right), int(bottom)],
        aspect_ratio=round(ratio, 4),
        is_9_16_compatible=compatible,
        is_admin=is_admin(),
        work_area=[work[0], work[1], work[2], work[3]],
    )


def normalize_window(
    title: str = 'gakumas',
    *,
    client_width: int | None = None,
    client_height: int | None = None,
    x: int | None = None,
    y: int | None = None,
    restore_if_minimized: bool = True,
) -> WindowInfo:
    if sys.platform != 'win32':
        return inspect_window(title)

    import win32con
    import win32gui

    info = inspect_window(title)
    if not info['found']:
        raise RuntimeError(f"Window '{title}' not found.")

    hwnd = info['hwnd']
    if info['minimized'] and restore_if_minimized:
        win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)

    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    _, _, cw, ch = win32gui.GetClientRect(hwnd)
    border_w = max(0, (right - left) - cw)
    border_h = max(0, (bottom - top) - ch)

    work_left, work_top, work_right, work_bottom = _get_work_area(hwnd)
    avail_w = max(360, work_right - work_left - border_w - 8)
    avail_h = max(640, work_bottom - work_top - border_h - 8)

    if client_width is not None and client_height is not None:
        target_cw, target_ch = int(client_width), int(client_height)
    elif client_width is not None:
        target_cw = int(client_width)
        target_ch = int(round(target_cw * TARGET_ASPECT_RATIO))
    elif client_height is not None:
        target_ch = int(client_height)
        target_cw = int(round(target_ch / TARGET_ASPECT_RATIO))
    else:
        if avail_h >= LOGIC_HEIGHT and avail_w >= LOGIC_WIDTH:
            target_cw, target_ch = LOGIC_WIDTH, LOGIC_HEIGHT
        else:
            scale = min(avail_w / LOGIC_WIDTH, avail_h / LOGIC_HEIGHT)
            target_cw = max(360, int(LOGIC_WIDTH * scale) // 2 * 2)
            target_ch = int(round(target_cw * TARGET_ASPECT_RATIO))

    outer_w = target_cw + border_w
    outer_h = target_ch + border_h
    target_x = work_left if x is None else int(x)
    target_y = work_top if y is None else int(y)

    flags = win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE
    if x is None and y is None:
        target_x = max(work_left, min(left, work_right - outer_w))
        target_y = max(work_top, min(top, work_bottom - outer_h))

    win32gui.SetWindowPos(hwnd, 0, target_x, target_y, outer_w, outer_h, flags)
    return inspect_window(title)
