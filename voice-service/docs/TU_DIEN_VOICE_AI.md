# Từ điển kỹ thuật HESTA Voice AI

Tài liệu tra cứu toàn bộ công nghệ trong chức năng giọng nói của HESTA, viết cho người mới học công nghệ thông tin. Mỗi mục trả lời 4 câu hỏi: **nó là gì**, **nó làm gì trong HESTA**, **nó nằm ở đâu trong code**, và **thông số nào điều khiển nó**.

- Mọi đường dẫn tính từ thư mục `backend_hesta/voice-service/`.
- Số dòng là theo code ngày 21/12/2026, có thể lệch vài dòng sau mỗi lần sửa. Nếu lệch, tìm theo tên hàm.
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
  - `wake_embeddings`: 5 câu "Hét ta ơi" (tối đa 20, `max_wake_clips`).
- **Hồ sơ giọng** (`_profile`, dòng 197) = trung bình các embedding, chuẩn hóa độ dài 1.
- **Xác thực câu gọi** (`verify_wake`, dòng 218): tính embedding câu gọi (kèm 0,6 s trước đó), so cosin với hồ sơ của **từng người** đã đăng ký, lấy người có điểm cao nhất. Điểm ≥ `wake_print_threshold` thì chấp nhận.
- **Từ web**: trang "Giọng chủ nhà" gọi các API trong `app/speaker_api.py`:
  - `POST /capture` (dòng 201): thu âm bằng mic Pi.
  - `POST /enroll/finish` (dòng 225): lưu hồ sơ.
  - `POST /test` (dòng 273): thử giọng.
  - `DELETE /people/{name}` (dòng 261): xóa hồ sơ.
- **Gọi từ edge**: `speaker_ok_wake` ở `app/edge_runner.py:660`.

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

**Fine-tune** (tinh chỉnh) là lấy một model đã học sẵn rồi cho học tiếp trên dữ liệu gần với bài toán của mình. Cách này rẻ hơn rất nhiều so với train từ đầu: chỉ cần khoảng 100 giờ dữ liệu thay vì 70 000 giờ.

| | Chi tiết |
|---|---|
| Công cụ | **icefall** (công thức huấn luyện), **k2** (thư viện tính hàm mất mát cho transducer), **lhotse** (chuẩn bị dữ liệu) |
| Máy | Laptop RTX 3050 4 GB, chạy trên WSL2 Ubuntu |
| Script chuẩn bị dữ liệu | `D:\hesta_voice_data\train\prepare_lhotse.py` (gom ViMD, LSVSC, VN-SLU thành manifest), `prepare_musan.py` (nhiễu), `prepare_pi.py` (câu thu bằng mic Pi). Các script này nằm ngoài repo. |
| Lượt 1 | 92,3 giờ, 39 207 câu (VN-SLU 20,9 h, ViMD 71,8 h ưu tiên miền Trung, LSVSC 30,5 h; lọc câu ≤ 25 s), trộn nhiễu MUSAN. 4 epoch, khoảng 2 giờ/epoch. Dev loss 0,283 → 0,149. |
| Lượt 2 | 193 câu tên thiết bị thu bằng mic Pi × 3 tốc độ (0,9 / 1,0 / 1,1) × 6 lần lặp, cộng 8 giờ dữ liệu cũ để model không quên kiến thức chung. 6 919 câu, 3 epoch. |
| Xuất model | Lấy trung bình trọng số các epoch (lượt 2: epoch 1–3), xuất ONNX, lượng tử int8 |

Thuật ngữ:
- **Epoch**: một lần học hết toàn bộ dữ liệu.
- **Dev loss**: sai số trên tập kiểm tra không dùng để học. Giảm là tốt. Nếu tăng lại thì model bắt đầu "học thuộc".
- **Data augmentation** (tăng cường dữ liệu): tạo thêm dữ liệu bằng cách trộn nhiễu, đổi tốc độ nói.
- **Catastrophic forgetting** (quên kiến thức cũ): khi học dữ liệu mới quá kỹ, model quên cái đã biết. Đây là lý do lượt 2 trộn thêm 8 giờ dữ liệu cũ.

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
| Epoch | Một lần học hết dữ liệu | 9 |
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
| Preroll | Âm thanh giữ lại ngay trước khi bắt đầu ghi | 4 |
| Regex | Biểu thức mô tả mẫu chuỗi | 10 |
| RMS | Độ to trung bình của một đoạn âm thanh | 2 |
| RTF | Thời gian xử lý ÷ độ dài âm thanh | 8.2 |
| Sampling 16 kHz | Lấy 16 000 mẫu mỗi giây | 2 |
| Snap | Bắt dính câu nghe sai vào lệnh hợp lệ | 14 |
| Transducer (RNN-T) | Kiến trúc nhận dạng giọng nói của Zipformer | 8.1 |
| TTS | Chuyển chữ thành giọng nói | 18 |
| Wake word | Từ đánh thức "Hét ta ơi" | 5, 6 |
| WER | Tỉ lệ lỗi từ | 20 |
| Zipformer | Kiến trúc encoder nhẹ, nhanh của Next-gen Kaldi | 8.1 |
