# Thử thực địa HESTA Voice — 5 người nam miền Trung

Đề cố định cho mọi người (so sánh được giữa các tỉnh). Đáp án viết tay theo thiết bị thật của nhà mẫu, không lấy từ
kết quả hệ thống. Chấm offline bằng `scripts/score_field_test.py`, chỉ dùng số đo thật.

## Người tham gia

5 người, mỗi người một tỉnh: Huế, Quảng Bình, Quảng Trị, Quảng Nam, Kon Tum. Đức là 1 trong 5, dùng mã `duc2` (thư mục `duc` đã có bản thu cũ, dùng lại sẽ bị bỏ qua các câu trùng tên);
4 người còn lại đặt mã theo tỉnh:

| Tỉnh | Mã gợi ý | --province |
|---|---|---|
| Huế | hue2 | Hue |
| Quảng Bình | qb1 | QuangBinh |
| Quảng Trị | qt1 | QuangTri |
| Quảng Nam | qnam1 | QuangNam |
| Kon Tum | kt1 | KonTum |

Hỏi đồng ý trước khi thu: giọng chỉ lưu trên máy nhóm (thư mục gitignore), dùng để đo và báo cáo, xóa khi người đó yêu cầu.

## Trình tự cho mỗi người (~20 phút)

Chạy trên Pi (mic thật), trong `~/backend_hesta/voice-service`:

1. **Lượt 1 — gần, yên tĩnh** (cách mic ~50 cm, tắt TV/quạt): 3 câu đăng ký + 30 lần "Hét ta ơi" + 43 lệnh

       venv/bin/python scripts/collect_eval_set.py --speaker hue2 --region Trung --province Hue --only field

2. **Lượt 2 — xa, có tiếng nền** (cách mic ~2 m, bật TV hoặc nhạc vừa nghe): 43 lệnh

       venv/bin/python scripts/collect_eval_set.py --speaker hue2 --region Trung --province Hue --only field2

   Mỗi câu: Enter → nói → Enter. `s` bỏ qua, `q` thoát (chạy lại sẽ tiếp từ câu còn thiếu).
   Thu lại 1 câu: thêm `--redo fcmd_05` (lượt 2: `fcmd2_05`). Nói tự nhiên theo giọng quê, không cần đọc chuẩn.

3. **(Tùy chọn) Đổi vai trực tiếp trên web:** một người bấm "Thêm giọng" (Cài đặt → Giọng nói), người khác gọi
   "Hét ta ơi" 10 lần vào mic Pi, chủ nhà gọi 10 lần. Phần chấm offline (mục 3 báo cáo) đã tự đổi vai cho cả 5 người
   từ file thu ở bước 1, nên bước này chỉ để kiểm chứng trên hệ thống chạy thật.

## Đo wake nhầm (1 giờ, không ai gọi)

Để Pi thu nền liên tục (TV/nói chuyện bình thường trong phòng, không ai nói "Hét ta ơi"):

    venv/bin/python scripts/collect_eval_set.py --background tv --minutes 60

## Chấm điểm (trên laptop, sau khi chép về)

    scp -r hesta-pi:backend_hesta/voice-service/recordings/eval_set/{duc2,<mã 4 người>,_background} recordings/eval_set/
    python scripts/score_field_test.py --speakers duc2,<mã 4 người còn lại> --seen duc2

Giọng Đức đã nằm trong dữ liệu fine-tune lượt 2 → `--seen duc2` tách riêng nhóm “đã nghe” / “chưa nghe”.
Số dùng để chứng minh fine-tune phải lấy ở nhóm **chưa nghe** (model chưa từng nghe giọng người đó).

