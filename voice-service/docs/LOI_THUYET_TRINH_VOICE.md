# HESTA Voice AI: nội dung slide và lời thuyết trình

Mọi con số dưới đây đều là số đo thật, lấy từ `docs/VOICE_BENCHMARKS.md` (ghi rõ mục) và `config/voice_config.yaml`.

---

## A. Những chỗ cần sửa trong bản nháp

| Bản nháp | Sửa thành | Lý do |
|---|---|---|
| Phần wake word chưa có nội dung | Wake word gồm 3 lớp kiểm tra, xem mục B | |
| "Model rất nhẹ và nhanh, nhưng vì thế độ chính xác không cao" | "Model gốc được huấn luyện trên tiếng nói tổng quát, nên chưa quen câu lệnh nhà thông minh và giọng địa phương" | Theo nhà phát hành, model gốc đã được train trên khoảng 70 000 giờ tiếng Việt. Nó sai vì lệch miền dữ liệu, không phải vì nhẹ. Nói "nhẹ nên kém" sẽ bị hỏi: vậy sao không dùng model lớn hơn? |
| "Hơn 92 h training" | "92 giờ **dữ liệu** (39 207 câu), huấn luyện khoảng 8 giờ trên GPU RTX 3050" | 92 giờ là lượng dữ liệu, không phải thời gian train. Lượt 1 gồm 4 epoch, khoảng 2 giờ mỗi epoch (mục 3). |
| Xác thực giọng chủ đặt sau bước nhận dạng lệnh | Xác thực giọng nằm **ngay trong bước wake word**, trước khi hệ thống nghe lệnh | Đúng với cách hệ thống chạy: người lạ bị chặn ngay từ câu gọi |
| "Ngưỡng 44 dBFS" | "**−44 dBFS**" (số âm) | dBFS luôn âm. Cấu hình là `rms_threshold: 200`, tương đương −44 dBFS. Âm thanh nhỏ hơn mức này bị bỏ qua. |
| "Hệ thống xử lý chỉ 0,1 s mỗi lệnh" | "Nhận dạng chữ của một câu lệnh mất khoảng 0,1 s trên Pi" | 0,1 s chỉ là bước nhận dạng chữ (RTF khoảng 0,05, mục 2). Cả vòng còn gồm 0,6 s chờ người dùng ngừng nói và thời gian đọc câu trả lời. |
| "Chạy hoàn toàn offline" (nếu nói) | "Nhận dạng và xử lý lệnh chạy offline trên Pi" | Giọng đọc phản hồi đang dùng gTTS (Google), cần internet. Nếu nói "hoàn toàn offline" mà hội đồng rút dây mạng thì máy sẽ không đọc được câu trả lời. |
| "Kết quả AI cũng cho ra tương đồng" | "Cho cùng xu hướng, và không có chênh lệch nam/nữ" | Giọng AI rõ hơn người thật nên số đẹp hơn (98,4% so với 96,5%). Nói "tương đồng" dễ bị hỏi lại. |
| Thiếu số mẫu | 429 câu thật, 2 401 câu VN-SLU, 430 câu giọng AI | Xem mục B |

---

## B. Nội dung từng slide

### Slide 1: Cơ chế hoạt động (sơ đồ luồng, ít số)

Sơ đồ ngang gồm 5 khối:

**① Đánh thức "Hét ta ơi"** → **② Xác thực giọng chủ nhà** → **③ Nhận dạng lời nói** → **④ Hiểu lệnh** → **⑤ Thực thi và phản hồi**

