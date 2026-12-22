# Báo cáo thử thực địa HESTA Voice (2026-12-21 16:05:47)

Số đo thật từ file thu âm, chấm offline bằng `scripts/score_field_test.py`; đề và đáp án trong `scripts/field_test_spec.py`.

Người tham gia: duc2 (Hue), phong (QuangTri), quan (QuangNam), toan (QuangBinh), viet (KonTum)

- Điều kiện c1: Gần, yên tĩnh: cách mic ~50 cm, không bật TV/quạt
- Điều kiện c2: Xa, có tiếng nền: cách mic ~2 m, bật TV hoặc nhạc vừa nghe

## 1. Hiểu đúng lệnh

- Mốc chữ gốc (đưa đúng câu mẫu vào pipeline, không qua STT): 410/429 (95.6%) — phần còn thiếu là lỗi hiểu lệnh, không phải lỗi nghe.

- WER = tỉ lệ lỗi từ. Câu lỗi từ = câu STT nghe sai ít nhất 1 từ. “Lỗi từ nhưng vẫn đúng lệnh” = câu nghe sai từ mà hệ thống vẫn thực hiện đúng (nhờ fuzzy/NLU). Sai lệnh = hệ thống làm sai hoặc không làm.

| Cấu hình | Model | Fuzzy | WER | Câu lỗi từ | Lỗi từ nhưng vẫn đúng lệnh | Đúng lệnh | Sai lệnh |
|---|---|---|---|---|---|---|---|
| A0 | gốc | tắt | 0.176 | 234/429 (54.5%) | 146/234 (62.4%) | 327/429 (76.2%) | 102/429 (23.8%) |
| A | gốc | bật | 0.176 | 234/429 (54.5%) | 170/234 (72.6%) | 351/429 (81.8%) | 78/429 (18.2%) |
| C0 | fine-tune | tắt | 0.090 | 136/429 (31.7%) | 98/136 (72.1%) | 377/429 (87.9%) | 52/429 (12.1%) |
| C | fine-tune | bật | 0.090 | 136/429 (31.7%) | 104/136 (76.5%) | 383/429 (89.3%) | 46/429 (10.7%) |

Giọng đã có trong dữ liệu fine-tune: duc2 — xem dòng “chua_nghe” để đánh giá công bằng (người model chưa từng nghe).

### Theo nhóm người (đã/chưa có trong dữ liệu train)

| Nhóm người (đã/chưa có trong dữ liệu train) | Chữ gốc | A0 | A | C0 | C |
|---|---|---|---|---|---|
| chua_nghe | 328/343 (95.6%) | 262/343 (76.4%) | 280/343 (81.6%) | 303/343 (88.3%) | 306/343 (89.2%) |
| da_nghe | 82/86 (95.3%) | 65/86 (75.6%) | 71/86 (82.6%) | 74/86 (86.0%) | 77/86 (89.5%) |

### Theo điều kiện

| Điều kiện | Chữ gốc | A0 | A | C0 | C |
|---|---|---|---|---|---|
| c1 | 205/214 (95.8%) | 161/214 (75.2%) | 175/214 (81.8%) | 190/214 (88.8%) | 193/214 (90.2%) |
| c2 | 205/215 (95.3%) | 166/215 (77.2%) | 176/215 (81.9%) | 187/215 (87.0%) | 190/215 (88.4%) |

### Theo người nói

| Người nói | Chữ gốc | A0 | A | C0 | C |
|---|---|---|---|---|---|
| duc2 | 82/86 (95.3%) | 65/86 (75.6%) | 71/86 (82.6%) | 74/86 (86.0%) | 77/86 (89.5%) |
| phong | 82/86 (95.3%) | 71/86 (82.6%) | 73/86 (84.9%) | 77/86 (89.5%) | 78/86 (90.7%) |
| quan | 82/86 (95.3%) | 53/86 (61.6%) | 62/86 (72.1%) | 76/86 (88.4%) | 77/86 (89.5%) |
| toan | 82/85 (96.5%) | 62/85 (72.9%) | 68/85 (80.0%) | 72/85 (84.7%) | 73/85 (85.9%) |
| viet | 82/86 (95.3%) | 76/86 (88.4%) | 77/86 (89.5%) | 78/86 (90.7%) | 78/86 (90.7%) |

### Theo tỉnh

| Tỉnh | Chữ gốc | A0 | A | C0 | C |
|---|---|---|---|---|---|
| Hue | 82/86 (95.3%) | 65/86 (75.6%) | 71/86 (82.6%) | 74/86 (86.0%) | 77/86 (89.5%) |
| KonTum | 82/86 (95.3%) | 76/86 (88.4%) | 77/86 (89.5%) | 78/86 (90.7%) | 78/86 (90.7%) |
| QuangBinh | 82/85 (96.5%) | 62/85 (72.9%) | 68/85 (80.0%) | 72/85 (84.7%) | 73/85 (85.9%) |
| QuangNam | 82/86 (95.3%) | 53/86 (61.6%) | 62/86 (72.1%) | 76/86 (88.4%) | 77/86 (89.5%) |
| QuangTri | 82/86 (95.3%) | 71/86 (82.6%) | 73/86 (84.9%) | 77/86 (89.5%) | 78/86 (90.7%) |

