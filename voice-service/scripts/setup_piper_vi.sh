#!/usr/bin/env bash
# HESTA Voice Service — Cài đặt Piper Neural TTS Offline tiếng Việt cho Orange Pi (ARM64 / Linux)
# Giúp Voice AI phát âm tiếng Việt mượt (~120ms) ngay cả khi mất Internet!
#
# Cách chạy trên Orange Pi:
#   cd ~/backend_hesta/voice-service
#   bash scripts/setup_piper_vi.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
PIPER_DIR="${ROOT_DIR}/assets/piper"
MODEL_NAME="vi_VN-vais1000-medium.onnx"
MODEL_URL="https://huggingface.co/rhasspy/piper-voices/resolve/main/vi/vi_VN/vais1000/medium/vi_VN-vais1000-medium.onnx"
CONFIG_URL="${MODEL_URL}.json"

echo "=== HESTA Piper Offline Vietnamese TTS Setup ==="
mkdir -p "${PIPER_DIR}"

if [ -x "${ROOT_DIR}/venv/bin/pip" ]; then
    PIP_BIN="${ROOT_DIR}/venv/bin/pip"
    PY_BIN="${ROOT_DIR}/venv/bin/python"
else
    PIP_BIN="pip3"
    PY_BIN="python3"
fi

echo "[1/3] Cài đặt piper-tts và onnxruntime..."
"${PIP_BIN}" install --upgrade piper-tts onnxruntime

echo "[2/3] Tải model giọng tiếng Việt (${MODEL_NAME})..."
if [ ! -f "${PIPER_DIR}/${MODEL_NAME}" ]; then
    curl -fL --progress-bar -o "${PIPER_DIR}/${MODEL_NAME}" "${MODEL_URL}"
else
    echo "  -> Đã có sẵn ${PIPER_DIR}/${MODEL_NAME}, bỏ qua tải lại."
fi

if [ ! -f "${PIPER_DIR}/${MODEL_NAME}.json" ]; then
    curl -fL --progress-bar -o "${PIPER_DIR}/${MODEL_NAME}.json" "${CONFIG_URL}"
else
    echo "  -> Đã có sẵn ${PIPER_DIR}/${MODEL_NAME}.json, bỏ qua tải lại."
fi

echo "[3/3] Kiểm tra tổng hợp giọng nói offline..."
"${PY_BIN}" - <<'PYEOF'
import time
from pathlib import Path
from app.tts_manager import TTSManager

tts = TTSManager()
assert tts.is_piper_ready, "Piper model chưa sẵn sàng!"
t0 = time.perf_counter()
wav = tts._synthesize_piper_sync("Hệ thống trợ lý giọng nói HESTA đã sẵn sàng ngoại tuyến.")
dt_ms = (time.perf_counter() - t0) * 1000
assert len(wav) > 1024, f"WAV output quá nhỏ: {len(wav)} bytes"
print(f"OK! Piper Offline TTS hoạt động tốt: {len(wav)} bytes trong {dt_ms:.0f}ms")
PYEOF

echo "=== Hoàn tất! Khởi động lại service: sudo systemctl restart hesta-voice ==="
