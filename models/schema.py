"""阶段 0 数据模型草案。

仅定义数据结构与 JSON 封装，不含任何识别算法。
设计约束：
- 身份识别与数量识别分离，各自保留原始文本、置信度、状态和失败原因。
- 跨截图关联状态独立于识别状态，置信度不足时保持 needs_review，不强行合并。
- 快照记录材料总量、堆叠格数量与完整性状态。
- 所有落盘结构带 schema_version。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional

SCHEMA_VERSION = "0.1.0"

# 通用状态值：pending / ok / failed / needs_review / not_material
STATUS_PENDING = "pending"
STATUS_OK = "ok"
STATUS_FAILED = "failed"
STATUS_NEEDS_REVIEW = "needs_review"
# 模板库已覆盖全部采集物；匹配不上模板的是非采集物，不进入统计、不算失败。
STATUS_NOT_MATERIAL = "not_material"

# 无法比较材料的醒目级别：供展示层决定标注强度。
# high=大数量且在 AFTER 消失（最易被误读为材料丢失）；medium=仅 AFTER 出现；
# low=数量极小，误判影响可忽略。
SEVERITY_HIGH = "high"
SEVERITY_MEDIUM = "medium"
SEVERITY_LOW = "low"


@dataclass
class IdentityResult:
    """材料身份识别结果。OCR 原始文本只作证据，不直接决定 material_id。"""

    material_id: Optional[str] = None
    raw_text: str = ""
    confidence: float = 0.0
    status: str = STATUS_PENDING
    failure_reason: str = ""


@dataclass
class QuantityResult:
    """数量识别结果，与身份识别相互独立。"""

    quantity: Optional[int] = None
    raw_text: str = ""
    confidence: float = 0.0
    status: str = STATUS_PENDING
    failure_reason: str = ""


@dataclass
class CardObservation:
    """单张截图中的一次材料卡片观察。"""

    observation_id: str
    screenshot_path: str
    phase: str  # before / after
    bbox: tuple[int, int, int, int]  # 截图内坐标 (x1, y1, x2, y2)
    identity: IdentityResult = field(default_factory=IdentityResult)
    quantity: QuantityResult = field(default_factory=QuantityResult)
    card_image_path: str = ""
    stack_id: Optional[str] = None  # 跨截图关联后的堆叠格标识
    link_confidence: float = 0.0
    link_status: str = STATUS_PENDING
    status: str = STATUS_PENDING
    failure_reason: str = ""


@dataclass
class Screenshot:
    """原始截图记录，路径不可被后续识别覆盖。"""

    path: str
    phase: str
    captured_at: str
    width: int = 0
    height: int = 0


@dataclass
class CaptureRound:
    """一次任务中的 BEFORE 或 AFTER 采集轮次。"""

    phase: str
    screenshots: list[Screenshot] = field(default_factory=list)
    status: str = STATUS_PENDING


@dataclass
class MaterialTotal:
    """某种材料的汇总：总量与构成它的堆叠格数量。"""

    material_id: str
    quantity: int
    stack_count: int


@dataclass
class InventorySnapshot:
    """一轮采集对应的库存快照。"""

    task_id: str
    phase: str
    materials: dict[str, MaterialTotal] = field(default_factory=dict)
    completeness: str = "incomplete"  # complete / incomplete / needs_review
    observation_ids: list[str] = field(default_factory=list)
    ignored_stack_count: int = 0  # 非采集物格数，不参与统计也不影响完整性
    failure_reason: str = ""
    # 已由完整帧证据自动消解的残缺观察说明；不影响完整性，但需可审计。
    resolution_notes: list[str] = field(default_factory=list)
    ignored_count: int = 0  # 已确认的非采集物格数（不进入统计，不影响完整性）
    # 用户显式声明此轮背包为空（截图区「背包为空」按钮），materials 为空但可信。
    # 与「有截图但漏检某材料」不同：声明空背包可把另一侧材料按 0 参与差值，
    # 漏检仍走 unmatched，不能当 0。仅当用户声明且该轮无截图时由 analyze 标记。
    empty_round: bool = False


@dataclass
class Difference:
    """单种材料的前后变化。

    status=needs_review 且 reason 非空时，表示这项变化幅度异常（疑似 OCR
    误读），数值仍保留但不建议直接采信，需人工复核。
    """

    material_id: str
    before: int
    after: int
    delta: int
    status: str = STATUS_OK
    reason: str = ""


@dataclass
class UnmatchedMaterial:
    """只在一轮快照中出现的材料，无法可靠比较。

    缺失侧快照若含待复核/不完整格子，材料的「消失」可能是识别退化而非真实
    归零，此时不能把缺失当成 0。保留两侧已知信息供人工复核。
    """

    material_id: str
    present_in: str  # before / after
    quantity: int
    reason: str
    severity: str = SEVERITY_LOW


@dataclass
class ComparisonResult:
    """前后库存比较结果，增加、减少、净变化分开呈现。"""

    task_id: str
    increased: list[Difference] = field(default_factory=list)
    decreased: list[Difference] = field(default_factory=list)
    net: list[Difference] = field(default_factory=list)
    unmatched: list[UnmatchedMaterial] = field(default_factory=list)
    completeness: str = "complete"  # complete / incomplete / needs_review
    failure_reason: str = ""


@dataclass
class Task:
    """一次统计任务，包含 BEFORE 与 AFTER 两轮。"""

    task_id: str
    created_at: str
    status: str = STATUS_PENDING
    before: Optional[CaptureRound] = None
    after: Optional[CaptureRound] = None


def envelope(kind: str, obj: Any) -> dict[str, Any]:
    """为落盘对象加 schema_version 与类型标记，不修改原对象。"""
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": kind,
        "payload": asdict(obj),
    }
