# Từ điển kỹ thuật HESTA Voice AI

Tài liệu tra cứu toàn bộ công nghệ trong chức năng giọng nói của HESTA, viết cho người mới học công nghệ thông tin. Mỗi mục trả lời 4 câu hỏi: **nó là gì**, **nó làm gì trong HESTA**, **nó nằm ở đâu trong code**, và **thông số nào điều khiển nó**.

- Mọi đường dẫn tính từ thư mục `backend_hesta/voice-service/`.
- Số dòng là theo code ngày 22/12/2026, có thể lệch vài dòng sau mỗi lần sửa. Nếu lệch, tìm theo tên hàm.
- Số đo trích từ `docs/VOICE_BENCHMARKS.md` (ghi rõ mục).

---

## Mục lục

1. [Bức tranh tổng thể](#1-bức-tranh-tổng-thể)
2. [Kiến thức nền về âm thanh số](#2-kiến-thức-nền-về-âm-thanh-số)
3. [Thu âm từ mic](#3-thu-âm-từ-mic)
4. [Cổng âm lượng (Audio Gate)](#4-cổng-âm-lượng-audio-gate)
5. [Wake word lớp 1: MFCC + DTW](#5-wake-word-lớp-1-mfcc--dtw)
6. [Wake word lớp 2: kiểm tra bằng chữ](#6-wake-word-lớp-2-kiểm-tra-bằng-chữ)
7. [Xác thực giọng chủ nhà: CAM++](#7-xác-thực-giọng-chủ-nhà-cam)
8. [Nhận dạng giọng nói (STT): Zipformer](#8-nhận-dạng-giọng-nói-stt-zipformer)
9. [Fine-tune model](#9-fine-tune-model)
10. [Chuẩn hóa chữ sau STT](#10-chuẩn-hóa-chữ-sau-stt)
11. [Tách câu ghép](#11-tách-câu-ghép)
12. [Hiểu lệnh (Intent)](#12-hiểu-lệnh-intent)
13. [Fuzzy match và thư viện rapidfuzz](#13-fuzzy-match-và-thư-viện-rapidfuzz)
14. [Bắt dính lệnh (Command Snap)](#14-bắt-dính-lệnh-command-snap)
15. [Tra thiết bị, kịch bản và ngữ cảnh hội thoại](#15-tra-thiết-bị-kịch-bản-và-ngữ-cảnh-hội-thoại)
16. [Hẹn giờ](#16-hẹn-giờ)
17. [Gửi lệnh tới thiết bị (Dispatcher)](#17-gửi-lệnh-tới-thiết-bị-dispatcher)
18. [Đọc câu trả lời (TTS)](#18-đọc-câu-trả-lời-tts)
19. [Server và API](#19-server-và-api)
20. [Đánh giá và chỉ số đo](#20-đánh-giá-và-chỉ-số-đo)
21. [Bảng tra nhanh thông số](#21-bảng-tra-nhanh-thông-số)
22. [Bảng tra nhanh thư viện](#22-bảng-tra-nhanh-thư-viện)
23. [Bảng thuật ngữ A–Z](#23-bảng-thuật-ngữ-az)
24. [Câu hỏi hội đồng và doanh nghiệp hay hỏi](#24-câu-hỏi-hội-đồng-và-doanh-nghiệp-hay-hỏi)
25. [Các model và thuật toán: dùng làm gì, lấy gì ra, huấn luyện thế nào](#25-các-model-và-thuật-toán-dùng-làm-gì-lấy-gì-ra-huấn-luyện-thế-nào)
26. [Phân quyền theo giọng nói](#26-phân-quyền-theo-giọng-nói)

---

## 1. Bức tranh tổng thể

### 1.1 Hai chương trình chạy trên Orange Pi

| Chương trình | File khởi động | Vai trò |
|---|---|---|
| **Edge** (dịch vụ `hesta-voice-edge`) | `run.py --edge` → `app/edge_runner.py` | "Tai" của hệ thống: nghe mic liên tục, phát hiện "Hét ta ơi", xác thực giọng, chuyển lời nói thành chữ, rồi gửi chữ cho server |
| **Server** (dịch vụ `hesta-voice`) | `server.py` (FastAPI, cổng 8001) | "Não": nhận chữ, hiểu lệnh, tra thiết bị, gửi lệnh tới backend Spring Boot, tạo câu trả lời bằng giọng nói |

Hai chương trình nói chuyện với nhau qua HTTP: edge gọi `POST http://127.0.0.1:8001/api/voice/process` (`app/edge_runner.py:309`, hàm `VoiceServerClient.process`).

### 1.2 Luồng một câu lệnh

```
Mic USB
  │  âm thanh 16 kHz, từng khúc 80 ms
  ▼
[4] Cổng âm lượng (RMS ≥ 200 ≈ −44 dBFS) ── nhỏ hơn → bỏ
  ▼
[5] Wake lớp 1: MFCC + DTW so với mẫu "Hét ta ơi" ── khoảng cách > 12,5 → bỏ
  ▼
[6] Wake lớp 2: Zipformer chuyển thành chữ, phải bắt đầu bằng "Hesta/hét ta" ── không → bỏ
  ▼
[7] Xác thực giọng chủ: CAM++ so với giọng đã đăng ký ── điểm < 0,65 → im lặng
  ▼
Loa: "Dạ, em nghe"  →  nghe câu lệnh (tối đa 10 s, dừng sau 0,6 s im lặng)
  ▼
[8] STT Zipformer (bản fine-tune): âm thanh → chữ
  ▼  HTTP tới server
[10] Chuẩn hóa chữ  →  [11] Tách câu ghép  →  [12] Hiểu lệnh
  ▼                                            │ không hiểu được
  ▼                                    [14] Bắt dính lệnh (fuzzy)
[15] Tra thiết bị theo phòng/loại, bù ngữ cảnh 45 s
  ▼
[17] Gửi lệnh tới backend Spring Boot → thiết bị (MQTT)
  ▼
[18] Tạo giọng đọc câu trả lời → edge phát ra loa
```

### 1.3 Bảng file chính

| File | Số dòng | Vai trò |
|---|---|---|
| `app/edge_runner.py` | 1 140 | Vòng lặp chính trên Pi: wake, xác thực, nghe lệnh, gửi server, phát loa |
| `app/mic_input.py` | 288 | Đọc mic, đổi tần số lấy mẫu về 16 kHz |
| `app/audio_gate.py` | 174 | Cổng âm lượng, cắt đoạn có tiếng nói |
| `app/wake_template.py` | 242 | MFCC + DTW cho wake word lớp 1 |
| `app/wake_word.py` | 234 | So chữ "Hesta" cho wake word lớp 2 |
| `app/speaker_verify.py` | 254 | Xác thực giọng bằng CAM++ |
| `app/speaker_admin.py`, `app/speaker_api.py` | 273, 290 | Đăng ký giọng chủ từ web |
| `app/stt.py` | 387 | Bọc model nhận dạng (Zipformer / Whisper) |
| `app/pipeline.py` | 1 687 | Điều phối xử lý một câu chữ ở server |
| `app/text_normalize.py` | 177 | Sửa lỗi nghe nhầm phổ biến, bỏ dấu tiếng Việt |
| `app/splitter.py` | 407 | Tách câu ghép |
| `app/intent.py` | 2 222 | Hiểu lệnh: hành động, thiết bị, phòng, tham số |
| `app/name_resolver.py` | 128 | Hiểu lệnh theo tên riêng của thiết bị trong DB |
| `app/command_snap.py` | 167 | Bắt dính câu nghe sai vào lệnh hợp lệ gần nhất |
| `app/device_directory.py`, `app/scene_directory.py` | 790, 333 | Danh bạ thiết bị và kịch bản lấy từ backend |
| `app/dialogue_state.py` | 376 | Nhớ ngữ cảnh hội thoại |
| `app/timer_manager.py` | 164 | Hẹn giờ |
| `app/dispatcher.py` | 639 | Gửi lệnh tới backend, soạn câu xác nhận |
| `app/tts_manager.py` | 841 | Tạo giọng đọc |
| `server.py` | 527 | API FastAPI |
| `config/voice_config.yaml` | | Toàn bộ thông số |
| `config/intents_vi.json` | | Mẫu câu cho từng lệnh |

---

## 2. Kiến thức nền về âm thanh số

### Lấy mẫu (sampling) và tần số lấy mẫu 16 kHz
Âm thanh là sóng áp suất liên tục. Máy tính chỉ lưu được số rời rạc, nên mic "chụp" độ lớn sóng nhiều lần mỗi giây. Mỗi lần chụp là một **mẫu** (sample). **16 kHz** nghĩa là 16 000 mẫu mỗi giây. Đây là chuẩn cho nhận dạng tiếng nói, vì giọng người chủ yếu nằm dưới 8 kHz (theo định lý Nyquist, cần lấy mẫu gấp đôi tần số cao nhất).
- Trong code: hằng số `SR = 16000` ở `app/speaker_verify.py:30` và `app/wake_template.py:25`.

### int16 và float32
Mỗi mẫu lưu dưới dạng số nguyên 16 bit (`int16`, từ −32 768 đến 32 767). Model AI thường cần số thực từ −1 đến 1 (`float32`), nên code chia cho 32 768.
- Ví dụ: `app/speaker_verify.py:74` (hàm `_to_float`), `app/stt.py:221` trở đi.

### Khung (frame) và khúc (chunk)
Âm thanh được cắt thành đoạn ngắn để xử lý dần:
- **Chunk 80 ms** (1 280 mẫu): đơn vị mic gửi lên (`edge.mic.chunk_ms: 80` trong config).
- **Frame 25 ms, bước 10 ms**: đơn vị tính đặc trưng MFCC (`WIN = 400`, `HOP = 160` ở `app/wake_template.py:26-27`).

### RMS (Root Mean Square, căn trung bình bình phương)
Con số đo **độ to** của một đoạn âm thanh: bình phương từng mẫu, lấy trung bình, rồi lấy căn.
- Trong code: `compute_rms` ở `app/audio_gate.py:51`.

### dBFS (decibel so với mức tối đa)
Thang đo độ to theo logarit, trong đó 0 dBFS là mức to nhất có thể (32 767). Mọi âm thanh thật đều có dBFS âm.
- Công thức: dBFS = 20 × log₁₀(RMS ÷ 32 768).
- HESTA dùng `rms_threshold: 200`, tức 20 × log₁₀(200/32 768) ≈ **−44 dBFS**.

### Phổ (spectrum), FFT và thang Mel
- **FFT** (biến đổi Fourier nhanh) tách một khung âm thanh thành các tần số thành phần, giống tách ánh sáng trắng qua lăng kính.
- **Thang Mel** co giãn trục tần số giống tai người: tai phân biệt rõ tần số thấp, kém ở tần số cao.
- Dùng trong `app/wake_template.py:64` (hàm `mfcc`) và trong bước trích đặc trưng của Zipformer, CAM++ (80 dải Mel, `feature_dim: 80` ở `app/stt.py`).

### Đặc trưng (feature)
Là cách biểu diễn âm thanh gọn hơn và dễ so sánh hơn dạng sóng thô. HESTA dùng 3 loại:
- MFCC cho DTW.
- Fbank 80 chiều cho Zipformer và CAM++.
- Embedding 192 chiều cho xác thực giọng (xem mục 7).

---

## 3. Thu âm từ mic

| | |
|---|---|
| **Là gì** | Lớp đọc mic USB qua thư viện `sounddevice`, đổi tần số lấy mẫu của mic (thường 44,1 hoặc 48 kHz) về 16 kHz |
| **Code** | `app/mic_input.py`: `find_input_device` (dòng 44) tìm mic theo tên. `pick_capture_rate` (dòng 74) chọn tần số. `StreamResampler` (dòng 85) đổi tần số bằng bộ lọc FIR 63 hệ số. `MicStream` (dòng 149) là luồng đọc mic. |
| **Thông số** | `edge.mic.device: "USB"`: chọn mic có tên chứa "USB" (mic AB13X trên Pi). `chunk_ms: 80`. `post_playback_mute_ms: 150`: tắt mic thêm 150 ms sau khi loa phát, để máy không tự nghe tiếng của chính mình. |
| **Tắt mic khi phát loa** | `MicStream.muted()` (`app/mic_input.py:230`) |

---

## 4. Cổng âm lượng (Audio Gate)

**Là gì.** Bộ lọc đơn giản nhất và chạy đầu tiên: chỉ khi âm thanh đủ to mới bắt đầu ghi một "đoạn nói". Nhờ vậy CPU không phải chạy các bước nặng phía sau cho tiếng ồn nền.

**Cách hoạt động** (máy trạng thái 3 trạng thái, `app/audio_gate.py:96`, hàm `feed`):
1. **waiting** (chờ): luôn giữ 240 ms âm thanh gần nhất trong bộ đệm gọi là *preroll*. Đây là âm thanh ngay trước lúc vượt ngưỡng, để không mất âm đầu của từ.
2. Khi RMS ≥ ngưỡng liên tục đủ `min_speech_ms` → chuyển sang **recording** (đang ghi), lấy luôn preroll làm phần đầu.
3. Đang ghi mà im lặng liên tục đủ `max_silence_ms` → **complete** (xong một đoạn).

**Thông số** (`config/voice_config.yaml`, mục `audio_gate` và `edge.audio_gate`):

| Thông số | Giá trị | Ý nghĩa |
|---|---|---|
| `rms_threshold` | 200 (≈ −44 dBFS) | Ngưỡng coi là có tiếng nói |
| `min_speech_ms` | 60 | Phải to liên tục ít nhất 60 ms mới tính là bắt đầu nói (chống tiếng "tách") |
| `edge.audio_gate.preroll_ms` | 240 | Giữ 240 ms trước điểm bắt đầu |
| `edge.audio_gate.max_silence_ms` | 480 | Đoạn chờ wake word: im 0,48 s là cắt |
| `edge.command_max_silence_ms` | **600** | Câu lệnh: im **0,6 s** là coi như nói xong |
| `edge.max_command_s` | 10 | Câu lệnh dài tối đa 10 s |
| `edge.listen_timeout_s` | 5 | Sau "Dạ, em nghe", chờ tối đa 5 s để người dùng bắt đầu nói |

Edge gộp 2 mục cấu hình này tại `app/edge_runner.py:1028`.

---

## 5. Wake word lớp 1: MFCC + DTW

**Wake word** là "từ đánh thức", giống "Hey Siri" hay "OK Google". Của HESTA là **"Hét ta ơi"** (chữ "Hesta" đọc theo tiếng Việt). Máy nghe liên tục, nhưng chỉ phản ứng khi nghe đúng câu này.

HESTA không dùng model AI cho lớp này mà dùng **so mẫu**: lưu sẵn vài bản ghi "Hét ta ơi" của chủ nhà, rồi so âm thanh mới với các bản ghi đó. Cách này nhẹ, chạy trong vài chục mili giây.

### 5.1 MFCC (Mel-Frequency Cepstral Coefficients)

**Là gì.** Một dãy 12 con số mô tả "màu âm" của mỗi khung 25 ms, tức hình dạng phổ của âm thanh. Hai người nói cùng một từ sẽ có dãy MFCC gần giống nhau, dù to nhỏ khác nhau.

**Các bước**, theo đúng thứ tự trong `mfcc()` ở `app/wake_template.py:64-82`:
1. **Pre-emphasis**: `x[n] − 0,97·x[n−1]`, làm rõ tần số cao (phụ âm).
2. Cắt khung 25 ms, bước 10 ms, nhân **cửa sổ Hamming** để hai mép khung mượt (`_WINDOW`, dòng 55).
3. **FFT 512 điểm** → phổ công suất.
4. Nhân với **26 bộ lọc Mel** (`_mel_filterbank`, dòng 33) → lấy log.
5. Cắt khung quá nhỏ ở hai đầu (thấp hơn khung to nhất 6 dB).
6. **DCT** (biến đổi cosin rời rạc, `_DCT`, dòng 54) → 13 hệ số, bỏ hệ số đầu (c0, chỉ mang độ to) → còn 12.
7. **CMN** (chuẩn hóa trung bình): trừ trung bình của từng hệ số, để mic to hay nhỏ không ảnh hưởng.

### 5.2 DTW (Dynamic Time Warping, co giãn thời gian động)

**Vấn đề.** Cùng câu "Hét ta ơi", lần nói nhanh dài 0,7 s, lần nói chậm dài 1,1 s. Không thể so từng khung một với nhau.

**Ý tưởng.** DTW tìm cách "kéo giãn" hoặc "nén" trục thời gian của một chuỗi sao cho khớp với chuỗi kia nhiều nhất, rồi trả về tổng khoảng cách sau khi đã khớp. Hình dung như kéo hai sợi dây chun có vạch chia sao cho các vạch giống nhau thẳng hàng.

**Thuật toán** (quy hoạch động, `dtw_open_end` ở `app/wake_template.py:85-110`):
1. Tính ma trận khoảng cách Euclid `d[i][j]` giữa khung *i* của mẫu và khung *j* của âm thanh mới (dòng 93).
2. Ma trận cộng dồn: `acc[i][j] = d[i][j] + min(acc[i−1][j], acc[i−1][j−1], acc[i][j−1])`. Mỗi ô là đường đi ngắn nhất tới đó.
3. **Open-end**: âm thanh mới có thể dài hơn (ví dụ "Hét ta ơi bật đèn"), nên chỉ cần mẫu khớp với **phần đầu** của nó. Hàm chọn điểm kết thúc tốt nhất (dòng 108-110) và trả về vị trí đó, để code biết phần lệnh nói liền phía sau bắt đầu từ đâu.
4. Chia cho độ dài đường đi để ra **khoảng cách chuẩn hóa**. Càng nhỏ càng giống.

**Ra quyết định** (`TemplateWakeDetector.check`, `app/wake_template.py:222`):
- So với mọi mẫu, lấy khoảng cách nhỏ nhất (`distances`, dòng 206).
- Khoảng cách > `threshold` → không phải wake.
- Hai bộ lọc phụ: đỉnh âm lượng `min_peak_rms: 250` (bỏ tiếng nói xa, tiếng TV nhỏ) và `min_voiced_ms: 100` (phải có ít nhất 100 ms âm hữu thanh, tức có cao độ như nguyên âm "e", "a"; chống tiếng gõ phím). Hàm `voiced_ms` ở dòng 128 dùng tự tương quan trong dải 75–400 Hz.

| Thông số | Giá trị | Ghi chú |
|---|---|---|
| `wake_word.engine` | `"template"` | Dùng MFCC + DTW (phương án khác là Whisper tiny, không dùng) |
| `wake_word.template.threshold` | **12,5** | Đo thật 1/12: câu gọi 9,8–12,6, câu thường ≥ 14,3 |
| `templates_dir` | `wake_templates/` | Thư mục chứa mẫu `.wav` |
| `max_query_ratio` | 1,6 | Chỉ so phần đầu dài tối đa 1,6 lần mẫu dài nhất |
| `cooldown_s` | 1,5 | Sau 1 lần wake, chờ 1,5 s mới cho wake tiếp |

Gọi từ edge: `_detect_template` ở `app/edge_runner.py:848`.

---

## 6. Wake word lớp 2: kiểm tra bằng chữ

**Vì sao cần.** DTW chỉ so hình dạng phổ, nên câu nói thường có nhịp và nguyên âm giống "Hét ta ơi" vẫn có thể lọt qua. Lớp 2 dùng chính model nhận dạng Zipformer (đã nạp sẵn trong RAM, không tốn thêm) để đọc đoạn đó thành chữ, rồi kiểm tra chữ có bắt đầu bằng "Hesta" không.

**Code**
- `EdgeRunner.verify_wake` ở `app/edge_runner.py:583`.
- So chữ bằng `WakeWordMatcher.match` ở `app/wake_word.py:135`.
- Danh sách biến thể và thông số trong `WakeVerifyConfig` (`app/wake_word.py:59`).

**Các bước**
1. Lấy thêm **600 ms** âm thanh ngay trước đoạn (`context_ms: 600`). Lý do: preroll chỉ có 240 ms, âm "He" rất nhẹ hay bị cắt mất.
2. Đệm im lặng 500 ms đầu và 1 000 ms cuối (`pad_head_ms`, `pad_tail_ms`), giúp model không "nuốt" âm biên.
3. Chuyển thành chữ, bỏ dấu (ví dụ "hét ta ơi" thành "het ta oi"), rồi tìm "Hesta" trong 3 từ đầu theo 3 cách:
   - **Khớp chính xác** một biến thể trong danh sách: `hesta`, `hecta`, `heta`, `hectai`, `hectoi`… (`variants`, dòng 68).
   - **Khớp mờ**: `fuzz.ratio(chuỗi, "hesta") ≥ 85` (`app/wake_word.py:133`).
   - **Khớp theo mẫu âm** bằng biểu thức chính quy (regex): âm 1 = `he` + (t|c|ch|s|k|p), âm 2 = (t|th|st) + (a|ai) (dòng 75).
4. Không khớp → thử lại với 65% đầu đoạn (`head_ratio: 0,65`), tức chỉ còn "Hes-ta" bỏ "ơi". Đo trên 10 mẫu: cách này nâng tỉ lệ khớp từ 4/10 lên 9/10.
5. Phần chữ **sau** "Hesta ơi" (ví dụ "bật đèn") được giữ lại làm lệnh luôn, không cần chạy nhận dạng lần 2.

---

## 7. Xác thực giọng chủ nhà: CAM++

### 7.1 Khái niệm
- **Nhận dạng người nói** (speaker recognition): xác định **ai** đang nói, khác với nhận dạng giọng nói (STT), là xác định nói **gì**.
- **Xác thực** (verification): trả lời câu hỏi "người này có phải là X không?" (có/không).
- **Embedding (vector đặc trưng giọng)**: model biến một đoạn âm thanh thành một dãy 192 con số. Hai đoạn của cùng một người cho hai vector "chỉ cùng hướng", còn hai người khác nhau cho hai vector lệch hướng. Có thể hình dung như "vân tay giọng nói".
- **Độ tương đồng cosin**: đo góc giữa hai vector. 1 là trùng hướng hoàn toàn, 0 là vuông góc (không liên quan). HESTA chuẩn hóa vector về độ dài 1 (`_l2`, `app/speaker_verify.py:81`), nên cosin chính là tích vô hướng `a @ b`.

### 7.2 Model CAM++
- **Tên đầy đủ**: Context-Aware Masking++, do nhóm 3D-Speaker (Alibaba DAMO) công bố năm 2023.
- **Cấu trúc**: mạng nơ-ron tích chập (CNN). Đầu vào là 80 dải Fbank. Điểm đặc biệt là cơ chế **context-aware masking**: model tự học bỏ qua khung nhiễu và tập trung vào khung mang đặc điểm giọng.
- **File model**: `models/speaker/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx`. Tên file cho biết model được train trên tiếng Trung và tiếng Anh, âm thanh 16 kHz. Đặc điểm giọng ít phụ thuộc ngôn ngữ, nên model vẫn dùng tốt cho tiếng Việt.
- **Định dạng ONNX**: định dạng model trung lập, chạy được bằng ONNX Runtime trên CPU ARM của Pi mà không cần PyTorch.
- **Cách chạy**: qua thư viện `sherpa_onnx.SpeakerEmbeddingExtractor` (`_sherpa_embedder`, `app/speaker_verify.py:86`). Phương án dự phòng `_fbank_onnx_embedder` (dòng 101) tự tính Fbank bằng `kaldi_native_fbank`, rồi chạy `onnxruntime`.

### 7.3 Đăng ký và xác thực
- **Đăng ký** (`enroll`, `app/speaker_verify.py:169`): mỗi câu thu được biến thành 1 embedding, lưu vào `data/voiceprints.json`. Có 2 loại mẫu:
  - `embeddings`: 3 câu dài (tối đa 10).
  - `wake_embeddings`: 5 câu "Hét ta ơi" (`max_wake_clips`: mặc định trong code 20, cấu hình đang đặt 80).
- **Hồ sơ giọng** (`_profile`, dòng 197) = trung bình các embedding, chuẩn hóa độ dài 1.
- **Xác thực câu gọi** (`verify_wake`, dòng 218): tính embedding câu gọi (kèm 0,6 s trước đó), so cosin với hồ sơ của **từng người** đã đăng ký, lấy người có điểm cao nhất. Điểm ≥ `wake_print_threshold` thì chấp nhận.
- **Từ web**: trang "Giọng chủ nhà" gọi các API trong `app/speaker_api.py`:
  - `POST /capture` (dòng 211): thu âm bằng mic Pi.
  - `POST /enroll/finish` (dòng 237): lưu hồ sơ.
  - `POST /test` (dòng 289): thử giọng.
  - `DELETE /people/{name}` (dòng 277): xóa hồ sơ.
- **Gọi từ edge**: `speaker_ok_wake` ở `app/edge_runner.py:660`.

### 7.4 Giới hạn tối đa 5 giọng chủ nhà
- **Vì sao**: máy chấp nhận câu gọi khi giọng khớp **bất kỳ** hồ sơ nào. Mỗi hồ sơ thêm vào là thêm một cơ hội để người lạ lọt. Đo ngày 21/12, ở ngưỡng 0,65 người lạ lọt 1,2% khi so với 1 hồ sơ. Ước tính thô: khoảng 6% với 5 hồ sơ, khoảng 11% với 10 hồ sơ. Hệ thống cũng đã được thử thực địa đúng với 5 người.
- **Code**:
  - Hằng số `MAX_PEOPLE = 5` ở `app/speaker_admin.py:45`.
  - Hàm kiểm tra `full_for_new_name` ở `app/speaker_api.py:146`: trả True khi đã đủ 5 người và tên đang đăng ký là người mới. Thu lại giọng của người đã có vẫn được.
  - API `/capture` và `/enroll/finish` trả lỗi 409 kèm câu `FULL_MSG` (dòng 152). Lúc lưu hồ sơ, hàm kiểm tra lại lần nữa bên trong khóa, phòng trường hợp mở 2 tab cùng bấm lưu.
  - API trạng thái gửi thêm `"maxPeople"` (dòng 195) để web hiện "Đã đăng ký x/5 giọng" và khóa nút Bắt đầu khi đã đủ (file `frontend_hesta/src/components/member/VoiceOwnerSection.tsx`).
  - Script dòng lệnh `scripts/voice_enroll.py --add` cũng từ chối người thứ 6.
  - Test: `tests/test_speaker_admin.py::test_api_limits_owner_count`.

| Thông số (`speaker_verify`) | Giá trị | Ý nghĩa |
|---|---|---|
| `wake_print_threshold` | **0,65** | Ngưỡng cho câu "Hét ta ơi" (nâng từ 0,63 ngày 21/12) |
| `threshold` | 0,58 | Ngưỡng cho câu lệnh dài (khi có kiểm tra lại) |
| `wake_threshold` | 0,42 | Dùng khi người đó chưa có mẫu "Hét ta ơi" riêng |
| `min_speech_s` | 0,5 | Câu ngắn hơn 0,5 s thì không đủ tin cậy để kết luận |
| `trust_verified_wake` | true | Câu gọi đã khớp giọng thì không kiểm tra lại câu lệnh cùng lượt |
| `learn_wake` | false | (Tắt) tự thêm câu gọi khớp chắc vào mẫu |

**Số đo** (mục 10 BENCHMARKS): 5 người, mỗi người lần lượt đóng vai chủ nhà.
- Ở ngưỡng 0,65: chủ nhà được nhận 125/125 lần, người lạ lọt 7/600 lần.
- **EER** (điểm mà tỉ lệ nhận nhầm bằng tỉ lệ từ chối nhầm) là 0,8%, đạt tại ngưỡng 0,672.

---

## 8. Nhận dạng giọng nói (STT): Zipformer

### 8.1 Khái niệm
- **STT / ASR** (Speech-to-Text / Automatic Speech Recognition): chuyển âm thanh thành chữ.
- **Transducer (RNN-T)**: một kiểu kiến trúc ASR gồm 3 mạng nhỏ:
  - **Encoder**: đọc âm thanh, tạo biểu diễn cho từng khung.
  - **Decoder** (prediction network): nhớ các ký tự đã sinh ra trước đó, giống một mô hình ngôn ngữ nhỏ.
  - **Joiner**: kết hợp hai mạng trên để đoán ký tự tiếp theo.

  Ưu điểm: chạy nhanh và không "bịa" câu khi gặp im lặng. Whisper hay mắc lỗi này, ví dụ tự sinh câu "Hãy đăng ký kênh".
- **Zipformer**: kiến trúc encoder do nhóm k2 / Next-gen Kaldi công bố năm 2023, cải tiến từ Conformer. Nó xử lý chuỗi khung ở nhiều độ phân giải thời gian khác nhau (nén rồi giãn, như khóa kéo, nên có tên "zip"), nhờ đó nhẹ và nhanh hơn.
- **BPE token**: model không sinh từng chữ cái mà sinh từng "mảnh từ" trong bộ từ vựng `tokens.txt`.

### 8.2 Model trong HESTA

| | Model gốc | Model fine-tune (đang chạy trên Pi) |
|---|---|---|
| Thư mục | `models/stt/sherpa-onnx-zipformer-vi-int8-2025-04-20` | `models/stt/hesta-zipformer-vi-ft2-2026-12-11` |
| File | `encoder-*.int8.onnx`, `decoder-*.onnx`, `joiner-*.int8.onnx`, `tokens.txt` | Encoder 72,8 MB (int8), decoder 5,2 MB, joiner 1,0 MB |
| Huấn luyện | Theo nhà phát hành: khoảng 70 000 giờ tiếng Việt | Thêm 92,3 giờ (mục 9) |

- **int8 (lượng tử hóa)**: lưu trọng số bằng số nguyên 8 bit thay vì số thực 32 bit. Model nhỏ đi khoảng 4 lần và chạy nhanh hơn trên CPU, đổi lại sai số rất nhỏ.
- **Code**:
  - Nạp model: `SpeechToText._load_sherpa_zipformer` ở `app/stt.py:126`, dùng `sherpa_onnx.OfflineRecognizer.from_transducer(...)`.
  - Chuyển âm thanh thành chữ: `_transcribe_sherpa` ở `app/stt.py:221`. Trước khi đưa vào model, code khuếch đại giọng nhỏ lên mức đỉnh 0,8 (`normalize_peak`), rồi đệm 250 ms im lặng ở đầu và 500 ms ở cuối.
  - Model trả chữ HOA, code đổi về chữ thường.

| Thông số (`edge.command_stt`) | Giá trị | Ý nghĩa |
|---|---|---|
| `engine` | `sherpa_zipformer` | Phương án khác: `faster_whisper` |
| `cpu_threads` | 2 | Chừa nhân CPU cho camera phát hiện té ngã |
| `decoding_method` | `modified_beam_search` | Giữ 4 giả thuyết tốt nhất cùng lúc (`max_active_paths: 4`) thay vì chỉ 1 (greedy). Chính xác hơn, vẫn nhanh. |
| `hotwords` + `hotwords_score: 2.0` | "cửa cuốn, phòng khách, …" | **Từ ưu tiên**: cộng điểm cho các cụm này khi giải mã, để model chọn "cửa cuốn" thay vì "của cuốn" |
| `preload_command_model` | true | Nạp sẵn vào RAM khi khởi động (mất khoảng 2,6 s, dùng khoảng 200 MB) |

**Tốc độ**: RTF khoảng 0,05, tức khoảng 0,1 s cho mỗi câu lệnh trên Pi (mục 4 BENCHMARKS). **RTF** (Real-Time Factor) = thời gian xử lý ÷ độ dài âm thanh. RTF 0,05 nghĩa là 1 giây âm thanh xử lý mất 0,05 giây.

**Whisper (không dùng cho lệnh)**: model ASR của OpenAI. Config ghi bản small mất khoảng 3,1 s mỗi câu, so với 50–90 ms của Zipformer, và hay tự bịa câu. Code vẫn giữ để dự phòng (`STTConfig.engine = "faster_whisper"`, hàm lọc câu bịa `_is_whisper_hallucination` ở `app/edge_runner.py:131`).

---

## 9. Fine-tune model

### 9.1 Ý tưởng
**Fine-tune** (tinh chỉnh) là lấy một model đã học sẵn rồi cho học tiếp trên dữ liệu gần với bài toán của mình.
- Model gốc Zipformer đã nghe khoảng 70 000 giờ tiếng Việt, nên nghe tiếng Việt chung khá tốt.
- Nhưng nó ít gặp 3 thứ: câu lệnh nhà thông minh, giọng miền Trung, và mic rẻ tiền trên Pi.
- Fine-tune dạy thêm đúng 3 thứ đó. Cách này chỉ cần khoảng 100 giờ dữ liệu, thay vì 70 000 giờ nếu train lại từ đầu.

### 9.2 Trọng số (weights) là gì
Model là một mạng nơ-ron gồm **68,6 triệu con số**, gọi là **trọng số** (con số này in ra trong `train.log`: "Number of model parameters: 68625511").
- Âm thanh đi vào được nhân, cộng qua các con số này rồi ra chữ. Toàn bộ "kiến thức nghe tiếng Việt" của model nằm trong đó.
- Trọng số **không phải** tên phòng, tên thiết bị hay ý định. Model STT không biết gì về nhà thông minh, nó chỉ chuyển âm thanh thành chữ.
- **"Nạp trọng số"** là mở file `D:\hesta_voice_data\models\zipformer_vi\exp\pretrained.pt` để bắt đầu từ bộ số đã giỏi sẵn, rồi chỉnh nhẹ chúng.
- Học = nghe câu, đoán chữ, so với chữ đúng, chỉnh trọng số theo hướng giảm sai. Lặp lại hàng chục nghìn lần.

### 9.3 Bốn bộ dữ liệu: dùng làm gì, lấy gì ra

| Bộ | Giờ dùng | Mục đích | Lấy gì ra | Nhãn dùng / không dùng |
|---|---|---|---|---|
| **VN-SLU** | 20,9 | Quen từ vựng và câu lệnh nhà thông minh | Cột `file` (âm thanh) và `sentence` (câu đúng) trong `train.jsonl`, `dev.jsonl`, `test.jsonl` | **Không dùng** `intent`, `entities`, `sentence_annotation`: model STT chỉ học âm thanh → chữ, việc hiểu ý định do bộ luật + fuzzy làm sau |
| **ViMD** | 71,8 | Quen giọng 63 tỉnh, ưu tiên miền Trung | Âm thanh + `text` | Dùng `region`, `province` để chọn tỉ lệ (Trung 100%, Nam 83%, Bắc 67%) và chấm riêng từng miền. Không dùng `gender` |
| **LSVSC** | 30,5 | Giữ khả năng nghe tiếng Việt thường ngày | Âm thanh + `text` | Dùng `dialect` để lấy thêm giọng Trung/Nam, `split` để giữ tập của tác giả. Không dùng `gender`, `age`, `topic`, `emotion` |
| **MUSAN** | khoảng 6 h tiếng ồn | Quen nghe trong phòng ồn | 774 file tiếng ồn | Không có lời nói, chỉ dùng để trộn (mục 9.6) |

**Nhãn từ đâu ra, khớp với file wav thế nào**
- Em không tự gắn nhãn. ViMD và LSVSC trên HuggingFace lưu dạng **parquet** (giống một bảng). Mỗi dòng chứa cả âm thanh, câu chữ và nhãn, do tác giả gắn sẵn.
- `D:\hesta_voice_data\extract_vimd.py` và `extract_lsvsc.py` đọc từng dòng, ghi âm thanh ra `.wav` 16 kHz, rồi ghi một dòng vào `manifest.jsonl` gồm đường dẫn file, câu chữ và nhãn của chính dòng đó. Vì âm thanh và chữ đi cùng một dòng, nên khớp chính xác.
- `manifest_extra.jsonl` là lượt tải thêm: ViMD lấy thêm cho đủ tỉ lệ từng miền (`extract_vimd_extra.py`), LSVSC lấy thêm toàn bộ câu giọng Trung/Nam (`extract_lsvsc_extra.py`).
- VN-SLU có sẵn trong `Capstone/data_set/VN-SLU`. File jsonl ghi tên file wav ở cột `file`.

### 9.4 Chuẩn bị dữ liệu (`D:\hesta_voice_data\train\prepare_lhotse.py`)
1. Gom cặp (âm thanh, câu chữ) từ 3 bộ.
2. **Chuẩn hóa chữ** bằng `train/textnorm.py` cho giống kiểu chữ model gốc đã học: viết HOA, bỏ dấu câu, số viết thành chữ ("26%" → "HAI MƯƠI SÁU PHẦN TRĂM", "16:30" → "MƯỜI SÁU GIỜ BA MƯƠI").
3. **Bỏ câu dài hơn 25 s** (`MAX_DUR = 25.0`), vì card 4 GB không chứa nổi.
4. **Chia tập: giữ nguyên cách chia của tác giả**, không tự chia ngẫu nhiên:

| Tập | Nguồn | Số câu | Giờ |
|---|---|---|---|
| train | ViMD train + LSVSC train + VN-SLU train | 39 207 | 92,3 |
| dev | LSVSC validation + VN-SLU dev | 3 340 | 5,3 |
| test_slu | VN-SLU test | 2 400 | 3,3 |
| test_lsvsc | LSVSC test | 1 909 | 3,4 |
| test_vimd | ViMD test | 231 | 1,1 |

5. Tính sẵn **đặc trưng fbank 80 dải** (dùng thư viện lhotse) lưu vào `train/data/feats_*`, để lúc train GPU không phải tính lại.
6. Đổi đường dẫn sang dạng WSL (`/mnt/d/...`) vì train chạy trong WSL Ubuntu.

### 9.5 Chạy train
**Công cụ**:
- **icefall**: bộ công thức train.
- **k2**: thư viện tính hàm mất mát transducer.
- **lhotse**: thư viện quản lý dữ liệu âm thanh.
- Công thức của HESTA nằm ở `D:\hesta_voice_data\wsl\icefall\egs\hesta_vi\ASR\zipformer\` (gồm `finetune.py` và `asr_datamodule.py`).
- Máy: laptop RTX 3050 4 GB, WSL2.
- Lệnh chạy: `D:\hesta_voice_data\wsl\train_finetune.sh` (lượt 1, tham số `--do-finetune 1 --finetune-ckpt .../pretrained.pt`) và `wsl\train_ft2.sh` (lượt 2, bắt đầu từ `train/exp_ft/pretrained.pt` là model lượt 1). Xuất và chấm: `wsl/export_eval.sh`, `wsl/export_eval2.sh`.
- Nhật ký: `train/train.log`, `train/train2.log`. Checkpoint từng epoch: `train/exp_ft/`, `train/exp_ft2/`.

| | Lượt 1 | Lượt 2 |
|---|---|---|
| Dữ liệu | 92,3 h (39 207 câu) | 193 câu tên thiết bị thu bằng mic Pi (bạn "ban1" + chủ nhà) × 3 tốc độ (0,9/1,0/1,1) × 6 lần lặp, cộng 8 h lấy ngẫu nhiên từ tập 92 h = 6 919 câu (`train/prepare_pi.py`) |
| Bắt đầu từ | `pretrained.pt` (model gốc) | Model lượt 1 |
| Epoch | 4 (khoảng 2 h mỗi epoch) | 3 |
| Learning rate (`base_lr`) | 0,0045 | 0,002 |
| Lô dữ liệu (`max_duration`) | 200 giây âm thanh mỗi lô | |
| Trộn MUSAN, SpecAugment | Có | Có |
| Dev loss theo epoch | 0,283 → 0,155 → 0,147 → 0,149 | 0,223 → 0,220 → 0,219 |
| Xuất model | Trung bình trọng số epoch 2–4 | Trung bình epoch 1–3 → ONNX int8 → `models/stt/hesta-zipformer-vi-ft2-2026-12-11` |

**Epoch là gì, vì sao 4**
- 1 epoch = model nghe **hết một lượt** toàn bộ tập train.
- Một lượt chưa đủ để học. Quá nhiều lượt thì model "học thuộc" (overfitting): đúng với câu đã nghe, kém với câu mới.
- Chọn số epoch bằng cách đo **dev loss** (sai số trên tập dev, model không học) sau mỗi epoch. Lượt 1: từ epoch 2 gần như không giảm, sang epoch 4 nhích lên, nên dừng ở 4.

**Learning rate (tốc độ học)**: mỗi lần chỉnh trọng số được phép thay đổi bao nhiêu. Fine-tune dùng số nhỏ để chỉ "chỉnh nhẹ", không phá kiến thức cũ. Lượt 2 nhỏ hơn lượt 1 vì chỉ tinh chỉnh thêm.

**Trung bình trọng số (model averaging)**: lấy trung bình bộ trọng số của vài epoch cuối. Kết quả ổn định hơn lấy riêng một epoch.

**Quên kiến thức cũ (catastrophic forgetting)**: học dữ liệu mới quá kỹ thì model quên cái đã biết. Đây là lý do lượt 2 trộn thêm 8 giờ dữ liệu cũ.

### 9.6 Trộn tiếng ồn MUSAN
- **File gốc**: `D:\hesta_voice_data\raw\MUSAN\noise\free-sound` (728 file) và `...\noise\sound-bible` (46 file). Hai thư mục `music` và `speech` trống, vì bản mirror trên HuggingFace không kèm phần đó.
- **Chuẩn bị**: `train/prepare_musan.py` cắt tiếng ồn thành đoạn 10 s, bỏ đoạn ngắn hơn 5 s, tính sẵn đặc trưng. Kết quả nằm ở `train/data/feats_musan` (140 MB) và danh sách `train/data/musan_cuts.jsonl.gz`.
- **Trộn trong lúc train, không tạo file mới**: dòng 244 của `wsl/icefall/egs/hesta_vi/ASR/zipformer/asr_datamodule.py`, `CutMix(cuts=cuts_musan, p=0.5, snr=(10, 20))`.
  - `p=0.5`: mỗi lần lấy một câu ra học, có 50% khả năng câu đó bị trộn một đoạn ồn chọn ngẫu nhiên.
  - `snr=(10, 20)`: **SNR** (tỉ lệ tín hiệu trên nhiễu) ngẫu nhiên từ 10 đến 20 dB. Nghĩa là giọng mạnh gấp khoảng 10 đến 100 lần tiếng ồn (theo năng lượng), giống TV hay quạt trong phòng.
  - Câu đã trộn chỉ nằm trong bộ nhớ, không ghi ra đĩa. Mỗi epoch trộn lại khác, nên model không học thuộc được kiểu nhiễu nào.
- Bật bằng `enable_musan: true` (ghi trong `train.log`).

### 9.7 SpecAugment
- **Là gì**: che ngẫu nhiên vài khoảng thời gian và vài dải tần của âm thanh (trên đặc trưng fbank) trước khi đưa cho model. Model buộc phải đoán từ ngữ cảnh, giống người nghe điện thoại bị rè.
- **Code**: `asr_datamodule.py` dòng 264–285, bật bằng `enable_spec_aug: true`.
- **Thông số**:
  - `num_frame_masks = 10`, `frames_mask_size = 100`: che tối đa 10 khoảng thời gian, mỗi khoảng tới 100 khung (khoảng 1 s).
  - `num_feature_masks = 2`, `features_mask_size = 27`: che 2 dải tần, mỗi dải tới 27 trong 80 dải.
  - `time_warp_factor = 80`: co giãn nhẹ trục thời gian, giống nói nhanh hay chậm hơn một chút.
- Cũng làm ngẫu nhiên trong bộ nhớ. Cộng dồn với MUSAN: một câu có thể vừa bị trộn ồn vừa bị che phổ.

### 9.8 Vì sao làm vậy thì model tốt hơn
- Nghe hàng chục nghìn câu đúng loại giọng và đúng loại câu cần, model dần ưu tiên các cách đọc đó:
  - Từ VN-SLU, nó học "cửa cuốn" hay đi sau "mở/đóng".
  - Từ ViMD, nó học người Huế đọc "phòng" thế nào.
  - Từ câu thu bằng mic Pi, nó học kiểu méo tiếng của mic AB13X.
- Trộn ồn và che phổ giúp model không chỉ đúng trong phòng yên tĩnh.

**Kết quả** (WER, chi tiết ở trang "Fine-tune STT" của `test-overall.xlsx`):

| Bộ test | Gốc | Lượt 1 | Lượt 2 |
|---|---|---|---|
| VN-SLU test | 12,56% | 4,87% | 5,22% |
| ViMD miền Trung | 12,51% | 8,78% | 9,08% |
| 40 lệnh mic Pi (không dùng để train) | 14,3% | 13,4% | 7,6% |
| "Hét ta ơi" | khoảng 66% | khoảng 22% | 0% |

Lượt 2 kém lượt 1 chút ít trên tập công khai, nhưng tốt hơn hẳn trên mic Pi và tên thiết bị thật, nên chọn lượt 2 để chạy trên Pi.

---

## 10. Chuẩn hóa chữ sau STT

**Là gì.** Sửa các lỗi nghe nhầm hay gặp bằng biểu thức chính quy, trước khi hiểu lệnh.

| Code | Chức năng |
|---|---|
| `_TRANSCRIPT_CORRECTIONS` (`app/text_normalize.py:15`) | Danh sách (mẫu regex → chữ thay thế). Ví dụ: "kết bạn" → "kịch bản", "tắc đèn" → "tắt đèn", "mắt tơ" → "master", "trái kịch bản" → "chạy kịch bản", "đang mở hãy đóng" → "đang mở hay đóng", bỏ "răng", "rứa" của tiếng miền Trung |
| `polish_transcript` (dòng 151) | Áp lần lượt các quy tắc trên. Được gọi ở `app/pipeline.py`, hàm `_process_text_core`. |
| `strip_vietnamese_tones` (dòng 165) | **Bỏ dấu tiếng Việt**: "khách" → "khach", "đ" → "d". Dùng chuẩn Unicode NFD để tách dấu ra khỏi chữ cái, rồi xóa các ký tự dấu (loại `Mn`). Hầu hết các phép so khớp mờ đều chạy trên chuỗi đã bỏ dấu, vì STT hay sai dấu. |
| `normalize_spoken_numbers` (`app/intent.py:224`) | Đổi số đọc thành chữ số: "hai mươi lăm" → 25 |

**Regex (biểu thức chính quy)** là ngôn ngữ mô tả mẫu chuỗi. Ví dụ `\b(?:trái|trả)\s+(?=kịch\s+bản\b)` nghĩa là: chữ "trái" hoặc "trả", theo sau là khoảng trắng, và ngay sau đó phải là "kịch bản".

---

## 11. Tách câu ghép

**Là gì.** Câu "bật đèn phòng khách và bật quạt phòng khách" được tách thành 2 lệnh đơn để chạy riêng.

| Code | Chức năng |
|---|---|
| `split_compound_command` (`app/splitter.py:202`) | Hàm chính |
| `CLAUSE_CONJUNCTIONS` (dòng 47) | Các từ nối dùng để tách: "và", "rồi", "sau đó", "xong"… |
| `_insert_implicit_breaks` (dòng 175) | STT không có dấu phẩy: "bật ti vi bật đèn" → chèn dấu ngắt trước động từ thứ hai |
| `find_action_verb`, `extract_device_phrase`, `extract_room_name` (dòng 114–144) | Tìm động từ, thiết bị, phòng trong từng vế để **bù phần thiếu**. Ví dụ "bật đèn và quạt phòng khách" → vế 1 được bù thêm "phòng khách". |

Ở `app/pipeline.py`, các vế không liên quan nhau chạy song song (`concurrent.futures`). Nếu câu có cả kịch bản lẫn thiết bị thì chạy kịch bản trước.

---

## 12. Hiểu lệnh (Intent)

**Intent** (ý định) là kết quả hiểu một câu, gồm: **hành động** (TURN_ON, SET_TEMPERATURE…), **loại thiết bị** (light, fan…), **phòng**, **tham số** (nhiệt độ 25, độ sáng 50%, màu đỏ), và **gợi ý tên thiết bị** ("ngủ" trong "đèn ngủ"). Kết quả là lớp `IntentResult` (`app/intent.py:283`).

HESTA hiểu lệnh **bằng luật** (rule-based), không dùng model AI. Lý do: tập lệnh nhà thông minh hữu hạn, cần chạy nhanh trên Pi, và cần kết quả dễ đoán (không được "sáng tạo" khi điều khiển thiết bị điện).

### 12.1 Thứ tự xử lý trong `IntentMapper.map` (`app/intent.py:1811`)

| Bước | Dòng | Làm gì |
|---|---|---|
| 0 | 1830 | Chặn câu phủ định ("đừng bật"), câu loại trừ ("tắt hết trừ…") |
| 0A | 1868 | Nhận diện lệnh kịch bản: `_SCENE_ACTIVATE_RE` (dòng 327), `_SCENE_DEACTIVATE_RE` (dòng 331) |
| 0B | 1879 | Ngôn ngữ đời thường: hẹn giờ, hỏi trạng thái ("cửa cuốn đang mở hay đóng"), "tôi lạnh quá", "tôi buồn ngủ" |
| 1 | 1911 | Tách tên phòng ra khỏi câu (`extract_room`, dòng 820; khớp mờ tên phòng ở dòng 893, 904) |
| Lớp bảo vệ 1 | 1914 | Chặn thiết bị không hỗ trợ: `_UNSUPPORTED_DOMAIN_RE` (dòng 692): tủ lạnh, máy giặt, mở nhạc… |
| 1.5 | 1936 | Trích chế độ ánh sáng, màu |
| 2 | 1977, 2143 | **Khớp mờ** phần còn lại với mọi mẫu câu trong `config/intents_vi.json` bằng `process.extractOne(..., scorer=fuzz.WRatio)` |
| Lớp bảo vệ 2–4 | 2098–2164 | Câu không có tín hiệu nhà thông minh (`_SMART_HOME_SIGNAL_RE`, dòng 703). Câu có danh từ thiết bị rõ ràng thì chỉ cho khớp đúng nhóm thiết bị đó (`_EXPLICIT_DEVICE_GROUPS`, dòng 713). Kiểm tra chất lượng khớp mờ (`_is_fuzzy_match_trustworthy`, dòng 1323). |
| 3 | 2184 | Trích tham số (`extract_parameters`, dòng 987) |
| 4 | 2187 | Trích gợi ý tên thiết bị |

### 12.2 File mẫu câu `config/intents_vi.json`
Mỗi mục có dạng `{"action": "TURN_ON", "device_type": "fan", "patterns": ["bật quạt", "mở quạt", ...]}`. Hiện có khoảng 40 intent và 650 mẫu câu. Thêm lệnh mới chủ yếu là thêm mẫu vào file này, ví dụ loại `computer` mới thêm ngày 21/12.

### 12.3 Hiểu theo tên riêng trong DB
`name_first_intent` (`app/name_resolver.py:68`) chạy **trước** `IntentMapper.map` (`app/pipeline.py:1018-1019`). Hàm này tìm tên thiết bị đúng như trong DB ("Đèn chiếu TV", "Điều hòa DAIKIN") ngay trong câu nói.

| Thông số | Giá trị | Ý nghĩa |
|---|---|---|
| `intent.min_confidence` | 68 | Điểm khớp mờ tối thiểu (thang 0–100) để chấp nhận một mẫu câu |
| `intent.context_ttl_seconds` | 45 | Thời gian nhớ ngữ cảnh (mục 15) |

---

## 13. Fuzzy match và thư viện rapidfuzz

### 13.1 Fuzzy match là gì
**So khớp mờ**: đo hai chuỗi giống nhau bao nhiêu phần trăm, thay vì chỉ so bằng/không bằng. Nhờ vậy "bat den phong khac" (STT nghe sai) vẫn khớp được với "bat den phong khach".

### 13.2 Khoảng cách Levenshtein
Số thao tác ít nhất (thêm, xóa, thay 1 ký tự) để biến chuỗi A thành chuỗi B.
- Ví dụ "khac" → "khach": thêm 1 chữ "h", khoảng cách = 1.
- Tính bằng quy hoạch động, cùng ý tưởng với DTW ở mục 5.

### 13.3 Thư viện rapidfuzz
Thư viện Python viết lõi bằng C++, rất nhanh. Cài qua `requirements.txt` (dòng `rapidfuzz`), import bằng `from rapidfuzz import fuzz, process`.

| Hàm | Cách tính | Khi nào dùng |
|---|---|---|
| `fuzz.ratio(a, b)` | 100 × (1 − khoảng cách ÷ tổng độ dài), dựa trên Levenshtein | So hai chuỗi dài gần bằng nhau |
| `fuzz.partial_ratio` | Lấy đoạn con giống nhất của chuỗi dài để so với chuỗi ngắn | Một chuỗi nằm trong chuỗi kia |
| `fuzz.token_sort_ratio` | Sắp xếp các từ theo thứ tự chữ cái rồi mới so | Đảo thứ tự từ: "phòng khách đèn" và "đèn phòng khách" |
| `fuzz.token_set_ratio` | So phần giao của 2 tập từ | Câu có thêm từ thừa |
| `fuzz.WRatio` | Tự kết hợp các cách trên, có trọng số | Khớp mẫu câu lệnh (mạnh nhưng dễ cho điểm ảo, nên cần lớp bảo vệ 4) |
| `process.extractOne(q, list, scorer=...)` | Trả phần tử giống `q` nhất trong danh sách | Tìm mẫu câu gần nhất |
| `process.extract(q, list, limit=2)` | Trả 2 phần tử giống nhất | Command Snap (so điểm hạng 1 với hạng 2) |

### 13.4 Những chỗ dùng rapidfuzz trong HESTA

| File:dòng | Hàm rapidfuzz | Mục đích |
|---|---|---|
| `app/wake_word.py:20, 133` | `fuzz.ratio` | So chữ nghe được với "hesta" (wake lớp 2) |
| `app/intent.py:22` | import `fuzz, process` | |
| `app/intent.py:893, 904` | `fuzz.ratio` | Khớp tên phòng ("phòng khác" ≈ "phòng khách") |
| `app/intent.py:1239` | `fuzz.ratio`, `token_set_ratio` | Khớp tên kịch bản |
| `app/intent.py:1323-1364` | `ratio`, `token_sort_ratio`, `token_set_ratio` | Kiểm tra lại kết quả `WRatio` có đáng tin không |
| `app/intent.py:1995, 2143` | `process.extractOne(..., fuzz.WRatio)` | **Khớp câu với mẫu lệnh** (bước 2 của intent) |
| `app/scene_directory.py:18, 319-321` | `ratio`, `token_sort_ratio`, `token_set_ratio` | Tìm kịch bản theo tên |
| `app/command_snap.py:24, 151` | `process.extract(..., fuzz.ratio, limit=2)` | Bắt dính lệnh (mục 14) |

---

## 14. Bắt dính lệnh (Command Snap)

Trong bài thuyết trình, đây là phần gọi là **"fuzzy match"** (cột "Fine-tune + fuzzy").

**Ý tưởng.** Một ngôi nhà chỉ có **tập lệnh hữu hạn**: (động từ) × (thiết bị đang có) × (tham số). Vì vậy có thể sinh sẵn **toàn bộ câu lệnh hợp lệ** của chính nhà đó. Khi một câu không hiểu được, tìm câu hợp lệ giống nó nhất rồi chạy câu đó.

**Code**: `CommandSnapper` (`app/command_snap.py:93`).
1. `build` (dòng 102): sinh câu mẫu từ danh sách thiết bị và kịch bản của nhà.
   - Mỗi loại thiết bị có mẫu câu riêng trong `_TYPE_TEMPLATES` (dòng 46), ví dụ đèn có "bật {d}", "tắt {d}", "đặt độ sáng {d} {n} phần trăm".
   - Thêm câu tự nhiên `_NATURAL_PHRASES` (dòng 61) và câu hẹn giờ `_TIMER_SUFFIX` (dòng 44).
   - Số câu mẫu tùy theo số thiết bị của nhà, in ra log dạng "Command snapper: N câu lệnh mẫu".
2. `_key` (dòng 77): đưa câu về dạng so sánh: bỏ dấu, chữ thường, bỏ dấu câu, mọi con số thay bằng `<n>`.
3. `snap` (dòng 143):
   - Câu phủ định ("đừng", "không được", `_NEGATION_RE` ở dòng 34) thì **không bao giờ** bắt dính, tránh biến "đừng bật đèn" thành "bật đèn".
   - `process.extract(..., scorer=fuzz.ratio, limit=2)`: lấy 2 câu giống nhất.
   - Điểm < `min_score` (78) thì bỏ.
   - Câu mẫu có chỗ trống số thì điền đúng con số người dùng đã nói. Người dùng không nói số thì không đoán.
4. Nơi gọi: `VoicePipeline.process_text` (`app/pipeline.py:1476`). Chỉ chạy khi `snap=True` (edge luôn bật) **và** lần hiểu đầu tiên thất bại với một trong các lỗi ở `_SNAP_RETRY_ERRORS` (dòng 39). Nếu câu chỉ đang mơ hồ (cần hỏi lại phòng nào) thì chỉ thay khi điểm ≥ 90.

**Số đo** (mục 12): fine-tune 95,1% → fine-tune + fuzzy 96,5% đúng lệnh. Model gốc: 80,2% → 85,8%.

---

## 15. Tra thiết bị, kịch bản và ngữ cảnh hội thoại

### 15.1 Danh bạ thiết bị (`app/device_directory.py`)
- `refresh` (dòng 324): gọi backend `GET /internal/devices?homeId=...` kèm header `X-Internal-Api-Key`, lưu vào bộ nhớ đệm. Tự làm mới mỗi 60 s (`device_directory.refresh_interval_seconds`).
- `_build_cache` (dòng 191): ánh xạ loại thiết bị trong DB sang loại chuẩn của voice qua `TYPE_ALIASES` (ví dụ `rolling_door` → `gate`, `smart_plug` → `socket`) và theo tên ("quạt" → `fan`).
- `resolve` (dòng 375): tìm thiết bị theo (nhà, phòng, loại). Có nhiều thiết bị cùng loại trong phòng thì trả tất cả.
- **`HESTA_HOME_ID`** (biến môi trường trong `.env` của Pi): giới hạn chỉ dùng thiết bị của **một** nhà. Thiếu biến này, voice sẽ đọc thiết bị của mọi nhà (lỗi tìm ra ngày 20/12). Edge in cảnh báo nếu biến này trống.

### 15.2 Danh bạ kịch bản (`app/scene_directory.py`)
- `refresh` (dòng 111) gọi backend `/internal/scenes`.
- `resolve_scene` (dòng 192) tìm theo tên, cho phép khớp mờ, nói số thứ tự ("kịch bản 1") hoặc từ đồng nghĩa (`_expand_scene_synonyms`, dòng 50).

### 15.3 Ngữ cảnh hội thoại (`app/dialogue_state.py`)
- **Là gì**: nhớ lệnh trước trong **45 giây**, để hiểu câu thiếu thông tin. Ví dụ: "bật đèn phòng khách" rồi "tắt đi", hoặc "chỉnh điều hòa 25 độ" rồi "tăng thêm 2 độ".
- `DialogueState(ttl_seconds=45)` (hàm khởi tạo ở dòng 92) lưu riêng cho từng phiên (nhà, người dùng).
- `fill_missing` (dòng 233) bù phòng và loại thiết bị còn thiếu. Gọi ở `app/pipeline.py:1150`.
- `set_pending_clarification` (dòng 181) nhớ câu hỏi lại ("Bạn muốn bật đèn phòng nào?") để hiểu câu trả lời ngắn ("phòng khách").
- Mẫu câu ngắn được hiểu theo ngữ cảnh: `CONTEXT_ACTION_PATTERNS` (`app/intent.py:732`): "tắt đi", "bật lên", "mở ra"…

---

## 16. Hẹn giờ

| | |
|---|---|
| **Ví dụ** | "sau 10 phút tắt quạt phòng khách", "bật máy bơm trong 15 phút rồi tắt" |
| **Hiểu câu** | `_parse_timer_intent` (`app/intent.py:1407`), đổi thời gian ra giây bằng `_parse_duration_seconds` (dòng 1367) |
| **Chạy** | `VoiceTimerManager.schedule` (`app/timer_manager.py:67`) tạo một `threading.Timer`. Hết giờ thì chạy lại lệnh. |
| **Giới hạn** | Tối đa 24 giờ (`MAX_TIMER_SECONDS`, dòng 23), tối đa 20 hẹn giờ mỗi nhà (`MAX_TIMERS_PER_HOME`, dòng 24) |
| **Lưu ý** | Hẹn giờ nằm trong RAM: khởi động lại dịch vụ là mất |

---

## 17. Gửi lệnh tới thiết bị (Dispatcher)

- `Dispatcher.dispatch` (`app/dispatcher.py:380`): gửi `POST {BACKEND_BASE_URL}/internal/devices/{device_id}/actions` với nội dung `{"action": "TURN_ON", "parameters": {...}, "userId": ...}` và header `X-Internal-Api-Key`. Backend Spring Boot kiểm tra quyền, rồi gửi lệnh tới thiết bị qua MQTT.
- `dispatch_batch` (dòng 494): gửi song song cho nhiều thiết bị (tối đa 5 luồng, `backend.max_workers`).
- `dispatch_scene` (dòng 549): chạy hoặc tắt kịch bản.
- `summary_message` (dòng 61): soạn câu xác nhận tự nhiên, ví dụ "Đã tắt 2 đèn Phòng khách".
- Thông số: `backend.request_timeout_seconds: 6.0`. Khóa nội bộ đọc từ biến môi trường `INTERNAL_API_KEY`.

---

## 18. Đọc câu trả lời (TTS)

**TTS** (Text-to-Speech) là chuyển chữ thành giọng nói.

| Engine | Hàm trong `app/tts_manager.py` | Đặc điểm |
|---|---|---|
| **gTTS** (đang dùng, `tts.primary_engine: gtts`) | `_synthesize_gtts_sync` (dòng 251) | Giọng Google. **Cần internet.** Khoảng 0,5 s cho mỗi câu mới. |
| edge-tts "Hoài My" | `DEFAULT_VOICE = "vi-VN-HoaiMyNeural"` (dòng 29) | Giọng Microsoft, cần internet |
| Piper | `_synthesize_piper_sync` (dòng 189), model `assets/piper/vi_VN-vais1000-medium.onnx` | **Offline hoàn toàn**, khoảng 150 ms |

- **Bộ nhớ đệm**: câu đã đọc được lưu thành file trong `.cache/tts/` (`save_to_cache`, dòng 457), lần sau phát ngay không cần mạng. Các câu hay dùng được tạo sẵn khi khởi động (`start_warmup`, dòng 756).
- Chọn engine: `_configure_tts_engine` (`server.py:48`), theo biến môi trường `TTS_PRIMARY_ENGINE` hoặc theo config.
- Phát âm thanh trên Pi: lớp `Player` (`app/edge_runner.py:210`) gọi `ffplay`.

---

## 19. Server và API

**FastAPI**: thư viện Python để viết API web. Chạy bằng **uvicorn** (ASGI server) tại cổng 8001 (`server.py:527`).

| API | Dòng trong `server.py` | Chức năng |
|---|---|---|
| `GET /health` | 258 | Kiểm tra dịch vụ còn sống |
| `POST /api/voice/process` | 411 | Nhận **chữ**, trả kết quả và âm thanh trả lời. Edge và nút lệnh nhanh trên web dùng API này. |
| `POST /api/voice/process-audio` | 449 | Nhận **file âm thanh** từ web, tự nhận dạng rồi xử lý |
| `GET /api/voice/tts` | 284 | Tạo giọng đọc cho một câu |
| `GET /api/voice/suggestions` | 320 | Gợi ý lệnh theo thiết bị trong nhà |
| `/api/voice/speaker/...` | `app/speaker_api.py` | Quản lý giọng chủ nhà (mục 7.3) |

**Đường mạng từ web**: trình duyệt → `voice.hesta.homes` (nginx trên VPS, kiểm tra đăng nhập JWT) → đường hầm SSH ngược → Pi cổng 8001. Lỗi 502 nghĩa là đường hầm hoặc server trên Pi đang tắt.

**Xử lý đồng thời**: pipeline chạy trong luồng riêng (`asyncio.to_thread`, `server.py:435`), để một lệnh chậm không chặn các request khác.

---

## 20. Đánh giá và chỉ số đo

| Chỉ số | Định nghĩa | Code |
|---|---|---|
| **WER** (Word Error Rate, tỉ lệ lỗi từ) | (số từ bị thay + bị xóa + bị chèn) ÷ tổng số từ đúng. Đo khâu **nghe**. | `edits` (`scripts/compare_stt_models.py:51`, khoảng cách Levenshtein theo **từ**), `norm` (dòng 29, chuẩn hóa trước khi so) |
| **Câu có lỗi từ** | Tỉ lệ câu sai ít nhất 1 từ | `scripts/score_field_test.py` |
| **Đúng lệnh** | Câu làm đúng thiết bị + hành động + tham số, hoặc trả lời đúng câu hỏi. Đo **kết quả cuối**. | `judge` trong `scripts/field_test_spec.py` (đáp án viết tay cho 43 lệnh) |
| **RTF** | Thời gian xử lý ÷ độ dài âm thanh | `scripts/eval_vnslu.py` |
| **EER** | Ngưỡng tại đó tỉ lệ nhận nhầm người lạ bằng tỉ lệ từ chối nhầm chủ nhà | `scripts/score_field_test.py` (phần speaker) |
| **Khoảng tin cậy 95%** | Khoảng mà giá trị thật nằm trong với độ tin cậy 95%. HESTA dùng công thức Wilson. | Tính tay, xem tin nhắn 21/12 |

| Script | Chức năng |
|---|---|
| `scripts/score_field_test.py` | Chấm bộ thử thực địa (429 câu, 5 người) theo 4 cấu hình A0 / A / C0 / C, kèm wake word và xác thực giọng |
| `scripts/field_test_spec.py` | Đề 43 lệnh và đáp án |
| `scripts/eval_vnslu.py`, `scripts/eval_vnslu_nlu.py` | Chấm tập test VN-SLU (2 401 câu) |
| `scripts/collect_eval_set.py` | Thu âm có hướng dẫn trên Pi |
| `scripts/run_voice_test_suite.py` | Bộ thử chữ không cần mic, dùng `MockTransport` giả lập backend |
| `tests/` | 640 test pytest |

Bốn cấu hình trong báo cáo:
- **A0**: model gốc, không fuzzy.
- **A**: model gốc + fuzzy.
- **C0**: fine-tune, không fuzzy.
- **C**: fine-tune + fuzzy (đang chạy trên Pi).

### 20.1 Quy trình kiểm thử
1. **Thu dữ liệu test**: người thật đọc đúng đề 43 lệnh (`scripts/field_test_spec.py`) bằng mic Pi, ở 2 điều kiện: gần và yên tĩnh (`fcmd_`), xa 2 m có TV (`fcmd2_`). Dùng `scripts/collect_eval_set.py`. Người test phải là người model chưa từng nghe lúc train.
2. **Chấm offline** bằng `scripts/score_field_test.py`. Chỉ một lệnh, script tự làm hết:
   - đọc đáp án trong `meta.jsonl`;
   - đưa từng file wav qua 4 cấu hình (A0/A/C0/C);
   - cho chữ nghe được qua phần hiểu lệnh với bộ gửi lệnh giả, nên không bật thiết bị thật (danh sách thiết bị lấy từ bản chụp `recordings/regression/inventory.json`, không cần mạng);
   - so kết quả với đáp án bằng hàm `judge`.
3. **Kết quả** ghi ra `docs/FIELD_TEST_REPORT.md` (bảng tổng hợp và câu sai) và `docs/field_test_report.json` (từng câu). Mỗi lần chạy sẽ ghi đè 2 file này.
4. **Nhật ký số đo**: `D:\hesta_voice_data\BENCHMARKS.md`, bản copy trong repo ở `docs/VOICE_BENCHMARKS.md`.

### 20.2 Thư mục trình hội đồng
`D:\hesta_voice_data\HOI_DONG_du_lieu_test_voice\`:
- `1_thuc_dia_5_nguoi_20261221`: 5 người, 595 file.
- `2_giong_AI_ElevenLabs`: 10 giọng × 43 lệnh.
- `3_giong_nu_Hue_hue1`: giọng nữ Huế.
- `4_tham_khao_khong_dung_cham_diem`: ban1 và duc, đã dùng để train nên không chấm.
- `5_bao_cao_ket_qua`: các báo cáo.
- `6_script_cham_diem`: bản sao các script.
- **`test-overall.xlsx`**: bảng Excel tổng hợp nhiều trang, số liệu tính bằng công thức từ dữ liệu từng câu.
- `README.md`: hướng dẫn.

### 20.3 Chạy lại test trước hội đồng (PowerShell)
```
cd C:\Users\Admin\Desktop\Capstone\backend_hesta\voice-service
$env:PYTHONIOENCODING = "utf-8"
python scripts/score_field_test.py --root "D:/hesta_voice_data/HOI_DONG_du_lieu_test_voice/1_thuc_dia_5_nguoi_20261221" --speakers viet --skip wake,speaker,background
```
Lệnh trên chạy khoảng 20 giây cho 1 người. Bỏ `--speakers viet --skip ...` để chạy đầy đủ 5 người.

---

## 21. Bảng tra nhanh thông số

| Thông số | Giá trị | Vị trí trong `config/voice_config.yaml` | Đọc ở code |
|---|---|---|---|
| Ngưỡng âm lượng | 200 RMS ≈ −44 dBFS | `audio_gate.rms_threshold` | `app/audio_gate.py:96` |
| Tối thiểu để tính là nói | 60 ms | `audio_gate.min_speech_ms` | `app/audio_gate.py` |
| Preroll | 240 ms | `edge.audio_gate.preroll_ms` | `app/audio_gate.py` |
| Ngắt câu lệnh | 600 ms im lặng | `edge.command_max_silence_ms` | `app/edge_runner.py` |
| Ngắt đoạn wake | 480 ms im lặng | `edge.audio_gate.max_silence_ms` | `app/audio_gate.py` |
| Câu lệnh tối đa | 10 s | `edge.max_command_s` | `app/edge_runner.py:781` |
| Chờ bắt đầu nói | 5 s | `edge.listen_timeout_s` | `app/edge_runner.py:781` |
| Ngưỡng DTW | 12,5 | `wake_word.template.threshold` | `app/wake_template.py:222` |
| Khớp chữ "Hesta" | ≥ 85 | `wake_word.verify.min_score` | `app/wake_word.py:133` |
| Âm thanh lấy thêm trước câu gọi | 600 ms | `wake_word.verify.context_ms` | `app/edge_runner.py:583` |
| Nghỉ giữa 2 lần wake | 1,5 s | `wake_word.cooldown_s` | `app/edge_runner.py:848` |
| Ngưỡng giọng câu gọi | **0,65** | `speaker_verify.wake_print_threshold` | `app/speaker_verify.py:218` |
| Ngưỡng giọng câu lệnh | 0,58 | `speaker_verify.threshold` | `app/speaker_verify.py:240` |
| Luồng CPU cho STT | 2 | `edge.command_stt.cpu_threads` | `app/stt.py:126` |
| Beam search | 4 đường | `edge.command_stt.max_active_paths` | `app/stt.py:126` |
| Điểm từ ưu tiên | 2,0 | `edge.command_stt.hotwords_score` | `app/stt.py:95` |
| Đệm đầu/cuối STT | 250 / 500 ms | `edge.command_stt.pad_head_ms`, `pad_tail_ms` | `app/stt.py:221` |
| Khớp mẫu câu lệnh | ≥ 68 | `intent.min_confidence` | `app/intent.py:2157` |
| Nhớ ngữ cảnh | 45 s | `intent.context_ttl_seconds` | `app/dialogue_state.py:92` |
| Bắt dính lệnh | ≥ 78 | (mặc định trong code) | `app/command_snap.py:94` |
| Làm mới danh bạ thiết bị | 60 s | `device_directory.refresh_interval_seconds` | `app/device_directory.py` |
| Hẹn giờ | ≤ 24 h, ≤ 20/nhà | (hằng số) | `app/timer_manager.py:23-24` |
| Engine giọng đọc | gTTS | `tts.primary_engine` | `server.py:48` |

---

## 22. Bảng tra nhanh thư viện

| Thư viện | Import ở đâu | Dùng để |
|---|---|---|
| `sherpa-onnx` | `app/stt.py:127`, `app/speaker_verify.py:87` | Chạy Zipformer (STT) và CAM++ (xác thực giọng) |
| `onnxruntime` | `app/speaker_verify.py:103` | Chạy model ONNX (phương án dự phòng) |
| `kaldi_native_fbank` | `app/speaker_verify.py:102` | Tính đặc trưng Fbank (phương án dự phòng) |
| `numpy` | hầu hết các file | Xử lý mảng âm thanh, MFCC, DTW, cosin |
| `rapidfuzz` | `app/intent.py:22`, `app/command_snap.py:24`, `app/wake_word.py:20`, `app/scene_directory.py:18` | So khớp mờ (mục 13) |
| `sounddevice` | `app/mic_input.py` | Đọc mic |
| `httpx` | `app/dispatcher.py:18`, `app/device_directory.py:24`, `app/scene_directory.py:17` | Gọi HTTP tới backend |
| `fastapi`, `uvicorn`, `pydantic` | `server.py`, `app/speaker_api.py` | API web |
| `pyyaml`, `python-dotenv` | `app/pipeline.py:22-23` | Đọc config và `.env` |
| `gTTS`, `edge-tts`, `piper` | `app/tts_manager.py` | Giọng đọc |
| `faster-whisper` | `app/stt.py` | Whisper (dự phòng, không dùng cho lệnh) |
| `pytest`, `jiwer` | `tests/` | Kiểm thử, tính WER |

---

## 23. Bảng thuật ngữ A–Z

| Thuật ngữ | Giải thích ngắn | Mục |
|---|---|---|
| ASR / STT | Nhận dạng giọng nói, chuyển âm thanh thành chữ | 8 |
| Audio Gate | Cổng âm lượng, chỉ ghi khi đủ to | 4 |
| Beam search | Giải mã giữ nhiều giả thuyết tốt nhất cùng lúc | 8 |
| BPE | Cách chia từ thành các mảnh nhỏ cho model | 8 |
| CAM++ | Model tạo vân tay giọng nói | 7 |
| CutMix | Lệnh của lhotse trộn tiếng ồn vào câu lúc train | 9.6 |
| CMN | Trừ trung bình đặc trưng để không phụ thuộc mic | 5.1 |
| Cosin | Độ giống nhau về hướng của 2 vector | 7.1 |
| Data augmentation | Tạo thêm dữ liệu bằng nhiễu, đổi tốc độ | 9 |
| dBFS | Độ to so với mức tối đa, luôn âm | 2 |
| DCT | Biến đổi cosin rời rạc, bước cuối của MFCC | 5.1 |
| Dev loss | Sai số trên tập kiểm tra khi train | 9 |
| DTW | So hai chuỗi có tốc độ khác nhau | 5.2 |
| Edge | Chương trình chạy sát thiết bị (trên Pi) | 1.1 |
| EER | Điểm cân bằng lỗi của xác thực giọng | 7.3, 20 |
| Embedding | Vector số đại diện cho một đoạn âm thanh | 7.1 |
| Encoder / Decoder / Joiner | 3 phần của model transducer | 8.1 |
| Epoch | Một lần học hết dữ liệu | 9.5 |
| Learning rate | Mức chỉnh trọng số mỗi lần học | 9.5 |
| Manifest | File jsonl liệt kê file âm thanh + câu chữ + nhãn | 9.3 |
| MUSAN | Bộ tiếng ồn dùng để trộn khi train | 9.6 |
| FFT | Tách âm thanh thành các tần số | 2 |
| Fbank | Năng lượng theo dải Mel, đặc trưng đầu vào của model | 2 |
| Fine-tune | Cho model đã học sẵn học tiếp dữ liệu riêng | 9 |
| Fuzzy match | So khớp mờ | 13 |
| Hotwords | Từ được ưu tiên khi nhận dạng | 8 |
| Intent | Ý định của câu: hành động + thiết bị + phòng + tham số | 12 |
| int8 / lượng tử hóa | Lưu trọng số bằng số nguyên 8 bit cho nhẹ | 8.2 |
| Levenshtein | Số thao tác sửa để biến chuỗi này thành chuỗi kia | 13.2 |
| Mel | Thang tần số theo cảm nhận của tai | 2 |
| MFCC | 12 hệ số mô tả màu âm của mỗi khung | 5.1 |
| ONNX | Định dạng model chạy được ở nhiều nơi | 7.2 |
| Overfitting | Model học thuộc, kém với câu mới | 9.5 |
| Parquet | Định dạng bảng dữ liệu, mỗi dòng chứa âm thanh + chữ + nhãn | 9.3 |
| Preroll | Âm thanh giữ lại ngay trước khi bắt đầu ghi | 4 |
| Regex | Biểu thức mô tả mẫu chuỗi | 10 |
| RMS | Độ to trung bình của một đoạn âm thanh | 2 |
| RTF | Thời gian xử lý ÷ độ dài âm thanh | 8.2 |
| Sampling 16 kHz | Lấy 16 000 mẫu mỗi giây | 2 |
| Snap | Bắt dính câu nghe sai vào lệnh hợp lệ | 14 |
| SNR | Tỉ lệ tín hiệu trên nhiễu (dB) | 9.6 |
| SpecAugment | Che ngẫu nhiên thời gian/tần số khi train | 9.7 |
| Transducer (RNN-T) | Kiến trúc nhận dạng giọng nói của Zipformer | 8.1 |
| Trọng số (weights) | 68,6 triệu con số chứa kiến thức của model | 9.2 |
| TTS | Chuyển chữ thành giọng nói | 18 |
| Wake word | Từ đánh thức "Hét ta ơi" | 5, 6 |
| WER | Tỉ lệ lỗi từ | 20 |
| Zipformer | Kiến trúc encoder nhẹ, nhanh của Next-gen Kaldi | 8.1 |

---

## 24. Câu hỏi hội đồng và doanh nghiệp hay hỏi

Đáp án dựa trên code và số đo thật. Chỗ nào hệ thống **chưa làm được** thì nói thẳng là chưa làm được, kèm hướng phát triển. Hội đồng đánh giá cao việc biết rõ giới hạn của hệ thống hơn là nói quá.

### 24.1 Người lạ thu âm giọng chủ nhà rồi phát lại thì có bật được thiết bị không?
**Có thể được. Đây là giới hạn đã biết.** CAM++ chỉ so "vân tay giọng". Nó không phân biệt được giọng nói trực tiếp với giọng phát qua loa (kiểu tấn công này gọi là *replay attack*). HESTA chưa có lớp chống giả giọng (*anti-spoofing / liveness detection*).
- Những thứ làm việc này khó hơn:
  - Phải có bản ghi đúng câu "Hét ta ơi" của chủ nhà, đủ rõ, phát gần mic.
  - Kẻ đó phải ở trong nhà hoặc sát nhà mới phát được tới mic.
  - Lệnh phải ra trong cùng lượt.
  - Mọi lệnh vẫn đi qua phân quyền của backend.
- Hướng phát triển:
  - Thêm model chống giả giọng (huấn luyện trên bộ dữ liệu ASVspoof).
  - Hỏi lại một câu ngẫu nhiên trước các lệnh nhạy cảm.
  - Không cho điều khiển bằng giọng các thiết bị an ninh như khóa cửa hay cửa cuốn, hoặc bắt xác nhận trên app.

### 24.2 Dùng AI nhái giọng (voice cloning) thì sao?
Giống câu 24.1. Giọng nhân bản đủ tốt có thể vượt qua CAM++, vì CAM++ được thiết kế để nhận ra người, không phải để phát hiện giọng giả. Cách phòng chống cũng giống câu 24.1. Đây là vấn đề chung của mọi hệ thống xác thực bằng giọng nói, kể cả của các hãng lớn.

### 24.3 Mất internet thì trợ lý còn chạy không?
- **Vẫn chạy trên Pi, không cần mạng**:
  - nghe "Hét ta ơi";
  - xác thực giọng;
  - chuyển giọng thành chữ (Zipformer);
  - hiểu lệnh.
- **Cần mạng**:
  - Gửi lệnh tới thiết bị: lệnh đi qua backend Spring Boot (`backend.base_url`) rồi tới thiết bị qua MQTT. Backend đặt trên server, nên mất mạng thì không điều khiển được.
  - Đọc câu trả lời bằng gTTS (giọng Google). Câu đã từng đọc được lưu trên đĩa nên vẫn phát được. Câu mới thì không.
- Hướng khắc phục:
  - Đổi sang `piper` (TTS chạy offline 100%, đã có sẵn trong cấu hình `tts.primary_engine`).
  - Cho Pi gửi MQTT trực tiếp tới thiết bị trong mạng LAN khi mất kết nối tới server.

### 24.4 Âm thanh có bị ghi lại hay gửi lên mạng không? (quyền riêng tư)
- Mic luôn mở, nhưng âm thanh chỉ nằm trong RAM. Cổng âm lượng chỉ giữ 240 ms gần nhất.
- Chức năng lưu câu lệnh ra đĩa (`save_command_audio`) **mặc định tắt**.
- Nhận dạng giọng chạy ngay trên Pi, không gửi âm thanh lên Google hay bất kỳ cloud nào. Thứ gửi lên server chỉ là **chữ** của câu lệnh.
- Khi đăng ký giọng, Pi lưu:
  - "vân tay giọng" (dãy số) trong `data/voiceprints.json`;
  - vài đoạn "Hét ta ơi" ngắn làm mẫu so DTW trong `wake_templates/enrolled`.
- Tất cả nằm trên Pi trong nhà. Xóa người trên web thì xóa luôn hồ sơ đó.

### 24.5 Sao không dùng Google Speech, Whisper hay ChatGPT cho dễ?
- **Riêng tư**: âm thanh không rời khỏi nhà.
- **Không tốn phí theo lượt** và chạy được khi mất mạng.
- **Nhanh**: Zipformer chạy khoảng 0,1 s mỗi câu trên Pi (RTF 0,05). Model Whisper chạy trên Pi chậm hơn nhiều, còn gọi cloud thì mất thêm thời gian gửi đi và nhận về.
- **Chỉnh được**: model mở nên fine-tune được cho giọng miền Trung và tên thiết bị. Kết quả: WER thực địa giảm từ 17,6% xuống 9,0%.

### 24.6 Hai người cùng nói, hoặc TV đang mở, thì sao?
- Đã thử: đứng xa 2 m, TV đang mở → đúng lệnh **95,8%** (215 câu). Gần và yên tĩnh là 97,2%.
- Hai người cùng nói một lúc thì chưa thử. Rất có thể câu bị lẫn và nghe sai, vì hệ thống chỉ có 1 mic, không tách được từng giọng.
- Hướng phát triển: dùng mic nhiều đầu thu (mic array) có lọc tiếng vọng.

### 24.7 Giọng trẻ em, người già, giọng Bắc, giọng Nam thì sao?
- Người thật mới thử 5 nam thanh niên miền Trung.
- Giọng Bắc, giọng Nam và giọng nữ: thử bằng 10 giọng AI ElevenLabs, đúng lệnh 97,7–100%. Số này **không gộp** với kết quả người thật, vì âm thanh AI sạch hơn thực tế.
- Trẻ em và người già **chưa thử**. Giọng trẻ em cao hơn nhiều so với dữ liệu train, nên có thể kém hơn. Đây là giới hạn cần nêu.

### 24.8 Nghe nhầm "bật" thành "tắt", hoặc nhầm thiết bị, thì sao?
- Fine-tune giảm lỗi nghe. Phần hiểu lệnh chỉ chấp nhận câu khớp mẫu đủ chắc (độ tin ≥ 68). Bắt dính lệnh (fuzzy) chỉ dùng khi không hiểu được, và cần độ giống ≥ 78.
- Không hiểu thì máy nói là không hiểu, không đoán bừa.
- Ở cấu hình đang chạy còn 15/429 câu sai (3,5%), liệt kê đủ ở trang "Cau sai (C)" của `test-overall.xlsx`.
- Lỡ sai thì người dùng nói lại hoặc sửa trên app. Thiết bị nhạy cảm nên có bước xác nhận (xem câu 24.1).

### 24.9 Trẻ con trong nhà có ra lệnh được không? Có phân quyền theo từng người không?
**Có, phân quyền theo từng giọng** (mục 26).
- Chủ nhà bấm nút … cạnh giọng → "Phân quyền thiết bị", chọn từng phòng, từng thiết bị: Không / Chỉ xem / Điều khiển, giống hệt phân quyền tài khoản thành viên.
- Ví dụ giọng của con chỉ được bật đèn phòng con. Con nói "tắt điều hòa phòng khách" thì máy trả lời "Giọng của … không có quyền điều khiển điều hòa phòng khách" và không gửi lệnh.
- Ngoài ra backend vẫn kiểm tra quyền của tài khoản chủ nhà mà Pi dùng (`HESTA_USER_ID`), nên quyền cuối cùng là phần giao của 2 lớp.
- Không muốn trẻ ra lệnh gì cả thì đừng đăng ký giọng trẻ.

### 24.10 Mất bao lâu từ lúc nói xong tới lúc đèn bật?
| Bước | Thời gian (đo thật) |
|---|---|
| So MFCC+DTW | khoảng 40 ms |
| Chờ im lặng để biết đã nói xong | 0,6 s (cấu hình) |
| Zipformer chuyển thành chữ | khoảng 0,1 s |
| gTTS đọc câu trả lời mới | khoảng 0,5 s (câu đã đọc rồi thì lấy từ đĩa) |

Thời gian gửi lệnh qua backend và MQTT phụ thuộc mạng, chưa đo riêng.

### 24.11 Đổi tên phòng hay thêm thiết bị mới có phải train lại không?
**Không.** Danh sách thiết bị và kịch bản được tải lại từ database mỗi 60 giây (`device_directory.refresh_interval_seconds`). Phần hiểu lệnh tự khớp theo tên mới. Chỉ khi tên quá lạ (từ nước ngoài, tên riêng) mà model hay nghe sai thì mới thêm vào `hotwords` để Zipformer ưu tiên. Việc này chỉ sửa cấu hình, không train lại.

### 24.12 Chi phí khi triển khai cho nhiều nhà?
- Mỗi nhà một Orange Pi tự xử lý giọng nói. Không thuê GPU cloud, không trả phí theo lượt gọi.
- Model dùng khoảng 200 MB RAM, nạp mất 2,6 s, chạy khoảng 0,1 s mỗi câu.
- Server chỉ nhận chữ, nên tải server rất nhẹ khi số nhà tăng.

### 24.13 Vì sao chỉ đạt 96,5%, không phải 100%?
- 15 câu sai chủ yếu thuộc 2 nhóm:
  - "Hỏi trạng thái" (83,3%): câu hỏi đa dạng, mẫu câu chưa phủ hết.
  - Câu nói tự nhiên, dùng từ địa phương.
- Mỗi câu sai đều được ghi lại kèm chữ model nghe ra, nên biết chính xác cần thêm mẫu câu nào.
- Không hệ thống nhận dạng giọng nói nào đạt 100% trong điều kiện thật.

### 24.14 Chỉ 5 người test thì có đủ tin cậy không?
- Đây là giới hạn, nên nói thẳng. Bù lại có nhiều nguồn khác:
  - 429 câu thật ở 2 điều kiện;
  - 430 câu giọng AI;
  - tập test công khai VN-SLU 2 401 câu, model chưa từng học (WER 13,4% → 6,3%);
  - giọng nữ Huế;
  - 725 lượt so giọng cho xác thực.
- Cả 5 người test đều chưa từng có giọng trong dữ liệu train, trừ Đức. Đức được tách riêng thành nhóm "đã nghe".
- Toàn bộ file ghi âm và script chấm đều lưu lại, chạy lại được trước hội đồng.

### 24.15 Lấy dữ liệu train từ đâu? Có vi phạm bản quyền không?
- Dùng các bộ dữ liệu công khai: VN-SLU, ViMD, LSVSC trên HuggingFace, tiếng ồn MUSAN, cộng 193 câu tự thu bằng mic Pi.
- Dùng cho mục đích nghiên cứu trong đồ án.
- Nếu thương mại hóa thì cần kiểm tra lại giấy phép từng bộ, hoặc thay bằng dữ liệu tự thu có sự đồng ý của người nói.

### 24.16 TV phát câu "Hét ta ơi" thì máy có thức không?
- Lớp 1 và lớp 2 có thể cho qua, vì nghe đúng âm thanh và đúng chữ.
- Nhưng lớp 3 (CAM++) chặn lại, vì giọng trên TV không phải giọng chủ nhà đã đăng ký.
- Trước khi đăng ký giọng, máy thức 134/150 lần khi gọi. Sau khi đăng ký thì thức 125/125 lần với chủ nhà. Người lạ lọt 7/600 (1,2%) ở ngưỡng 0,65.

### 24.17 Pi khởi động lại hay mất điện thì mất gì?
- **Còn**: hồ sơ giọng, mẫu wake word, cấu hình (lưu trên thẻ nhớ); lịch kịch bản (lưu trong database ở backend).
- **Mất**: hẹn giờ bằng giọng nói đang chạy, vì chỉ nằm trong RAM (mục 16); ngữ cảnh hội thoại 45 s gần nhất.
- Dịch vụ tự chạy lại khi Pi khởi động.

### 24.18 Sao không cho AI (LLM) tự hiểu mọi câu cho thông minh hơn?
- Trên Pi không đủ sức chạy LLM nhanh. Gọi LLM trên cloud thì lại cần mạng, tốn phí và chậm hơn.
- Bộ luật + fuzzy chạy nhẹ trên CPU của Pi và cho kết quả **đoán trước được**: cùng một câu luôn ra cùng một lệnh. Điều này quan trọng khi điều khiển thiết bị thật.
- Đánh đổi là câu quá lạ thì không hiểu. Đó là lý do nhóm "Hỏi trạng thái" còn thấp.
- Hướng phát triển: dùng một model nhỏ chạy trên máy làm phương án dự phòng cho câu không khớp luật.

---

## 25. Các model và thuật toán: dùng làm gì, lấy gì ra, huấn luyện thế nào

Tóm tắt từng "bộ não" trong hệ thống. Chỉ có 2 model AI thật sự (Zipformer và CAM++). Các bước còn lại là thuật toán hoặc bộ luật, không cần huấn luyện.

| # | Thành phần | Loại | Dùng làm gì | Đầu vào → đầu ra | Huấn luyện |
|---|---|---|---|---|---|
| 1 | MFCC + DTW | Thuật toán so mẫu | Wake word lớp 1: có giống "Hét ta ơi" không | Âm thanh → 1 điểm khoảng cách | Không train. Chỉ lưu vài câu mẫu khi đăng ký giọng |
| 2 | **Zipformer** (transducer) | Model AI nhận dạng giọng nói | Wake word lớp 2 (đọc câu gọi thành chữ) và nghe câu lệnh | Âm thanh 16 kHz → chữ tiếng Việt | Model gốc khoảng 70 000 giờ (nhà phát hành). Em fine-tune thêm 2 lượt (mục 9) |
| 3 | **CAM++** | Model AI nhận dạng người nói | Wake word lớp 3: có phải giọng chủ nhà không, là ai | Âm thanh → vân tay giọng 192 số → điểm giống 0–1 | Train sẵn bởi nhóm 3D-Speaker. Em **không train lại**, chỉ đăng ký giọng |
| 4 | Bộ hiểu lệnh (intent) | Bộ luật + rapidfuzz | Từ chữ ra lệnh: hành động, thiết bị, phòng, giá trị | Chữ → lệnh có cấu trúc | Không train. Viết mẫu câu trong `config/intents_vi.json` |
| 5 | Bắt dính lệnh (snap) | Fuzzy match | Câu nghe sai → câu lệnh hợp lệ gần nhất | Chữ → câu lệnh chuẩn (nếu giống ≥ 78) | Không train. Tập câu sinh tự động từ danh sách thiết bị |
| 6 | gTTS | Dịch vụ của Google | Đọc câu trả lời | Chữ → file mp3 | Không train (dùng dịch vụ có sẵn) |

### 25.1 MFCC + DTW (không phải model AI)
- **Dùng làm gì**: bộ lọc rẻ nhất cho wake word, chạy trên mọi đoạn có tiếng nói. Mục tiêu là loại 99% âm thanh không liên quan trước khi gọi model AI.
- **Lấy gì ra**: MFCC biến mỗi khung 25 ms thành 12 số mô tả hình dạng phổ. DTW ghép chuỗi khung của câu mới với câu mẫu, rồi trả về **khoảng cách trung bình**. Khoảng cách ≤ 12,5 thì cho qua.
- **"Huấn luyện"**: không có. Lúc đăng ký giọng, máy chọn vài câu "Hét ta ơi" có độ dài gần trung vị, lưu vào `wake_templates/enrolled/` làm mẫu (`install_templates`, `app/speaker_admin.py`).
- **Ưu, nhược**: rất nhanh (khoảng 40 ms) và không cần GPU. Nhưng dễ nhầm câu có âm gần giống, nên phải có lớp 2 và lớp 3 phía sau.
- Chi tiết: mục 5.

### 25.2 Zipformer: nhận dạng giọng nói (STT)
- **Dùng làm gì**:
  1. Đọc câu gọi thành chữ để chắc đó là "Hét ta" (wake word lớp 2).
  2. Nghe câu lệnh sau "Dạ, em nghe".
- **Lấy gì ra**: chữ tiếng Việt. Bên trong:
  - âm thanh → 80 dải fbank mỗi 10 ms;
  - **encoder** biến mỗi khung thành biểu diễn;
  - **decoder** nhớ các mảnh từ đã sinh;
  - **joiner** đoán mảnh từ tiếp theo (BPE token trong `tokens.txt`);
  - giải mã bằng `modified_beam_search` (giữ 4 giả thuyết), có cộng điểm cho **hotwords** như tên thiết bị.
- **Kích thước**: 68,6 triệu tham số (trọng số). Bản int8 trên Pi: encoder 72,8 MB, dùng khoảng 200 MB RAM, khoảng 0,1 s mỗi câu.
- **Huấn luyện**:
  - **Model gốc** (sherpa-onnx-zipformer-vi, 2025): nhà phát hành train trên khoảng 70 000 giờ tiếng Việt. Em tải về dùng, không train từ đầu.
  - **Fine-tune lượt 1**: 92,3 giờ (VN-SLU + ViMD + LSVSC), trộn tiếng ồn MUSAN và SpecAugment. 4 epoch trên RTX 3050, khoảng 2 giờ mỗi epoch.
  - **Fine-tune lượt 2**: 193 câu tên thiết bị thu bằng mic Pi, cộng 8 giờ dữ liệu cũ, 3 epoch.
  - **Nhãn dùng**: chỉ cặp (âm thanh, câu chữ đúng). Không dùng nhãn ý định hay giới tính.
  - **Hàm mục tiêu**: pruned RNN-T loss (thư viện k2). Model được chỉnh để tăng xác suất ra đúng câu chữ.
  - **Xuất model**: lấy trung bình trọng số các epoch, xuất ONNX, lượng tử int8.
- **Kết quả**: thực địa 429 câu, WER 17,6% → 9,0%; VN-SLU 2 401 câu, 13,4% → 6,3%.
- Chi tiết: mục 8 và 9.

### 25.3 CAM++: nhận dạng người nói
- **Dùng làm gì**: trả lời câu hỏi "đây có phải một trong các giọng chủ nhà đã đăng ký không, và là ai". Chạy ngay trên câu "Hét ta ơi".
- **Lấy gì ra**: một **vân tay giọng** (embedding) gồm **192 số** cho mỗi đoạn âm thanh. Máy so độ giống cosin giữa vân tay câu gọi và hồ sơ từng người (trung bình vân tay các câu lúc đăng ký), lấy người giống nhất. Điểm ≥ 0,65 thì chấp nhận.
- **Huấn luyện**:
  - Nhóm 3D-Speaker (Alibaba DAMO) **train sẵn** trên dữ liệu tiếng Trung và tiếng Anh (theo tên file `..._sv_zh_en_16k-common_advanced.onnx`). Mục tiêu khi train: vân tay của cùng một người gần nhau, của hai người khác nhau xa nhau.
  - Em **không train lại**, vì đặc điểm giọng (độ dày, âm sắc) ít phụ thuộc ngôn ngữ.
  - "Đăng ký giọng" **không phải là train**: chỉ tính vân tay 3 câu dài và 5 câu "Hét ta ơi" rồi lưu lại (`data/voiceprints.json`). Code có sẵn chức năng **tự học thêm** câu gọi có điểm cao khi có lệnh theo sau (tối đa 30 câu), nhưng đang **tắt** (`learn_wake: false`).
  - Phần em làm là **chọn ngưỡng**: đo trên 5 người (725 lượt so), chọn 0,65. Chủ nhà được nhận 125/125, người lạ lọt 7/600.
- Chi tiết: mục 7.

### 25.4 Bộ hiểu lệnh và bắt dính lệnh (không phải model AI)
- **Dùng làm gì**: biến chữ thành lệnh. Ví dụ "tắt đèn phòng khách" → hành động TURN_OFF, loại `light`, phòng "phòng khách".
- **Cách làm**:
  1. Chuẩn hóa chữ.
  2. Tách câu ghép.
  3. So với các mẫu câu trong `intents_vi.json` bằng rapidfuzz (độ tin ≥ 68).
  4. Tách phòng, tên riêng, giá trị (nhiệt độ, độ sáng, màu).
  5. Không hiểu thì thử **bắt dính** vào câu lệnh hợp lệ gần nhất (≥ 78).
- **Vì sao không dùng model AI cho bước này**: chạy nhẹ trên Pi, kết quả đoán trước được, dễ sửa (thêm 1 mẫu câu là xong). Nhờ STT đã fine-tune, chữ đầu vào đúng hơn nên bộ luật hiểu đúng hơn: 80,2% → 96,5% đúng lệnh.
- Chi tiết: mục 10–14.

### 25.5 gTTS: đọc câu trả lời
- **Dùng làm gì**: đọc câu trả lời như "Đã tắt đèn phòng khách".
- **Lấy gì ra**: file mp3 giọng Google. Câu đã đọc được lưu đĩa để lần sau phát ngay.
- **Huấn luyện**: không. Đây là dịch vụ có sẵn và cần internet. Có thể đổi sang Piper (offline) trong cấu hình.
- Chi tiết: mục 18.

---

## 26. Phân quyền theo giọng nói

**Ý tưởng**: mỗi giọng chủ nhà đã đăng ký có quyền riêng với từng thiết bị, theo đúng mô hình phân quyền tài khoản thành viên. Giọng của Việt chỉ điều khiển được thiết bị phân cho Việt. Thiết bị khác thì máy trả lời "không có quyền" và **không gửi lệnh**.

### 26.1 Ba mức quyền (giống tài khoản)
| Mức | Điều khiển | Hỏi trạng thái |
|---|---|---|
| Không (NONE) | Không | Không |
| Chỉ xem (VIEW) | Không | Có |
| Điều khiển (CONTROL) | Có | Có |

- **Toàn bộ nhà** (scope ALL): điều khiển mọi thiết bị. Đây là mặc định cho giọng mới và giọng cũ.
- **Tùy chỉnh** (scope CUSTOM): mức của thiết bị lấy theo mức riêng của thiết bị nếu có, không thì theo mức của phòng, không thì là Không.
- **Kịch bản**: chạy được khi giọng có quyền Điều khiển với **mọi** thiết bị trong kịch bản.
- **Hẹn giờ**: kiểm tra quyền ngay lúc đặt. Lúc tới giờ cũng kiểm tra lại, nên đổi quyền sau khi đặt vẫn có hiệu lực.
- **Lệnh nhiều thiết bị** ("tắt tất cả đèn"): chỉ chạy các thiết bị được phép. Thiết bị còn lại được ghi là không có quyền.

### 26.2 Cách dùng trên web
Cài đặt → Giọng nói → bấm **…** cạnh tên giọng → **Phân quyền thiết bị**. Chọn "Toàn bộ nhà" hoặc "Tùy chỉnh" rồi chọn mức cho từng phòng, từng thiết bị, rồi bấm **Lưu quyền**. Chỉ chủ nhà mới làm được.

### 26.3 Luồng chạy
1. Edge xác thực giọng câu gọi bằng CAM++ và biết tên người nói (ví dụ "Việt").
2. Edge gửi chữ của câu lệnh **kèm tên giọng** (`speaker`) tới server (`VoiceServerClient.process`, `app/edge_runner.py`).
3. Server đặt tên giọng vào ngữ cảnh của lượt xử lý (`voice_access.current_speaker`, một ContextVar). Câu ghép chạy song song vẫn mang theo ngữ cảnh này.
4. Trước khi gửi lệnh tới từng thiết bị, pipeline tra mức quyền (`level_for_current`). Thiết bị không đủ quyền thì không gửi, ghi `ACCESS_DENIED`, và máy đọc câu "Giọng của Việt không có quyền điều khiển …".
5. Backend vẫn kiểm tra quyền tài khoản như cũ (lớp thứ 2).

### 26.4 Code
- `app/voice_access.py`: lưu và đọc quyền (`data/voice_access.json` trên Pi, không đụng database), quy tắc tính mức quyền, ContextVar giọng đang nói.
- `app/speaker_api.py`: API `GET` và `PUT /api/voice/speaker/access` (chỉ chủ nhà). Xóa giọng thì xóa luôn quyền của giọng đó.
- `app/pipeline.py`: kiểm tra quyền ở 4 chỗ:
  - gửi lệnh thiết bị;
  - kịch bản (`_voice_scene_allowed`);
  - hẹn giờ;
  - hỏi trạng thái (`_voice_viewable`).
- `app/edge_runner.py`: gửi tên giọng đã xác thực (`command_speaker`).
- Web: `frontend_hesta/src/components/member/VoiceAccessPanel.tsx`. Panel này dùng lại đúng bộ chỉnh quyền `AccessEditor` của tài khoản thành viên. Menu … ở `VoiceOwnerSection.tsx`.
- Test: `tests/test_voice_access.py` (18 test).
  - Giọng Việt bật được đèn phòng khách, nhưng bị chặn với đèn phòng ngủ và backend không nhận lệnh nào.
  - Mức Chỉ xem: hỏi được trạng thái nhưng không điều khiển được.
  - Kịch bản có thiết bị ngoài quyền bị chặn.
  - Hẹn giờ bị chặn lúc đặt.
  - Câu ghép chỉ chạy phần được phép.
  - Giọng chủ nhà không phân quyền vẫn toàn quyền.
  - Lệnh từ nút trên web (không có giọng) không bị ảnh hưởng.

### 26.5 Giới hạn
- Phân quyền giọng chỉ chắc chắn khi **xác thực giọng đang bật**. Khi tắt, máy không biết ai đang nói nên không áp được.
- Vẫn chịu rủi ro nhận nhầm người của CAM++ (mục 24.1, 24.2). Nếu giọng A bị nhận thành B, lệnh chạy theo quyền của B.

