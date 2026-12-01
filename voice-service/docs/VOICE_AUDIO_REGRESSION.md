# Báo cáo test giọng thật — audio (2026-12-02 05:32:12)

- Cấu hình STT: `{'engine': 'sherpa_zipformer', 'model': 'models/stt/sherpa-onnx-zipformer-vi-int8-2025-04-20', 'cpu_threads': 2, 'decoding': 'modified_beam_search'}`
- **Whisper giữ đúng lệnh: 50/51 (98%)** (kết quả từ chữ Whisper nghe được trùng với kết quả từ chữ gốc)
- Thời gian Whisper: trung bình 64 ms, p95 93 ms (máy chạy test, không phải Pi)
- WER trung bình (so với câu gốc, sau khi bỏ dấu câu): 0.26

| Nhóm | Khớp |
|---|---|
| 0. DB AIR_CONDITIONER | 3/4 |
| 0. DB CURTAIN | 3/3 |
| 0. DB DOOR | 2/2 |
| 0. DB FAN | 2/2 |
| 0. DB LED_RGB | 5/5 |
| 0. DB LIGHT | 18/18 |
| 0. DB ROLLING_DOOR | 3/3 |
| 0. DB SCENE | 6/6 |
| 0. DB SMART_PLUG | 4/4 |
| 0. DB TV | 2/2 |
| 0. DB WATER_PUMP | 2/2 |

## Câu Whisper làm hỏng

| ID | Câu gốc | Whisper nghe | Sau sửa lỗi | Phản hồi (Whisper) | Phản hồi đúng (chữ gốc) |
|---|---|---|---|---|---|
| DB-040 | tắt điều hòa DAIKIN | điều hòa | điều hòa | Đã bật điều hòa | Đã tắt điều hòa phòng ngủ của con |
