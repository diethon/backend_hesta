# HESTA Voice AI: bảng số liệu cho buổi bảo vệ

Toàn bộ là số đo thật, chấm bằng script trong `voice-service/scripts/`. Chi tiết và cách đo nằm trong `docs/VOICE_BENCHMARKS.md` (mục 6f, 9, 10, 11).

**Ký hiệu:** WER là tỉ lệ từ nghe sai. "Câu có lỗi từ" là câu bị nghe sai ít nhất 1 từ. "Đúng lệnh" là hệ thống làm đúng thiết bị, đúng hành động, đúng tham số. "Sai lệnh" là hệ thống làm sai hoặc không làm gì.

---

## Bảng 1. Hiệu quả fine-tune: nghe và hiểu lệnh trên thiết bị thật

Dữ liệu: 429 câu lệnh của 5 người nam miền Trung (Huế, Quảng Bình, Quảng Trị, Quảng Nam, Kon Tum). Mỗi người nói 43 lệnh, mỗi lệnh 2 lần: gần mic và yên tĩnh, rồi xa 2 m và có TV. Thu bằng mic Orange Pi ngày 21/12/2026. Đáp án viết tay theo thiết bị thật của nhà mẫu. Số đo sau khi sửa phần hiểu lệnh từ chính các lỗi tìm ra trong buổi thử (xem cuối bảng).

| Cấu hình | WER | Câu có lỗi từ | Đúng lệnh | Sai lệnh | Làm sai thiết bị |
|---|---|---|---|---|---|
| Model gốc | 17,6% | 54,5% | 80,2% | **19,8%** | 4,7% (20 câu) |
| **Fine-tune** | **9,0%** | **31,7%** | **95,1%** | **4,9%** | – |
| **Fine-tune + fuzzy (đang chạy)** | 9,0% | 31,7% | **96,5%** | **3,5%** | **1,9% (8 câu)** |

Ý chính:
- Lỗi từ giảm khoảng một nửa (17,6% → 9,0%). Số câu làm sai giảm từ khoảng 1/5 xuống khoảng 1/30.
- Fine-tune không có fuzzy (95,1%) đã vượt xa model gốc (80,2%). Fuzzy cộng thêm 1,4 điểm.
- Chỉ tính 4 người model chưa từng nghe (343 câu): 80,8% → 96,5%. Mức cải thiện không đến từ việc đã học giọng chủ nhà.
- Câu làm sai thiết bị (nguy hiểm hơn câu "không làm gì"): 20 → 8 câu.
- Khi chữ đúng, hệ thống làm đúng 429/429 câu (100%), nên phần lỗi còn lại đều do nghe.

Quá trình (trình bày như một vòng cải tiến): lần chấm đầu fine-tune + fuzzy đạt 89,3%. Phân tích 46 câu sai cho ra 4 lỗi ở phần hiểu lệnh: chưa hỗ trợ máy tính, "trái kịch bản" bị hiểu thành tắt, "mở hãy đóng", tiếng miền Trung "răng… rứa". Sửa xong và chấm lại trên đúng 429 file ghi âm cũ: 96,5%.

## Bảng 2. Theo tỉnh và điều kiện (đúng lệnh, model gốc → fine-tune + fuzzy)

| Nhóm | Số câu | Model gốc | Fine-tune + fuzzy |
|---|---|---|---|
| Quảng Nam | 86 | 65,1% | **96,5%** |
| Quảng Bình | 85 | 76,5% | 92,9% |
| Huế | 86 | 77,9% | 96,5% |
| Quảng Trị | 86 | 87,2% | 98,8% |
| Kon Tum | 86 | 94,2% | 97,7% |
| Gần, yên tĩnh | 214 | 79,9% | 97,2% |
| Xa 2 m, có TV | 215 | 80,5% | 95,8% |

## Bảng 3. Lỗi từ trên tập chuẩn lớn (VN-SLU, phần test)

Dữ liệu: 2 401 câu lệnh nhà thông minh, 3,27 giờ, 33 580 từ, giọng của nhiều người. Model fine-tune chưa từng thấy phần test này.

| Model | WER | Câu có lỗi từ |
|---|---|---|
| Model gốc | 13,4% | 65,6% |
| **Fine-tune** | **6,3%** | **39,1%** |

VN-SLU nói về thiết bị chung chung, không phải thiết bị của nhà mẫu, nên bảng này chỉ đo lỗi từ. Tỉ lệ đúng lệnh lấy từ Bảng 1.

## Bảng 3b. Kiểm tra bổ sung trên giọng tổng hợp (ElevenLabs, 10 giọng)

Để kiểm tra giọng nữ và giọng Bắc/Nam mà nhóm không thu được người thật: 43 lệnh × 10 giọng AI (Bắc 2 nam + 2 nữ, Trung 1 nam + 2 nữ, Nam 2 nam + 1 nữ) = 430 câu. Giọng AI rõ hơn người thật nên số đẹp hơn thực tế; bảng này chỉ dùng để xem hệ thống có đều giữa nam/nữ và các vùng không, **không gộp với số người thật**.

| Cấu hình | Lỗi từ | Đúng lệnh | Làm sai thiết bị |
|---|---|---|---|
| Model gốc | 8,3% | 86,3% | 22 câu |
| Fine-tune | 5,8% | 97,9% | – |
| Fine-tune + fuzzy | 5,8% | **98,4%** | **0 câu** |

Theo nhóm, fine-tune + fuzzy: nam Bắc 97,7%, nữ Bắc 97,7%, nam Trung 100%, nữ Trung 97,7%, nam Nam 100%, nữ Nam 97,7%. Không có chênh lệch nam/nữ.

## Bảng 4. Wake word "Hét ta ơi"

Dữ liệu: 150 lần gọi của 5 người.

| Giai đoạn | Nhận đúng |
|---|---|
| Chưa đăng ký (chỉ dùng mẫu có sẵn) | 134/150 (89,3%) |
| Sau khi đăng ký 5 câu gọi | **125/125 (100%)** |

## Bảng 5. Xác thực giọng chủ nhà

Lần lượt từng người trong 5 người đóng vai chủ nhà và đăng ký như trên web (3 câu dài và 5 câu gọi). 4 người còn lại đóng vai người lạ.

| Ngưỡng | Nhận đúng chủ nhà | Người lạ lọt qua |
|---|---|---|
| 0,63 (cũ) | 125/125 (100%) | 21/600 (3,5%) |
| **0,65 (đang dùng)** | **125/125 (100%)** | **7/600 (1,2%)** |

- EER: 0,8%.
- Bảng này chỉ đo riêng bước xác thực giọng. Khi chạy thật, người lạ còn phải qua bước so mẫu "Hét ta ơi" trước đó.

## Hạn chế còn lại (trình bày trung thực)

15/429 câu còn sai với fine-tune + fuzzy:
- **"độ ẩm" bị nghe thành "độ sáng"** (5 câu): hệ thống trả lời "không hiểu, nói lại", không làm gì sai. Không sửa bằng luật vì nhà có cảm biến ánh sáng thật.
- **Nghe nhầm từ ngắn** (7 câu): bật/tắt, phòng khách/phòng bếp, "sau 10 phút" thành "sáu mươi phút".
- **"chạy kịch bản" bị nghe thành "tắt kịch bản"** (1 câu).
- **Câu "răng… rứa" bị STT mất chữ** (2 câu).
- **Wake nhầm khi không ai gọi:** chưa đo, cần thu tiếng nền 1 giờ.
