# HESTA Production Deployment

VPS: `root@103.77.209.19` (alias: `hesta`) | Landing: `https://hesta.homes` (repo hesta_landingpage) | Dashboard: `https://dashboard.hesta.homes` (Vercel, repo frontend_hesta)

## 1. Kiến trúc
- **Nginx (Host):** Phục vụ landing (`hesta.homes`) từ `/var/www/hesta-landing`; `api.hesta.homes` reverse proxy toàn bộ tới backend (`127.0.0.1:8080`).
- **Docker Compose (`/opt/hesta`):**
  - `backend`: Chạy `app.jar` trên `eclipse-temurin:21-jre` (`127.0.0.1:8080`).
  - `recommendation`: Build từ source (`127.0.0.1:8000`).
  - `mosquitto`: Public port `1883`, xác thực mật khẩu user `hesta`.
  - `redis`: Image `redis:7-alpine`, bảo vệ bằng mật khẩu (`127.0.0.1:6379`).
- **CI/CD (GitHub Actions):** Push `main` tự build, test và deploy; `develop`/PR chỉ chạy CI. Cần cấu hình Secrets ở cả 2 repo: `VPS_HOST`, `VPS_USER`, `VPS_SSH_KEY`.

## 2. Secrets
Tuyệt đối không lưu vào Git. Secrets chỉ nằm trên VPS tại:
- `/opt/hesta/.env` (Backend, Redis, Mosquitto)
- `/opt/hesta/.env.recommendation` (Recommendation service)

## 3. Lệnh hay dùng
Truy cập VPS: `ssh hesta` (hoặc `ssh root@103.77.209.19`), thư mục làm việc: `cd /opt/hesta`.

- **Xem logs:**
  ```bash
  docker compose logs -f [backend|recommendation|mosquitto|redis]
  ```
- **Khởi động / Restart:**
  ```bash
  docker compose up -d                  # Chạy/cập nhật toàn bộ stack
  docker compose restart <service_name> # Khởi động lại 1 container
  ```
- **Thêm Mosquitto user:**
  ```bash
  docker run --rm -v /opt/hesta/mosquitto:/m eclipse-mosquitto:2.0.18 mosquitto_passwd -b /m/passwd <username> <password>
  docker compose restart mosquitto
  ```
- **SSL Certificate:** Certbot tự động gia hạn (kiểm tra thử với `certbot renew --dry-run`).

## 4. Camera phát hiện té ngã

- Trên Orange Pi, thiết lập tunnel camera riêng từ `127.0.0.1:5000` đến `127.0.0.1:18003` trên VPS. Tunnel voice tiếp tục dùng cổng `18001`.
- Trên VPS, đặt `HESTA_FALL_CAMERA_HOME_ID` trong `/opt/hesta/.env` bằng UUID nhà sở hữu camera. Khi để trống, backend từ chối quyền truy cập camera từ xa.
- Chạy `vps_camera_relay.py` trên VPS với cổng `18002` chỉ bind loopback. Nếu Edge AI cấu hình `HESTA_EDGE_API_KEY`, truyền cùng giá trị vào môi trường relay để các thao tác xác nhận và mô phỏng sự kiện hoạt động.
- Cập nhật virtual host HTTPS của API và voice theo hai file Nginx trong thư mục này. Khai báo `map` của camera trong ngữ cảnh `http` đúng một lần. Kiểm tra `nginx -t` trước khi reload. Đường dẫn camera mới nằm dưới `/api/v1/homes/{homeId}/fall-camera/`. Các bản web và app còn gọi `/cam` hoặc `/camera` trên host voice cần được cập nhật.
- Xác nhận camera và voice hoạt động sau khi chuyển tuyến. Kiểm tra thành viên xem được camera, tài khoản ngoài nhà nhận `403`, đường dẫn camera cũ nhận `404`, và voice vẫn xử lý lệnh.

## 5. Rollback
Khi cần khôi phục phiên bản cũ, vào tab **Actions** trên GitHub:
1. Chọn workflow run thành công gần nhất trên nhánh `main`.
2. Bấm **Re-run all jobs** để kích hoạt deploy lại bản phát hành ổn định đó.
