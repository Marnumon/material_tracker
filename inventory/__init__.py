"""库存包：跨截图关联与库存快照构建。

只消费识别层（身份/数量）的结果，不做任何图像识别；
所有失败/冲突都保留状态与原因，不猜测材料或数量。
"""

from .association import (  # noqa: F401
    CellObservation,
    FrameCells,
    FrameLayout,
    LinkedStack,
    associate,
    estimate_row_offset,
)
from .snapshot import build_snapshot  # noqa: F401
from .pipeline import RoundAnalysis, analyze_round  # noqa: F401
from . import manifest, task  # noqa: F401
