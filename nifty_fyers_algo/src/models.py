from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional


Direction = Literal["CE", "PE", "NONE"]
Mode = Literal["PAPER", "LIVE"]


@dataclass
class Signal:
    direction: Direction = "NONE"
    strength: float = 0.0
    score: float = 0.0
    strategy_name: Optional[str] = None
    reason: List[str] = field(default_factory=list)
    timestamp: Optional[str] = None
    spot: Optional[float] = None
    selected_symbol: Optional[str] = None

    @property
    def is_trade(self) -> bool:
        return self.direction in ("CE", "PE")

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Position:
    symbol: str
    direction: Literal["CE", "PE"]
    qty: int
    entry_price: float
    stop_loss: float
    target: float
    opened_at: str
    mode: Mode = "PAPER"
    order_id: str = ""
    status: str = "OPEN"
    target_hit: bool = False
    highest_ltp: float = 0.0
    last_ltp: float = 0.0
    realized_pnl: float = 0.0
    strategy_name: str = ""
    signal_score: float = 0.0
    notes: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Position":
        return cls(**data)


@dataclass
class OrderResult:
    ok: bool
    order_id: str = ""
    message: str = ""
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class CycleResult:
    status: str
    message: str
    signal: Signal = field(default_factory=Signal)
    position: Optional[Position] = None
    order: Optional[OrderResult] = None
    diagnostics: Dict[str, Any] = field(default_factory=dict)
