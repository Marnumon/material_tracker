"""数据模型包：任务、采集、观察、识别、快照与比较结果。"""

from .schema import (  # noqa: F401
    SCHEMA_VERSION,
    CaptureRound,
    CardObservation,
    ComparisonResult,
    Difference,
    IdentityResult,
    InventorySnapshot,
    MaterialTotal,
    QuantityResult,
    Screenshot,
    Task,
    envelope,
)