### Theo nhóm lệnh

| Nhóm lệnh | Chữ gốc | A0 | A | C0 | C |
|---|---|---|---|---|---|
| Bật/tắt 1 thiết bị | 110/120 (91.7%) | 93/120 (77.5%) | 98/120 (81.7%) | 107/120 (89.2%) | 107/120 (89.2%) |
| Có giá trị (nhiệt độ, độ sáng, màu) | 50/50 (100.0%) | 40/50 (80.0%) | 41/50 (82.0%) | 50/50 (100.0%) | 50/50 (100.0%) |
| Hẹn giờ | 20/20 (100.0%) | 12/20 (60.0%) | 12/20 (60.0%) | 19/20 (95.0%) | 19/20 (95.0%) |
| Hỏi trạng thái | 30/30 (100.0%) | 23/30 (76.7%) | 23/30 (76.7%) | 15/30 (50.0%) | 15/30 (50.0%) |
| Kịch bản | 50/50 (100.0%) | 49/50 (98.0%) | 49/50 (98.0%) | 44/50 (88.0%) | 45/50 (90.0%) |
| Nhiều thiết bị 1 câu | 50/50 (100.0%) | 39/50 (78.0%) | 39/50 (78.0%) | 48/50 (96.0%) | 48/50 (96.0%) |
| Rèm, cửa | 40/40 (100.0%) | 24/40 (60.0%) | 38/40 (95.0%) | 39/40 (97.5%) | 40/40 (100.0%) |
| Nói tự nhiên / từ địa phương | 60/69 (87.0%) | 47/69 (68.1%) | 51/69 (73.9%) | 55/69 (79.7%) | 59/69 (85.5%) |

### Câu sai ở cấu hình cuối (C)

