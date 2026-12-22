"""Windows 平台辅助工具：防休眠、声音报警、浏览器检测。"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from pathlib import Path
from typing import Optional

try:
    import winsound
except ImportError:
    winsound = None  # type: ignore[assignment]


# Windows SetThreadExecutionState 常量
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002


class AntiSleepManager:
    """挂机期间阻止 Windows 系统自动休眠，停止后恢复默认电源策略。"""

    def __init__(self) -> None:
        self._active = False

    def enable(self, keep_display_on: bool = False) -> bool:
        if sys.platform != "win32":
            return False
        flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED
        if keep_display_on:
            flags |= ES_DISPLAY_REQUIRED
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(flags)
            self._active = True
            return True
        except Exception:
            return False

    def disable(self) -> None:
        if sys.platform != "win32" or not self._active:
            return
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
        except Exception:
            pass
        finally:
            self._active = False


class SoundNotifier:
    """非阻塞 Windows 声音报警工具。"""

    @staticmethod
    def _play_sequence(notes: list[tuple[int, int]]) -> None:
        if winsound is None:
            return
        for freq, duration_ms in notes:
            try:
                if freq <= 0:
                    time.sleep(duration_ms / 1000.0)
                else:
                    winsound.Beep(freq, duration_ms)
            except Exception:
                try:
                    winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
                except Exception:
                    pass
                break

    @classmethod
    def play_success(cls) -> None:
        """抢课成功 / 发现余量：欢快的三连升调报警。"""
        notes = [
            (880, 160),
            (1109, 160),
            (1318, 220),
            (0, 120),
            (880, 160),
            (1109, 160),
            (1760, 400),
        ]
        threading.Thread(target=cls._play_sequence, args=(notes,), daemon=True).start()

    @classmethod
    def play_warning(cls) -> None:
        """登录失效 / 需要人工干预：急促警示音。"""
        notes = [
            (600, 220),
            (0, 80),
            (450, 260),
            (0, 80),
            (600, 220),
            (0, 80),
            (450, 320),
        ]
        threading.Thread(target=cls._play_sequence, args=(notes,), daemon=True).start()

    @classmethod
    def play_capture(cls) -> None:
        """接口捕获成功：清脆短提示音。"""
        notes = [(1046, 110), (1318, 130)]
        threading.Thread(target=cls._play_sequence, args=(notes,), daemon=True).start()


def find_browser_executable(browser: str = "chrome") -> Optional[str]:
    """查找本机已安装的 Chrome 或 Edge 可执行文件路径。"""
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    candidates = {
        "chrome": [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            str(Path(local_app_data) / r"Google\Chrome\Application\chrome.exe"),
        ],
        "msedge": [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            str(Path(local_app_data) / r"Microsoft\Edge\Application\msedge.exe"),
        ],
    }
    for path in candidates.get(browser, []):
        if path and Path(path).is_file():
            return path
    return None
