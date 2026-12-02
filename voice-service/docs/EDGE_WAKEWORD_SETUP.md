# Edge mode trên Orange Pi 5 Plus: mic USB + wake word "Hesta"

## Cách hoạt động
```
mic USB ─► MicStream (dò mic theo tên, resample → 16k, chunk 80ms)
        ─► AudioGate RMS (gần như 0 CPU; phòng im lặng thì dừng ở đây)
        ─► đoạn nói 0.25–8s? (dài hơn = TV/trò chuyện → bỏ, không chạy Whisper)
        ─► MFCC + DTW so với mẫu giọng "Hesta"/"Hesta ơi" đã ghi (numpy, vài ms, không Whisper)
        ─► loa: "Dạ, Hesta nghe" (mic tắt + xả buffer → bỏ luôn chữ "ơi")
        ─► AudioGate ─► Whisper small (2 luồng) ─► POST /api/voice/process (server.py :8001)
        ─► phát audio Hoài My server trả về qua loa Bluetooth (ffplay → PulseAudio/PipeWire)
```
- Không train model. Whisper/KWS có sẵn không nhận ra "Hesta" (đã đo 2026-12-01: Whisper ghi
  thành "hết bà/hẹp bà", sherpa-onnx KWS Anh/Trung gần như không bắt) → dùng mẫu giọng.
- Engine cũ (Whisper tiny + so khớp chữ) vẫn còn: `wake_word.engine: whisper`.
- Không train model. Không sửa server/web/app. Ngữ cảnh hội thoại + TTS cache do server giữ.
- Nói liền "Hesta bật đèn phòng khách" cũng chạy (one-shot, không phát "Hesta nghe").
- Server hỏi lại (needsFollowUp) → nghe tiếp tối đa 2 lượt, không cần gọi lại "Hesta".

## Cài trên Pi
```bash
sudo apt install -y libportaudio2 ffmpeg
cd <repo>/backend_hesta/voice-service && source venv/bin/activate
pip install -r requirements.txt
```

## Ghi mẫu giọng (mỗi người dùng, mỗi máy)
```bash
python scripts/edge_mic_check.py --enroll 5 --label hesta       # nói "Hesta" 5 lần
python scripts/edge_mic_check.py --enroll 5 --label hesta_oi    # nói "Hesta ơi" 5 lần
```
Mẫu lưu ở `wake_templates/<label>/` (gitignore — giọng người dùng, không commit).
Đo ngưỡng: thu `--wake 40 --save recordings --label hesta|hesta_oi|khac` rồi `--eval recordings`.

## Kiểm tra từng bước (chạy trên Pi, server.py đang chạy)
```bash
arecord -l                                          # tên mic USB
python scripts/edge_mic_check.py --list             # tên trong sounddevice → edge.mic.device
python scripts/edge_mic_check.py --levels 10        # im lặng 5s rồi nói 5s → chỉnh audio_gate.rms_threshold
python scripts/edge_mic_check.py --wake 60          # gọi "Hesta ơi" 10 lần + nói câu khác → tỉ lệ khớp, stt ms, %CPU
paplay /usr/share/sounds/alsa/Front_Center.wav      # loa Bluetooth phát được trong phiên user
python run.py --edge                                # chạy thật
```
Gửi lại kết quả `--levels` và `--wake` để chỉnh `rms_threshold`, `min_score`, ghim core.

## Đo ảnh hưởng tới fall detection
```bash
top -H -p $(pgrep -f "run.py --edge")              # luồng nào đang ăn CPU
ps -L -o tid,psr,pcpu,comm -p $(pgrep -f "run.py --edge")   # psr = core đang chạy
```
So FPS của ai_hesta khi edge tắt / bật-im lặng / bật-đang nói. RK3588: core 0–3 = A55, 4–7 = A76.
Sau khi đo, đặt `edge.wake_cpu_cores` / `edge.command_cpu_cores` trong `config/voice_config.yaml`.

## Chạy nền
Xem `deploy/hesta-voice-edge.service` (systemd **user** service, để có quyền phát loa Bluetooth).

## Lưu ý
- Nếu mở `hw:` báo "Device busy" (PipeWire/PulseAudio đang giữ mic): đặt `edge.mic.device: "pulse"`.
- Cần RAM thêm cho Whisper tiny + small chạy thường trực; nếu thiếu, đặt `command_idle_unload_s: 300`
  (lần gọi đầu sau khi giải phóng sẽ chậm hơn do phải nạp lại).
