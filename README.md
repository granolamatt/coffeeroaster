# Bullet R1 phone controller

Control an Aillio Bullet R1 from a phone browser over Tailscale, with an
optional microphone that listens for first crack.

A personal project, not affiliated with Aillio. Use it at your own risk, and
never leave a running roaster unattended.

## One-time setup

    # let your user talk to the roaster over USB (needs sudo)
    sudo install -m 644 deploy/99-aillio-bullet.rules /etc/udev/rules.d/
    sudo udevadm control --reload && sudo udevadm trigger
    # if it still says "Access denied", unplug/replug the roaster's USB cable

    python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

## Roast day

1. Plug in the roaster and pass its USB device into the container (LXC host).
2. `./roast.sh` (or `./roast.sh --monitor` for read-only). Fixes USB permissions
   with sudo if needed, then serves on port 9600.
3. Open the page on your phone (via nginx `/roaster/` or `http://<this-machine>:9600`).
4. Ctrl-C the server when done.

## Run (individual pieces)

    .venv/bin/python -m roaster.probe 10                 # read-only USB check
    .venv/bin/python -m roaster.server                   # monitor only
    .venv/bin/python -m roaster.server --control         # allow commands
    .venv/bin/python -m roaster.server --sim --control   # no hardware needed

Publish to your tailnet with HTTPS (needed for the screen wake-lock):

    tailscale serve --bg 9600

Then open `https://<this-machine>.<tailnet>.ts.net` on the phone.

## First-crack alert

With the mic connected, the server listens for first crack (`roaster/listen.py`):
3 sharp pops within 15 s, once the beans reach 180 °C. The phone sounds and
shows a banner, and the roast log gets an `FC mic` event, separate from your own
`FCs` mark. It is tuned for the mic in a tube in the bean sample port.

It also tries to spot the roaster's attendance beep, but the beans often drown
that out. Do not rely on it.

    .venv/bin/python tools/replay_listener.py [roast]    # re-run it on saved roasts

## Following a past roast

Pick a past roast under **Target roast**. Its bean curve is drawn behind the live
one from the moment the beans go in, and the page suggests power and fan
settings. It only suggests; you press the buttons. Suggestions copy the target's
settings and correct by at most 2 power steps, using an assumed effect per step
(`POWER_GAIN` in `roaster/profile.py`). Matching the target's batch size and
starting temperature matters more than anything the corrections can do.

    .venv/bin/python tools/replay_advisor.py [-v]    # try it on saved roasts

## Safety

* **The page has no login.** Anyone who can reach the port can control the
  roaster when `--control` is on. Keep it on a private network or tailnet, and
  never expose it to the internet.
* The roaster's attendance check (beep + button) must be answered at the
  roaster. This software does not acknowledge it remotely.
* Commands are dropped if the USB link drops or if they are more than 2 s old.
* The main (PRS) button needs a 1-second press-and-hold on the phone.
* The phone page sounds an alarm and vibrates if it loses the server, or the
  server loses the roaster, during a roast.

Each roast is saved to `roasts/<timestamp>.csv` (plus `.json` with events).
Raw USB status frames go to `logs/raw-YYYYMMDD.log` for protocol research.
Protocol details are in `roaster/r1.py` (based on Artisan's reverse engineering).

## License

AGPL-3.0, see [LICENSE](LICENSE). The USB protocol work is based on
[Artisan](https://github.com/artisan-roaster-scope/artisan).
