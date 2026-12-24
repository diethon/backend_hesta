"""Tiền xử lý + hậu xử lý (numpy / OpenCV) cho các model chạy trên NPU RK3588.

File .rknn chỉ chứa phần mạng chạy được trên NPU; những gì NPU không làm được (NMS, decode box, shape động)
được cắt khỏi đồ thị ONNX lúc convert (scripts/rknn/convert.py) và làm lại ở đây, cho ra ĐÚNG định dạng kết
quả mà code CPU hiện tại trả về, để phần nghiệp vụ phía sau không phải đổi gì.

Quy ước đầu vào RKNN: ảnh uint8 NHWC (1, H, W, 3); phép chuẩn hoá (mean/std) đã nằm trong file .rknn.

- YOLOv9t biển số: input RGB 384x384 (letterbox xám 114), 6 output = (box DFL 64 kênh, logit lớp) x stride 8/16/32.
  ``decode_plate`` -> (N, 7) [batch, x1, y1, x2, y2, lớp, điểm], giống output "end2end" của file ONNX gốc
  (NMS IoU 0.45, điểm >= 0.001, tối đa 100 hộp).
- YuNet: input BGR 0-255, shape CỐ ĐỊNH ``YUNET_HW`` (OpenCV thì đổi shape theo khung hình). Khung nhỏ hơn
  -> thêm viền 0 ở phải/dưới (đúng như OpenCV tự đệm lên bội số 32), khung lớn hơn -> thu nhỏ giữ tỉ lệ.
  ``decode_yunet`` -> các hàng (N, 15) [x, y, w, h, 5 điểm mốc, điểm], giống ``cv2.FaceDetectorYN.detect``.
- SFace: input ảnh mặt đã căn chỉnh 112x112, RGB (OpenCV ``FaceRecognizerSF.feature`` đổi BGR->RGB).
- OCR CCT: input RGB 64x128, batch 1 (ONNX gốc nhận batch động).
"""

from __future__ import annotations

import cv2
import numpy as np

# ====================================================================== YOLOv9t biển số

PLATE_STRIDES = (8, 16, 32)
PLATE_REG_MAX = 16
PLATE_NMS_IOU = 0.45  # các hằng số này lấy từ node NonMaxSuppression của file ONNX gốc
PLATE_NMS_SCORE = 0.001
PLATE_MAX_DET = 100


def _sigmoid(x: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-x))


def nms_xyxy(boxes: np.ndarray, scores: np.ndarray, iou_thr: float, max_det: int) -> np.ndarray:
    """NMS tham lam (giống ONNX NonMaxSuppression: bỏ hộp có IoU > ngưỡng). Trả chỉ số, điểm giảm dần."""
    order = np.argsort(-scores, kind="stable")
    areas = np.maximum(boxes[:, 2] - boxes[:, 0], 0) * np.maximum(boxes[:, 3] - boxes[:, 1], 0)
    keep: list[int] = []
    while order.size and len(keep) < max_det:
        i = int(order[0])
        keep.append(i)
        rest = order[1:]
        xx1 = np.maximum(boxes[i, 0], boxes[rest, 0])
        yy1 = np.maximum(boxes[i, 1], boxes[rest, 1])
        xx2 = np.minimum(boxes[i, 2], boxes[rest, 2])
        yy2 = np.minimum(boxes[i, 3], boxes[rest, 3])
        inter = np.maximum(xx2 - xx1, 0) * np.maximum(yy2 - yy1, 0)
        iou = inter / np.maximum(areas[i] + areas[rest] - inter, 1e-9)
        order = rest[iou <= iou_thr]
    return np.asarray(keep, dtype=np.int64)


def decode_plate(outputs: list[np.ndarray], score_thr: float = PLATE_NMS_SCORE) -> np.ndarray:
    """6 output thô của YOLOv9t (box8, cls8, box16, cls16, box32, cls32) -> (N, 7) như ONNX end2end."""
    boxes, scores = [], []
    for k, stride in enumerate(PLATE_STRIDES):
        box = np.asarray(outputs[2 * k], dtype=np.float32)
        cls = np.asarray(outputs[2 * k + 1], dtype=np.float32)
        h, w = box.shape[-2:]
        # DFL: 4 cạnh x 16 bin -> softmax -> kỳ vọng = khoảng cách (đơn vị: stride)
        logits = box.reshape(4, PLATE_REG_MAX, h * w)
        logits = logits - logits.max(axis=1, keepdims=True)
        prob = np.exp(logits)
        prob /= prob.sum(axis=1, keepdims=True)
        dist = (prob * np.arange(PLATE_REG_MAX, dtype=np.float32)[None, :, None]).sum(axis=1)  # (4, hw)
        gy, gx = np.divmod(np.arange(h * w, dtype=np.float32), w)
        ax, ay = gx + 0.5, gy + 0.5
        xyxy = np.stack([ax - dist[0], ay - dist[1], ax + dist[2], ay + dist[3]], axis=1) * stride
        boxes.append(xyxy)
        scores.append(_sigmoid(cls.reshape(-1)))
    boxes_all = np.concatenate(boxes)
    scores_all = np.concatenate(scores)
    mask = scores_all >= score_thr
    boxes_all, scores_all = boxes_all[mask], scores_all[mask]
    if not len(scores_all):
        return np.zeros((0, 7), np.float32)
    keep = nms_xyxy(boxes_all, scores_all, PLATE_NMS_IOU, PLATE_MAX_DET)
    n = len(keep)
    return np.concatenate([np.zeros((n, 1), np.float32), boxes_all[keep], np.zeros((n, 1), np.float32),
                           scores_all[keep, None]], axis=1).astype(np.float32)


