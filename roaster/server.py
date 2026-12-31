"""Web server for phone control of the Bullet R1.

  python -m roaster.server [--sim] [--control] [--host 0.0.0.0] [--port 9600]

Without --control the server is read-only: it streams data and records roasts
but refuses every command. Expose it on your tailnet with `tailscale serve`.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse

from .audio import Recorder
from . import profile
from .r1 import BulletR1, SimulatedR1, Status

try:
    from .listen import Listener
except ImportError as e:      # numpy/scipy missing: still record and control
    Listener = None
    _listen_missing = str(e)

log = logging.getLogger("roaster.server")

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
ROASTS = ROOT / "roasts"
LOGS = ROOT / "logs"
AUDIO = ROOT / "audio"

EVENTS = ["CHARGE", "DRY", "FCs", "FCe", "SCs", "DROP", "NOTE"]
ACTIVE_STATES = {"preheating", "charge", "roasting", "cooling"}
AUDIO_AFTER_DROP_S = 120.0    # keep recording this long once roasting ends


COLUMNS = ["t", "state", "bt", "bt_ror", "dt", "exitt", "heater", "fan", "drum",
           "fan_rpm", "voltage", "preheat_target", "roaster_time", "irt", "pcbt", "event"]
META_FIELDS = {"bean": str, "charge_g": float, "out_g": float, "notes": str}


class Session:
    """One roast: from leaving 'off' (or from cooling back into preheat) until
    back to 'off' / the next preheat. Sampled at 1 Hz; every command and event
    is also written as its own row so response lag can be measured later."""

    def __init__(self, s: Status, mic: str | None = None,
                 on_alert: Callable[[Session, str, dict], None] | None = None) -> None:
        self.started = time.time()
        self.name = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.samples: list[dict] = []
        self.events: list[dict] = []
        self.commands: list[dict] = []
        self.meta: dict = {}
        self.beans_in: float | None = None    # log time 'roasting' began
        self.dropped: float | None = None     # wall clock when roasting ended
        self.target: str | None = None        # profile being followed
        self.advice: list[dict] = []          # every change of suggestion
        self.roaster = {"serial": s.serial, "firmware": s.firmware,
                        "roast_count": s.roast_count}
        ROASTS.mkdir(exist_ok=True)
        self._f = open(ROASTS / f"{self.name}.csv", "w", newline="", buffering=1)
        self._w = csv.writer(self._f)
        self._w.writerow(COLUMNS)
        self.audio: Recorder | None = None
        self.listener = None
        self._audio_done = mic is None
        if mic:
            AUDIO.mkdir(exist_ok=True)
            if Listener and on_alert:
                self.listener = Listener(lambda kind, info: on_alert(self, kind, info))
            self.audio = Recorder(mic, AUDIO / f"{self.name}.wav",
                                  self.listener.feed if self.listener else None)
            self.audio.start()
        self.save_json()

    def _row(self, t: float, s: Status, event: str = "") -> None:
        rt = (s.minutes * 60 + s.seconds) if s.minutes is not None else None
        self._w.writerow([t, s.state, s.bt, s.bt_ror, s.dt, s.exitt, s.heater,
                          s.fan, s.drum, s.fan_rpm, s.voltage, s.preheat_target,
                          rt, s.irt, s.pcbt, event])

    def _t(self) -> float:
        return round(time.time() - self.started, 2)

    def add(self, s: Status) -> dict:
        row = {"t": round(s.t - self.started, 1), "state": s.state, "bt": s.bt,
               "ror": s.bt_ror, "dt": s.dt, "et": s.exitt, "p": s.heater,
               "f": s.fan, "d": s.drum}
        self.samples.append(row)
        self._row(row["t"], s)
        return row

    def event(self, kind: str, s: Status, auto: bool = False, **extra) -> dict:
        ev = {"t": self._t(), "kind": kind, "bt": s.bt, "auto": auto, **extra}
        self.events.append(ev)
        self._row(ev["t"], s, kind)
        self.save_json()
        return ev

    def command(self, name: str, s: Status) -> None:
        c = {"t": self._t(), "cmd": name, "heater": s.heater, "fan": s.fan,
             "drum": s.drum}
        self.commands.append(c)
        self._row(c["t"], s, f"cmd:{name}")

    def set_meta(self, data: dict) -> dict:
        for k, typ in META_FIELDS.items():
            if k in data:
                v = data[k]
                if v in ("", None):
                    self.meta.pop(k, None)
                else:
                    try:
                        self.meta[k] = typ(v)
                    except (TypeError, ValueError):
                        pass
        self.save_json()
        return self.meta

    def save_json(self) -> None:
        tmp = ROASTS / f"{self.name}.json.tmp"
        with open(tmp, "w") as f:
            json.dump({"name": self.name, "started": self.started,
                       "roaster": self.roaster, "meta": self.meta,
                       "events": self.events, "commands": self.commands,
                       "target": self.target, "advice": self.advice,
                       "audio": self._audio_info()},
                      f, indent=1)
        tmp.replace(ROASTS / f"{self.name}.json")

    def _audio_info(self) -> dict | None:
        a = self.audio
        if a is None:
            return None
        # offset_s: roast-log time t (CSV column 't') of audio sample 0.
        # Audio position for log time t is (t - offset_s) seconds.
        return {"file": f"audio/{a.path.name}", "device": a.device, "rate": 48000,
                "offset_s": (round(a.start_time - self.started, 4)
                             if a.start_time is not None else None),
                "seconds": round(a.frames / 48000, 2), "error": a.error}

    def tick_audio(self, s: Status) -> None:
        """Stop the recording a while after the drop; the log carries on."""
        if self._audio_done or not s.connected or self.beans_in is None:
            return
        if s.state == "roasting":
            self.dropped = None
        elif self.dropped is None:
            self.dropped = time.time()
        elif time.time() - self.dropped >= AUDIO_AFTER_DROP_S:
            self.stop_audio()
            self.save_json()

    def stop_audio(self) -> None:
        if self._audio_done:
            return
        self._audio_done = True
        if self.audio:
            self.audio.stop()
        if self.listener:
            self.listener.stop()

    def close(self) -> None:
        self.stop_audio()
        self.save_json()
        self._f.close()

    def snapshot(self) -> dict:
        return {"name": self.name, "started": self.started, "meta": self.meta,
                "samples": self.samples, "events": self.events,
                "beans_in": self.beans_in}


class Hub:
    def __init__(self, roaster: BulletR1, control: bool, mic: str | None = None) -> None:
        self.r = roaster
        self.mic = mic
        self.control = control
        self.clients: set[WebSocket] = set()
        self.session: Session | None = None
        self.last_session: Session | None = None  # for entering roasted weight after 'off'
        self.loop: asyncio.AbstractEventLoop | None = None
        self._last_sample = 0.0
        self._last_state = None
        self.target: profile.Profile | None = None
        self.advisor: profile.Advisor | None = None

    # Called on the USB thread for every status frame (~8 Hz).
    def on_status(self, s: Status) -> None:
        if self.loop:
            self.loop.call_soon_threadsafe(self._handle_status, s)

    def _handle_status(self, s: Status) -> None:
        msgs: list[dict] = []
        prev, self._last_state = self._last_state, s.state
        # Back-to-back roasts: preheat/charge after a roast (however it got
        # there), or straight after cooling, starts a new log.
        if (self.session and s.connected and s.state in ("preheating", "charge")
                and (self.session.beans_in is not None or prev in ("cooling", "shutdown"))):
            self._end_session(msgs)
        if s.connected and s.state in ACTIVE_STATES and self.session is None:
            self.session = Session(s, self.mic, self._on_mic_alert)
            self.last_session = self.session
            self.session.target = self.target.name if self.target else None
            self.advisor = profile.Advisor(self.target) if self.target else None
            log.info("roast log started: %s", self.session.name)
            msgs.append({"type": "session", "session": self.session.snapshot()})
        if self.session and s.state == "roasting" and self.session.beans_in is None:
            self.session.beans_in = round(s.t - self.session.started, 1)
            msgs.append({"type": "beans_in", "t": self.session.beans_in})
        if self.session and prev != s.state:
            if prev == "charge" and s.state == "roasting":
                msgs.append({"type": "event", "event": self.session.event("CHARGE", s, True)})
            elif prev == "roasting" and s.state == "cooling":
                msgs.append({"type": "event", "event": self.session.event("DROP", s, True)})
            elif s.state == "off" and s.connected:   # usually after "shutdown"
                self._end_session(msgs)

        if self.session:
            self.session.tick_audio(s)
        listener = self.session.listener if self.session else None
        if listener and s.connected:     # a USB dropout must not reset it
            listener.set_roast(s.state == "roasting", s.bt)

        now = time.time()
        if now - self._last_sample >= 1.0 or prev != s.state:
            self._last_sample = now
            msg = {"type": "status", "status": _public(s)}
            if self.session and s.connected:
                msg["sample"] = self.session.add(s)
            if listener:
                msg["listen"] = listener.public()
            advice = self._advise(s)
            if advice:
                msg["advice"] = advice
            msgs.append(msg)
        for m in msgs:
            self._broadcast(m)

    def _advise(self, s: Status) -> dict | None:
        ses = self.session
        if not (ses and self.advisor and s.connected and s.state == "roasting"
                and ses.beans_in is not None):
            return None
        t = s.t - ses.started
        try:
            a = self.advisor.update(t - ses.beans_in, s.bt)
        except Exception:  # noqa: BLE001 - advice must never break logging or control
            log.exception("advisor failed")
            self.advisor = None
            return None
        if a and "p" in a:
            last = ses.advice[-1] if ses.advice else None
            if last is None or (last["p"], last["f"]) != (a["p"], a["f"]):
                ses.advice.append({"t": round(t, 1), "p": a["p"], "f": a["f"], "err": a["err"],
                                   "had_p": s.heater, "had_f": s.fan})
        return a

    def set_target(self, name) -> tuple[bool, str]:
        target = None
        if name:
            target = profile.load(ROASTS, str(name))
            if target is None:
                return False, "can't use that roast as a target"
        self.target = target
        self.advisor = profile.Advisor(target) if target else None
        if self.session:
            self.session.target = target.name if target else None
            self.session.save_json()
        self._broadcast({"type": "target", "target": target.public() if target else None})
        return True, "target set" if target else "target cleared"

    # Called on the listener thread.
    def _on_mic_alert(self, session: Session, kind: str, info: dict) -> None:
        if self.loop:
            self.loop.call_soon_threadsafe(self._handle_mic_alert, session, kind, info)

    def _handle_mic_alert(self, session: Session, kind: str, info: dict) -> None:
        if session is not self.session:
            return
        log.info("mic alert: %s %s", kind, info)
        # Kept apart from the user's own marks: "FC mic", never "FCs".
        ev = session.event("FC mic", self.r.status, True, **info)
        self._broadcast({"type": "event", "event": ev})
        self._broadcast({"type": "alert", "event": ev})

    def _end_session(self, msgs: list[dict]) -> None:
        log.info("roast log closed: %s", self.session.name)
        self.session.close()
        self.session = None
        msgs.append({"type": "session", "session": None})

    def _broadcast(self, msg: dict) -> None:
        data = json.dumps(msg)
        for ws in list(self.clients):
            asyncio.ensure_future(self._send(ws, data))

    async def _send(self, ws: WebSocket, data: str) -> None:
        try:
            await ws.send_text(data)
        except Exception:  # noqa: BLE001
            self.clients.discard(ws)

    def command(self, cmd: str, arg=None) -> tuple[bool, str]:
        if cmd == "event":
            if arg not in EVENTS:
                return False, "unknown event"
            if not self.session:
                return False, "no roast in progress"
            ev = self.session.event(arg, self.r.status)
            self._broadcast({"type": "event", "event": ev})
            return True, arg
        if cmd == "meta":
            target = self.session or self.last_session
            if target is None or not isinstance(arg, dict):
                return False, "no roast to attach info to"
            meta = target.set_meta(arg)
            self._broadcast({"type": "meta", "name": target.name, "meta": meta})
            return True, "saved"
        if cmd == "target":
            return self.set_target(arg)
        if not self.control:
            return False, "server is read-only (start with --control)"
        if not self.r.status.connected:
            return False, "roaster not connected"
        if cmd == "heater_up":
            ok = self.r.heater_up()
        elif cmd == "heater_down":
            ok = self.r.heater_down()
        elif cmd == "fan_up":
            ok = self.r.fan_up()
        elif cmd == "fan_down":
            ok = self.r.fan_down()
        elif cmd == "drum":
            try:
                lvl = int(arg)
            except (TypeError, ValueError):
                return False, "bad drum level"
            if not 1 <= lvl <= 9:
                return False, "drum must be 1-9"
            ok = self.r.set_drum(lvl)
        elif cmd == "prs":
            ok = self.r.prs()
        else:
            return False, f"unknown command {cmd}"
        log.info("command %s %s -> %s", cmd, arg if arg is not None else "", ok)
        if ok and self.session:
            self.session.command(cmd if arg is None else f"{cmd}={arg}", self.r.status)
        return ok, cmd


def _public(s: Status) -> dict:
    d = s.to_dict()
    d.pop("raw1", None)
    d.pop("raw2", None)
    return d


def build_app(hub: Hub) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        hub.loop = asyncio.get_running_loop()
        hub.r.listeners.append(hub.on_status)
        hub.r.start()
        yield
        hub.r.stop()
        if hub.session:
            hub.session.close()

    app = FastAPI(title="Bullet R1", lifespan=lifespan)

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/api/status")
    async def status() -> JSONResponse:
        return JSONResponse({"status": _public(hub.r.status), "control": hub.control})

    @app.get("/api/roasts")
    async def roasts() -> JSONResponse:
        return JSONResponse(sorted((p.stem for p in ROASTS.glob("*.csv")), reverse=True))

    @app.get("/api/profiles")
    def profiles() -> JSONResponse:       # plain def: reads files, so off the event loop
        live = hub.session.name if hub.session else None
        return JSONResponse(profile.list_all(ROASTS, skip=live))

    @app.websocket("/ws")
    async def ws(sock: WebSocket) -> None:
        await sock.accept()
        hub.clients.add(sock)
        await sock.send_text(json.dumps({
            "type": "hello", "control": hub.control, "events": EVENTS,
            "status": _public(hub.r.status),
            "session": hub.session.snapshot() if hub.session else None,
            "target": hub.target.public() if hub.target else None,
            "last": ({"name": hub.last_session.name, "meta": hub.last_session.meta}
                     if hub.last_session else None)}))
        try:
            while True:
                msg = json.loads(await sock.receive_text())
                ok, info = hub.command(msg.get("cmd", ""), msg.get("arg"))
                await sock.send_text(json.dumps(
                    {"type": "ack", "id": msg.get("id"), "ok": ok, "info": info}))
        except WebSocketDisconnect:
            pass
        except Exception:  # noqa: BLE001
            log.exception("websocket error")
        finally:
            hub.clients.discard(sock)

    return app


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sim", action="store_true", help="use a simulated roaster")
    ap.add_argument("--control", action="store_true", help="allow control commands")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=9600)
    ap.add_argument("--mic", help="ALSA device to record each roast, e.g. hw:2,0")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    LOGS.mkdir(exist_ok=True)
    raw = None if a.sim else str(LOGS / f"raw-{datetime.now():%Y%m%d}.log")
    roaster = SimulatedR1() if a.sim else BulletR1(raw_log_path=raw)
    hub = Hub(roaster, control=a.control, mic=a.mic)
    log.info("mode: %s, control %s", "SIM" if a.sim else "USB",
             "ENABLED" if a.control else "disabled (read-only)")
    log.info("audio: %s", a.mic or "off (no --mic)")
    if a.mic:
        log.info("first-crack alert: %s", "on" if Listener else f"OFF ({_listen_missing})")

    import uvicorn
    uvicorn.run(build_app(hub), host=a.host, port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