| Khối | Nội dung trên slide |
|---|---|
| ① Đánh thức | Cổng âm lượng −44 dBFS. So mẫu "Hét ta ơi" bằng DTW. Kiểm tra lại bằng chữ. |
| ② Xác thực giọng | Model CAM++ so với giọng đã đăng ký, ngưỡng 0,65 |
| ③ Nhận dạng | Zipformer tiếng Việt, **fine-tune trên 92 giờ dữ liệu**, nén int8, khoảng 0,1 s mỗi câu trên Pi |
| ④ Hiểu lệnh | Tách câu ghép. Trích hành động, thiết bị, phòng, giá trị, thời gian. Fuzzy match. Nhớ ngữ cảnh 45 s. |
| ⑤ Thực thi | Gửi lệnh tới thiết bị qua backend, đọc câu trả lời |

Chân slide: *Orange Pi 5 Plus (RK3588, 8 GB), mic USB. Nhận dạng và xử lý lệnh chạy offline.*

### Slide 2: Kết quả benchmark

**Bảng chính.** 429 câu lệnh thật: 5 người ở 5 tỉnh miền Trung × 43 lệnh × 2 điều kiện (gần mic yên tĩnh / xa 2 m có TV).

| | Model gốc | Fine-tune | Fine-tune + fuzzy |
|---|---|---|---|
| Lỗi từ (WER) | 17,6% | **9,0%** | 9,0% |
| Câu có lỗi từ | 54,5% | **31,7%** | 31,7% |
| Đúng lệnh | 80,2% | 95,1% | **96,5%** |
| Sai lệnh | 19,8% | 4,9% | **3,5%** |

**Ô phụ bên phải** (2 dòng nhỏ):
- *Tập chuẩn VN-SLU, 2 401 câu chưa dùng để train:* lỗi từ 13,4% → 6,3%
- *10 giọng AI (nam/nữ, Bắc/Trung/Nam), 430 câu:* đúng lệnh 86,3% → 98,4%

**Một dòng nhấn mạnh:** Quảng Nam 65,1% → **96,5%**.

### Slide 3 (ẩn): Nguồn và thông số kỹ thuật

| Thành phần | Chi tiết |
|---|---|
| Model nhận dạng gốc | sherpa-onnx Zipformer tiếng Việt int8 (bản 2025-04-20), theo nhà phát hành đã train trên khoảng 70 000 giờ |
| Model fine-tune | `hesta-zipformer-vi-ft2`, khoảng 79 MB, dùng khoảng 200 MB RAM, nạp trong 2,6 s |
| Dữ liệu fine-tune lượt 1 | VN-SLU 20,9 giờ (240 người), ViMD 71,8 giờ (63 tỉnh, ưu tiên miền Trung), LSVSC 30,5 giờ, nhiễu MUSAN. Sau lọc (câu ≤ 25 s): **92,3 giờ, 39 207 câu** |
| Dữ liệu fine-tune lượt 2 | 193 câu tên thiết bị thu bằng mic Pi × 3 tốc độ × 6 lần, cộng 8 giờ dữ liệu cũ, tổng 6 919 câu |
| Huấn luyện | icefall / k2 / lhotse, RTX 3050 4 GB, khoảng 2 giờ mỗi epoch |
| Xác thực giọng | CAM++ (3D-Speaker), ngưỡng 0,65 |
| Wake word | Mẫu DTW (ngưỡng 12,5) và kiểm tra chữ "Hesta" (rapidfuzz ≥ 85) |
| Thông số âm thanh | Cổng −44 dBFS, ngắt câu sau 600 ms im lặng, câu lệnh tối đa 10 s, ngữ cảnh 45 s |
| Giấy phép dữ liệu | ViMD CC BY-NC-ND 4.0, LSVSC CC BY 4.0, MUSAN CC BY 4.0, VN-SLU theo điều khoản tác giả. Chỉ dùng cho nghiên cứu. |
| Thiết bị | Orange Pi 5 Plus 8 GB (RK3588), mic USB AB13X |

---

## C. Lời thuyết trình (đọc nguyên văn, khoảng 3 phút)

### Slide 1

