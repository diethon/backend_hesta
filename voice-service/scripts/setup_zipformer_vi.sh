#!/usr/bin/env bash
# HESTA Voice Service — Tải model STT Offline tiếng Việt Sherpa-ONNX Zipformer INT8 (70.000 giờ)
# Chạy siêu nhanh trên CPU Orange Pi 5 Plus (~60-120ms/câu thay vì ~3.100ms của Whisper small), ~73MB.
#
# Cách chạy trên Orange Pi:
#   cd ~/backend_hesta/voice-service
#   bash scripts/setup_zipformer_vi.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
MODEL_DIR="${ROOT_DIR}/models/stt/sherpa-onnx-zipformer-vi-int8-2025-04-20"
BASE_URL="https://huggingface.co/csukuangfj/sherpa-onnx-zipformer-vi-int8-2025-04-20/resolve/main"

echo "=== HESTA Sherpa-ONNX Zipformer VI (70k h INT8) Setup ==="
mkdir -p "${MODEL_DIR}"

if [ -x "${ROOT_DIR}/venv/bin/pip" ]; then
    PIP_BIN="${ROOT_DIR}/venv/bin/pip"
    PY_BIN="${ROOT_DIR}/venv/bin/python"
else
    PIP_BIN="pip3"
    PY_BIN="python3"
fi

echo "[1/3] Kiểm tra cài đặt sherpa-onnx..."
"${PY_BIN}" -c "import sherpa_onnx" 2>/dev/null || "${PIP_BIN}" install --upgrade sherpa-onnx

echo "[2/3] Tải 4 file model INT8 (~73MB) vào ${MODEL_DIR}..."
for FN in tokens.txt decoder-epoch-12-avg-8.onnx encoder-epoch-12-avg-8.int8.onnx joiner-epoch-12-avg-8.int8.onnx; do
    if [ ! -f "${MODEL_DIR}/${FN}" ]; then
        echo "  -> Tải ${FN}..."
        curl -fL --progress-bar -o "${MODEL_DIR}/${FN}" "${BASE_URL}/${FN}"
    else
        echo "  -> Đã có sẵn ${FN}, bỏ qua."
    fi
done

echo "[3/3] Kiểm tra load model..."
"${PY_BIN}" - <<'PYEOF'
import time
import numpy as np
from app.stt import SpeechToText, STTConfig

stt = SpeechToText(STTConfig(
    engine="sherpa_zipformer",
    model_dir="models/stt/sherpa-onnx-zipformer-vi-int8-2025-04-20",
    cpu_threads=2,
))
t0 = time.perf_counter()
stt.load_model()
res = stt.transcribe(np.zeros(16000, dtype=np.int16))
print(f"OK! Zipformer VI sẵn sàng (load {(time.perf_counter()-t0)*1000:.0f}ms, test silence={res.text!r})")
PYEOF

echo "=== Hoàn tất! Chạy thử: python run.py --edge ==="
