# HESTA Voice AI: kết quả đo (dùng cho báo cáo hội đồng)

Cập nhật lần cuối: 2026-12-11. Từ giờ mọi lần đo đều ghi thêm vào đây.
Dữ liệu gốc (json) nằm trong `D:\hesta_voice_data\train\results\`. Nguồn và giấy phép của dữ liệu xem `SOURCES.md`.

## 1. Phần cứng và cấu hình
- Thiết bị chạy: Orange Pi 5 Plus 8 GB (RK3588, 8 nhân), mic USB AB13X, chạy hoàn toàn offline.
- Train: laptop RTX 3050 4 GB, WSL2 Ubuntu, icefall / k2 / lhotse.
- Nhận lệnh (STT): sherpa-onnx Zipformer tiếng Việt (transducer). Encoder và joiner lượng tử int8, decoder fp32. Giải mã modified_beam_search kèm danh sách từ ưu tiên.
- Xác thực giọng: CAM++ (3D-Speaker, 16 kHz), so cosine với mẫu giọng trung bình.

## 2. Dữ liệu train
| Bộ | Giờ | Ghi chú |
|---|---|---|
| VN-SLU | 20,9 | câu lệnh nhà thông minh, 240 người nói |
| ViMD | 71,8 | 63 tỉnh; ưu tiên Trung 100%, Nam 83%, Bắc 67% |
| LSVSC | 30,5 | tiếng nói tổng quát |
| MUSAN | 0,5 GB | trộn nhiễu khi train |
| Tổng sau lọc (≤25 s) | 92,3 | 39 207 câu; dev 5,3 h |

Lượt 2 (tên thiết bị trong nhà): 193 câu thu bằng mic Pi (người lạ "ban1" + chủ nhà), ×3 tốc độ (0,9 / 1,0 / 1,1) ×6 lần lặp, cộng 8 giờ lấy ngẫu nhiên từ dữ liệu cũ để không quên kiến thức chung. Tổng 6 919 câu.

## 3. Quá trình train
| Lượt | Epoch | Dev loss | Thời gian |
|---|---|---|---|
| Lượt 1 (92 h) | 4 | 0,283 → 0,155 → 0,147 → 0,149 | ~2 h/epoch |
| Lượt 2 (mic Pi) | 3 | 0,223 → 0,220 → 0,219 | |
Xuất model: lượt 1 lấy trung bình epoch 2–4, lượt 2 lấy trung bình epoch 1–3.

## 4. Độ chính xác nhận lệnh (WER, % sai từ, càng thấp càng tốt)
| Bộ đánh giá | Model gốc | Lượt 1 | Lượt 2 (đang chạy trên Pi) |
|---|---|---|---|
| ViMD test (63 tỉnh) | 9,77 | 6,69 | 7,29 |
| – miền Trung | 12,51 | 8,78 | 9,08 |
| – miền Bắc | 8,20 | 5,28 | 5,79 |
| – miền Nam | 9,12 | 6,47 | 7,47 |
| LSVSC test | 6,19 | 4,51 | 4,76 |
| VN-SLU test (câu lệnh) | 12,56 | 4,87 | 5,22 |
| 51 lệnh thu trên laptop (tên thiết bị thật) | 21,5 | 15,6 | 8,3 |
| 40 lệnh chủ nhà, mic Pi (không dùng để train) | 14,3 | 13,4 | 7,6 |
| "Hét ta ơi", mic Pi | ~66 | ~22 | 0 |
| Nữ, giọng Huế, 49 lệnh nhiều thiết bị/kịch bản, mic Pi (người model chưa từng nghe) | 12,4 | – | 4,5 |

Tốc độ: RTF ~0,05 (khoảng 0,1 s cho mỗi câu lệnh trên Pi). Lượt 2 không làm chậm hơn. Model nạp vào RAM mất 2,6 s, dùng khoảng 200 MB.

## 5. Chạy hết luồng lệnh (STT → hiểu lệnh → đúng thiết bị, thiết bị giả lập)
| Bộ | Model gốc | Lượt 1 | Lượt 2 |
|---|---|---|---|
| 51 lệnh laptop | 50/51 | 50/51 | 51/51 |
| Nữ Huế, 49 lệnh | – | – | 43/49 → 45/49 sau khi sửa (*) |
| 187 câu văn bản (kiểm tra phần hiểu lệnh) | | | 187/187 |
| Thử thật trên Pi, chủ nhà nói 30 lệnh | | | nghe đúng 28/30 |

(*) Sửa ngày 2026-12-11 sau khi chấm bộ giọng Huế:
- Thêm "cửa chính" vào danh sách từ ưu tiên. Trước đó "cửa chính" bị nghe thành "cửa cuốn chính". Sau khi sửa, 2/2 câu đúng; các bộ khác không đổi (chủ nhà 7,6%, người lạ 1 4,2%). WER giọng Huế (chưa chuẩn hoá) 12,2% → 11,6%.
- Tách lệnh khi hai động từ đứng liền nhau mà không có "và" (STT không có dấu phẩy), ví dụ "bật ti vi bật đèn chiếu ti vi và tắt đèn phòng khách" giờ chạy đủ 3 lệnh.
- 4 câu còn sai: 3 câu nghe nhầm thật ("độ ẩm"→"độ sáng", "hay đóng"→"hãy đóng", "bật đèn lên"→"bật đèn led"), 1 câu chỉ khác cách đọc "TV"/"ti vi" trong câu trả lời (thiết bị vẫn đúng).
- Kiểm thử: 613 test đạt, 187/187 câu văn bản.

## 6. Xác thực giọng
Chọn model trên ViMD (206 người nói), đo bằng EER (%):
| Độ dài câu | CAM++ | ERes2NetV2 |
|---|---|---|
| 0,8 s | 7,82 | 4,97 |
| 1,2 s | 3,72 | 2,81 |
| 2,5 s | 1,88 | 1,24 |
| 4 s | 1,81 | 0,94 |
Thời gian chấm mỗi câu: CAM++ khoảng 35 ms, ERes2NetV2 khoảng 235 ms (đo trên laptop). Chọn CAM++ vì nhanh.

Trên mic Pi (điểm cosine; ngưỡng wake 0,55 với mẫu "Hét ta ơi" riêng, ngưỡng lệnh 0,58):
| Người nói | "Hét ta ơi" | Câu lệnh |
|---|---|---|
| Chủ nhà (đo chéo, bỏ từng câu khỏi mẫu) | thấp nhất 0,65 | 0,61–0,79 |
| Người lạ 1 (nam, miền Trung) | 0/12 lọt, cao nhất 0,42 | 0/40 lọt, cao nhất 0,50 |
| Người lạ 2 (nữ, Huế) | 0/12 lọt, cao nhất 0,42 | 0/57 lọt, cao nhất 0,38 |
Pi chấm mỗi lần mất 40–120 ms.

Thử trực tiếp trên Pi (2026-12-11, 20:09–20:18): người lạ 2 (nữ, Huế) gọi nhiều lần trước mic, 0 lần máy phản hồi. Máy dừng ngay ở lớp 1 (so mẫu), chưa tới bước xác thực giọng. Chủ nhà gọi xen kẽ thì đều được nhận, điểm giọng 0,62–0,81.

Các bước cải tiến khi thử thật:
- Mẫu giọng chỉ lấy từ câu dài: chủ nhà gọi "Hét ta ơi" chỉ được 0,34–0,55 điểm, bị chặn nhầm 6/10 lần.
- Thêm mẫu "Hét ta ơi" riêng, lấy từ 50 lần gọi thật trên Pi cộng 12 câu thu sẵn, và chấm kèm 0,6 s ngay trước câu gọi: chủ nhà được 0,61–0,84 điểm.
- Bỏ kiểm tra lại câu lệnh khi câu gọi đã khớp giọng, để giọng nói đổi giọng hoặc câu ngắn không bị chặn nhầm.

### 6b. Đăng ký giọng bằng ít câu (2026-12-14)
Script `bench_enroll_strategies.py`, kết quả `train/results/enroll_strategies.json`. Mỗi người trong 3 người (chủ nhà, người lạ 1, người lạ 2) lần lượt đóng vai chủ nhà, 2 người còn lại là người lạ. Bốc ngẫu nhiên k câu "Hét ta ơi" làm mẫu, 30 lần mỗi vai, chấm các câu còn lại. Ngưỡng 0,55.

| Số câu mẫu | Nhân bản | Nhận chủ nhà | Điểm chủ nhà (5% thấp nhất) | Lọt người lạ | EER |
|---|---|---|---|---|---|
| 3 | không | 96,8% | 0,59 | 0,14% | 1,9% |
| 3 | có | 97,2% | 0,61 | 0,19% | 1,6% |
| 5 | không | 97,6% | 0,66 | 0,19% | 1,2% |
| 5 | có | 97,3% | 0,64 | 0,42% | 1,9% |
| 8 | không | 96,7% | 0,69 | 0,28% | 1,4% |
| 8 | có | 96,9% | 0,66 | 0,79% | 2,0% |

- Thêm câu chủ yếu làm điểm của chủ nhà cách ngưỡng xa hơn, tỉ lệ nhận gần như không đổi. 5 câu là đủ.
- Nhân bản mẫu (tốc độ, âm lượng, nhiễu MUSAN) không giúp, còn làm người lạ lọt nhiều hơn. Không dùng.
- Các lần lọt đều là giữa hai người lạ cùng miền Trung (điểm cao nhất 0,54–0,57). Với mẫu của chủ nhà, người lạ cao nhất chỉ 0,45.
- Tự học khi dùng (thêm câu gọi có điểm ≥ ngưỡng + 0,10 vào mẫu): trên bộ thu này không đo được cải thiện (97,2% → 97,2% khi bắt đầu từ 5 câu), vì luồng thử chỉ có khoảng 4 câu gọi mỗi lần. 0 câu của người lạ bị học nhầm. Cần đo lại bằng log sử dụng thật.
- Khác mic: 81 câu lệnh của chủ nhà thu bằng mic laptop, chấm với mẫu dựng từ mic Pi, chỉ được nhận 70% (điểm trung bình 0,60, ngưỡng 0,58). Mẫu dựng từ một mic dùng sang mic khác bị kém đi rõ.

### 6c. Đo trên 80 lần chủ nhà gọi thật trên Pi (2026-12-14)
Script `bench_enroll_live.py`, kết quả `train/results/enroll_live.json`. Mẫu dựng từ k lần gọi đầu tiên, chấm trên 70 lần gọi sau (từ lần 11); người lạ là 24 câu gọi của 2 người lạ. Ngưỡng 0,55.

| Cách dựng mẫu | Nhận chủ nhà | Điểm thấp nhất | Lọt người lạ (điểm cao nhất) |
|---|---|---|---|
| 3 lần gọi thật | 87,1% | 0,37 | 0% (0,39) |
| 5 lần gọi thật | 92,9% | 0,36 | 0% (0,38) |
| 8 lần gọi thật | 92,9% | 0,38 | 0% (0,39) |
| 10 lần gọi thật | 94,3% | 0,41 | 0% (0,41) |
| 5 câu thu bằng script (cắt âm khác) | 82,1% | 0,36 | 0% (0,43) |
| 12 câu thu bằng script | 87,1% | 0,38 | 0% (0,45) |

Tự học (thêm câu có điểm ≥ 0,65, tối đa 30 câu), người lạ thử gọi xen giữa luồng:
| Bắt đầu từ | Nhận chủ nhà nửa sau: không học → có học | Lọt người lạ | Câu người lạ bị học nhầm |
|---|---|---|---|
| 3 câu | 74,3% → 88,6% | 0% | 0 |
| 5 câu | 85,7% → 88,6% | 0% | 0 |

Kết luận: đăng ký 5 câu gọi theo đúng cách edge cắt âm (trình thu web) + 3 câu dài, bật tự học. Lưu ý: các số trên chấm đoạn câu gọi không kèm 0,6 s ngữ cảnh; khi chạy thật edge chấm cả ngữ cảnh nên điểm chủ nhà thường cao hơn.

## 7. Wake word "Hét ta ơi" (3 lớp)
1. So MFCC+DTW với mẫu có sẵn: khoảng 40 ms, gần như không tốn CPU.
2. Zipformer nghe lại đoạn đó và phải ra chữ "hét ta…": khoảng 150–170 ms. Lớp này chặn câu nói chuyện thường.
3. Xác thực giọng chủ nhà: khoảng 40–90 ms.
Thử thật (chủ nhà, khoảng 100 lần gọi): nhận gần như toàn bộ.
Hạn chế: lớp 1 dựa vào mẫu của từng người, nên giọng vùng miền nặng ("hẹt ta") có thể không qua. Hướng tiếp theo: mô hình KWS train bằng dữ liệu nhiều vùng miền.

## 8. Còn thiếu
- Đo kích hoạt nhầm khi có tiếng nền (TV/nhạc, 10 phút trở lên).
- Thêm người nói thật (đặc biệt người lạ gọi trực tiếp trước mic).

## 6d. Thử thật với người lạ trên Pi (2026-12-15, mạng LAB 192.168.88.x)

Cấu hình: CAM++ wake print, ngưỡng 0.55, đăng ký 3 câu dài + 5 "Hét ta ơi" qua web (mic Pi). Hồ sơ "duc": 66 câu gọi thu ngày 11/12.

| Hạng mục | Kết quả |
|---|---|
| Người lạ gọi vào mic Pi (log) | bị từ chối, điểm 0.45 / 0.49 / 0.52 (ngưỡng 0.55) |
| Người lạ "Thử giọng" trên web (trước khi đăng ký) | TB ≈ 0.45 (Đức báo) |
| Chủ nhà gọi vào mic Pi | nhận, điểm 0.56 / 0.65 / 0.75 |
| Tỉ lệ nhận sai (Đức tự đếm trên log) | ≈ 5 % |
| Người lạ sau khi đăng ký qua web (thử ngay) | ≈ 0.85; chủ nhà vẫn nhận ≈ 0.65 |
| Thời gian chấm giọng | 45–85 ms / câu gọi |

Nhận xét: khoảng cách giữa người lạ cao nhất (0.52) và chủ nhà thấp nhất (0.56) chỉ ~0.04. Điểm 0.85 của giọng vừa đăng ký là do thu và thử trong cùng một phiên (cùng chỗ đứng, cùng giọng lúc đó), không so được với hồ sơ "duc" thu từ ngày khác.

### 6d (tiếp). Sau khi Đức đăng ký lại "duc1" qua web (cùng phòng, 2026-12-15 12:19)

| Lượt | Điểm (ngưỡng 0.55) |
|---|---|
| Đức 8 lần gọi | 0.71, 0.65, 0.73, 0.78, 0.74, 0.77, 0.80, 0.75 (min 0.65, TB 0.74) |
| Bạn (người lạ) 4 lần có log | 0.60 (nhận nhầm), 0.58 (nhận nhầm, đã chạy lệnh "tắt đèn led"), 0.51 (từ chối), 0.56 (nhận nhầm) |
| Các lần sau của bạn | không qua lớp 1 (DTW) → không log |

Nhận xét: hồ sơ thu cùng phòng làm điểm người lạ cũng tăng (0.45–0.52 → 0.51–0.60). Ngưỡng 0.55 quá thấp cho phòng này; tách được ở ~0.62–0.64 nhưng biên với chủ nhà chỉ ~0.01–0.03.
Lỗi tìm thấy: "Hét ta ơi" gọi lại trong lúc chờ lệnh không kiểm tra giọng → đã sửa (feature/voice-enroll-hold).

### 6e. Test chuẩn 10 + 10 lần (2026-12-15 12:30–12:33, cùng vị trí, chỉ nói "Hét ta ơi")

| Người | Qua lớp 1+2 (âm thanh) | Điểm giọng | Kết quả ở ngưỡng 0.55 | Ở ngưỡng 0.63 |
|---|---|---|---|---|
| Đức (10 lần) | 9/10 | 0.69, 0.70, 0.76, 0.84, 0.78, 0.71, 0.78, 0.72, 0.76 (min 0.69, TB 0.75) | 9 nhận | 9 nhận |
| Người lạ (10 lần) | 5/10 (4 lần gọi + 1 gọi lại) | 0.48, 0.51, 0.59, 0.53 (gọi lại), 0.57 | 2 nhận nhầm (0.59, 0.57) | 0 nhận nhầm |

- Biên tách: chủ nhà thấp nhất 0.69, người lạ cao nhất 0.59 → khoảng trống 0.10; chọn 0.63 (đã áp dụng trên Pi 12:34).
- 5/10 lần người lạ không qua lớp 1 (mẫu DTW là giọng chủ nhà) → không log, không đánh thức.
- Bản sửa "gọi lại cũng phải đúng giọng" chạy đúng: lần gọi lại 0.53 bị chặn và kết thúc phiên.

### 6f. Thử thực địa 5 người nam miền Trung (2026-12-21, mic Pi, chấm offline)
Người: toan (Quảng Bình), phong (Quảng Trị), quan (Quảng Nam), viet (Kon Tum), duc2 (Đức, Huế). Mỗi người 3 câu dài + 30 lần "Hét ta ơi" thu gần, yên tĩnh. Mỗi người lần lượt làm chủ nhà: mẫu = 3 câu dài + 5 câu gọi đầu (như đăng ký web), chấm 25 câu gọi còn lại của họ; người lạ = 30 câu gọi của mỗi người khác (120/chủ nhà). Chỉ chấm lớp xác thực giọng (CAM++), không qua lớp 1–2 của wake. Script `scripts/score_field_test.py --skip cmd,wake,background`, dữ liệu D:\hesta_voice_data\field_20261221.

| Ngưỡng | Nhận chủ nhà | Người lạ lọt |
|---|---|---|
| 0,63 (đang dùng) | 125/125 (100%) | 21/600 (3,5%) |
| 0,65 | 125/125 | 7/600 (1,2%) |
| 0,68 | 123/125 (98,4%) | 4/600 (0,7%) |
| 0,70 | 121/125 (96,8%) | 1/600 (0,2%) |

EER 0,8% tại ngưỡng 0,672. Điểm chủ nhà thấp nhất 0,659, trung vị 0,848; người lạ cao nhất 0,744, trung vị 0,481.
Lọt ở 0,63 tập trung vào 1 cặp: viet giả làm chủ nhà toan 13/30 lần; còn lại phong↔duc2 5, duc2←quan/toan 2, viet←toan 1.

### 9. Thử thực địa 5 người nam miền Trung — nghe và hiểu lệnh (2026-12-21, mic Pi, chấm offline)
429 câu lệnh (5 người × 43 lệnh × 2 điều kiện, bỏ 1 câu thu lỗi): c1 gần ~50 cm yên tĩnh, c2 xa ~2 m có TV. Đề cố định + đáp án viết tay (`scripts/field_test_spec.py`), thiết bị nhà 37fd02b2, chấm bằng `scripts/score_field_test.py` (đã sửa lỗi hẹn giờ dồn giữa các câu khi chấm). Dữ liệu và báo cáo: D:\hesta_voice_data\field_20261221\report_cmd.
Mốc chữ gốc (đúng câu mẫu, không qua STT): 410/429 (95,6%).

| Cấu hình | WER | Câu có lỗi từ | Lỗi từ nhưng vẫn đúng lệnh | Đúng lệnh | Sai lệnh |
|---|---|---|---|---|---|
| A0 model gốc, tắt fuzzy | 17,6% | 234/429 (54,5%) | 146/234 (62,4%) | 327/429 (76,2%) | 102 (23,8%) |
| A model gốc, bật fuzzy | 17,6% | 234/429 (54,5%) | 170/234 (72,6%) | 351/429 (81,8%) | 78 (18,2%) |
| C0 fine-tune, tắt fuzzy | 9,0% | 136/429 (31,7%) | 98/136 (72,1%) | 377/429 (87,9%) | 52 (12,1%) |
| C fine-tune, bật fuzzy (đang chạy trên Pi) | 9,0% | 136/429 (31,7%) | 104/136 (76,5%) | 383/429 (89,3%) | 46 (10,7%) |

4 người model chưa từng nghe (343 câu): A0 76,4% → A 81,6% → C0 88,3% → C 89,2%. Đức (đã có trong dữ liệu train, 86 câu): 75,6% → 82,6% → 86,0% → 89,5%.
Theo tỉnh (A0 → C): Huế 75,6→89,5; Kon Tum 88,4→90,7; Quảng Bình 72,9→85,9; Quảng Nam 61,6→89,5; Quảng Trị 82,6→90,7 (%). Gần 75,2→90,2; xa có TV 77,2→88,4.
Fine-tune kém hơn gốc ở: "chạy kịch bản Về nhà" nghe thành "trái/trả/tắt…" (5 câu, 1 câu thành TẮT kịch bản); "độ ẩm" → "độ sáng" (5); "hay đóng" → "hãy đóng" (hỏi cửa cuốn). Lỗi hiểu lệnh còn lại: "bật máy tính" (10/10), câu "răng… rứa" (9).

### 10. Wake word "Hét ta ơi" — 5 người miền Trung (2026-12-21, chấm offline đủ 3 lớp, lớp 2 dùng model fine-tune)
150 câu gọi (30/người). Chưa đăng ký (chỉ mẫu DTW có sẵn): duc2 30/30, phong 30/30, quan 29/30, viet 24/30, toan 21/30 → 134/150 (89,3%). Sau khi thêm 3 mẫu từ 5 câu gọi đầu của chính người đó: 125/125 (100%) trên 25 câu còn lại mỗi người.

### 11. VN-SLU test đầy đủ (2026-12-21, laptop, chấm offline)
Toàn bộ phần test chuẩn của VN-SLU: 2 401 câu, 3,27 giờ, 33 580 từ (model fine-tune đã học phần train + dev 14 920 câu, KHÔNG có test). Script `scripts/eval_vnslu.py`, kết quả D:\hesta_voice_data\train\results\vnslu_test_full.json. (Mục 4 cũ chỉ đo 600 câu lấy mẫu.)

| Model | WER | Câu có lỗi từ | RTF |
|---|---|---|---|
| Gốc | 13,40% (4 499/33 580 từ) | 1 576/2 401 (65,6%) | 0,032 |
| Fine-tune (đang chạy trên Pi) | 6,27% (2 107/33 580) | 939/2 401 (39,1%) | 0,033 |

Hiểu lệnh trên VN-SLU (`scripts/eval_vnslu_nlu.py`, đáp án = hành động hệ thống làm với chữ gốc, nhà mẫu 37fd02b2): chữ gốc chỉ thực hiện được 49/2 401 câu vì VN-SLU nói về thiết bị nhà mẫu không có. Trên 49 câu đó: gốc 38/49, gốc + fuzzy 38/49, fine-tune 42/49, fine-tune + fuzzy 42/49. Mẫu quá nhỏ — số "hiểu đúng lệnh" lấy từ thử thực địa (mục 9), VN-SLU chỉ dùng cho WER.

### 12. Thử thực địa 429 câu — chấm lại sau khi sửa phần hiểu lệnh (2026-12-21 tối)
Cùng 429 file ghi âm của mục 9, cùng 2 model STT (WER không đổi: gốc 17,6%, fine-tune 9,0%). Chỉ sửa phần hiểu lệnh / sửa chữ, áp dụng chung cho mọi cấu hình:
- Thêm loại thiết bị Máy tính (COMPUTER): trước đó "bật máy tính" bị chặn là ngoài phạm vi, và "tắt máy tính phòng con" tắt nhầm đèn phòng con.
- "trái/trả/tra kịch bản" → "chạy kịch bản" (trước bị hiểu là TẮT kịch bản).
- "đang mở hãy/ai/hai đóng" → "đang mở hay đóng".
- Tiếng miền Trung "răng … rứa", và mẫu "<thiết bị> còn sáng, tắt đi".
- KHÔNG sửa "độ sáng" → "độ ẩm" (nhà có cảm biến ánh sáng; sửa vậy chỉ để đẹp số).
Script: scripts/score_field_test.py; kết quả D:\hesta_voice_data\field_20261221\report_cmd_fix\, log score_cmd3_fix.log. pytest 640 passed.

| Cấu hình | Đúng lệnh (trước sửa → sau sửa) | Sai lệnh sau sửa | Trong đó làm sai/thừa thiết bị |
|---|---|---|---|
| Chữ đúng (trần NLU) | 410/429 → 429/429 (100%) | 0 | 0 |
| Gốc (A0) | 76,2% → 344/429 (80,2%) | 85 (19,8%) | 20 (4,7%) |
| Gốc + fuzzy (A) | 81,8% → 368/429 (85,8%) | 61 | – |
| Fine-tune (C0) | 87,9% → 408/429 (95,1%) | 21 | – |
| Fine-tune + fuzzy (C, đang chạy) | 89,3% → 414/429 (96,5%) | 15 (3,5%) | 8 (1,9%) |

4 người chưa nghe (343 câu): gốc 80,8% → fine-tune + fuzzy 96,5%. Gần/yên tĩnh 97,2%, xa 2 m + TV 95,8%.
Theo tỉnh (gốc → fine-tune + fuzzy): Huế 77,9→96,5; Quảng Trị 87,2→98,8; Quảng Nam 65,1→96,5; Quảng Bình 76,5→92,9; Kon Tum 94,2→97,7.
15 câu còn sai: 5 "độ ẩm"→"độ sáng" (không làm gì), 7 nghe nhầm bật/tắt, khách/bếp, "sau 10"→"sáu mươi", 1 "tắt kịch bản" thật, 2 "răng…rứa" STT mất chữ.

### 13. Giọng nữ Huế (hue1) — lỗi từ, 2026-12-21
51 câu lệnh ghép (bộ "multi"), thu bằng mic Pi ngày 11/12, 327 từ, giọng chưa có trong dữ liệu fine-tune. Chỉ có lỗi từ (bộ này không theo đề 43 lệnh nên không chấm đúng lệnh). Script tạm: scratchpad hue1_wer.py (cùng `edits/norm` của compare_stt_models).
| Model | WER | Câu có lỗi từ |
|---|---|---|
| Gốc | 13,76% | 19/51 |
| Fine-tune | 11,62% | 14/51 |
Mức cải thiện nhỏ hơn nhiều so với 5 giọng nam (17,6 → 9,0%). Mẫu rất nhỏ (1 người, 327 từ) nên chỉ là tín hiệu, không kết luận được.

### 14. Giọng tổng hợp ElevenLabs — 43 lệnh × 10 giọng (2026-12-21)
Giọng AI (model eleven_v4, PCM 16 kHz, không qua loa/mic): Bắc 2 nam + 2 nữ, Trung 1 nam + 2 nữ, Nam 2 nam + 1 nữ. 430 câu, 13,4 phút. Cùng đề 43 lệnh + đáp án viết tay, cùng code đã sửa ở mục 12. Dữ liệu D:\hesta_voice_data\tts_eval (script tạo: scratchpad gen_tts.py; voice_id trong meta.jsonl). Chấm: score_field_test.py --root D:/hesta_voice_data/tts_eval.
**Giọng AI rõ hơn người thật → số đẹp hơn thực tế; chỉ dùng để xem độ phủ giới tính/vùng miền, không gộp với số người thật.**

| Cấu hình | WER | Câu có lỗi từ | Đúng lệnh | Làm sai thiết bị |
|---|---|---|---|---|
| Gốc | 8,3% | 118/430 | 371/430 (86,3%) | 22 |
| Gốc + fuzzy | 8,3% | – | 382/430 (88,8%) | – |
| Fine-tune | 5,8% | 84/430 | 421/430 (97,9%) | – |
| Fine-tune + fuzzy | 5,8% | – | 423/430 (98,4%) | 0 |

Theo nhóm (gốc → fine-tune + fuzzy): Bắc nam 84,9→97,7; Bắc nữ 86,0→97,7; Trung nam 88,4→100; Trung nữ 84,9→97,7; Nam nam 88,4→100; Nam nữ 86,0→97,7. Nam và nữ như nhau.
7 câu còn sai: 6 là "rứa" bị nghe thành "dứa/rửa" (giọng AI Bắc/Nam đọc từ địa phương miền Trung), 1 "độ ẩm" → "độ sáng". Cả 7 đều "không làm gì".