"Thưa hội đồng, em xin trình bày phần trợ lý giọng nói của HESTA. Toàn bộ phần nhận dạng và xử lý lệnh chạy trực tiếp trên Orange Pi đặt trong nhà, không gửi giọng nói lên đám mây. Một câu lệnh đi qua 5 bước như trên sơ đồ.

**Bước một là đánh thức.** Hệ thống luôn lắng nghe nhưng chỉ phản ứng khi nghe câu 'Hét ta ơi'. Để tránh bị đánh thức nhầm, câu gọi phải qua 3 lớp lọc. Đầu tiên là cổng âm lượng: âm thanh nhỏ hơn −44 dBFS, như tiếng ồn nền, bị bỏ qua ngay. Tiếp theo, đoạn âm thanh được so hình dạng với các mẫu 'Hét ta ơi' đã ghi sẵn bằng thuật toán DTW. Cuối cùng, hệ thống chuyển đoạn đó thành chữ để kiểm tra lại có đúng là 'Hét ta' hay không. Nhờ vậy, tiếng TV hay người nói chuyện bình thường không làm máy thức dậy.

**Bước hai là xác thực giọng chủ nhà.** Ngay trong câu gọi, model CAM++ so giọng người nói với giọng đã đăng ký trên web. Nếu không khớp, hệ thống im lặng và không nghe lệnh. Người lạ bị chặn từ đầu.

**Bước ba là nhận dạng lời nói.** Nhóm dùng model Zipformer tiếng Việt mã nguồn mở. Đây là model nhỏ, chỉ khoảng 79 MB, chạy được trên Pi. Tuy nhiên model này được huấn luyện trên tiếng nói tổng quát, nên chưa quen câu lệnh nhà thông minh và giọng địa phương. Khi thử, trung bình **cứ 5 lệnh thì có 1 lệnh bị làm sai**, và với giọng Quảng Nam tỉ lệ sai lên tới **35%**. Vì vậy nhóm đã **fine-tune model trên 92 giờ dữ liệu tiếng nói**, ưu tiên giọng miền Trung và câu lệnh nhà thông minh, có trộn tiếng ồn để model quen môi trường thật. Sau khi nén, model nhận dạng một câu lệnh trên Pi chỉ mất khoảng **0,1 giây**.

**Bước bốn là hiểu lệnh.** Câu nói được tách thành các lệnh nhỏ nếu là câu ghép. Từ mỗi lệnh, hệ thống trích ra hành động, thiết bị, phòng, giá trị như nhiệt độ hay độ sáng, và thời gian hẹn giờ. Khi chữ nghe được bị lệch một chút, thuật toán **fuzzy match** so câu đó với danh sách lệnh hợp lệ sinh ra từ chính thiết bị trong nhà, để tìm lệnh gần nhất. Hệ thống cũng **nhớ ngữ cảnh trong 45 giây**: nói 'bật đèn phòng khách' rồi 'tắt nó đi' thì máy hiểu 'nó' là đèn phòng khách.

**Bước năm là thực thi.** Lệnh được gửi tới thiết bị qua backend, và loa đọc câu xác nhận. Về thời điểm kết thúc câu nói, hệ thống coi người dùng đã nói xong khi im lặng **0,6 giây**. Đây là mức cân bằng giữa phản hồi nhanh và không cắt ngang người đang nói."

### Slide 2

"Đây là kết quả benchmark sau quá trình fine-tune. Để đo công bằng, nhóm thu **429 câu lệnh** của 5 người ở 5 tỉnh miền Trung. Mỗi người nói 43 lệnh, mỗi lệnh 2 lần: một lần gần mic trong phòng yên tĩnh, một lần đứng xa 2 mét khi TV đang bật. Đáp án được viết tay trước, theo đúng thiết bị trong nhà mẫu.

Về khả năng nghe, **tỉ lệ lỗi từ giảm gần một nửa, từ 17,6% xuống 9%**, và số câu có ít nhất một từ sai giảm từ 54,5% xuống 31,7%.