# ====================================================================== YuNet

YUNET_HW = (480, 864)  # (H, W): vừa khung D455 848x480 và webcam 640x480 mà không phải thu nhỏ
# Ảnh hồng ngoại của chống giả mạo (IrFaceDetector) chạy ở nửa kích thước: 848x480 -> 424x240, OpenCV đệm lên
# 448x256 -> file .rknn riêng đúng shape này (nhanh ~4 lần so với đệm lên 864x480, kết quả như OpenCV).
YUNET_IR_HW = (256, 448)
YUNET_STRIDES = (8, 16, 32)
# thứ tự output của file ONNX gốc (và của .rknn): cls, obj, bbox, kps x stride 8/16/32
YUNET_OUTPUTS = tuple(f"{k}_{s}" for k in ("cls", "obj", "bbox", "kps") for s in YUNET_STRIDES)


def prepare_yunet(frame_bgr: np.ndarray, hw: tuple[int, int] = YUNET_HW) -> tuple[np.ndarray, float]:
    """Khung BGR -> ảnh (H, W, 3) uint8 cố định (đặt góc trên-trái, viền 0), và tỉ lệ đã thu nhỏ."""
    h, w = frame_bgr.shape[:2]
    r = min(1.0, hw[0] / h, hw[1] / w)
    if r < 1.0:
        frame_bgr = cv2.resize(frame_bgr, (max(1, int(round(w * r))), max(1, int(round(h * r)))),
                               interpolation=cv2.INTER_LINEAR)
    out = np.zeros((hw[0], hw[1], 3), np.uint8)
    out[:frame_bgr.shape[0], :frame_bgr.shape[1]] = frame_bgr
    return out, r


def decode_yunet(outputs: dict[str, np.ndarray], hw: tuple[int, int], scale: float, score_thr: float,
                 nms_thr: float, top_k: int) -> np.ndarray | None:
    """Output YuNet (cls/obj/bbox/kps x stride) -> hàng (N, 15) như ``cv2.FaceDetectorYN.detect``, toạ độ
    trên khung gốc. Công thức giống face_detect.cpp của OpenCV (đã so khớp từng số trên ảnh thật)."""
    boxes, scores, kps = [], [], []
    for s in YUNET_STRIDES:
        cols = hw[1] // s
        n = cols * (hw[0] // s)
        r, c = np.divmod(np.arange(n, dtype=np.float32), cols)
        cls = np.clip(np.asarray(outputs[f"cls_{s}"], np.float32).reshape(n), 0, 1)
        obj = np.clip(np.asarray(outputs[f"obj_{s}"], np.float32).reshape(n), 0, 1)
        bb = np.asarray(outputs[f"bbox_{s}"], np.float32).reshape(n, 4)
        kp = np.asarray(outputs[f"kps_{s}"], np.float32).reshape(n, 10).copy()
        cx, cy = (c + bb[:, 0]) * s, (r + bb[:, 1]) * s
        bw, bh = np.exp(bb[:, 2]) * s, np.exp(bb[:, 3]) * s
        boxes.append(np.stack([cx - bw / 2, cy - bh / 2, bw, bh], 1))
        scores.append(np.sqrt(cls * obj))
        kp[:, 0::2] = (kp[:, 0::2] + c[:, None]) * s
        kp[:, 1::2] = (kp[:, 1::2] + r[:, None]) * s
        kps.append(kp)
    b, sc, k = np.concatenate(boxes), np.concatenate(scores), np.concatenate(kps)
    cand = np.flatnonzero(sc >= score_thr)
    if not cand.size:
        return None
    keep = cv2.dnn.NMSBoxes(b[cand].tolist(), sc[cand].tolist(), score_thr, nms_thr, top_k=top_k)
    keep = cand[np.asarray(keep, dtype=np.int64).reshape(-1)]
    if not keep.size:
        return None
    rows = np.concatenate([b[keep], k[keep], sc[keep, None]], axis=1).astype(np.float32)
    if scale != 1.0:
        rows[:, :14] /= scale
    return rows


# ====================================================================== SFace / OCR

def prepare_sface(aligned_bgr: np.ndarray) -> np.ndarray:
    """Mặt đã căn chỉnh (BGR, từ ``FaceRecognizerSF.alignCrop``) -> (1, 112, 112, 3) uint8 RGB."""
    if aligned_bgr.shape[:2] != (112, 112):
        aligned_bgr = cv2.resize(aligned_bgr, (112, 112))
    return np.ascontiguousarray(aligned_bgr[:, :, ::-1])[None]
