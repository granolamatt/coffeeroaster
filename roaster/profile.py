"""Target profiles (past roasts) and power/fan suggestions for following them.

A target is a logged roast, lined up with the live one from the moment the
roaster enters 'roasting' (beans in). Advisor starts from the power and fan the
target used at this point, then nudges power to correct the bean temperature.
It only suggests: nothing in this module sends a command.
"""

from __future__ import annotations

import csv
import json
import re
from bisect import bisect_right
from collections import deque
from pathlib import Path
from statistics import median

MIN_LEN_S = 300               # shorter logs are false starts
NAME_RE = re.compile(r"\d{8}-\d{6}")

START_S = 150                 # before this the bean probe is still settling
ROR_S = 30                    # heating rate is measured over this long
LOOKAHEAD_MIN = 1.0           # judge where the beans will be in a minute...
CORRECT_MIN = 2.0             # ...and aim to be back on target in two
# Heating-rate change (C/min) from one power step. ASSUMED: the roasts logged so
# far always changed power and fan together, so it can't be measured yet.
POWER_GAIN = 2.0
MAX_STEPS = 2                 # never suggest further than this from the target
HOLD_S = 45                   # let a correction act before changing it again


class Profile:
    def __init__(self, name: str, meta: dict, rows: list[dict], marks: list[dict]) -> None:
        self.name, self.meta, self.marks = name, meta, marks
        t = [r["t"] for r in rows]
        self.length = int(t[-1])
        at = [rows[max(0, bisect_right(t, s) - 1)] for s in range(self.length + 1)]
        raw = [r["bt"] for r in at]
        n = len(raw)
        self.bt = [sum(w) / len(w) for w in (raw[max(0, i - 5):i + 6] for i in range(n))]
        # The median drops a mis-press that was undone within a few seconds.
        self.p, self.f, self.d = (
            [int(median(v[max(0, i - 5):min(n, i + 6)])) for i in range(n)]
            for v in ([r[k] for r in at] for k in ("p", "f", "d")))

    def ror(self, i: int) -> float:
        a, b = max(0, i - ROR_S), min(self.length, i)
        return (self.bt[b] - self.bt[a]) / max(1, b - a) * 60

    def summary(self) -> dict:
        fc = next((m["bt"] for m in reversed(self.marks) if m["kind"] == "FCs"), None)
        return {"name": self.name, "bean": self.meta.get("bean"),
                "charge_g": self.meta.get("charge_g"), "seconds": self.length,
                "start_bt": round(self.bt[0]),
                "end_bt": round(self.bt[-1], 1), "fc_bt": fc, "drum": self.d[-1]}

    def public(self) -> dict:
        idx = range(0, self.length + 1, 5)
        return {**self.summary(), "curve": [[i, round(self.bt[i], 1)] for i in idx],
                "marks": [m for m in self.marks if m["kind"] in ("FCs", "SCs")]}


def load(folder: Path, name: str) -> Profile | None:
    """None if there is no such roast or it is too short to be a target."""
    if not NAME_RE.fullmatch(name):
        return None
    try:
        info = json.loads((folder / f"{name}.json").read_text())
        rows, t0 = [], None
        with open(folder / f"{name}.csv", newline="") as f:
            for r in csv.DictReader(f):
                if r["state"] != "roasting" or r["event"] or not (r["bt"] and r["heater"] and r["fan"]):
                    continue
                t = float(r["t"])
                t0 = t if t0 is None else t0
                rows.append({"t": t - t0, "bt": float(r["bt"]), "p": int(r["heater"]),
                             "f": int(r["fan"]), "d": int(r["drum"] or 0)})
        if not rows or rows[-1]["t"] < MIN_LEN_S:
            return None
        # Keep the last press of each mark: early ones get pressed again.
        last = {e["kind"]: e for e in info.get("events", []) if e["t"] >= t0}
        marks = [{"t": round(e["t"] - t0, 1), "kind": k, "bt": e["bt"]} for k, e in last.items()]
        return Profile(name, info.get("meta", {}), rows, marks)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def list_all(folder: Path, skip: str | None = None) -> list[dict]:
    names = sorted((p.stem for p in folder.glob("*.json")), reverse=True)
    found = (load(folder, n) for n in names if n != skip)
    return [p.summary() for p in found if p]


class Advisor:
    """Call update() about once a second while roasting."""

    def __init__(self, target: Profile) -> None:
        self.target = target
        self._hist: deque[tuple[float, float]] = deque()
        self._steps = 0               # correction on top of the target's power
        self._changed = -1e9

    def update(self, t: float, bt: float | None) -> dict | None:
        """t: seconds since beans in. Returns the suggestion, or None if there isn't one."""
        if bt is None:
            return None
        self._hist.append((t, bt))
        while t - self._hist[0][0] > ROR_S:
            self._hist.popleft()
        i, tg = int(t), self.target
        if i > tg.length:
            return {"over": True, "end_bt": round(tg.bt[-1], 1)}
        out = {"p": tg.p[i], "f": tg.f[i], "err": round(bt - tg.bt[i], 1),
               "target_bt": round(tg.bt[i], 1), "settling": t < START_S}
        t0, b0 = self._hist[0]
        if t < START_S or t - t0 < ROR_S * 0.8:
            return out
        ror = (bt - b0) / (t - t0) * 60
        ahead = (bt - tg.bt[i]) + (ror - tg.ror(i)) * LOOKAHEAD_MIN
        want = -ahead / CORRECT_MIN / POWER_GAIN
        # Move only when clearly past the half-way point, and not too often.
        if abs(want - self._steps) > 0.65 and t - self._changed >= HOLD_S:
            new = max(-MAX_STEPS, min(MAX_STEPS, round(want)))
            if new != self._steps:
                self._steps, self._changed = new, t
        out["p"] = max(0, min(9, tg.p[i] + self._steps))
        out.update(steps=self._steps, ror=round(ror, 1), target_ror=round(tg.ror(i), 1))
        return out
