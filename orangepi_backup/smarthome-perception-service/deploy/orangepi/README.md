# Chạy Camera AI trên Orange Pi và dùng từ app Hesta

```
 D455 ─USB─ Orange Pi 5 Plus (192.168.88.120)                     VPS 103.77.209.19
            hesta-perception.service                              nginx  https://api.hesta.homes/perception/
            uvicorn app.api:app  127.0.0.1:8000  ◄── tunnel ssh ──  127.0.0.1:18010   (chỉ cho qua khi có JWT hợp lệ)
            hesta-perception-tunnel.service   (Pi:8000 -> VPS:18010)          ▲
                                                                              │ HTTPS + Authorization: Bearer <JWT>
                                                                         App Hesta (Wi-Fi / 4G, không cần cáp)
```

* Perception service trên Pi giống hệt bản Windows: cùng `config/config.yaml`, cùng model, cùng dữ liệu `data/`
  (khuôn mặt, biển số...). Lệnh điều khiển thiết bị gửi tới `https://api.hesta.homes` (`.env` trên Pi).
* Mỗi camera AI là một tiến trình con do API bật / tắt (giống trên Windows). Pi không có màn hình nên service chạy
  trong màn hình ảo Xvfb (`xvfb-run`); hình AI vẫn phát vào app như cũ.
* Hình camera trong app đi qua WebSocket `/cameras/{key}/ws`: server chỉ gửi khung mới nhất sau khi app báo
  đã nhận khung trước, mạng chậm thì tự thu nhỏ hình (640 / 480 px). Nhờ vậy độ trễ luôn khoảng 0,1–0,3 giây
  thay vì dồn tới vài giây như MJPEG (`/stream`, vẫn giữ để dự phòng).
* Webcam UGREEN (`/dev/video0`) đang được `hesta-ai-camera.service` (phát hiện té ngã) dùng; perception dùng D455.

## Các file

| File | Cài ở đâu |
|---|---|
| `hesta-perception.service` | Pi: `/etc/systemd/system/` |
| `hesta-perception-tunnel.service` | Pi: `/etc/systemd/system/` (dùng chung khoá `~/.ssh/hesta_tunnel` của tunnel voice) |
| `nginx-hesta-perception.conf` | VPS: `/etc/nginx/snippets/hesta-perception.conf`, `include` trong server `api.hesta.homes` (`/etc/nginx/sites-available/hesta-api`) |
| `../../requirements-pi.txt` | Thư viện cho Python 3.10 ARM |

VPS: dòng khoá `pi-voice-tunnel` trong `/home/pitunnel/.ssh/authorized_keys` có thêm `permitlisten="127.0.0.1:18010"`.

## Cài lại từ đầu trên Pi

```bash
# từ Windows: copy code (không copy .venv)
cd smarthome-perception-service
tar --exclude=./.venv --exclude=./.git --exclude=__pycache__ --exclude=./images --exclude=./data/live -czf perception.tgz .
scp perception.tgz lamatrw@192.168.88.120:~

# trên Pi
mkdir -p ~/smarthome-perception-service && cd ~/smarthome-perception-service && tar xzf ~/perception.tgz
sudo apt-get install -y python3-tk xvfb
python3 -m venv .venv && .venv/bin/pip install -r requirements-pi.txt
# .env: như bản Windows nhưng BACKEND_BASE_URL / SYNA_BACKEND_BASE_URL = https://api.hesta.homes
sudo cp deploy/orangepi/*.service /etc/systemd/system/ && sudo systemctl daemon-reload
sudo systemctl enable --now hesta-perception hesta-perception-tunnel
```

## Cập nhật code lên Pi

Chỉ copy lại thư mục `app/` (và `config/` nếu có đổi), rồi khởi động lại:

```bash
scp -r app config lamatrw@192.168.88.120:~/smarthome-perception-service/
ssh lamatrw@192.168.88.120 "sudo systemctl restart hesta-perception"
```

## Thông báo cử chỉ qua loa Bluetooth

Camera cử chỉ đọc "Đã bật Đèn trần Phòng khách.", "Đã chọn Đèn ngủ.", "Đã bật điều khiển cử chỉ."... qua loa
Bluetooth đang nối với Pi, cùng giọng với Voice AI (`app/announce.py`, cấu hình `config.yaml` → `gesture.announce`).

* Âm thanh lấy từ voice-service trên Pi (`http://127.0.0.1:8001/api/voice/tts`); voice-service tắt thì dùng Google TTS.
  Câu đã đọc lưu ở `data/tts_cache/` nên lần sau phát ngay.
* Phát bằng `ffplay` qua PipeWire/PulseAudio của user `lamatrw` (giống `hesta-voice-edge`). Service hệ thống không có
  `XDG_RUNTIME_DIR`, code tự trỏ về `/run/user/<uid>` → cần `loginctl enable-linger lamatrw` (đã bật cho voice edge).
* Tắt: `GESTURE_ANNOUNCE=0` trong `.env`.

```bash
# trên Pi: kiểm tra loa từ đúng môi trường của service
which ffplay || sudo apt-get install -y ffmpeg
curl -s -o /tmp/t.mp3 -w "%{http_code}\n" "http://127.0.0.1:8001/api/voice/tts?text=Xin%20ch%C3%A0o"   # 200
XDG_RUNTIME_DIR=/run/user/$(id -u) ffplay -nodisp -autoexit -loglevel quiet /tmp/t.mp3                # nghe được
journalctl -u hesta-perception -f | grep -i "loa\|announce"   # "Thông báo bằng loa: BẬT ..." khi bật camera cử chỉ
```

## Kiểm tra / sửa lỗi

```bash
# trên Pi
systemctl status hesta-perception hesta-perception-tunnel
journalctl -u hesta-perception -f                    # log API + tiến trình camera
curl -s http://127.0.0.1:8000/cameras | head -c 300  # phải có "realsense":true
# trên VPS
ss -tlnp | grep 18010                                # tunnel đang nối
curl -s -o /dev/null -w "%{http_code}\n" https://api.hesta.homes/perception/cameras   # 401 = đúng (chưa có token)
```

| Triệu chứng | Nguyên nhân thường gặp |
|---|---|
| App báo 502 | Tunnel chưa nối (`systemctl restart hesta-perception-tunnel` trên Pi) hoặc service chết |
| App báo 401 | Chưa đăng nhập / token hết hạn và không làm mới được: đăng xuất rồi đăng nhập lại |
| `"realsense": false` | Rút / cắm lại D455 (cắm cổng USB 3, màu xanh) rồi `sudo systemctl restart hesta-perception` |
| Cử chỉ chạy nhưng loa im | `journalctl -u hesta-perception` tìm "Thông báo bằng loa" / "Không tìm thấy lệnh phát"; loa Bluetooth chưa nối (`bluetoothctl info`); thử lệnh ffplay ở mục trên |
| Camera AI không lên hình | Xem nhật ký tiến trình trong app (nút nhật ký) hoặc `journalctl -u hesta-perception` |