Báo cáo ra `docs/FIELD_TEST_REPORT.md`:
1. Hiểu đúng lệnh: A0/A (model gốc, fuzzy tắt/bật), C0/C (fine-tune, tắt/bật), mốc chữ gốc, WER; theo điều kiện, người, tỉnh, nhóm lệnh; bảng câu sai.
2. Wake word: tỉ lệ thức dậy trước và sau khi đăng ký (3 mẫu DTW từ 5 câu gọi đầu).
3. Xác thực giọng: mỗi người làm chủ nhà, 4 người còn lại làm người lạ → tỉ lệ nhận chủ nhà, người lạ lọt, EER.
4. Wake nhầm mỗi giờ trên file nền.

Lưu ý khi đọc số: chấm trên thiết bị của đúng nhà mẫu (`--home-id`, mặc định nhà 37fd02b2…). Mốc chữ gốc hiện là
**41/43** — 2 câu hệ thống chưa hiểu ngay cả khi chữ đúng (F08 "bật máy tính"; F40 câu có "răng… rứa").
Giữ nguyên trong đề để đo đúng hiện trạng. **Trước buổi thu phải đặt HESTA_HOME_ID trên Pi**, nếu không Pi sẽ lấy
cả thiết bị của nhà khác (VD "tắt đèn garage" từng tắt nhầm "led phòng khách" của nhà khác).

## 43 lệnh và đáp án

