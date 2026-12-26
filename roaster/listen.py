"""Live listening on the crack mic: first crack, and the presence-check beep.

First crack: a "pop" is a 1 ms peak at least POP_RATIO times the median level
of the previous 10 s, in 3-6 kHz and 6-10 kHz at the same moment. FC_POPS pops
within FC_WINDOW_S raise the alert. Tuned on the 2026-12-26 roasts, with the
mic in a tube in the bean sample port; other mic positions will need retuning
(tools/replay_listener.py runs this over saved roasts).

Beep: a 2 s, ~2388 Hz tone. The beans mask it badly through the tube, so
expect misses. It only tells the phone; nothing here acknowledges the check.

Audio arrives through a queue and is processed on its own thread, so a slow or
broken detector can never hold up the recording.
"""

from __future__ import annotations

import logging
import queue
import threading
from typing import Callable

import numpy as np
from scipy.signal import butter, sosfilt

log = logging.getLogger("roaster.listen")

RATE = 48000
BLOCK = RATE // 4             # process 0.25 s at a time
MS = RATE // 1000             # samples per 1 ms envelope point

POP_BANDS = ((3000, 6000), (6000, 10000))
POP_RATIO = 4.0
POP_GAP_MS = 50               # peaks closer than this are one pop
LEVEL_MS = 10_000             # background = median over this long
FC_POPS = 3
FC_WINDOW_S = 15.0
FC_MIN_BT = 180.0             # ignore pops below this bean temperature
SETTLE_S = 30.0               # ignore the bean dump after charge

BEEP_N = int(1.75 * RATE)
BEEP_RATIO = 17.0             # tone vs. neighbouring frequencies
BEEP_REPEAT_S = 30.0          # the roaster beeps twice, ~4 s apart: one alert


class Listener:
    """feed() raw S16 mono audio; on_alert(kind, info) is called from the
    worker thread with kind 'FC' or 'BEEP'. set_roast() gates what counts."""

    def __init__(self, on_alert: Callable[[str, dict], None], threaded: bool = True) -> None:
        self.on_alert = on_alert
        self.error: str | None = None
        self.pops: list[float] = []       # audio time (s) of pops while armed
        self.fc_at: float | None = None
        self._armed = False
        self._roasting = False
        self._roast_from: float | None = None   # audio time roasting began
        self._pending = b""
        self._t = 0                       # samples processed
        self._sos = [butter(4, b, "band", fs=RATE, output="sos") for b in POP_BANDS]
        self._zi = [np.zeros((s.shape[0], 2)) for s in self._sos]
        self._env = [np.zeros(0) for _ in POP_BANDS]
        self._last_pop_ms = -10**9
        self._tone = np.zeros(0, dtype=np.float32)
        f = np.fft.rfftfreq(BEEP_N, 1 / RATE)
        self._nb = np.flatnonzero((f > 2250) & (f < 2530))
        fb = f[self._nb]
        self._is_tone = (fb > 2378) & (fb < 2398)
        self._is_ref = (fb < 2370) | (fb > 2406)
        self._win = np.hanning(BEEP_N).astype(np.float32)
        self._last_beep = -1e9
        self._q: queue.Queue | None = None
        self._thread: threading.Thread | None = None
        if threaded:
            self._q = queue.Queue(maxsize=3000)   # ~60 s of recorder chunks
            self._thread = threading.Thread(target=self._run, name="listen", daemon=True)
            self._thread.start()

    # -- called from other threads -------------------------------------------
    def feed(self, data: bytes) -> None:
        if self.error or self._q is None:
            return
        try:
            self._q.put_nowait(data)
        except queue.Full:
            self._fail("fell behind the microphone")

    def stop(self) -> None:
        if self._q is not None and self._thread:
            try:
                self._q.put_nowait(None)
            except queue.Full:
                pass
            self._thread.join(timeout=2)

    def set_roast(self, roasting: bool, bt: float | None) -> None:
        now = self._t / RATE
        if not roasting:
            self._roast_from = None
        elif self._roast_from is None:
            self._roast_from = now
        settled = self._roast_from is not None and now - self._roast_from >= SETTLE_S
        self._roasting = settled
        # Once armed, stay armed for the rest of the roast.
        self._armed = settled and (self._armed or (bt is not None and bt >= FC_MIN_BT))

    def public(self) -> dict:
        return {"armed": self._armed, "pops": len(self.pops),
                "fc": self.fc_at is not None, "error": self.error}

    # -- worker ---------------------------------------------------------------
    def _fail(self, why: str) -> None:
        self.error = why
        log.error("listening stopped (recording continues): %s", why)

    def _run(self) -> None:
        assert self._q is not None
        while True:
            data = self._q.get()
            if data is None or self.error:
                return
            try:
                self.process(data)
            except Exception as e:  # noqa: BLE001
                log.exception("listener failed")
                self._fail(str(e) or type(e).__name__)
                return

    def process(self, data: bytes) -> None:
        self._pending += data
        size = BLOCK * 2
        while len(self._pending) >= size:
            block, self._pending = self._pending[:size], self._pending[size:]
            self._block(np.frombuffer(block, dtype="<i2").astype(np.float32) / 32768)

    def _block(self, x: np.ndarray) -> None:
        self._find_pops(x)
        self._t += len(x)
        self._find_beep(x)

    def _find_pops(self, x: np.ndarray) -> None:
        n = len(x) // MS
        ratios = []
        for i, sos in enumerate(self._sos):
            y, self._zi[i] = sosfilt(sos, x, zi=self._zi[i])
            e = np.abs(y).reshape(n, MS).max(1)
            past = self._env[i]
            level = np.median(past[-LEVEL_MS:]) if len(past) >= LEVEL_MS else np.inf
            ratios.append(e / max(level, 1e-7))
            self._env[i] = np.concatenate([past, e])[-LEVEL_MS:]
        lo, hi = ratios
        # The two bands may peak 1 ms apart.
        near = np.maximum(hi, np.maximum(np.r_[hi[1:], 0], np.r_[0, hi[:-1]]))
        t0 = self._t // MS
        for k in np.flatnonzero(np.minimum(lo, near) >= POP_RATIO):
            ms = t0 + int(k)
            if ms - self._last_pop_ms >= POP_GAP_MS:
                self._pop(ms / 1000)
            self._last_pop_ms = ms

    def _pop(self, t: float) -> None:
        if not self._armed:
            return
        self.pops.append(t)
        recent = [p for p in self.pops[-FC_POPS:] if t - p <= FC_WINDOW_S]
        if self.fc_at is None and len(recent) >= FC_POPS:
            self.fc_at = t
            self.on_alert("FC", {"audio_t": round(t, 2), "first_pop": round(recent[0], 2)})

    def _find_beep(self, x: np.ndarray) -> None:
        self._tone = np.concatenate([self._tone, x])[-BEEP_N:]
        if not self._roasting or len(self._tone) < BEEP_N:
            return
        now = self._t / RATE
        if now - self._last_beep < BEEP_REPEAT_S:
            return
        spec = np.abs(np.fft.rfft(self._tone * self._win))[self._nb]
        ratio = float(spec[self._is_tone].max() / (np.median(spec[self._is_ref]) + 1e-12))
        if ratio >= BEEP_RATIO:
            self._last_beep = now
            self.on_alert("BEEP", {"audio_t": round(now, 2), "ratio": round(ratio, 1)})
