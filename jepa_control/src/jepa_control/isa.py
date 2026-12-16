"""Layered Discrete Action ISA for Computer-Use JEPA (HID -> OS/AX -> Compiled/Kernel).

Every computer action is represented as a discrete instruction:
    Instruction(opcode, x_bin, y_bin)

Layers:
  - Layer 0 (HID):      NOOP, CLICK, DOUBLE_CLICK, RIGHT_CLICK, SCROLL_UP, SCROLL_DOWN, KEY_SHORTCUT
  - Layer 1 (OS/AX):    FOCUS_APP, INVOKE_AX
  - Layer 2 (Compiled): EXEC_OP  (extensible hook for compiled/shell/kernel primitives)
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum


GRID_BINS = 16  # 16x16 discrete spatial grid for fast v0 PoC (scales cleanly to 32/64)


class ActionLayer(IntEnum):
    HID = 0
    OS_AX = 1
    COMPILED = 2


class Opcode(IntEnum):
    NOOP = 0
    CLICK = 1
    DOUBLE_CLICK = 2
    RIGHT_CLICK = 3
    SCROLL_UP = 4
    SCROLL_DOWN = 5
    KEY_SHORTCUT = 6
    FOCUS_APP = 7
    INVOKE_AX = 8
    EXEC_OP = 9


NUM_OPCODES = len(Opcode)

OPCODE_LAYER: dict[Opcode, ActionLayer] = {
    Opcode.NOOP: ActionLayer.HID,
    Opcode.CLICK: ActionLayer.HID,
    Opcode.DOUBLE_CLICK: ActionLayer.HID,
    Opcode.RIGHT_CLICK: ActionLayer.HID,
    Opcode.SCROLL_UP: ActionLayer.HID,
    Opcode.SCROLL_DOWN: ActionLayer.HID,
    Opcode.KEY_SHORTCUT: ActionLayer.HID,
    Opcode.FOCUS_APP: ActionLayer.OS_AX,
    Opcode.INVOKE_AX: ActionLayer.OS_AX,
    Opcode.EXEC_OP: ActionLayer.COMPILED,
}

SPATIAL_OPCODES: set[Opcode] = {
    Opcode.CLICK,
    Opcode.DOUBLE_CLICK,
    Opcode.RIGHT_CLICK,
}


@dataclass(frozen=True)
class Instruction:
    opcode: Opcode
    x_bin: int = 0  # 0..GRID_BINS-1 (for spatial ops, or app_id/shortcut_id for non-spatial ops)
    y_bin: int = 0  # 0..GRID_BINS-1

    @property
    def layer(self) -> ActionLayer:
        return OPCODE_LAYER[self.opcode]

    def to_tuple(self) -> tuple[int, int, int]:
        return (
            int(self.opcode),
            max(0, min(GRID_BINS - 1, int(self.x_bin))),
            max(0, min(GRID_BINS - 1, int(self.y_bin))),
        )

    @classmethod
    def from_tuple(cls, t: tuple[int, int, int]) -> "Instruction":
        return cls(
            opcode=Opcode(int(t[0])),
            x_bin=max(0, min(GRID_BINS - 1, int(t[1]))),
            y_bin=max(0, min(GRID_BINS - 1, int(t[2]))),
        )

    def norm_coords(self) -> tuple[float, float]:
        """Convert discrete (x_bin, y_bin) center to normalized 0..1000 screen coordinates."""
        cx = ((self.x_bin + 0.5) / GRID_BINS) * 1000.0
        cy = ((self.y_bin + 0.5) / GRID_BINS) * 1000.0
        return cx, cy

    @staticmethod
    def quantize_norm(x_norm: float, y_norm: float) -> tuple[int, int]:
        """Quantize normalized 0..1000 coordinates into discrete 0..GRID_BINS-1 bins."""
        xb = int(max(0.0, min(999.999, float(x_norm))) / 1000.0 * GRID_BINS)
        yb = int(max(0.0, min(999.999, float(y_norm))) / 1000.0 * GRID_BINS)
        return xb, yb

    def pretty(self) -> str:
        if self.opcode in SPATIAL_OPCODES:
            return f"{self.opcode.name}(x={self.x_bin}, y={self.y_bin})"
        if self.opcode in (Opcode.KEY_SHORTCUT, Opcode.FOCUS_APP, Opcode.INVOKE_AX, Opcode.EXEC_OP):
            return f"{self.opcode.name}(id={self.x_bin})"
        return self.opcode.name
