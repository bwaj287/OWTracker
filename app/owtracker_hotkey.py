from __future__ import annotations

import argparse
import ctypes
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

import psutil
from PIL import ImageGrab
import win32gui
import win32process
from ctypes import wintypes

from process_screenshot import process_and_store_screenshot


USER32 = ctypes.windll.user32

WM_HOTKEY = 0x0312
PM_REMOVE = 0x0001
VK_EQUALS = 0xBB
HOTKEY_ID = 1
MOD_NOREPEAT = 0x4000
MONITOR_DEFAULTTONEAREST = 0x00000002

OVERWATCH_PROCESS_TOKENS = ("overwatch",)
OVERWATCH_TITLE_TOKENS = ("overwatch", "overwatch 2", "守望先锋")

BASE_DIR = Path(__file__).resolve().parents[1]
SCREENSHOTS_DIR = BASE_DIR / "screenshots"


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
    ]


@dataclass(frozen=True)
class ForegroundWindow:
    hwnd: int
    pid: int
    process_name: str
    title: str


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Listen for = and capture the Overwatch screen when it is in the foreground."
    )
    parser.add_argument(
        "--probe",
        action="store_true",
        help="Print the current foreground window info and exit.",
    )
    parser.add_argument(
        "--capture-foreground",
        action="store_true",
        help="Capture the monitor of the current foreground window once and exit.",
    )
    return parser


def get_foreground_window() -> Optional[ForegroundWindow]:
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd:
        return None

    title = win32gui.GetWindowText(hwnd).strip()
    _, pid = win32process.GetWindowThreadProcessId(hwnd)

    process_name = ""
    if pid:
        try:
            process_name = psutil.Process(pid).name()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            process_name = ""

    return ForegroundWindow(
        hwnd=hwnd,
        pid=pid,
        process_name=process_name,
        title=title,
    )


def looks_like_overwatch(window: Optional[ForegroundWindow]) -> bool:
    if window is None:
        return False

    process_name = window.process_name.lower()
    title = window.title.lower()

    if any(token in process_name for token in OVERWATCH_PROCESS_TOKENS):
        return True

    if any(token in title for token in OVERWATCH_TITLE_TOKENS):
        return True

    return False


def format_window(window: Optional[ForegroundWindow]) -> str:
    if window is None:
        return "No active window"

    return (
        f"hwnd={window.hwnd} "
        f"pid={window.pid} "
        f"process={window.process_name or '<unknown>'} "
        f"title={window.title or '<no title>'}"
    )


def monitor_bbox_for_window(hwnd: int) -> tuple[int, int, int, int]:
    monitor_handle = USER32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    if not monitor_handle:
        raise RuntimeError("Could not resolve monitor for the active window.")

    monitor_info = MONITORINFO()
    monitor_info.cbSize = ctypes.sizeof(MONITORINFO)

    if not USER32.GetMonitorInfoW(monitor_handle, ctypes.byref(monitor_info)):
        raise ctypes.WinError()

    rect = monitor_info.rcMonitor
    return rect.left, rect.top, rect.right, rect.bottom


def save_monitor_capture(hwnd: int) -> Path:
    bbox = monitor_bbox_for_window(hwnd)
    SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)

    image = ImageGrab.grab(bbox=bbox, all_screens=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    output_path = SCREENSHOTS_DIR / f"ow_{timestamp}.png"
    image.save(output_path)
    return output_path


def capture_foreground_once(require_overwatch: bool) -> int:
    window = get_foreground_window()
    print(format_window(window))

    if window is None:
        print("No foreground window found.")
        return 1

    if require_overwatch and not looks_like_overwatch(window):
        print("Foreground window is not Overwatch, so no screenshot was taken.")
        return 1

    output_path = save_monitor_capture(window.hwnd)
    print(f"Saved screenshot: {output_path}")

    if require_overwatch:
        result = process_and_store_screenshot(output_path)
        if result.stored:
            print(
                f"Stored match #{result.match_id}: "
                f"{result.game_mode} confidence={result.mode_confidence:.3f}"
            )
        else:
            print(result.ocr_message)

    return 0


def register_hotkey() -> None:
    if not USER32.RegisterHotKey(None, HOTKEY_ID, MOD_NOREPEAT, VK_EQUALS):
        raise RuntimeError(
            "Could not register the = hotkey. Another app may already be using it."
        )


def unregister_hotkey() -> None:
    USER32.UnregisterHotKey(None, HOTKEY_ID)


def run_listener() -> int:
    register_hotkey()
    print("OWTracker screenshot listener is running.")
    print("Hotkey: =")
    print("Behavior: capture only when Overwatch is the foreground window.")
    print(f"Save folder: {SCREENSHOTS_DIR}")
    print("Press Ctrl+C to stop.")

    msg = wintypes.MSG()

    try:
        while True:
            while USER32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                    window = get_foreground_window()

                    if not looks_like_overwatch(window):
                        print(f"Ignored =. Active window: {format_window(window)}")
                        continue

                    try:
                        output_path = save_monitor_capture(window.hwnd)
                        result = process_and_store_screenshot(output_path)
                        print(
                            f"Saved screenshot: {output_path} | "
                            f"stored match #{result.match_id} | "
                            f"mode={result.game_mode} confidence={result.mode_confidence:.3f}"
                        )
                    except Exception as exc:
                        print(f"Capture failed: {exc}")

            time.sleep(0.05)
    except KeyboardInterrupt:
        print("Stopping listener.")
        return 0
    finally:
        unregister_hotkey()


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if args.probe:
        print(format_window(get_foreground_window()))
        return 0

    if args.capture_foreground:
        return capture_foreground_once(require_overwatch=False)

    return run_listener()


if __name__ == "__main__":
    raise SystemExit(main())