Quan trọng hơn là kết quả thực thi: **tỉ lệ làm sai lệnh giảm từ 19,8% xuống 4,9%**. Khi bật thêm fuzzy match, tỉ lệ sai còn **3,5%**, tức là từ 1/5 lệnh sai xuống còn khoảng 1/30. Cải thiện rõ nhất là giọng Quảng Nam: số lệnh đúng tăng từ **65,1% lên 96,5%**.

Để chắc chắn kết quả không chỉ đúng với nhóm thử, nhóm kiểm chứng thêm 2 cách. Thứ nhất, trên **2 401 câu** của tập chuẩn VN-SLU mà model chưa từng thấy, lỗi từ giảm từ 13,4% xuống 6,3%, cùng xu hướng. Thứ hai, vì chưa tìm được người miền Bắc, miền Nam và giọng nữ tham gia thu âm, nhóm dùng **10 giọng AI** gồm nam và nữ ở cả 3 miền để đọc lại 43 lệnh, tổng **430 câu**. Kết quả cùng xu hướng: tỉ lệ đúng lệnh tăng từ 86,3% lên 98,4%, không có chênh lệch giữa giọng nam và nữ. Nhóm lưu ý giọng AI rõ hơn người thật, nên bảng chính vẫn là 429 câu thu thật."

---

## D. Chuẩn bị cho phần hỏi đáp

| Câu hỏi có thể gặp | Trả lời |
|---|---|
| 429 câu có ít không? | Khoảng tin cậy 95%: model gốc 76,2–83,7%, fine-tune + fuzzy 94,3–97,9%. Hai khoảng không chồng lên nhau nên cải thiện có ý nghĩa thống kê. Kiểm chứng thêm trên 2 401 câu VN-SLU. |
| Model có học thuộc giọng nhóm không? | 4 trong 5 người thử chưa từng có giọng trong dữ liệu train. Riêng 4 người này: 80,8% → 96,5%. |
| 3,5% còn sai là gì? | 15/429 câu. Trong đó 7 câu hệ thống không làm gì (hỏi lại), 8 câu làm sai thiết bị (model gốc: 20 câu). Nguyên nhân chủ yếu là nghe nhầm từ ngắn, ví dụ "độ ẩm" thành "độ sáng", "bật" thành "tắt". |
| Fuzzy match giúp bao nhiêu? | Thêm 1,4 điểm (95,1% → 96,5%). Fuzzy chỉ chạy khi câu không hiểu được, và chỉ chọn trong các lệnh hợp lệ của chính nhà đó. |
| Người lạ có điều khiển được không? | Thử 5 người, mỗi người lần lượt đóng vai chủ nhà: chủ nhà được nhận 125/125 lần, người lạ lọt 7/600 lần (1,2%) ở bước xác thực giọng. Khi chạy thật, người lạ còn phải qua bước so mẫu câu gọi trước đó. |
| Wake word có nhận đúng không? | Sau khi đăng ký 5 câu gọi: 125/125 lần gọi được nhận. |
| Có chạy offline không? | Nhận dạng giọng nói, xác thực giọng và hiểu lệnh chạy offline trên Pi. Giọng đọc phản hồi hiện dùng gTTS nên cần internet. Có thể đổi sang Piper để chạy offline hoàn toàn. |
| Sao không dùng Whisper hay model lớn? | Đã thử Whisper small: mất khoảng 3,1 s mỗi câu, so với 0,05–0,09 s của Zipformer (theo ghi chú trong cấu hình; nếu hội đồng hỏi kỹ thì nên đo lại trên Pi). Zipformer cũng không bị "ảo giác" sinh ra câu không có thật. |
| Ngưỡng 0,65 chọn thế nào? | Đo trên 5 người: ở 0,63 người lạ lọt 3,5%, ở 0,65 còn 1,2%, mà chủ nhà vẫn được nhận 100%. EER (điểm cân bằng lỗi) là 0,8%. |
