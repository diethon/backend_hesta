#!/usr/bin/env bash
# RealSense USB watchdog for the Orange Pi (installed as /usr/local/bin/realsense-watchdog.sh, run as root by
# realsense-watchdog.service).
#
# Why: the D455 sometimes drops off the USB3 hub ("device not accepting address, error -71" / "unable to enumerate
# USB device" in dmesg). After that the kernel gives up on the port, /dev/video* disappears and the app shows
# "Camera đang bận hoặc chưa cắm" / no picture when enrolling a face. Re-authorizing the parent hub makes the kernel
# enumerate the port again, which brings the camera back without replugging or restarting hesta-perception.
#
# How: every INTERVAL s check that a RealSense is enumerated and authorized. After GRACE consecutive misses, toggle
# /sys/bus/usb/devices/<parent hub>/authorized 0 -> 1. If the camera still does not come back, retry with an
# exponential backoff (MIN_GAP .. MAX_GAP s) so an unplugged camera does not make the hub flap every few seconds.
# The parent hub is remembered from the last time the camera was seen (falls back to DEFAULT_PARENT).
set -u

VIDPIDS="${RS_VIDPIDS:-8086:0b5c 8086:0b07 8086:0b3a 8086:0b64}"  # D455, D435, D435i, D455f
DEFAULT_PARENT="${RS_DEFAULT_PARENT:-6-1}"
INTERVAL="${RS_INTERVAL:-5}"
GRACE="${RS_GRACE:-3}"
MIN_GAP="${RS_MIN_GAP:-30}"
MAX_GAP="${RS_MAX_GAP:-600}"
SETTLE="${RS_SETTLE:-15}"
STATE_DIR=/var/lib/realsense-watchdog
STATE_FILE="$STATE_DIR/parent"

log() { echo "realsense-watchdog: $*"; }

find_camera() {  # prints the sysfs name (e.g. 6-1.3) of an enumerated + authorized RealSense
    local d vid pid
    for d in /sys/bus/usb/devices/*; do
        [ -r "$d/idVendor" ] && [ -r "$d/idProduct" ] || continue
        vid=$(<"$d/idVendor"); pid=$(<"$d/idProduct")
        case " $VIDPIDS " in
            *" $vid:$pid "*)
                if [ "$(cat "$d/authorized" 2>/dev/null)" = "1" ]; then
                    basename "$d"; return 0
                fi ;;
        esac
    done
    return 1
}

parent_of() {  # 6-1.3 -> 6-1 ; 6-1 (on a root port) -> usb6
    local dev="$1"
    if [[ "$dev" == *.* ]]; then echo "${dev%.*}"; else echo "usb${dev%%-*}"; fi
}

reset_hub() {
    local hub="$1" auth="/sys/bus/usb/devices/$1/authorized"
    if [ ! -w "$auth" ]; then
        log "hub $hub not found ($auth), cannot reset"
        return 1
    fi
    log "RealSense missing -> re-enumerating USB hub $hub"
    echo 0 > "$auth"
    sleep 3
    echo 1 > "$auth"
}

mkdir -p "$STATE_DIR"
parent="$DEFAULT_PARENT"
[ -s "$STATE_FILE" ] && parent=$(<"$STATE_FILE")
misses=0
gap="$MIN_GAP"
last_reset=0
was_present=""

log "started (parent hub: $parent, ids: $VIDPIDS)"
while true; do
    if dev=$(find_camera); then
        p=$(parent_of "$dev")
        if [ "$p" != "$parent" ]; then
            parent="$p"
            echo "$parent" > "$STATE_FILE"
        fi
        if [ "$was_present" != "1" ]; then
            log "RealSense present at $dev (hub $parent)"
        fi
        was_present=1
        misses=0
        gap="$MIN_GAP"
    else
        if [ "$was_present" != "0" ]; then
            log "RealSense not enumerated"
        fi
        was_present=0
        misses=$((misses + 1))
        now=$(date +%s)
        if [ "$misses" -ge "$GRACE" ] && [ $((now - last_reset)) -ge "$gap" ]; then
            reset_hub "$parent"
            last_reset=$(date +%s)
            sleep "$SETTLE"
            if dev=$(find_camera); then
                log "recovered: RealSense back at $dev"
                gap="$MIN_GAP"
            else
                gap=$((gap * 2)); [ "$gap" -gt "$MAX_GAP" ] && gap="$MAX_GAP"
                log "still missing after reset, next try in ${gap}s (check cable / power if this repeats)"
            fi
            continue
        fi
    fi
    sleep "$INTERVAL"
done
