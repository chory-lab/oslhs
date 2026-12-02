"""One machine's configuration: where the gateway is, the head's frame and tool offsets, and the deck waypoints.

Everything that differs between Festo machines lives in a ``rig.toml`` next to that machine's data, never in code:

    uv run oslhs-demo-lid-tips --rig C:\\rig\\rig.toml        (or set OSLHS_RIG)

A new machine copies ``examples/duke/`` and replaces every value it marks MEASURE (README, "Calibration"). Until
``calibrated = true`` is set in ``[rig]``, the demos run only against the simulator.

Layout of rig.toml (paths are relative to the file):

    [rig]
    name = "duke"
    calibrated = false
    festo_config = "festo-config.json"     # Festo gateway hardware config: device IPs, axes, limits, valves

    [gateway]
    host = "127.0.0.1"
    port = 50051

    [frame]                                # machine -> PLR deck frame (oslhs.deck.frame.RigFrame)
    y_flip = 402.1
    z_flip = 223.0
    [frame.tools.pipettor]
    axis = "ZP"; x = 0.25; y = -2.5; z = 0.0
    [frame.tools.gripper]
    axis = "ZG"; x = 141.0; y = -28.25; z = -78.0

    [deck]
    waypoints = "waypoints.json"           # {"waypoints": {name: {"X", "Y", "ZP", "ZG"}}}
    # or the jog server's database:  log_db = "C:/data/log.db"  and  layout = "TB"
"""

from __future__ import annotations

import json
import os
import sqlite3
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from oslhs.deck.frame import RigFrame, Tool

ENV = "OSLHS_RIG"


class RigConfigError(ValueError):
    pass


@dataclass
class Rig:
    path: Path
    name: str
    calibrated: bool
    festo_config: Path | None
    host: str
    port: int
    frame: RigFrame
    waypoints: dict[str, dict[str, float]]
    waypoints_source: str
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def target(self) -> str:
        return f"{self.host}:{self.port}"

    def section(self, name: str) -> dict[str, Any]:
        """A free-form section, e.g. ``rig.section("demo.lid_tips")``; {} when absent."""
        node: Any = self.raw
        for part in name.split("."):
            node = node.get(part, {}) if isinstance(node, dict) else {}
        return node if isinstance(node, dict) else {}

    def require(self, *names: str) -> None:
        missing = [n for n in names if n not in self.waypoints]
        if missing:
            raise RigConfigError(f"{self.waypoints_source}: waypoints missing {missing} (README, Calibration)")


def _frame(cfg: dict[str, Any]) -> RigFrame:
    if not cfg:
        raise RigConfigError("[frame] is required: the head's frame and tool offsets are per machine (README)")
    tools = {}
    for name, t in cfg.get("tools", {}).items():
        try:
            tools[name] = Tool(str(t["axis"]), float(t["x"]), float(t["y"]), float(t.get("z", 0.0)))
        except (KeyError, TypeError, ValueError) as e:
            raise RigConfigError(f"[frame.tools.{name}] needs axis, x, y (and z): {e}") from e
    if "pipettor" not in tools:
        raise RigConfigError("[frame.tools.pipettor] is required")
    try:
        return RigFrame(y_flip=float(cfg["y_flip"]), z_flip=float(cfg["z_flip"]), tools=tools)
    except KeyError as e:
        raise RigConfigError(f"[frame] needs {e}") from e


def _waypoints(cfg: dict[str, Any], base: Path) -> tuple[dict[str, dict[str, float]], str]:
    if "waypoints" in cfg:
        p = (base / cfg["waypoints"]).resolve()
        data = json.loads(p.read_text(encoding="utf-8"))
        return {k: dict(v) for k, v in data.get("waypoints", data).items() if not k.startswith("_")}, str(p)
    if "log_db" in cfg:
        p = (base / cfg["log_db"]).resolve()
        layout = cfg.get("layout", "TB")
        db = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
        try:
            rows = db.execute("SELECT name, x, y, zp, zg FROM waypoints WHERE deck_layout = ? AND superseded_at IS NULL",
                              (layout,)).fetchall()
        finally:
            db.close()
        wp = {n: {k: v for k, v in zip(("X", "Y", "ZP", "ZG"), vals) if v is not None} for n, *vals in rows}
        return wp, f"{p} (layout {layout})"
    raise RigConfigError("[deck] needs waypoints = <file> or log_db = <log.db>")


def load_rig(path: str | os.PathLike[str] | None = None) -> Rig:
    """Load rig.toml from ``path``, else ``$OSLHS_RIG``."""
    path = path or os.environ.get(ENV)
    if not path:
        raise RigConfigError(f"no rig config: pass --rig <rig.toml> or set {ENV} (README, Configuration)")
    p = Path(path).resolve()
    raw = tomllib.loads(p.read_text(encoding="utf-8"))
    rig, gw = raw.get("rig", {}), raw.get("gateway", {})
    festo = rig.get("festo_config")
    wp, src = _waypoints(raw.get("deck", {}), p.parent)
    return Rig(path=p, name=str(rig.get("name", p.parent.name)), calibrated=bool(rig.get("calibrated", False)),
               festo_config=(p.parent / festo).resolve() if festo else None, host=str(gw.get("host", "127.0.0.1")),
               port=int(gw.get("port", 50051)), frame=_frame(raw.get("frame", {})), waypoints=wp,
               waypoints_source=src, raw=raw)
