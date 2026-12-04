from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class Check:
    name: str
    passed: bool
    detail: str
    weight: float = 1.0


@dataclass
class TradingSignal:
    direction: str
    entry: float
    stop_loss: float
    take_profit: float
    rr_ratio: float
    win_probability: float
    checks: List[Check] = field(default_factory=list)
    confluence: int = 0
    total_checks: int = 4
    skip_reason: str = ""
    timeframe: str = "H1+5M"
    strategy_name: str = ""
    candle_ts: str = ""
    signal_num: Optional[int] = None
    symbol: str = "NAS100"
    decimals: int = 1
