"""Record the crack mic alongside a roast log.

Runs `arecord` (raw PCM on stdout) and writes a WAV from a reader thread.
The wall-clock time of audio sample 0 is estimated from chunk arrivals:
each chunk arrives a little *after* the audio it holds, so
`arrival - frames_so_far / rate` is always >= the true start, and the minimum
over the first few seconds is a tight estimate (typically within ~10 ms).
"""

from __future__ import annotations

import logging
import subprocess
import threading
import time
import wave
from pathlib import Path
from typing import Callable

log = logging.getLogger("roaster.audio")

RATE = 48000
CHUNK = 1024          # frames per read (~21 ms)
CALIBRATE_S = 5.0     # use chunk arrivals in this window to pin the start time


class Recorder:
    def __init__(self, device: str, path: Path,
                 on_audio: Callable[[bytes], None] | None = None) -> None:
        self.device = device
        self.path = path
        self.on_audio = on_audio               # must return quickly
        self.start_time: float | None = None   # wall clock of sample 0
        self.frames = 0
        self.error: str | None = None
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._proc = subprocess.Popen(
            ["arecord", "-q", "-D", self.device, "-f", "S16_LE", "-r", str(RATE),
             "-c", "1", "-t", "raw", "--buffer-time=200000"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self._thread = threading.Thread(target=self._run, name="audio", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        assert self._proc and self._proc.stdout
        nbytes = CHUNK * 2
        try:
            with wave.open(str(self.path), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(RATE)
                while True:
                    data = self._proc.stdout.read(nbytes)
                    now = time.time()
                    if not data:
                        break
                    self.frames += len(data) // 2
                    est = now - self.frames / RATE
                    if self.start_time is None or (
                            est < self.start_time and now - self.start_time < CALIBRATE_S):
                        self.start_time = est
                    w.writeframesraw(data)
                    if self.on_audio:
                        self.on_audio(data)
        except Exception as e:  # noqa: BLE001
            self.error = str(e)
            log.exception("audio writer failed")
        rc = self._proc.wait()
        if rc not in (0, -15) and self.frames == 0:
            err = self._proc.stderr.read().decode(errors="replace").strip() if self._proc.stderr else ""
            self.error = err or f"arecord exited {rc}"
            log.error("audio recording failed: %s", self.error)

    def stop(self) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
        if self._thread:
            self._thread.join(timeout=3)
        log.info("audio saved: %s (%.0f s)", self.path.name, self.frames / RATE)