| Người | File | Câu mẫu | STT nghe | Lý do |
|---|---|---|---|---|
| duc2 | fcmd2_08.wav | bật máy tính | bật máy tính | thiếu: Máy tính |
| duc2 | fcmd2_28.wav | chạy kịch bản Về nhà | trái kịch bản về nhà | thiếu: Scene:Về nhà(ACTIVATE); thừa/sai: Scene:Về nhà(DEACTIVATE) |
| duc2 | fcmd2_34.wav | cửa cuốn đang mở hay đóng | cửa cuốn đang mở hãy đóng | câu trả lời thiếu: cửa cuốn, đang |
| duc2 | fcmd2_40.wav | răng đèn phòng bếp còn sáng rứa, tắt đi | đèn phòng khách còn sáng rứa tắt đi | thiếu: Đèn phòng bếp |
| duc2 | fcmd_08.wav | bật máy tính | bật máy tính | thiếu: Máy tính |
| duc2 | fcmd_28.wav | chạy kịch bản Về nhà | tra kịch bản về nhà | thiếu: Scene:Về nhà(ACTIVATE); thừa/sai: Scene:Về nhà(DEACTIVATE) |
| duc2 | fcmd_34.wav | cửa cuốn đang mở hay đóng | cửa cuốn đang mở hãy đóng | câu trả lời thiếu: cửa cuốn, đang |
| duc2 | fcmd_38.wav | tắt giùm cái TV đi | tắt giùm cả ti vi đi | thiếu: TV; thừa/sai: TV |
| duc2 | fcmd_40.wav | răng đèn phòng bếp còn sáng rứa, tắt đi | trong phòng bếp còn sáng rứa tắt đi | thiếu: Đèn phòng bếp |
| phong | fcmd2_08.wav | bật máy tính | bật máy tính | thiếu: Máy tính |
| phong | fcmd2_33.wav | độ ẩm trong nhà bao nhiêu | độ sáng trong nhà là bao nhiêu | câu trả lời thiếu: độ ẩm |
| phong | fcmd2_34.wav | cửa cuốn đang mở hay đóng | cửa cuốn đang mở hãy đóng | câu trả lời thiếu: cửa cuốn, đang |
| phong | fcmd2_40.wav | răng đèn phòng bếp còn sáng rứa, tắt đi | răng đèn phòng bếp còn sáng rứa tắt đi | thiếu: Đèn phòng bếp |
| phong | fcmd_08.wav | bật máy tính | bật máy tính | thiếu: Máy tính |
| phong | fcmd_28.wav | chạy kịch bản Về nhà | trái kịch bản về nhà | thiếu: Scene:Về nhà(ACTIVATE); thừa/sai: Scene:Về nhà(DEACTIVATE) |
| phong | fcmd_34.wav | cửa cuốn đang mở hay đóng | cửa cuốn đang mở hãy đóng | câu trả lời thiếu: cửa cuốn, đang |
| phong | fcmd_40.wav | răng đèn phòng bếp còn sáng rứa, tắt đi | răng đèn phòng bếp còn sáng rứa tắt đi | thiếu: Đèn phòng bếp |
| quan | fcmd2_08.wav | bật máy tính | bật máy tính | thiếu: Máy tính |
| quan | fcmd2_22.wav | bật đèn phòng khách và bật quạt phòng khách | bật đèn phòng khách và bật quạt phòng con | thiếu: Quạt phòng khách |
| quan | fcmd2_28.wav | chạy kịch bản Về nhà | tắt kịch bản về nhà | thiếu: Scene:Về nhà(ACTIVATE); thừa/sai: Scene:Về nhà(DEACTIVATE) |
| quan | fcmd2_34.wav | cửa cuốn đang mở hay đóng | cửa cuốn đang mở hãy đóng | câu trả lời thiếu: cửa cuốn, đang |
| quan | fcmd2_40.wav | răng đèn phòng bếp còn sáng rứa, tắt đi | đèn phòng bếp còn sáng rứa tắt đi | thiếu: Đèn phòng bếp |
| quan | fcmd_02.wav | tắt đèn phòng bếp | tắt đèn phòng khách tắt đèn phòng bếp | thừa/sai: Đèn chiếu TV, Đèn phòng khách |
| quan | fcmd_08.wav | bật máy tính | bật máy tính | thiếu: Máy tính |
| quan | fcmd_34.wav | cửa cuốn đang mở hay đóng | cửa cuốn đang mở hãy đóng | câu trả lời thiếu: cửa cuốn, đang |
| quan | fcmd_40.wav | răng đèn phòng bếp còn sáng rứa, tắt đi | răng đèn phòng bếp còn sáng rứa tắt đi | thiếu: Đèn phòng bếp |
| toan | fcmd2_06.wav | bật quạt phòng khách | tắt quạt phòng khách | thiếu: Quạt phòng khách; thừa/sai: Quạt phòng khách |
| toan | fcmd2_08.wav | bật máy tính | bật máy tính | thiếu: Máy tính |
| toan | fcmd2_26.wav | bật đèn phòng bếp rồi tắt đèn phòng khách | bật đèn phòng bếp rồi tắt đèn phòng bếp | thiếu: Đèn phòng khách; thừa/sai: Đèn phòng bếp |
| toan | fcmd2_28.wav | chạy kịch bản Về nhà | trả kịch bản về nhà | thiếu: Scene:Về nhà(ACTIVATE); thừa/sai: Scene:Về nhà(DEACTIVATE) |
| toan | fcmd2_30.wav | sau 10 phút tắt quạt phòng khách | sáu mươi phút tắt quạt phòng khách | điều khiển thiết bị trong khi lẽ ra chỉ trả lời/hẹn giờ |
| toan | fcmd2_33.wav | độ ẩm trong nhà bao nhiêu | độ sáng trong nhà là bao nhiêu | câu trả lời thiếu: độ ẩm |
| toan | fcmd2_34.wav | cửa cuốn đang mở hay đóng | cửa cuốn đang mở hãy đóng | câu trả lời thiếu: cửa cuốn, đang |
| toan | fcmd2_40.wav | răng đèn phòng bếp còn sáng rứa, tắt đi | đèn phòng bếp còn sáng rứa tắt đi | thiếu: Đèn phòng bếp |
| toan | fcmd_02.wav | tắt đèn phòng bếp | tắt đèn phòng khách | thiếu: Đèn phòng bếp; thừa/sai: Đèn chiếu TV, Đèn phòng khách |
| toan | fcmd_08.wav | bật máy tính | bật máy tính | thiếu: Máy tính |
| toan | fcmd_33.wav | độ ẩm trong nhà bao nhiêu | độ sáng trong nhà bao nhiêu | câu trả lời thiếu: độ ẩm |
| toan | fcmd_34.wav | cửa cuốn đang mở hay đóng | cửa cuốn đang mở hãy đóng | câu trả lời thiếu: cửa cuốn, đang |
| viet | fcmd2_08.wav | bật máy tính | bật máy tính | thiếu: Máy tính |
| viet | fcmd2_33.wav | độ ẩm trong nhà bao nhiêu | độ sáng trong nhà là bao nhiêu | câu trả lời thiếu: độ ẩm |
| viet | fcmd2_34.wav | cửa cuốn đang mở hay đóng | cửa cuốn đang mở ai đóng | câu trả lời thiếu: cửa cuốn, đang |
| viet | fcmd2_40.wav | răng đèn phòng bếp còn sáng rứa, tắt đi | răng đèn phòng bếp còn sáng rớ tắt đi | thiếu: Đèn phòng bếp |
| viet | fcmd_08.wav | bật máy tính | bật máy tính | thiếu: Máy tính |
| viet | fcmd_33.wav | độ ẩm trong nhà bao nhiêu | độ sáng trong nhà bao nhiêu | câu trả lời thiếu: độ ẩm |
| viet | fcmd_34.wav | cửa cuốn đang mở hay đóng | cửa cuốn đang mở ai đóng | câu trả lời thiếu: cửa cuốn, đang |
| viet | fcmd_40.wav | răng đèn phòng bếp còn sáng rứa, tắt đi | răng đèn phòng bếp còn sáng rứa tắt đi | thiếu: Đèn phòng bếp |
