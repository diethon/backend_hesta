#!/usr/bin/env bash
MAC="XX:XX:XX:XX:XX:XX"
LAST_CARD=""

while true; do
  # 1. Giữ loa BT3401 kết nối ở chuẩn A2DP 75%
  bluetoothctl power on >/dev/null 2>&1 || true
  if ! bluetoothctl info "$MAC" 2>/dev/null | grep -q "Connected: yes"; then
    bluetoothctl connect "$MAC" >/dev/null 2>&1 || true
    sleep 2
  fi
  pactl set-card-profile bluez_card.B9_A4_0B_50_6E_69 a2dp_sink >/dev/null 2>&1 || true
  SINK=$(pactl list short sinks 2>/dev/null | awk '/bluez_sink/ {print $2; exit}')
  if [ -n "$SINK" ]; then
    CUR=$(pactl get-default-sink 2>/dev/null || true)
    if [ "$CUR" != "$SINK" ]; then
      pactl set-default-sink "$SINK" >/dev/null 2>&1 || true
      pactl set-sink-mute "$SINK" 0 >/dev/null 2>&1 || true
      pactl set-sink-volume "$SINK" 75% >/dev/null 2>&1 || true
    fi
  fi

  # 2. Tự tắt/bật hesta-voice-edge khi rút/cắm nóng mic AB13X
  USB_CARD=$(arecord -l 2>/dev/null | awk -F'[: ]+' '/AB13X/ {print $2; exit}')
  if [ -z "$USB_CARD" ]; then
    if systemctl --user is-active --quiet hesta-voice-edge.service; then
      systemctl --user kill -s KILL hesta-voice-edge.service 2>/dev/null || true
      systemctl --user stop hesta-voice-edge.service 2>/dev/null || true
    fi
    LAST_CARD=""
  else
    amixer -c "$USB_CARD" sset Mic 75% >/dev/null 2>&1 || true
    for CARD in $(pactl list short cards 2>/dev/null | awk '/alsa_card\.usb/ {print $2}'); do
      pactl set-card-profile "$CARD" off >/dev/null 2>&1 || true
    done
    if [ "$USB_CARD" != "$LAST_CARD" ] || ! systemctl --user is-active --quiet hesta-voice-edge.service; then
      sleep 1
      systemctl --user reset-failed hesta-voice-edge.service 2>/dev/null || true
      systemctl --user restart hesta-voice-edge.service 2>/dev/null || true
      LAST_CARD="$USB_CARD"
    fi
  fi

  sleep 4
done
