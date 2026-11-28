package com.hesta.backend.enums;

/**
 * Trạng thái hồ sơ khuôn mặt (Bảng: home_face_profiles.status).
 * - PENDING_TRAINING: App đã tải video khuôn mặt, chờ Perception Service huấn luyện.
 * - TRAINING: Perception Service đang trích xuất đặc trưng & huấn luyện.
 * - TRAINED: Đã học xong, có thể nhận diện để mở cửa.
 * - FAILED: Video không đạt (không thấy mặt, mờ, chưa quay đủ góc...). Cần quay lại.
 */
public enum FaceProfileStatus {
    PENDING_TRAINING,
    TRAINING,
    TRAINED,
    FAILED
}
