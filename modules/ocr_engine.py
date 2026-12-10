"""OCR 识别模块。

职责：
- 输入一张背包截图（BGR numpy 数组）。
- 预处理（裁剪 ROI、灰度/二值化等）。
- 使用 RapidOCR 识别材料名称与数量。
- 输出 {"材料名称": 数量_int, ...} 字典。

RapidOCR 采用惰性初始化，首次识别时才加载模型，
避免骨架阶段拖慢启动。
"""

from typing import Any, Dict

# 背包列表的感兴趣区域（ROI），先给占位值，阶段2/5 用真实截图校准
ROI_X = 0
ROI_Y = 0
ROI_W = 0
ROI_H = 0


class OCREngine:
    """材料数量 OCR 识别器。

    负责将背包截图转为 {名称: 数量} 字典。
    """

    def __init__(self) -> None:
        """初始化 OCR 引擎（惰性加载 RapidOCR 模型）。"""
        self._engine: Any = None

    def _ensure_engine(self) -> None:
        """按需加载 RapidOCR 实例（延迟 import rapidocr）。"""
        # TODO(阶段2): from rapidocr import RapidOCR; self._engine = RapidOCR()
        raise NotImplementedError("阶段2 实现")

    def preprocess(self, image: Any) -> Any:
        """对截图做预处理，返回送入 OCR 的 ROI 图。

        Args:
            image: 原始 BGR numpy 数组。

        Returns:
            预处理后的图像（BGR 或灰度），供 OCR 使用。
        """
        # TODO(阶段2): cv2 裁剪 ROI + 灰度 + 二值化
        raise NotImplementedError("阶段2 实现")

    def recognize(self, image: Any) -> Dict[str, int]:
        """识别背包截图中的材料数量。

        Args:
            image: BGR numpy 数组（原图）。

        Returns:
            {"材料名称": 数量} 字典。识别失败的条目会被跳过。
        """
        # TODO(阶段2): preprocess -> RapidOCR -> 解析文本
        raise NotImplementedError("阶段2 实现")