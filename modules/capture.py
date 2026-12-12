"""截图模块。

职责：
- 用 wgc_python 的 WindowCapture 捕获游戏窗口。
- 用 pynput 注册全局热键，触发截图。
- 提供“手动多截图会话”，供用户边滚背包边截图。

第三方依赖采用延迟 import，保持骨架阶段“import 不崩溃”的特性。
"""

import ctypes
import os
import re
import threading
from typing import Any, Callable, Optional

import numpy as np

# 游戏窗口匹配参数（阶段1 按实际情况调整）
WINDOW_TITLE_KEYWORD = "洛克王国"
WINDOW_CLASS_NAME = ""

# 截图保存路径（相对项目根目录）
SCREENSHOT_PATH = os.path.join("data", "latest_screenshot.png")

# 手动多截图帧目录
FRAMES_DIR = os.path.join("data", "frames")

# ---- 以下为“自动滚动截图”遗留常量，保留供 capture_scrolling 使用，
# ---- 但自动滚动方案已因游戏反作弊拦截模拟输入而废弃，当前不注册热键。
SCROLL_CENTER_X = 960
SCROLL_CENTER_Y = 540
WHEEL_DELTA = 120
MOUSEEVENTF_WHEEL = 0x0800
SCROLL_WAIT_SECONDS = 0.6
SIMILAR_THRESHOLD = 2.0
MAX_SCROLL_FRAMES = 30


class GameCapture:
    """游戏窗口截图器（单帧）。

    封装 wgc_python 的 WindowCapture，负责：
    - 按窗口标题/类名匹配游戏窗口
    - 捕获单帧图像并返回 BGR numpy 数组
    - 保存截图到本地文件
    """

    def __init__(
        self,
        title_keyword: str = WINDOW_TITLE_KEYWORD,
        class_name: str = WINDOW_CLASS_NAME,
    ) -> None:
        self.title_keyword = title_keyword
        self.class_name = class_name
        self._capture: Any = None
        self._lock = threading.Lock()

    def _ensure_capture(self) -> None:
        """按需创建底层 WindowCapture 实例（延迟 import wgc_python）。"""
        if self._capture is not None:
            return
        from wgc_python import WindowCapture, enumerate_windows

        matched_title = None
        matched_class = None
        for title, cls in enumerate_windows():
            if self.title_keyword in title:
                matched_title = title
                matched_class = cls
                break

        if matched_title is None:
            raise RuntimeError(
                f"未找到标题包含“{self.title_keyword}”的窗口，"
                f"请确认游戏已启动。可用窗口列表：{[t for t, _ in enumerate_windows()]}"
            )

        self._capture = WindowCapture(matched_title, matched_class or "")
        print(f"[capture] 已绑定窗口：{matched_title} ({matched_class})")

    def capture_one(self) -> Optional[np.ndarray]:
        """捕获一帧画面，返回 BGR numpy 数组；失败返回 None。"""
        try:
            with self._lock:
                self._ensure_capture()
                frame_bgra = self._capture.capture_one()
            if frame_bgra is None:
                print("[capture] 截图失败：capture_one() 返回 None")
                return None
            import cv2

            return cv2.cvtColor(frame_bgra, cv2.COLOR_BGRA2BGR)
        except Exception as exc:
            print(f"[capture] 截图异常：{exc}")
            return None

    @staticmethod
    def save(frame: np.ndarray, path: str = SCREENSHOT_PATH) -> bool:
        """把截图保存为图片文件，成功返回 True。"""
        try:
            import cv2

            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            ok = cv2.imwrite(path, frame)
            if not ok:
                print(f"[capture] 保存失败：{path}")
            return ok
        except Exception as exc:
            print(f"[capture] 保存异常：{exc}")
            return False

    def close(self) -> None:
        """释放底层捕获会话。"""
        if self._capture is not None:
            try:
                self._capture.close()
            except Exception:
                pass
            self._capture = None

    # ---- 以下方法已废弃（自动滚动方案被反作弊拦截），保留代码不再注册热键 ----
    def capture_scrolling(self, max_frames: int = MAX_SCROLL_FRAMES) -> list[str]:
        """【已废弃】自动滚动背包并连续截图。"""
        raise NotImplementedError("自动滚动方案已废弃，请使用 ManualCaptureSession")


