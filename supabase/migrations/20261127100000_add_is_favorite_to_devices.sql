-- Đánh dấu thiết bị yêu thích để hiển thị ở mục "Thiết bị yêu thích" trên màn Home (app SYNA).
-- Cờ dùng chung cho cả nhà (mọi thành viên có quyền xem thiết bị đều thấy cùng danh sách).

ALTER TABLE public.devices
    ADD COLUMN IF NOT EXISTS is_favorite BOOLEAN NOT NULL DEFAULT FALSE;
