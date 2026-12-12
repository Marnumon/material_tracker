"""识别包：背包定位、卡片检测、材料身份识别与数量识别。"""

from .card_detector import (  # noqa: F401
    BackpackRegion,
    CardCandidate,
    detect_backpack_region,
    detect_cards,
    detect_grid_lines,
)
from .identity import IdentityRecognizer, load_templates  # noqa: F401
from .quantity import QuantityRecognizer, render_glyph_templates  # noqa: F401
