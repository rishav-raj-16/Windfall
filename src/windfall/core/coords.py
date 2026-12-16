"""Bidirectional coordinate mapping between downscaled vision frames and physical displays."""

from __future__ import annotations

from dataclasses import dataclass

from .commands import ActionCommand
from .types import Frame

_SINGLE_POINT_VERBS: frozenset[str] = frozenset({"move", "click", "double", "scroll", "point"})


@dataclass(frozen=True)
class CoordinateTransform:
    """Maps coordinates between an encoded vision Frame and physical Win32 virtual screen."""

    frame_width: int
    frame_height: int
    display_x: int = 0
    display_y: int = 0
    source_width: int = 0
    source_height: int = 0

    def __post_init__(self) -> None:
        fw = max(1, int(self.frame_width))
        fh = max(1, int(self.frame_height))
        sw = max(1, int(self.source_width or fw))
        sh = max(1, int(self.source_height or fh))
        object.__setattr__(self, "frame_width", fw)
        object.__setattr__(self, "frame_height", fh)
        object.__setattr__(self, "source_width", sw)
        object.__setattr__(self, "source_height", sh)

    @classmethod
    def from_frame(cls, frame: Frame) -> CoordinateTransform:
        """Build a transform from ``Frame`` dimensions and its ``meta`` display bounds."""
        meta = frame.meta or {}
        return cls(
            frame_width=frame.width,
            frame_height=frame.height,
            display_x=int(meta.get("display_x", 0)),
            display_y=int(meta.get("display_y", 0)),
            source_width=int(meta.get("source_width", frame.width)),
            source_height=int(meta.get("source_height", frame.height)),
        )

    @property
    def is_identity(self) -> bool:
        return (
            self.display_x == 0
            and self.display_y == 0
            and self.frame_width == self.source_width
            and self.frame_height == self.source_height
        )

    def frame_to_screen(self, fx: int | float, fy: int | float) -> tuple[int, int]:
        """Convert model frame coordinates ``(fx, fy)`` into physical screen pixels."""
        scale_x = self.source_width / self.frame_width
        scale_y = self.source_height / self.frame_height
        raw_x = self.display_x + round(float(fx) * scale_x)
        raw_y = self.display_y + round(float(fy) * scale_y)
        sx = max(self.display_x, min(self.display_x + self.source_width - 1, int(raw_x)))
        sy = max(self.display_y, min(self.display_y + self.source_height - 1, int(raw_y)))
        return sx, sy

    def screen_to_frame(self, sx: int | float, sy: int | float) -> tuple[int, int]:
        """Convert physical virtual-screen pixels ``(sx, sy)`` into frame pixel coordinates."""
        rel_x = float(sx) - self.display_x
        rel_y = float(sy) - self.display_y
        fx = round(rel_x * self.frame_width / self.source_width)
        fy = round(rel_y * self.frame_height / self.source_height)
        return (
            max(0, min(self.frame_width - 1, int(fx))),
            max(0, min(self.frame_height - 1, int(fy))),
        )

    def rect_to_frame(self, sx: int, sy: int, sw: int, sh: int) -> tuple[int, int, int, int]:
        """Scale a physical screen rectangle ``(x, y, w, h)`` into vision frame pixels."""
        if self.is_identity:
            return (sx, sy, sw, sh)
        fx, fy = self.screen_to_frame(sx, sy)
        fw = max(1, round(sw * self.frame_width / self.source_width))
        fh = max(1, round(sh * self.frame_height / self.source_height))
        return (fx, fy, int(fw), int(fh))

    def scale_command_to_screen(self, cmd: ActionCommand) -> ActionCommand:
        """Return a copy of ``cmd`` with vision-frame coordinates mapped to physical screen space."""
        if self.is_identity:
            return cmd
        if cmd.verb in _SINGLE_POINT_VERBS:
            fx, fy = int(cmd.args["x"]), int(cmd.args["y"])
            sx, sy = self.frame_to_screen(fx, fy)
            new_args = {**cmd.args, "x": sx, "y": sy, "frame_coords": (fx, fy)}
            return ActionCommand(cmd.verb, new_args, cmd.raw)
        if cmd.verb == "drag":
            fx1, fy1 = int(cmd.args["x1"]), int(cmd.args["y1"])
            fx2, fy2 = int(cmd.args["x2"]), int(cmd.args["y2"])
            sx1, sy1 = self.frame_to_screen(fx1, fy1)
            sx2, sy2 = self.frame_to_screen(fx2, fy2)
            new_args = {
                **cmd.args,
                "x1": sx1,
                "y1": sy1,
                "x2": sx2,
                "y2": sy2,
                "frame_coords": (fx1, fy1, fx2, fy2),
            }
            return ActionCommand(cmd.verb, new_args, cmd.raw)
        return cmd
