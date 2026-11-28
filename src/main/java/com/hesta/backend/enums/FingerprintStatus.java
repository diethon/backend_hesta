package com.hesta.backend.enums;

/**
 * Trạng thái một vân tay của cảm biến cửa (Bảng: home_fingerprints.status).
 * - ENROLLING: App vừa yêu cầu đăng ký, ESP32 đang hướng dẫn đặt ngón tay.
 * - ACTIVE: Đã lưu trong cảm biến, mở được cửa.
 * - FAILED: Đăng ký thất bại (timeout, trùng vân tay, thiết bị offline...).
 * - CANCELLED: Người dùng hủy giữa chừng.
 */
public enum FingerprintStatus {
    ENROLLING,
    ACTIVE,
    FAILED,
    CANCELLED
}
