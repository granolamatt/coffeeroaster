"""Read-only connection test: python -m roaster.probe [seconds]

Prints the roaster's info and a status line every second. Sends no control
commands.
"""

import logging
import sys
import time

from .r1 import BulletR1


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 10
    r = BulletR1()
    r.start()
    end = time.time() + secs
    try:
        while time.time() < end:
            s = r.status
            if not s.connected:
                print(f"not connected: {s.error}")
            else:
                print(f"{s.state:<11} BT={s.bt} RoR={s.bt_ror} DT={s.dt} ET={s.exitt} "
                      f"P{s.heater} F{s.fan} D{s.drum} rpm={s.fan_rpm} V={s.voltage} "
                      f"ph={s.preheat_target} t={s.minutes}:{s.seconds}")
            time.sleep(1)
        s = r.status
        print(f"serial={s.serial} firmware={s.firmware} roasts={s.roast_count}")
        print("raw1:", s.raw1)
        print("raw2:", s.raw2)
    finally:
        r.stop()


if __name__ == "__main__":
    main()
