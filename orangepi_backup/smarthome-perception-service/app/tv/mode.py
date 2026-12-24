"""Camera giám sát: chế độ "Giám sát con chơi game, xem TV" - đếm thời gian con xem TV / ngồi máy tính và báo
cho phụ huynh khi vượt số phút đã đặt; với máy tính, phụ huynh tắt máy từ xa được.

    python -m app.main --mode tv [--camera auto|realsense|webcam] [--camera-index N]

Chỉ đếm khi BẬT chế độ giám sát (nút trên cửa sổ camera / phím G, hoặc nút ở tab "Giám sát con" của cửa sổ
trung tâm). Khi đó đếm riêng 2 hoạt động:
  - Xem TV (cách đặt camera ``tv_in_view``, mặc định): thấy TV đang bật (màn hình sáng / hình đang chạy / có màu,
    chữ, ô ứng dụng - xem app/tv/scene.py) + có NGƯỜI trong phòng (RF-DETR lớp "person", không cần khuôn mặt).
  - Chơi máy tính: có người NGỒI TRƯỚC laptop / PC (RF-DETR lớp "laptop", hoặc "tv" có bàn phím / chuột bên dưới).
Gộp hạn mức (mặc định, ``home.tv.shared_limit``): TV và máy tính trừ chung vào 1 quỹ giờ chơi mỗi ngày; hết quỹ mà
vẫn xem / chơi -> báo cáo. Tắt gộp: liên tục quá số phút đã đặt (TV và máy tính đặt riêng) -> báo cáo: thông báo Windows + data/tv/alerts.jsonl
(cửa sổ trung tâm hiện lên, có nút "Tắt máy tính" / "Tắt TV" -> gửi lệnh POWER_OFF qua backend; sau này app gọi
POST /monitor/devices/computer/power-off của app/api.py). Máy tính cần agent nhận lệnh tắt (KE_HOACH_AGENT_WINDOWS.md).
Người rời đi / TV tắt ngắn hơn ``home.tv.grace_seconds`` vẫn tính là liên tục.
``home.tv.placement: camera_on_tv``: camera gắn ở TV (không thấy TV) -> có người là tính xem TV.

Phím trên cửa sổ camera: G = bật/tắt giám sát, + / - = số phút TV, ] / [ = số phút máy tính (gộp hạn mức: cả hai
cặp phím đều đổi quỹ chung), Q = thoát.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import cv2
import numpy as np

from ..config import PROJECT_ROOT, Settings
from ..live_frames import app_ui
from ..notify import notify_parent
from ..perception.overlay import put_text
from ..study.tracker import StudyLog, fmt_duration
from .computer_status import (
    COMPUTER_SOURCE_AGENT,
    COMPUTER_SOURCE_BOTH,
    COMPUTER_SOURCE_CAMERA,
    ComputerStatus,
    build_computer_poller,
    normalize_computer_source,
)
from .scene import COMPUTER_NAMES_VI, TV_DETECTOR_MODEL, SceneState, TvDetector, TvSceneConfig, TvWatcher
from .watch import (
    ACTIVITIES,
    ALERTS_FILE,
    COMPUTER,
    LIVE_FILE,
    MIN_ALERT_MINUTES,
    MODE_NAME,
    SESSION_FILE,
    SHARED_ID,
    SHARED_NAME,
    TV,
    WATCH_IDS,
    WATCH_LOG,
    WATCH_NAMES,
    ActivityCounter,
    MonitorMode,
    MonitorSettings,
    SharedBudgetAlerter,
    SharedBudgetCounter,
    WatchAlerter,
    alert_title,
    append_alert,
    clear_live,
    clear_session_state,
    fmt_limit,
    load_session_state,
    save_session_state,
    write_live,
)

log = logging.getLogger("perception.tv")

WINDOW = "SYNA - Giam sat con choi game, xem TV (Q thoat)"
GREEN, ORANGE, RED, WHITE, GRAY, CYAN, PURPLE = (0, 200, 0), (0, 165, 255), (0, 0, 255), (255, 255, 255), \
    (150, 150, 150), (255, 220, 0), (220, 80, 200)


def is_watching(scene: SceneState, placement: str) -> bool:
    """Có người + TV đang bật (camera gắn ở TV: chỉ cần có người)."""
    if not scene.people:
        return False
    return placement == "camera_on_tv" or scene.tv_on


def is_using_computer(scene: SceneState) -> bool:
    """Có người ngồi trước laptop / PC."""
    return scene.computer_users > 0


def step_minutes(minutes: float, up: bool) -> float:
    """Phím + / -: bước 15 giây dưới 1 phút, 1 phút dưới 5 phút, 5 phút từ 5 trở lên; tối thiểu 15 giây."""
    if up:
        return minutes + (MIN_ALERT_MINUTES if minutes < 1 else 1 if minutes < 5 else 5)
    return max(MIN_ALERT_MINUTES, minutes - (MIN_ALERT_MINUTES if minutes <= 1 else 1 if minutes <= 5 else 5))


def _draw_button(view: np.ndarray, active: bool) -> tuple[int, int, int, int]:
    h, w = view.shape[:2]
    bw, bh = 240, 46
    x1, y1 = w - bw - 12, 12
    x2, y2 = x1 + bw, y1 + bh
    fill = (40, 40, 200) if active else (170, 110, 30)
    cv2.rectangle(view, (x1, y1), (x2, y2), fill, -1)
    cv2.rectangle(view, (x1, y1), (x2, y2), WHITE, 2)
    put_text(view, "TẮT GIÁM SÁT (G)" if active else "BẬT GIÁM SÁT (G)", (x1 + 18, y1 + 31), WHITE, 0.62)
    return x1, y1, x2, y2


def _draw_progress(view: np.ndarray, top: int, label: str, seconds: float, minutes: float) -> int:
    """Thanh tiến độ ``label 12:30 / 30 phút`` (hoặc ``/ 15 giây``); trả về toạ độ y bên dưới."""
    if minutes <= 0:
        return top
    w = view.shape[1]
    x1, x2 = w - 252, w - 12
    frac = min(1.0, seconds / (minutes * 60))
    cv2.rectangle(view, (x1, top), (x2, top + 12), (60, 60, 60), -1)
    cv2.rectangle(view, (x1, top), (x1 + int((x2 - x1) * frac), top + 12), RED if frac >= 1 else ORANGE, -1)
    put_text(view, f"{label}: {fmt_duration(seconds)} / {fmt_limit(minutes)}", (x1, top + 32), WHITE, 0.5)
    return top + 44


def run_tv(settings: Settings, camera: str | None = None, camera_index: int | None = None) -> None:
    from ..perception.face.camera_source import open_source
    from ..perception.face.local_face import _next_frame, _safe_console

    _safe_console()
    home = settings.home or {}
    cfg = home.get("tv") or {}
    scene_cfg = TvSceneConfig.from_dict(cfg)
    toast = bool(cfg.get("windows_notification", True))
    try:
        detector = TvDetector(PROJECT_ROOT / TV_DETECTOR_MODEL, scene_cfg.tv_detect_conf)
    except FileNotFoundError as exc:
        raise SystemExit(str(exc)) from exc
    watcher = TvWatcher(scene_cfg, detector)
    monitor = MonitorMode.from_config(PROJECT_ROOT, cfg)
    computer_source = normalize_computer_source(cfg.get("computer_source", COMPUTER_SOURCE_AGENT))
    use_pc_agent = computer_source in (COMPUTER_SOURCE_AGENT, COMPUTER_SOURCE_BOTH)
    pc_poller = build_computer_poller(settings) if use_pc_agent else None
    grace, min_session = float(cfg.get("grace_seconds", 15)), float(cfg.get("min_session_seconds", 30))
    counters: dict[str, ActivityCounter] = {TV: ActivityCounter(TV, grace, min_session)}
    if use_pc_agent:
        # Máy tính theo trạng thái ONLINE từ agent -> đếm ngay khi bật giám sát (không chờ 30 giây như đi ngang qua)
        pc_grace = 0.0 if computer_source == COMPUTER_SOURCE_AGENT else grace
        pc_min = 0.0 if computer_source == COMPUTER_SOURCE_AGENT else min_session
        counters[COMPUTER] = ActivityCounter(COMPUTER, pc_grace, pc_min)
    elif scene_cfg.watch_computer:
        counters[COMPUTER] = ActivityCounter(COMPUTER, grace, min_session)
    instant = (COMPUTER,) if computer_source == COMPUTER_SOURCE_AGENT else ()
    budget = SharedBudgetCounter(grace, min_session, instant_activities=instant)
    watch_log = StudyLog(PROJECT_ROOT / WATCH_LOG)
    alerts_path, live_path, session_path = (
        PROJECT_ROOT / ALERTS_FILE, PROJECT_ROOT / LIVE_FILE, PROJECT_ROOT / SESSION_FILE
    )
    if COMPUTER in counters and monitor.active:
        saved = load_session_state(session_path, monitor.settings.since)
        if saved is not None:
            now_init = time.monotonic()
            cont = float(saved.get("computer_continuous") or 0.0)
            counters[COMPUTER].restore(monitor.settings, cont, saved.get("computer_fired_at"), now_init)
            budget.restore(monitor.settings, cont > 0, saved.get("shared_fired_at"), now_init)

    cam = (home.get("cameras") or {}).get("tv_room") or {}
    kind = (camera or str(cam.get("camera", "auto"))).lower()
    index = int(cam.get("index", 0)) if camera_index is None else camera_index
    rs_cfg = {**((settings.face.get("local") or {}).get("realsense") or {}), **(cam.get("realsense") or {})}
    mirror = bool(cfg.get("mirror", False))

    cv2.namedWindow(WINDOW)
    waiting = np.zeros((480, 848, 3), np.uint8)
    put_text(waiting, "Đang mở camera giám sát...", (24, 240), WHITE, 0.8)
    cv2.imshow(WINDOW, waiting)
    cv2.waitKey(1)
    try:
        source = open_source(kind, index, rs_cfg, webcam=cam)
    except RuntimeError as exc:
        cv2.destroyAllWindows()
        raise SystemExit(f"{exc}\n-> Kiểm tra cáp USB của camera hoặc chạy với --camera webcam.") from exc
    if pc_poller is not None:
        pc_poller.start()
    log.info("Camera giám sát (%s, máy tính: %s): %s | %s: %s | báo khi %s", scene_cfg.placement,
             computer_source if COMPUTER in counters else "tắt", source.name, MODE_NAME,
             "BẬT" if monitor.active else "TẮT", monitor.settings.describe())

    ui: dict[str, Any] = {"button": (0, 0, 0, 0), "clicked": False}

    def _on_mouse(event: int, x: int, y: int, _flags: int, _param: Any) -> None:
        x1, y1, x2, y2 = ui["button"]
        if event == cv2.EVENT_LBUTTONDOWN and x1 <= x <= x2 and y1 <= y <= y2:
            ui["clicked"] = True

    cv2.setMouseCallback(WINDOW, _on_mouse)
    state: dict[str, Any] = {"flushed": 0.0, "reloaded": 0.0, "last_alert": "", "last_alert_at": -1e9,
                             "counting": {a: False for a in counters}, "tv_on": None, "pc_online": None}
    fps_t0, fps_n, fps = time.monotonic(), 0, 0.0

    def toggle_monitor(how: str) -> None:
        s = monitor.set_active(not monitor.active)
        if s.active and pc_poller is not None:
            pc_poller.trigger()
        log.info("%s: %s (%s)%s", MODE_NAME, "BẬT" if s.active else "TẮT", how,
                 f" - báo khi {s.describe()}" if s.active else "")

    def change_minutes(activity: str, up: bool) -> None:
        if activity not in counters:
            return
        if monitor.settings.shared_limit:
            s = monitor.set_minutes(shared_minutes=step_minutes(monitor.settings.shared_minutes, up))
            log.info("Báo khi %s (phím)", s.describe())
            return
        new = step_minutes(monitor.settings.minutes_for(activity), up)
        s = monitor.set_minutes(computer_minutes=new) if activity == COMPUTER else monitor.set_minutes(new)
        log.info("Báo khi %s (phím)", s.describe())

    def send_alert(alert: dict[str, Any], now: float) -> None:
        append_alert(alerts_path, alert)
        notify_parent(f"SYNA - {alert_title(alert)}", alert["message"], toast=toast)
        state.update(last_alert=alert["message"], last_alert_at=now)

    try:
        while True:
            frame = _next_frame(source, mirror)
            now = time.monotonic()
            if now - state["reloaded"] > 1.0:
                if monitor.reload():
                    if monitor.active and pc_poller is not None:
                        pc_poller.trigger()
                    log.info("%s: %s (từ cửa sổ trung tâm / app) - báo khi %s", MODE_NAME,
                             "BẬT" if monitor.active else "TẮT", monitor.settings.describe())
                state["reloaded"] = now
            settings_now = monitor.settings
            scene = watcher.update(frame.color, now)
            if scene.screen is not None and scene.tv_on != state["tv_on"]:
                sc = scene.screen
                log.info("TV %s (sáng %.0f, so với xung quanh %.2f, chuyển động %.1f, màu %.1f, tương phản %.1f, "
                         "cạnh %.3f)", "BẬT" if sc.on else "TẮT", sc.luma, sc.ratio, sc.motion, sc.colorful,
                         sc.contrast, sc.edges)
                state["tv_on"] = scene.tv_on
            pc_status = pc_poller.current if pc_poller is not None else ComputerStatus(status="UNCONFIGURED")
            if use_pc_agent and pc_status.online != state["pc_online"]:
                state["pc_online"] = pc_status.online
                log.info("Máy tính (agent): %s (%s%s)", pc_status.status, pc_status.name or "Máy tính",
                         f", user={pc_status.user}" if pc_status.user else "")
            if computer_source == COMPUTER_SOURCE_AGENT:
                pc_doing = pc_status.online
            elif computer_source == COMPUTER_SOURCE_BOTH:
                pc_doing = pc_status.online or is_using_computer(scene)
            else:
                pc_doing = is_using_computer(scene)
            pc_by_agent = computer_source == COMPUTER_SOURCE_AGENT or (
                computer_source == COMPUTER_SOURCE_BOTH and pc_status.online and not is_using_computer(scene)
            )
            doing = {TV: is_watching(scene, scene_cfg.placement), COMPUTER: pc_doing}
            people = {TV: len(scene.people),
                      COMPUTER: 0 if computer_source == COMPUTER_SOURCE_AGENT else scene.computer_users}
            for activity, counter in counters.items():
                added, alert = counter.update(
                    settings_now, doing[activity], people[activity], now,
                    by_agent=(activity == COMPUTER and pc_by_agent),
                    device_label=pc_status.name if activity == COMPUTER else "",
                )
                if added:
                    watch_log.add(WATCH_IDS[activity], WATCH_NAMES[activity], added)
                if counter.tracker.counting != state["counting"][activity]:
                    state["counting"][activity] = counter.tracker.counting
                    log.info("%s khi đang giám sát: %s", WATCH_NAMES[activity],
                             "bắt đầu đếm" if counter.tracker.counting else
                             f"dừng (hôm nay {fmt_duration(watch_log.on_day(WATCH_IDS[activity]))})")
                if alert:
                    send_alert(alert, now)
            doing_now = {a: doing[a] for a in counters}
            watch_log.add(SHARED_ID, SHARED_NAME, budget.update(settings_now, doing_now, now))
            shared_used = watch_log.on_day(SHARED_ID)
            alert = budget.check(settings_now, shared_used, doing_now, max(people[a] for a in counters),
                                 {a: watch_log.on_day(WATCH_IDS[a]) for a in counters},
                                 computer_by_agent=pc_by_agent)
            if alert:
                send_alert(alert, now)

            # ---------------------------------------------------------- vẽ
            view = frame.color.copy()
            if scene.tv is not None:
                x1, y1, x2, y2 = scene.tv.as_int()
                color = GREEN if scene.tv_on else GRAY
                cv2.rectangle(view, (x1, y1), (x2, y2), color, 2)
                put_text(view, f"TV {'đang bật' if scene.tv_on else 'tắt'} ({scene.tv.score:.2f})",
                         (x1, max(18, y1 - 8)), color, 0.6)
            if computer_source != COMPUTER_SOURCE_AGENT:
                for c in scene.computers:
                    x1, y1, x2, y2 = c.box.as_int()
                    color = PURPLE if c.in_use else GRAY
                    cv2.rectangle(view, (x1, y1), (x2, y2), color, 2)
                    put_text(view, f"{COMPUTER_NAMES_VI.get(c.kind, c.kind)} - "
                                   f"{'có người ngồi' if c.in_use else 'không ai dùng'}",
                             (x1, max(18, y1 - 8)), color, 0.55)
            for p in scene.people:
                x1, y1, x2, y2 = p.as_int()
                cv2.rectangle(view, (x1, y1), (x2, y2), CYAN, 2)
                put_text(view, f"Người {p.score:.2f}", (x1, max(18, y1 - 8)), CYAN, 0.55)

            fps_n += 1
            if now - fps_t0 >= 1.0:
                fps, fps_t0, fps_n = fps_n / (now - fps_t0), now, 0
            if scene_cfg.placement == "camera_on_tv":
                tv_line = ("Camera đặt ở TV: có người = đang xem", WHITE)
            elif scene.tv is None:
                tv_line = ("Không thấy TV", GRAY)
            else:
                tv_line = (f"TV: {'ĐANG BẬT' if scene.tv_on else 'TẮT'}", GREEN if scene.tv_on else GRAY)
            lines: list[tuple[str, tuple[int, int, int]]] = [
                (f"Camera giám sát | {fps:.0f} FPS | {source.name}", WHITE),
                tv_line,
            ]
            if not app_ui():  # chạy từ app: các phím là nút trong app
                lines.insert(1, ("G / bấm nút: giám sát | + -: phút TV | ] [: phút máy tính | Q: thoát", WHITE))
            if COMPUTER in counters:
                if computer_source == COMPUTER_SOURCE_AGENT:
                    pc_label = pc_status.name or "Máy tính"
                    if pc_status.online:
                        who = f" ({pc_status.user})" if pc_status.user else ""
                        lines.append((f"{pc_label} (agent): ĐANG ONLINE{who}", PURPLE))
                    elif pc_status.status in ("OFFLINE", "OFF"):
                        lines.append((f"{pc_label} (agent): đang tắt", GRAY))
                    elif pc_status.status == "UNREACHABLE":
                        lines.append((f"{pc_label} (agent): mất kết nối backend", ORANGE))
                    else:
                        lines.append(("Máy tính (agent): chưa có thiết bị COMPUTER", GRAY))
                elif scene.computers:
                    pcs = ", ".join(COMPUTER_NAMES_VI.get(c.kind, c.kind) for c in scene.computers)
                    lines.append((f"Máy tính: {pcs} | {scene.computer_users} người đang ngồi",
                                  PURPLE if scene.computer_users else WHITE))
                else:
                    lines.append(("Không thấy laptop / PC", GRAY))
            lines.append((f"Người trong phòng: {len(scene.people)}", CYAN if scene.people else WHITE))
            if settings_now.active:
                since = time.strftime("%H:%M", time.localtime(settings_now.since)) if settings_now.since else "?"
                lines.append((f"ĐANG GIÁM SÁT (từ {since}) - báo khi {settings_now.describe()}", ORANGE))
                for activity, counter in counters.items():
                    name = WATCH_NAMES[activity]
                    if counter.tracker.counting:
                        lines.append((f"{name}: đang đếm {fmt_duration(counter.continuous)}", RED))
                    elif counter.tracker.studying:
                        lines.append((f"{name}: phát hiện... (chờ vài giây để chắc chắn)", ORANGE))
                    lines.append((f"Hôm nay {name.lower()}: {fmt_duration(watch_log.on_day(WATCH_IDS[activity]))}",
                                  WHITE))
                if settings_now.shared_limit:
                    left = max(0.0, settings_now.shared_minutes * 60 - shared_used)
                    lines.append((f"Quỹ chung hôm nay: đã dùng {fmt_duration(shared_used)}, còn {fmt_duration(left)}",
                                  ORANGE if left else RED))
            else:
                lines.append(("KHÔNG GIÁM SÁT - không đếm giờ" + ("" if app_ui() else " (bấm G để bắt đầu)"), GREEN))
            if app_ui():
                # Chạy từ app: chỉ giữ dòng trên cùng + khung TV / máy tính / người. Nút giám sát, thời gian đã xem
                # và báo cáo quá giờ nằm trong app (thông báo hiện trên thanh thông báo của tablet).
                lines = lines[:1]
            for i, (text, color) in enumerate(lines):
                put_text(view, text, (10, 24 + 22 * i), color, 0.55)
            if not app_ui():
                ui["button"] = _draw_button(view, settings_now.active)
                if settings_now.active:
                    top = ui["button"][3] + 10
                    if settings_now.shared_limit:
                        _draw_progress(view, top, "TV + máy tính", shared_used, settings_now.shared_minutes)
                    for activity, counter in () if settings_now.shared_limit else counters.items():
                        label = "TV" if activity == TV else "Máy tính"
                        top = _draw_progress(view, top, label, counter.continuous,
                                             settings_now.minutes_for(activity))
                if state["last_alert"] and now - state["last_alert_at"] < 30:
                    put_text(view, f"ĐÃ BÁO PHỤ HUYNH: {state['last_alert']}", (10, view.shape[0] - 16), RED, 0.55)
            cv2.imshow(WINDOW, view)

            if now - state["flushed"] > 1.0:
                watch_log.flush()
                tv_counter, pc_counter = counters[TV], counters.get(COMPUTER)
                if settings_now.active and pc_counter is not None and (
                    pc_counter.continuous > 0 or pc_counter.alerter._fired_at is not None
                    or budget.alerter._fired_at is not None
                ):
                    save_session_state(
                        session_path, settings_now.since, pc_counter.continuous,
                        pc_counter.alerter._fired_at, budget.alerter._fired_at,
                    )
                elif not settings_now.active:
                    clear_session_state(session_path)
                write_live(live_path, {
                    "camera_running": True,
                    "active": settings_now.active, "since": settings_now.since,
                    "alert_minutes": settings_now.alert_minutes,
                    "computer_alert_minutes": settings_now.computer_alert_minutes,
                    "shared_limit": settings_now.shared_limit, "shared_minutes": settings_now.shared_minutes,
                    "shared_counting": budget.tracker.counting, "shared_today_seconds": round(shared_used, 1),
                    "people": len(scene.people),
                    "tv": ("CAMERA_ON_TV" if scene_cfg.placement == "camera_on_tv" else
                           "NO_TV" if scene.tv is None else "ON" if scene.tv_on else "OFF"),
                    "watching": doing[TV], "counting": tv_counter.tracker.counting,
                    "continuous_seconds": round(tv_counter.continuous, 1),
                    "today_seconds": round(watch_log.on_day(WATCH_IDS[TV]), 1),
                    "computers": [] if computer_source == COMPUTER_SOURCE_AGENT
                    else [{"kind": c.kind, "users": c.users} for c in scene.computers],
                    "computer_source": computer_source,
                    "computer_online": pc_status.online if use_pc_agent else False,
                    "computer_status": pc_status.status if use_pc_agent else COMPUTER_SOURCE_CAMERA.upper(),
                    "computer_name": pc_status.name if use_pc_agent else "",
                    "computer_user": pc_status.user if use_pc_agent else "",
                    "computer_device_id": pc_status.device_id if use_pc_agent else "",
                    "computer_in_use": doing[COMPUTER],
                    "computer_counting": bool(pc_counter and pc_counter.tracker.counting),
                    "computer_continuous_seconds": round(pc_counter.continuous, 1) if pc_counter else 0.0,
                    "computer_today_seconds": round(watch_log.on_day(WATCH_IDS[COMPUTER]), 1)})
                state["flushed"] = now

            key = cv2.waitKey(1) & 0xFF
            if key in (ord("q"), ord("Q")):
                break
            if key in (ord("g"), ord("G")):
                toggle_monitor("phím G")
            elif ui["clicked"]:
                toggle_monitor("nút trên cửa sổ camera")
            elif key in (ord("+"), ord("=")):
                change_minutes(TV, True)
            elif key in (ord("-"), ord("_")):
                change_minutes(TV, False)
            elif key in (ord("]"), ord("}")):
                change_minutes(COMPUTER, True)
            elif key in (ord("["), ord("{")):
                change_minutes(COMPUTER, False)
            ui["clicked"] = False
            if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:  # bấm X đóng cửa sổ
                break
    finally:
        if pc_poller is not None:
            pc_poller.stop()
        source.close()
        watch_log.flush()
        pc_counter = counters.get(COMPUTER)
        if monitor.active and pc_counter is not None and (
            pc_counter.continuous > 0 or pc_counter.alerter._fired_at is not None
            or budget.alerter._fired_at is not None
        ):
            save_session_state(
                session_path, monitor.settings.since, pc_counter.continuous,
                pc_counter.alerter._fired_at, budget.alerter._fired_at,
            )
        clear_live(live_path)
        cv2.destroyAllWindows()