| # | Nhóm | Câu nói | Đáp án |
|---|---|---|---|
| F01 | Bật/tắt 1 thiết bị | bật đèn phòng khách | Đèn phòng khách → TURN_ON · được phép thêm: Đèn chiếu TV |
| F02 | Bật/tắt 1 thiết bị | tắt đèn phòng bếp | Đèn phòng bếp → TURN_OFF |
| F03 | Bật/tắt 1 thiết bị | bật đèn ngủ master | Đèn ngủ master → TURN_ON |
| F04 | Bật/tắt 1 thiết bị | tắt đèn garage | Đèn garage → TURN_OFF |
| F05 | Bật/tắt 1 thiết bị | bật đèn chiếu TV | Đèn chiếu TV → TURN_ON |
| F06 | Bật/tắt 1 thiết bị | bật quạt phòng khách | Quạt phòng khách → TURN_ON |
| F07 | Bật/tắt 1 thiết bị | tắt TV | TV → TURN_OFF |
| F08 | Bật/tắt 1 thiết bị | bật máy tính | Máy tính → TURN_ON |
| F09 | Bật/tắt 1 thiết bị | tắt máy bơm nước | Máy bơm nước → TURN_OFF |
| F10 | Bật/tắt 1 thiết bị | tắt ổ cắm phòng ngủ của con | Ổ Cắm Thông Minh HESTA PowerPlug v1 → TURN_OFF |
| F11 | Bật/tắt 1 thiết bị | bật điều hòa DAIKIN | Điều hòa DAIKIN → TURN_ON |
| F12 | Bật/tắt 1 thiết bị | bật đèn led RGB phòng con | Đèn led RGB phòng con → TURN_ON |
| F13 | Rèm, cửa | mở rèm phòng ngủ | Rèm phòng ngủ → OPEN/TURN_ON |
| F14 | Rèm, cửa | đóng rèm phòng ngủ | Rèm phòng ngủ → CLOSE/TURN_OFF |
| F15 | Rèm, cửa | mở cửa cuốn | Cửa cuốn → OPEN/TURN_ON |
| F16 | Rèm, cửa | đóng cửa chính phòng khách | Cửa chính phòng khách → CLOSE/TURN_OFF |
| F17 | Có giá trị (nhiệt độ, độ sáng, màu) | chỉnh điều hòa 25 độ | Điều hòa DAIKIN → SET_TEMPERATURE (temperature=25) |
| F18 | Có giá trị (nhiệt độ, độ sáng, màu) | tăng nhiệt độ điều hòa lên 2 độ | Điều hòa DAIKIN → INCREASE_TEMPERATURE (amount=2) |
| F19 | Có giá trị (nhiệt độ, độ sáng, màu) | đặt độ sáng đèn ngủ master 50 phần trăm | Đèn ngủ master → SET_BRIGHTNESS (brightness=50) |
| F20 | Có giá trị (nhiệt độ, độ sáng, màu) | đổi màu đèn led RGB phòng con sang màu đỏ | Đèn led RGB phòng con → SET_COLOR (color=đỏ) |
| F21 | Có giá trị (nhiệt độ, độ sáng, màu) | giảm độ sáng đèn ngủ master | Đèn ngủ master → DECREASE_BRIGHTNESS |
| F22 | Nhiều thiết bị 1 câu | bật đèn phòng khách và bật quạt phòng khách | Đèn phòng khách → TURN_ON · Quạt phòng khách → TURN_ON · được phép thêm: Đèn chiếu TV |
| F23 | Nhiều thiết bị 1 câu | tắt TV và tắt đèn chiếu TV | TV → TURN_OFF · Đèn chiếu TV → TURN_OFF |
| F24 | Nhiều thiết bị 1 câu | đóng cửa cuốn và tắt đèn garage | Cửa cuốn → CLOSE/TURN_OFF · Đèn garage → TURN_OFF |
| F25 | Nhiều thiết bị 1 câu | mở rèm phòng ngủ và tắt đèn ngủ master | Rèm phòng ngủ → OPEN/TURN_ON · Đèn ngủ master → TURN_OFF |
| F26 | Nhiều thiết bị 1 câu | bật đèn phòng bếp rồi tắt đèn phòng khách | Đèn phòng bếp → TURN_ON · Đèn phòng khách → TURN_OFF · được phép thêm: Đèn chiếu TV |
| F27 | Kịch bản | bật kịch bản Chúc ngủ ngon | Scene:Chúc ngủ ngon(ACTIVATE) → EXEC |
| F28 | Kịch bản | chạy kịch bản Về nhà | Scene:Về nhà(ACTIVATE) → EXEC |
| F29 | Kịch bản | tôi đi ngủ đây | Scene:Chúc ngủ ngon(ACTIVATE) → EXEC |
| F30 | Hẹn giờ | sau 10 phút tắt quạt phòng khách | Trả lời có: “hẹn giờ”, “quạt”, “10 phút” |
| F31 | Hẹn giờ | 20 phút nữa tắt điều hòa | Trả lời có: “hẹn giờ”, “điều hòa”, “20 phút” |
| F32 | Hỏi trạng thái | nhiệt độ phòng khách là bao nhiêu | Trả lời có: “nhiệt độ” |
| F33 | Hỏi trạng thái | độ ẩm trong nhà bao nhiêu | Trả lời có: “độ ẩm” |
| F34 | Hỏi trạng thái | cửa cuốn đang mở hay đóng | Trả lời có: “cửa cuốn”, “đang” |
| F35 | Nói tự nhiên / từ địa phương | tắt cái đèn phòng khách đi hỉ | Đèn phòng khách → TURN_OFF · được phép thêm: Đèn chiếu TV |
| F36 | Nói tự nhiên / từ địa phương | mở cửa cuốn ra cho tui với | Cửa cuốn → OPEN/TURN_ON |
| F37 | Nói tự nhiên / từ địa phương | nóng quá bật điều hòa lên đi | Điều hòa DAIKIN → TURN_ON |
| F38 | Nói tự nhiên / từ địa phương | tắt giùm cái TV đi | TV → TURN_OFF |
| F39 | Nói tự nhiên / từ địa phương | bật cái quạt phòng khách lên coi | Quạt phòng khách → TURN_ON |
| F40 | Nói tự nhiên / từ địa phương | răng đèn phòng bếp còn sáng rứa, tắt đi | Đèn phòng bếp → TURN_OFF |
| F41 | Kịch bản | bật kịch bản 1 | Scene:Chúc ngủ ngon(ACTIVATE) → EXEC |
| F42 | Kịch bản | tôi buồn ngủ quá | Scene:Chúc ngủ ngon(ACTIVATE) → EXEC |
| F43 | Nói tự nhiên / từ địa phương | tôi lạnh quá | Điều hòa DAIKIN → INCREASE_TEMPERATURE/TURN_OFF |