class ManualCaptureSession:
    """手动多截图会话。

    用户手动滚动背包，每滚一段按一次热键截一张；
    程序按 frame_001.png、frame_002.png ... 递增命名保存到目标目录。

    重要：start() 绝不删除或覆盖任何已有截图。原始截图是识别与复核的唯一
    证据，一次会话只追加新帧，编号从目录中已有的最大编号继续。

    生命周期：
        start(dir=...)    选择目标目录、探测起始编号、开启会话（不删任何文件）
        capture_once()    截一张，成功返回路径
        finish()          结束会话，返回本次所有路径
    """

    def __init__(self, capturer: Optional[GameCapture] = None) -> None:
        self._capturer = capturer or GameCapture()
        self._lock = threading.Lock()
        self._paths: list[str] = []
        self._counter = 0
        self._active = False
        self._dir = FRAMES_DIR

    @staticmethod
    def _next_frame_number(directory: str) -> int:
        """返回目录中 frame_NNN.png 的最大编号；没有帧时返回 0。"""
        highest = 0
        for name in os.listdir(directory):
            match = re.fullmatch(r"frame_(\d+)\.png", name)
            if match:
                highest = max(highest, int(match.group(1)))
        return highest

    def start(self, directory: str = FRAMES_DIR) -> None:
        """开启新会话，不删除任何旧帧。

        Args:
            directory: 本轮截图保存目录。默认沿用 data/frames/；BEFORE 与
                AFTER 应各自传入独立目录（如 data/frames/before、
                data/frames/after），避免两轮帧混在同一目录。
        """
        with self._lock:
            os.makedirs(directory, exist_ok=True)
            self._dir = directory
            self._counter = self._next_frame_number(directory)
            self._paths = []
            self._active = True

    def capture_once(self) -> Optional[str]:
        """截一张并保存为递增命名的帧，成功返回路径，失败返回 None。"""
        with self._lock:
            if not self._active:
                print("[manual] 会话未开始，请先调用 start()")
                return None
            frame = self._capturer.capture_one()
            if frame is None:
                print("[manual] 截图失败，本次跳过")
                return None
            self._counter += 1
            path = os.path.join(self._dir, f"frame_{self._counter:03d}.png")
            if not self._capturer.save(frame, path):
                self._counter -= 1  # 保存失败则回滚，保持文件名连续
                return None
            self._paths.append(path)
            return path

    def finish(self) -> list[str]:
        """结束会话并返回本次所有帧路径（按顺序）。"""
        with self._lock:
            self._active = False
            return list(self._paths)

    def get_count(self) -> int:
        """当前已截取张数。"""
        with self._lock:
            return len(self._paths)


def start_manual_capture_hotkey(
    session: Optional[ManualCaptureSession] = None,
    directory: str = FRAMES_DIR,
    on_finish: Optional[Callable[[ManualCaptureSession], None]] = None,
    restart_on_finish: bool = True,
) -> tuple[Any, ManualCaptureSession]:
    """注册手动多截图热键。

    - Ctrl+Alt+S：截一张
    - Ctrl+Alt+Enter：结束本次会话，打印总数，调用 on_finish 回调；
      默认继续递增编号开启新一轮（restart_on_finish=True）。

    不会删除任何已有截图。BEFORE / AFTER 应通过不同的 directory 分别采集。

    Args:
        session: 可选的会话对象，便于注入假采集器做测试。
        directory: 本轮截图保存目录。
        on_finish: 结束本轮时回调（如写 manifest），在会话 finish 后调用。
        restart_on_finish: 结束后是否立即开启新一轮；分轮 CLI 应设为 False。

    Returns:
        (listener, session) 元组，调用方退出时需执行 listener.stop()。
    """
    from pynput import keyboard

    session = session or ManualCaptureSession()
    session.start(directory)  # 程序启动即开启第一轮会话

    def _on_screenshot() -> None:
        path = session.capture_once()
        if path:
            print(f"[manual] 第 {session.get_count()} 张已保存：{path}")

    def _on_finish() -> None:
        paths = session.finish()
        print(f"[manual] 本次共截取 {len(paths)} 张，保存在 {directory}/")
        if on_finish is not None:
            on_finish(session)
        if restart_on_finish:
            session.start(directory)
            print("[manual] 已开启新一轮（编号继续递增，不删除旧帧），可继续 Ctrl+Alt+S 截图")

    hotkeys = {
        "<ctrl>+<alt>+s": _on_screenshot,
        "<ctrl>+<alt>+<enter>": _on_finish,
    }
    listener = keyboard.GlobalHotKeys(hotkeys)
    listener.start()
    print("[manual] 热键已启动：Ctrl+Alt+S 截一张，Ctrl+Alt+Enter 结束本次")
    return listener, session