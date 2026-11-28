-- Thiết bị yêu thích RIÊNG cho từng người dùng (thay cho cờ dùng chung devices.is_favorite).
-- Mỗi dòng = một người dùng ghim một thiết bị vào mục "Thiết bị yêu thích" trên màn Home.

CREATE TABLE IF NOT EXISTS public.user_favorite_devices (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    device_id UUID NOT NULL REFERENCES public.devices(id) ON DELETE CASCADE,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_user_favorite_device UNIQUE (user_id, device_id)
);

CREATE INDEX IF NOT EXISTS idx_user_favorite_devices_device
    ON public.user_favorite_devices (device_id);

-- Chỉ backend (table owner) truy cập; chặn truy cập trực tiếp qua Supabase API.
ALTER TABLE public.user_favorite_devices ENABLE ROW LEVEL SECURITY;

-- Cờ dùng chung không còn được sử dụng.
ALTER TABLE public.devices DROP COLUMN IF EXISTS is_favorite;
