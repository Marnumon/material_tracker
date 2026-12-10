"""截图模块。

职责：
- 注册全局热键（pynput），触发截图。
- 使用 Windows Graphics Capture（wgc-python）捕获游戏窗口。
- 返回 BGR 格式的 numpy 数组，并支持保存到本地。

第三方依赖采用延迟 import，避免骨架阶段未安装依赖时
导致 main.py 无法 import。
"""

from typing import Any, Callable, Optional

# 游戏窗口匹配参数（阶段1 按实际情况调整）
WINDOW_TITLE_KEYWORD = "洛克王国"
WINDOW_CLASS_NAME = ""


class GameCapture:
    """游戏窗口截图器。

    封装 wgc-python 的 WindowCapture，负责：
    - 按窗口标题/类名匹配游戏窗口
    - 捕获单帧图像并返回 BGR numpy 数组
    - 保存截图到本地文件

    使用示例（阶段1）：
        capturer = GameCapture()
        frame = capturer.capture_one()          # 返回 BGR ndarray 或 None
        capturer.save(frame, "data/latest_screenshot.png")
    """

    def __init__(
        self,
        title_keyword: str = WINDOW_TITLE_KEYWORD,
        class_name: str = WINDOW_CLASS_NAME,
    ) -> None:
        """初始化截图器。

        Args:
            title_keyword: 窗口标题包含的关键字，用于定位游戏窗口。
            class_name: 窗口类名，留空则只用标题匹配。
        """
        self.title_keyword = title_keyword
        self.class_name = class_name
        self._capture: Any = None  # 延迟创建底层 WindowCapture 实例

    def _ensure_capture(self) -> None:
        """按需创建底层 WindowCapture 实例（延迟 import wgc_python）。"""
        # TODO(阶段1): from wgc_python import WindowCapture
        raise NotImplementedError("阶段1 实现")

    def capture_one(self) -> Optional[Any]:
        """捕获一帧画面。

        Returns:
            BGR 格式的 numpy 数组；失败（窗口未找到 / 帧为空）时返回 None。
        """
        # TODO(阶段1): 调用 self._ensure_capture() 后取一帧并转 BGR
        raise NotImplementedError("阶段1 实现")

    @staticmethod
    def save(frame: Any, path: str) -> bool:
        """把截图保存为图片文件。

        Args:
            frame: BGR numpy 数组。
            path: 目标文件路径（如 data/latest_screenshot.png）。

        Returns:
            保存成功返回 True，失败返回 False。
        """
        # TODO(阶段1): 使用 cv2.imwrite 保存
        raise NotImplementedError("阶段1 实现")


def start_hotkey_listener(
    on_before: Callable[[], None],
    on_after: Callable[[], None],
) -> Any:
    """注册全局热键并启动监听线程。

    Args:
        on_before: “记录采集前”回调（绑定 Ctrl+Alt+B）。
        on_after:  “记录采集后”回调（绑定 Ctrl+Alt+A）。

    Returns:
        监听器对象，调用方退出时需执行 listener.stop()。

    Notes:
        回调运行在 pynput 后台线程中。若回调内部要更新 Tkinter 界面，
        必须通过 root.after(0, ...) 切回主线程，否则会触发
        “main thread is not in main loop” 错误。
    """
    # TODO(阶段1): 用 pynput.keyboard.GlobalHotKeys 实现
    raise NotImplementedError("阶段1 实现")