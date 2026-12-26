#!/bin/sh
# Roast day: make the roaster's USB device usable, then start the server.
#   ./roast.sh            controls enabled
#   ./roast.sh --monitor  read-only
cd "$(dirname "$0")" || exit 1

found=""
for d in /sys/bus/usb/devices/*; do
    [ "$(cat "$d/idVendor" 2>/dev/null)" = 0483 ] || continue
    grep -qE "a27e|5741" "$d/idProduct" 2>/dev/null || continue
    node=/dev/bus/usb/$(printf %03d "$(cat "$d/busnum")")/$(printf %03d "$(cat "$d/devnum")")
    found=$node
    if [ ! -e "$node" ]; then
        echo "Roaster is on the USB bus but $node isn't in this container."
        echo "Pass it through from the LXC host first."
        exit 1
    fi
    if [ ! -w "$node" ]; then
        echo "Fixing permissions on $node (sudo)..."
        sudo chmod 666 "$node" || exit 1
    fi
done
[ -n "$found" ] || echo "Roaster not detected yet (off or unplugged?). Server will keep looking."

# Crack mic (C-Media USB adapter 0d8c:0014): auto gain off, fixed capture gain,
# so pop levels are comparable across a roast. Card number can change on replug.
MIC_USBID=0d8c:0014
MIC_GAIN=20   # capture gain, 0-35
mic=""
for c in /proc/asound/card[0-9]*; do
    [ "$(cat "$c/usbid" 2>/dev/null)" = "$MIC_USBID" ] && mic=${c#/proc/asound/card}
done
micarg=""
if [ -n "$mic" ]; then
    micarg="--mic hw:$mic,0"
    amixer -q -c "$mic" sset 'Auto Gain Control' off &&
    amixer -q -c "$mic" sset 'Mic' capture "$MIC_GAIN" cap &&
    echo "Mic ready: hw:$mic,0 (AGC off, gain $MIC_GAIN)" ||
    echo "Warning: couldn't set mic mixer on card $mic"
else
    echo "Crack mic not found (no sound recording this roast)."
fi

if [ "$1" = "--monitor" ]; then
    exec .venv/bin/python -m roaster.server --port 9600 $micarg
fi
exec .venv/bin/python -m roaster.server --control --port 9600 $micarg
