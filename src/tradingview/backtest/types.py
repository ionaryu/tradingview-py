from __future__ import annotations

from typing import Any, Callable, Literal, Sequence

from .._types import AttrDict

Bar = AttrDict
Direction = Literal["long", "short"]
Signal = AttrDict
SignalFunction = Callable[[Sequence[Bar]], Sequence[Signal]]
Entry = AttrDict
Segment = AttrDict
Costs = AttrDict
ExitContext = AttrDict
ExitModel = AttrDict
ExitReason = Literal[
    "stop",
    "trailing_stop",
    "stop_gap",
    "target",
    "target_gap",
    "stop_and_target_same_bar",
    "segment_end",
]
Trade = AttrDict
Metrics = AttrDict
Baseline = AttrDict
