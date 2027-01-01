"""Run checkpointed daily tasks and recheck rewards on every normal invocation."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from ctypes import wintypes
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from PIL import Image


TOOLS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from enter_game import TOUCH_CLICK, recognize_entry_state  # noqa: E402
from adaptive_wait import AdaptivePoll, MAX_NON_DOWNLOAD_WAIT  # noqa: E402
from receipt_scope import ReceiptBlocked  # noqa: E402
from free_gacha import (  # noqa: E402
    CLICK_POINTS,
    MAX_OVERLAY_DISMISSALS,
    RunLogger,
    _click_ratio,
    _mean_region_difference,
    classify_state,
    click_with_fixed_retry,
    overlay_content_changed,
    run_free_gacha,
    safe_capture_client,
)
from game_text_recognition import (  # noqa: E402
    recognize_age_verification,
    recognize_arena_season_reward,
    recognize_entry_status,
    recognize_return_home_control,
    recognize_skin_draw_navigation,
)
from reward_flow import return_to_home  # noqa: E402
from open_game import LauncherUpdateRequired, find_game_window, open_game  # noqa: E402
from quick_hunt import (  # noqa: E402
    enter_quick_hunt,
    maximize_and_confirm_quick_hunt,
    run_crystal_cave_cycle,
    run_rice_recheck,
    start_selected_quick_hunt,
)
from win32_windowpos_click import click_client  # noqa: E402
from daily_arena import run_daily_arena  # noqa: E402
from settlement_arena import leave_arena_setup, recognize_arena_rank_confirm, return_arena_home  # noqa: E402
from daily_settlement import (run_settlement_business as run_business_management,
                              recognize_settlement_page, return_from_settlement)  # noqa: E402
from settlement_hunt import run_settlement_hunts  # noqa: E402
from settlement_batch import run_settlement_batch  # noqa: E402
from plaza_prayer import run_plaza_prayer  # noqa: E402
from restaurant_decor import run_restaurant_decor_recheck  # noqa: E402
from daily_intimacy import (has_completed_intimacy_receipt, recognize_intimacy_navigation,  # noqa: E402
                             return_from_intimacy, run_daily_intimacy)
from adventure_route import run_adventure_route_recheck  # noqa: E402
from chapter_collection import run_chapter_absorb  # noqa: E402
from chapter_probe import recognize_chapter_navigation, return_from_chapter, run_chapter_probe_recheck  # noqa: E402
from season_activity import recognize_season_navigation, return_from_season, run_season_battle_recheck, run_mamono_preparation_recheck  # noqa: E402
from season_quick import run_season_quick  # noqa: E402
from weekly_cabin import run_weekly_cabin, run_weekly_cabin_second_like, run_weekly_cabin_third_like, run_weekly_cabin_fourth_like  # noqa: E402
from weekly_cabin import recognize_cabin_navigation, return_from_cabin  # noqa: E402
from weekly_arcade import run_weekly_arcade  # noqa: E402
from weekly_lastnight import run_weekly_lastnight  # noqa: E402
from activity_rewards import (recognize_activity_navigation, recover_exchange_dialog,  # noqa: E402
                              return_from_activity, run_activity_rewards)
from mail_rewards import run_mail_rewards  # noqa: E402
from pass_rewards import run_pass_rewards, _confirm_pass_reward_page, return_from_pass  # noqa: E402
from task_rewards import run_task_rewards  # noqa: E402
from mute_browndust import set_mute  # noqa: E402
from daily_plan import (  # noqa: E402
    RECHECK_PHASE_IDS,
    DAILY_PRESETS,
    DAILY_STAGE_IDS,
    FAST_PRESET,
    daily_plan_to_dict,
    get_current_stages,
    get_daily_plan,
)
from daily_state import DailyStateStore  # noqa: E402
from maintenance import MAINTENANCE_EXIT_CODE, MaintenanceDeferred  # noqa: E402


TASK_NAME = "BrownDust2DailyAutomation"
MUTEX_NAME = r"Local\BrownDust2DailyAutomation"
ERROR_ALREADY_EXISTS = 183
MOUSEEVENTF_MOVE = 0x0001
DESKTOP_ACTIVITY_INTERVAL_SECONDS = 30.0
GOOGLE_CONNECTIVITY_URL = "https://www.google.com/generate_204"
GOOGLE_SIGN_IN_CLICK = (0.725, 0.560)
GOOGLE_ACCOUNT_CLICK = (0.560, 0.460)
DOWNLOAD_CONFIRM_CLICK = (0.548, 0.725)
STARTUP_PROMOTION_TRANSITION_MIN_DIFF = 12.0
STARTUP_PROMOTION_UNVERIFIED_STATES = {"unknown", "ambiguous_home", "gacha_animation", "gacha_result", "loading"}
DAILY_READY_STATES = {
    "real_home",
    "home_overlay",
    "blocking_ad_overlay",
    "plaza",
    "gacha_page",
    "confirm_free_gacha",
    "gacha_animation",
    "gacha_result",
    "gacha_item_overlay",
    "arena_lobby",
    "arena_auto_battle_dialog",
    "arena_battle_prep",
    "quick_hunt_map",
    "quick_hunt_setup",
    "business_management_dialog",
    "reward_overlay",
    "restaurant_home",
    "restaurant_regular_customer_mode",
    "restaurant_regular_customer_notes",
}
ENTRY_WAITING_STATES = {
    "google_auth_loading",
    "loading_title",
    "startup_waiting",
}
MAX_UNKNOWN_ENTRY_FRAMES = 3
DAILY_RESET_HOUR = 8

MASTER_STAGE_NAMES = {
    "daily": "每日任务",
    "network": "网络检查",
    "enter_game": "进入游戏",
    "resume_game": "恢复游戏",
    "prepare_home": "返回主页",
    "free_gacha_home": "抽卡前返回主页",
    "free_gacha": "免费抽卡",
    "return_home": "抽卡后返回主页",
    "quick_hunt_entry": "进入快速狩猎",
    "chapter_collection": "卢戈镇一次吸收",
    "chapter_probe_recheck": "只读复核卢戈镇探查",
    "hunting_ground_setup": "设置狩猎场",
    "hunting_ground_confirm": "执行狩猎场",
    "adventure_route_recheck": "只读复核金币航线设置",
    "rice_recheck": "只读复核免费米饭",
    "crystal_cave_cycle": "执行圣石洞穴",
    "daily_arena": "每日竞技场",
    "season_battle_recheck": "只读复核赛季普通战斗资格",
    "mamono_preparation_recheck": "只读复核魔兽准备期",
    "weekly_home": "周常前返回主页",
    "weekly_cabin": "周常小屋一次免费点赞",
    "weekly_cabin_second_like": "周常小屋第二次免费点赞",
    "weekly_cabin_third_like": "周常小屋第三次免费点赞",
    "weekly_cabin_fourth_like": "周常小屋第四次免费点赞",
    "weekly_arcade": "周常访问街机页面",
    "weekly_lastnight": "周常末日之书一次战斗",
    "restaurant_decor_recheck": "餐馆装饰币余额与每日额度只读复核",
    "daily_intimacy": "一次免费亲密度谈心",
    "business_management_home": "经营管理前返回主页",
    "business_management": "经营管理收益",
    "plaza_prayer": "广场每日祈求",
    "reward_prepare_home": "领奖前返回主页",
    "task_rewards": "每日和每周任务奖励",
    "activity_rewards": "活动奖励",
    "pass_rewards": "通行证奖励",
    "mail_rewards": "邮件奖励",
    "check": "环境检查",
}

MASTER_STATUS_NAMES = {
    "start": "开始",
    "waiting": "等待",
    "success": "完成",
    "error": "失败",
    "skipped": "跳过",
}


class DailyRunError(RuntimeError):
    """A fatal daily-flow error that has already been described for the log."""

    def __init__(self, reason, *, repairable=True):
        super().__init__(reason)
        self.repairable = repairable


class AgeVerificationRequired(RuntimeError):
    """The client is blocked on an age verification the player must complete."""


def stop_for_age_verification(
    logger: RunLogger, *, image: Image.Image | None = None, details: dict[str, Any] | None = None,
) -> None:
    if image is not None:
        path = logger.save_image(image, "age-verification.png")
        logger.event(action="age_verification_required", details=details, screenshot=str(path))
    reason = "游戏要求确认年龄，请在客户端手动完成年龄验证后正常续跑"
    logger.failure(reason)
    raise AgeVerificationRequired(reason)


class SingleInstance:
    """Prevent concurrent scheduled and manually forced runs."""

    def __init__(self, name: str = MUTEX_NAME) -> None:
        self.name = name
        self.handle: int | None = None

    def __enter__(self) -> "SingleInstance":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL

        ctypes.set_last_error(0)
        handle = kernel32.CreateMutexW(None, False, self.name)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            raise DailyRunError("another daily automation process is already running")
        self.handle = int(handle)
        return self

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        if self.handle:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.CloseHandle(self.handle)
            self.handle = None


def _pulse_desktop_activity() -> None:
    """Reset Windows' idle timer without moving the physical cursor."""
    ctypes.windll.user32.mouse_event(MOUSEEVENTF_MOVE, 0, 0, 0, 0)


class DesktopActivityGuard:
    """Keep the interactive desktop available while the daily run is active."""

    def __init__(self, interval: float = DESKTOP_ACTIVITY_INTERVAL_SECONDS) -> None:
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            _pulse_desktop_activity()

    def start(self) -> None:
        _pulse_desktop_activity()
        self._thread = threading.Thread(
            target=self._run,
            name="daily-desktop-activity",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None

    def __enter__(self) -> "DesktopActivityGuard":
        self.start()
        return self

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        self.stop()


class MasterLogger:
    """Write both human-readable and structured run logs."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.text_path = root / "run.log"
        self.events_path = root / "events.jsonl"
        self.summary_path = root / "summary.json"

    def event(self, stage: str, status: str, message: str, **details: Any) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        stage_name = MASTER_STAGE_NAMES.get(stage, stage)
        status_name = MASTER_STATUS_NAMES.get(status, status)
        line = f"[{now[11:19]}] [{status_name}] [{stage_name}] {message}"
        payload = {
            "time": now,
            "stage": stage,
            "status": status,
            "message": message,
            **details,
        }
        with self.events_path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(payload, ensure_ascii=False) + "\n")
        with self.text_path.open("a", encoding="utf-8") as file:
            file.write(line + "\n")
        print(line, flush=True)

    def summary(self, **payload: Any) -> None:
        self.summary_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )


def game_day_key(current: datetime) -> str:
    """Return the local game day, which rolls over every day at 08:00."""
    if current.hour < DAILY_RESET_HOUR:
        current -= timedelta(days=1)
    return current.date().isoformat()


def current_proxy_settings() -> dict[str, str]:
    """Read proxy settings again so a VPN started after this process is visible."""
    if os.name != "nt":
        return urllib.request.getproxies()

    registry = urllib.request.getproxies_registry()
    environment = urllib.request.getproxies_environment()
    supported_environment = {
        scheme: url
        for scheme, url in environment.items()
        if scheme in {"http", "https", "ftp", "all"}
    }
    return {**registry, **supported_environment}


def wait_for_network(
    logger: MasterLogger,
    *,
    timeout: float | None,
    request_timeout: float = 5.0,
) -> bool:
    timeout = min(timeout, MAX_NON_DOWNLOAD_WAIT) if timeout and timeout > 0 else MAX_NON_DOWNLOAD_WAIT
    deadline = time.monotonic() + timeout
    poll = AdaptivePoll()
    attempt = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            logger.event("network", "error", f"等待 Google 网络连接已达 {timeout:.0f} 秒")
            return False
        attempt += 1
        try:
            request = urllib.request.Request(
                GOOGLE_CONNECTIVITY_URL,
                headers={"User-Agent": "BrownDust2DailyAutomation/1.0"},
            )
            proxy_handler = urllib.request.ProxyHandler(current_proxy_settings())
            opener = urllib.request.build_opener(proxy_handler)
            with opener.open(request, timeout=min(request_timeout, remaining)) as response:
                status = response.getcode()
            if status == 204:
                logger.event(
                    "network",
                    "success",
                    "已确认可以访问 Google",
                    attempt=attempt,
                    endpoint=GOOGLE_CONNECTIVITY_URL,
                    http_status=status,
                )
                return True
            error = f"unexpected HTTP status {status}"
        except (OSError, urllib.error.URLError) as exc:
            error = repr(exc)

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            continue
        delay = poll.next_delay(remaining=remaining)
        logger.event(
            "network",
            "waiting",
            "暂时无法访问 Google，稍后重新检查",
            attempt=attempt,
            endpoint=GOOGLE_CONNECTIVITY_URL,
            error=error,
            next_check_seconds=delay,
        )
        time.sleep(delay)


def _click_touch(
    hwnd: int,
    image: Any,
    *,
    logger: RunLogger,
    attempt: int,
) -> None:
    width, height = image.size
    x = int(width * TOUCH_CLICK[0])
    y = int(height * TOUCH_CLICK[1])
    click_index = logger.next_click_index()
    marked = logger.save_click_image(
        image,
        f"click-{click_index:03d}-touch-to-start.png",
        x=x,
        y=y,
        key="touch_to_start",
        dry_run=False,
    )
    logger.event(
        action="click",
        key="touch_to_start",
        x=x,
        y=y,
        attempt=attempt,
        dry_run=False,
        screenshot=str(marked),
    )
    click_client(hwnd, x, y)


def _click_logged_ratio(
    hwnd: int,
    image: Any,
    ratio: tuple[float, float],
    *,
    key: str,
    logger: RunLogger,
    attempt: int,
) -> None:
    width, height = image.size
    x = int(width * ratio[0])
    y = int(height * ratio[1])
    click_index = logger.next_click_index()
    marked = logger.save_click_image(
        image,
        f"click-{click_index:03d}-{key}.png",
        x=x,
        y=y,
        key=key,
        dry_run=False,
    )
    logger.event(
        action="click",
        key=key,
        x=x,
        y=y,
        attempt=attempt,
        dry_run=False,
        screenshot=str(marked),
    )
    click_client(hwnd, x, y)


def mute_game_audio(logger: RunLogger, *, attempt: int) -> bool:
    """Mute every active BrownDust II audio session and record the result."""
    try:
        muted_sessions = set_mute(True)
    except Exception as exc:  # noqa: BLE001 - audio control must not hide failures.
        logger.event(
            action="mute_game_audio",
            result="error",
            attempt=attempt,
            error=repr(exc),
        )
        return False

    if muted_sessions is None:
        logger.event(
            action="mute_game_audio",
            result="success",
            attempt=attempt,
            muted_sessions=0,
            reason="no default Windows audio output endpoint is available",
        )
        return True

    if muted_sessions:
        logger.event(
            action="mute_game_audio",
            result="success",
            attempt=attempt,
            muted_sessions=muted_sessions,
        )
        return True

    logger.event(
        action="mute_game_audio",
        result="waiting",
        attempt=attempt,
        reason="BrownDust II audio session is not available yet",
    )
    return False


def recognize_daily_entry_state(
    image: Any,
    *,
    text_result: tuple[str, dict[str, Any]] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Recognize current title art without mistaking loading text for Touch To Start."""
    text_state, text_details = text_result or recognize_entry_status(image)
    if text_state != "unknown":
        return text_state, {"source": "ocr", "text": text_details}

    state, details = recognize_entry_state(image)
    if state != "unknown":
        return state, details

    title = details.get("title", {})
    touch = details.get("touch", {})
    title_anchor = (
        title.get("dark_ratio", 0.0) > 0.08
        and title.get("bright_ratio", 0.0) > 0.40
        and title.get("edge_ratio", 0.0) > 0.030
        and title.get("contrast", 0.0) > 55
    )
    touch_prompt = (
        title_anchor
        and touch.get("dark_ratio", 0.0) > 0.01
        and touch.get("bright_ratio", 0.0) > 0.80
        and touch.get("edge_ratio", 0.0) > 0.010
        and touch.get("contrast", 0.0) > 30
    )
    details = {
        **details,
        "source": "image_stats",
        "text": text_details,
        "daily_fallback": {
            "title_anchor": title_anchor,
            "touch_prompt": touch_prompt,
        },
    }
    if touch_prompt:
        return "touch_ready", details
    if title_anchor:
        return "loading_title", details
    return state, details


def recognize_startup_iap_error(image: Any) -> tuple[bool, dict[str, Any]]:
    """Only acknowledge the recorded NoProductsAvailable initialization error."""
    if image.size != (2304, 1296):
        return False, {"error": "unverified client size"}
    try:
        panel = image.crop((900, 490, 1405, 820))
        with Image.open(TOOLS_DIR / "assets/startup-iap-init-error.png") as template:
            # Independently require title, exact exception body and sole confirm
            # control; a generic payment/purchase dialog must never match.
            differences = {
                name: _mean_region_difference(panel.crop(box), template.crop(box), (0, 0, 1, 1))
                for name, box in {
                    "title": (170, 9, 340, 52),
                    "exception": (10, 83, 492, 220),
                    "confirm": (65, 266, 438, 323),
                }.items()
            }
        return all(value < 6 for value in differences.values()), {"differences": differences}
    except Exception as exc:
        return False, {"error": repr(exc)}


def classify_daily_entry_context(
    image: Any,
) -> tuple[str, dict[str, Any], str, dict[str, Any]]:
    """Apply specific known-state recognition before the return-home fallback."""
    iap_error, iap_details = recognize_startup_iap_error(image)
    if iap_error:
        return "entry_screen", {}, "startup_iap_error", iap_details
    text_result = recognize_entry_status(image)
    text_state, text_details = text_result
    if text_state != "unknown":
        return (
            "entry_screen",
            {},
            text_state,
            {"source": "ocr", "text": text_details},
        )

    state, details = classify_state(image)
    if (
        state == "gacha_animation"
        and details.get("classification_rule") == "bright_scene"
    ):
        return (
            "loading",
            details,
            "unknown",
            {"source": "unverified_bright_scene", "text": text_details},
        )
    if state not in {"unknown", "gacha_animation"}:
        return state, details, "unknown", {"source": "deferred", "text": text_details}

    entry_state, entry_details = recognize_daily_entry_state(
        image,
        text_result=text_result,
    )
    if entry_state in {
        "touch_ready",
        "download_waiting",
        "download_confirmation",
        "loading_title",
        "google_account_selection",
    }:
        return "entry_screen", details, entry_state, entry_details

    returnable, return_details = recognize_return_home_control(image)
    details["return_home_control"] = return_details
    if returnable:
        state = "returnable_scene"
    return state, details, entry_state, entry_details


def normalize_google_auth_context(
    state: str,
    details: dict[str, Any],
    entry_state: str,
    entry_details: dict[str, Any],
    *,
    google_auth_pending: bool,
) -> tuple[str, dict[str, Any], str, dict[str, Any]]:
    """Keep the empty Google webview shell inside the entry state machine."""
    if (
        not google_auth_pending
        or entry_state != "unknown"
        or state != "gacha_result"
        or details.get("classification_rule") != "bright_scene"
    ):
        return state, details, entry_state, entry_details

    center = details.get("center", {})
    modal = details.get("modal", {})
    empty_webview = (
        center.get("bright_ratio", 0.0) >= 0.995
        and center.get("contrast", float("inf")) <= 1.0
        and modal.get("bright_ratio", 0.0) >= 0.995
        and modal.get("contrast", float("inf")) <= 1.0
    )
    if not empty_webview:
        return state, details, entry_state, entry_details

    return (
        "entry_screen",
        details,
        "google_auth_loading",
        {
            "source": "google_auth_transition",
            "previous_entry_details": entry_details,
        },
    )


def overlay_transition_succeeded(before: Any, next_state: str, after: Any) -> bool:
    if next_state in {"real_home", "plaza", "loading"}:
        return True
    if next_state in {"home_overlay", "blocking_ad_overlay"}:
        return overlay_content_changed(before, after)
    if next_state in {"unknown", "gacha_animation"}:
        # Login ads can lead directly to a Pickup promotion. Hand it back to
        # ensure_home only when entry OCR confirms it, never on artwork alone.
        entry_state, _details = recognize_entry_status(after)
        return entry_state == "startup_promotion"
    return False


def startup_promotion_transition_succeeded(
    before: Any,
    next_state: str,
    after: Any,
    *,
    logger: RunLogger | None = None,
) -> bool:
    if next_state in {"real_home", "home_overlay", "blocking_ad_overlay", "plaza", "arena_lobby"}:
        return True
    if next_state not in STARTUP_PROMOTION_UNVERIFIED_STATES:
        return False
    entry_state, details = recognize_entry_status(after)
    if entry_state == "age_verification_required" and logger is not None:
        stop_for_age_verification(logger, image=after, details=details["verification"])
    if entry_state == "download_waiting":
        return True
    return entry_state == "startup_promotion" and (
        _mean_region_difference(before, after) >= STARTUP_PROMOTION_TRANSITION_MIN_DIFF
    )


def return_home_transition_succeeded(next_state: str) -> bool:
    return next_state in {
        "real_home",
        "home_overlay",
        "blocking_ad_overlay",
        "loading",
        "unknown",
    }


def can_finish_entry_phase(
    state: str,
    *,
    requires_entry_screen: bool,
    touch_screen_seen: bool,
) -> bool:
    """Allow warm resumes, but gate cold launches until Touch To Start was observed."""
    return state in DAILY_READY_STATES and (
        not requires_entry_screen or touch_screen_seen
    )


def enter_game_logged(*, timeout: float, log_root: Path) -> tuple[bool, str]:
    """Open the client and record every Touch To Start click."""
    logger = RunLogger(log_root, annotate_clicks=True)
    logger.event(action="start", flow="enter_game", timeout=timeout)
    existing_hwnd = find_game_window()
    requires_entry_screen = not bool(existing_hwnd)
    touch_screen_seen = not requires_entry_screen
    logger.event(
        action="startup_gate",
        requires_entry_screen=requires_entry_screen,
        existing_window=bool(existing_hwnd),
    )
    try:
        hwnd = open_game(timeout=min(timeout, 120.0))
    except Exception as exc:  # noqa: BLE001
        reason = f"failed to open game: {exc!r}"
        logger.failure(reason)
        if isinstance(exc, LauncherUpdateRequired):
            raise
        return False, reason

    last_progress_at = time.monotonic()
    wait_limit = last_progress_at + MAX_NON_DOWNLOAD_WAIT
    previous_context: tuple[str, str] | None = None
    step = 0
    touch_attempt = 0
    promotion_clicks = 0
    download_confirm_attempts = 0
    audio_muted = False
    mute_attempt = 0
    next_mute_attempt = 0.0
    unknown_entry_frames = 0
    terms_agreement_attempts = 0
    google_sign_in_clicked = False
    google_account_clicked = False
    iap_error_acknowledged = False
    arena_notices_dismissed = set()
    poll = AdaptivePoll()

    def wait_for_next_frame() -> None:
        remaining = min(last_progress_at + timeout, wait_limit) - time.monotonic()
        time.sleep(poll.next_delay(remaining=remaining))

    while time.monotonic() < min(last_progress_at + timeout, wait_limit):
        if not audio_muted and time.monotonic() >= next_mute_attempt:
            mute_attempt += 1
            audio_muted = mute_game_audio(logger, attempt=mute_attempt)
            next_mute_attempt = time.monotonic() + 5.0
            if audio_muted:
                last_progress_at = time.monotonic()
                logger.event(
                    action="progress",
                    reason="game_audio_muted",
                    stall_timeout=timeout,
                )

        step += 1
        image = safe_capture_client(hwnd, logger=logger)
        state, details, entry_state, entry_details = classify_daily_entry_context(image)
        state, details, entry_state, entry_details = normalize_google_auth_context(
            state,
            details,
            entry_state,
            entry_details,
            google_auth_pending=google_sign_in_clicked,
        )
        context = (state, entry_state)
        if previous_context is not None and context != previous_context:
            last_progress_at = time.monotonic()
            poll.reset()
            logger.event(
                action="progress",
                reason="recognized_state_changed",
                previous_state=previous_context[0],
                previous_entry_state=previous_context[1],
                state=state,
                entry_state=entry_state,
                stall_timeout=timeout,
            )
        previous_context = context
        path = logger.save_image(image, f"step-{step:03d}-{state}-{entry_state}.png")
        logger.event(
            action="classify",
            step=step,
            state=state,
            entry_state=entry_state,
            screenshot=str(path),
            details=details,
            entry_details=entry_details,
        )

        if entry_state == "age_verification_required":
            stop_for_age_verification(logger)

        if entry_state == "startup_iap_error":
            if iap_error_acknowledged:
                reason = "NoProductsAvailable initialization error persisted after confirmation; no repeated input"
                logger.failure(reason)
                return False, reason
            _click_logged_ratio(
                hwnd, image, (1152 / 2304, 784 / 1296),
                key="startup_iap_error_confirm", logger=logger, attempt=1,
            )
            iap_error_acknowledged = True
            last_progress_at = time.monotonic()
            poll.reset()
            wait_for_next_frame()
            continue

        if entry_state == "maintenance":
            maintenance = entry_details["text"]["maintenance"]
            logger.event(action="maintenance", screenshot=str(path), **maintenance)
            raise MaintenanceDeferred(maintenance)

        if entry_state == "login_required":
            reason = (
                "game account login is required; complete sign-in manually "
                "before retrying"
            )
            logger.failure(reason)
            return False, reason

        if entry_state == "login_provider_selection":
            if google_sign_in_clicked:
                logger.event(
                    action="wait_google_sign_in",
                    reason="Google sign-in was selected; waiting for authentication",
                    screenshot=str(path),
                )
                wait_for_next_frame()
                continue
            _click_logged_ratio(
                hwnd,
                image,
                GOOGLE_SIGN_IN_CLICK,
                key="google_sign_in",
                logger=logger,
                attempt=1,
            )
            google_sign_in_clicked = True
            last_progress_at = time.monotonic()
            poll.reset()
            logger.event(
                action="progress",
                reason="google_sign_in_selected",
                stall_timeout=timeout,
            )
            wait_for_next_frame()
            continue

        if entry_state == "google_account_selection":
            if google_account_clicked:
                logger.event(
                    action="wait_google_account",
                    reason="Google account was selected; waiting for authentication",
                    screenshot=str(path),
                )
                wait_for_next_frame()
                continue
            _click_logged_ratio(
                hwnd,
                image,
                GOOGLE_ACCOUNT_CLICK,
                key="google_account",
                logger=logger,
                attempt=1,
            )
            google_account_clicked = True
            last_progress_at = time.monotonic()
            poll.reset()
            logger.event(
                action="progress",
                reason="google_account_selected",
                stall_timeout=timeout,
            )
            wait_for_next_frame()
            continue

        if entry_state == "touch_ready":
            touch_screen_seen = True

        if state == "unknown" and entry_state == "unknown":
            unknown_entry_frames += 1
        else:
            unknown_entry_frames = 0

        arena_notice = state == "arena_rank_change" or (
            state == "reward_overlay" and "arena_rank_change" in arena_notices_dismissed
            and recognize_arena_season_reward(image, overlay_text=details.get("reward_overlay_text", {}))
        )
        if arena_notice:
            if state in arena_notices_dismissed or (
                state == "arena_rank_change" and not recognize_arena_rank_confirm(image)
            ):
                logger.event(action="wait_arena_notice", state=state, screenshot=str(path))
                remaining = min(last_progress_at + timeout, wait_limit) - time.monotonic()
                time.sleep(poll.next_delay(remaining=remaining))
                continue
            accepted = {"arena_lobby", "plaza", "real_home", "loading"}
            key = "arena_rank_confirm" if state == "arena_rank_change" else "reward_overlay_dismiss"
            arena_notices_dismissed.add(state)
            ok, next_state, _next_image, reason = click_with_fixed_retry(
                hwnd,
                image,
                key,
                verify=lambda candidate, frame: (
                    candidate in accepted
                    or (state == "reward_overlay" and candidate == "arena_rank_change")
                    or (state == "arena_rank_change" and candidate == "reward_overlay"
                        and recognize_arena_season_reward(frame))
                ),
                description="confirm leftover arena notice during game entry",
                dry_run=False,
                logger=logger,
                attempts=1,
                wait_on_unknown_transition=True,
            )
            if not ok:
                logger.failure(reason)
                return False, reason
            touch_screen_seen = True
            last_progress_at = time.monotonic()
            poll.reset()
            logger.event(
                action="progress",
                reason="verified_arena_notice",
                state=next_state,
                click=key,
                stall_timeout=timeout,
            )
            continue

        if can_finish_entry_phase(
            state,
            requires_entry_screen=requires_entry_screen,
            touch_screen_seen=touch_screen_seen,
        ):
            if not audio_muted:
                logger.event(
                    action="wait_audio_mute",
                    state=state,
                    reason="game is ready but its audio session is not muted yet",
                )
                wait_for_next_frame()
                continue
            reason = f"game is ready at state={state}"
            logger.event(action="stop", result="success", reason=reason)
            return True, reason
        if state in DAILY_READY_STATES:
            logger.event(
                action="wait_startup_gate",
                state=state,
                entry_state=entry_state,
                reason="cold launch has not shown Touch To Start yet",
                screenshot=str(path),
            )
            wait_for_next_frame()
            continue
        if state == "terms_agreement":
            terms_agreement_attempts += 1
            if terms_agreement_attempts > 2:
                reason = "game terms agreement did not close after 2 attempts"
                logger.failure(reason)
                return False, reason
            _click_logged_ratio(
                hwnd,
                image,
                CLICK_POINTS["terms_all_agree"],
                key="terms_all_agree",
                logger=logger,
                attempt=terms_agreement_attempts,
            )
            wait_for_next_frame()
            ok, next_state, _next_image, reason = click_with_fixed_retry(
                hwnd,
                image,
                "terms_start",
                verify=lambda candidate, _image: candidate != "terms_agreement",
                description="accept game terms and start",
                dry_run=False,
                logger=logger,
                attempts=1,
                wait_on_unknown_transition=True,
            )
            if ok:
                touch_screen_seen = True
                last_progress_at = time.monotonic()
                poll.reset()
                logger.event(
                    action="progress",
                    reason="game_terms_accepted",
                    next_state=next_state,
                    stall_timeout=timeout,
                )
            elif terms_agreement_attempts >= 2:
                logger.failure(reason)
                return False, reason
            continue
        if entry_state == "download_waiting":
            download_confirm_attempts = 0
            last_progress_at = time.monotonic()
            wait_limit = last_progress_at + MAX_NON_DOWNLOAD_WAIT
            logger.event(action="wait_entry_download", screenshot=str(path), entry_details=entry_details)
            wait_for_next_frame()
            continue
        if state == "loading":
            last_progress_at = time.monotonic()
            wait_for_next_frame()
            continue
        if entry_state == "startup_promotion":
            promotion_clicks += 1
            promotion_before = image.copy()
            ok, next_state, next_image, reason = click_with_fixed_retry(
                hwnd,
                image,
                "startup_promotion",
                verify=lambda next_state, next_image: startup_promotion_transition_succeeded(
                    promotion_before,
                    next_state,
                    next_image,
                    logger=logger,
                ),
                description="advance startup promotion",
                dry_run=False,
                logger=logger,
                attempts=1,
                wait_on_unknown_transition=True,
                wait_on_transition_states=("gacha_animation", "gacha_result"),
                wait_deadline=wait_limit,
            )
            if ok:
                last_progress_at = time.monotonic()
                if (
                    next_state in STARTUP_PROMOTION_UNVERIFIED_STATES
                    and recognize_entry_status(next_image)[0] == "download_waiting"
                ):
                    wait_limit = last_progress_at + MAX_NON_DOWNLOAD_WAIT
                else:
                    touch_screen_seen = True
                logger.event(
                    action="progress",
                    reason="verified_promotion_advance",
                    click="startup_promotion",
                    click_count=promotion_clicks,
                    next_state=next_state,
                    stall_timeout=timeout,
                )
            else:
                logger.event(
                    action="wait_startup_promotion",
                    reason=reason,
                    click_count=promotion_clicks,
                    stall_timeout=timeout,
                )
            continue
        if entry_state in ENTRY_WAITING_STATES:
            download_confirm_attempts = 0
            last_progress_at = time.monotonic()
            logger.event(
                action="wait_entry_state",
                reason="startup or login is still waiting",
                screenshot=str(path),
                entry_details=entry_details,
            )
            wait_for_next_frame()
            continue
        if entry_state == "download_confirmation":
            download_confirm_attempts += 1
            if download_confirm_attempts > 2:
                reason = "download confirmation did not take effect after 2 clicks"
                logger.failure(reason)
                return False, reason
            _click_logged_ratio(
                hwnd,
                image,
                DOWNLOAD_CONFIRM_CLICK,
                key="confirm_download",
                logger=logger,
                attempt=download_confirm_attempts,
            )
            poll.reset()
            wait_for_next_frame()
            continue
        if entry_state == "touch_ready":
            download_confirm_attempts = 0
            touch_attempt += 1
            _click_touch(hwnd, image, logger=logger, attempt=touch_attempt)
            poll.reset()
            wait_for_next_frame()
            continue
        if state == "returnable_scene":
            ok, _next_state, _next_image, reason = click_with_fixed_retry(
                hwnd,
                image,
                "plaza_home",
                verify=lambda next_state, _image: return_home_transition_succeeded(next_state),
                description="return home from fallback scene",
                dry_run=False,
                logger=logger,
            )
            if not ok:
                logger.failure(reason)
                return False, reason
            last_progress_at = time.monotonic()
            logger.event(
                action="progress",
                reason="verified_click_succeeded",
                state=state,
                click="plaza_home",
                stall_timeout=timeout,
            )
            continue

        if unknown_entry_frames >= MAX_UNKNOWN_ENTRY_FRAMES:
            reason = (
                "unrecognized startup page persisted for "
                f"{unknown_entry_frames} checks; stopped safely for review"
            )
            logger.failure(reason)
            return False, reason

        logger.event(
            action="wait_entry_screen",
            state=state,
            entry_state=entry_state,
            reason="startup or login screen is not actionable yet",
            screenshot=str(path),
        )
        wait_for_next_frame()

    reason = (
        f"game entry exceeded {MAX_NON_DOWNLOAD_WAIT:.0f}s without reaching the scene or a verified download"
        if time.monotonic() >= wait_limit else f"game entry made no progress for {timeout:.0f} seconds"
    )
    logger.failure(reason)
    return False, reason


def ensure_home(*, timeout: float, log_root: Path) -> tuple[bool, str]:
    """Return from gacha/plaza/overlay states to the recognized home screen."""
    from open_game import find_game_window

    logger = RunLogger(log_root, annotate_clicks=True)
    logger.event(action="start", flow="ensure_home", timeout=timeout)
    hwnd = find_game_window()
    if not hwnd:
        reason = "game window not found"
        logger.failure(reason)
        return False, reason

    last_progress_at = time.monotonic()
    wait_limit = last_progress_at + MAX_NON_DOWNLOAD_WAIT
    previous_state: str | None = None
    loading_transition_pending = False
    acknowledgement_deadline = None
    overlay_dismissals = 0
    arena_notices_dismissed = set()
    step = 0
    poll = AdaptivePoll()
    while time.monotonic() < min(last_progress_at + timeout, wait_limit):
        step += 1
        image = safe_capture_client(hwnd, logger=logger)
        state, details = classify_state(image)
        loading_title = details.get("game_loading_text", {}).get("texts", {}).get("title", [])
        age_verification, verification_details = recognize_age_verification(image, loading_title)
        if age_verification:
            stop_for_age_verification(logger, image=image, details=verification_details)
        if state not in {"real_home", "network_timeout"}:
            settlement_state, settlement_details = recognize_settlement_page(image)
            if settlement_state in {"daily", "challenge"}:
                path = logger.save_image(image, f"step-{step:03d}-settlement.png")
                logger.event(action="settlement_recovery", details=settlement_details, screenshot=str(path))
                return return_from_settlement(hwnd, image, logger=logger)
        if state in {"unknown", "gacha_animation"}:
            chapter_state, chapter_details = recognize_chapter_navigation(image)
            if chapter_state != "unknown":
                path = logger.save_image(image, f"step-{step:03d}-chapter-{chapter_state}.png")
                logger.event(action="chapter_recovery", state=chapter_state, details=chapter_details,
                             screenshot=str(path))
                ok, reason = return_from_chapter(hwnd, image, chapter_state, logger=logger)
                if not ok:
                    logger.failure(reason)
                return ok, reason
        if state in {"unknown", "blocking_ad_overlay", "home_overlay", "gacha_animation"}:
            intimacy_state = recognize_intimacy_navigation(image)
            if intimacy_state == "blocked":
                path = logger.save_image(image, f"step-{step:03d}-intimacy-blocked.png")
                logger.event(action="wait_intimacy_obstruction", screenshot=str(path))
                remaining = min(last_progress_at + timeout, wait_limit) - time.monotonic()
                time.sleep(poll.next_delay(remaining=remaining))
                continue
            if intimacy_state != "unknown":
                path = logger.save_image(image, f"step-{step:03d}-intimacy-{intimacy_state}.png")
                logger.event(action="intimacy_recovery", state=intimacy_state, screenshot=str(path))
                ok, reason = return_from_intimacy(hwnd, image, intimacy_state, logger=logger)
                if not ok:
                    logger.failure(reason)
                return ok, reason
            cabin_state, cabin_details = recognize_cabin_navigation(image)
            if cabin_details.get("network_loading"):
                state = "loading"
            if cabin_state != "unknown":
                path = logger.save_image(image, f"step-{step:03d}-cabin-{cabin_state}.png")
                logger.event(action="cabin_recovery", state=cabin_state, details=cabin_details,
                             screenshot=str(path))
                ok, reason = return_from_cabin(hwnd, image, logger=logger)
                if not ok:
                    logger.failure(reason)
                return ok, reason
        if state in {"unknown", "blocking_ad_overlay", "home_overlay", "real_home"}:
            pass_found, pass_details = _confirm_pass_reward_page(image)
            if pass_found:
                logger.event(action="pass_recovery", details=pass_details)
                ok, reason = return_from_pass(hwnd, logger=logger)
                if not ok:
                    logger.failure(reason)
                return ok, reason
        # A dimmed activity confirmation can satisfy the generic loading heuristic.
        if state in {"unknown", "blocking_ad_overlay", "home_overlay", "real_home", "loading"}:
            activity_found, activity_details = recognize_activity_navigation(image)
            if activity_found:
                path = logger.save_image(image, f"step-{step:03d}-activity.png")
                logger.event(action="activity_recovery", details=activity_details, screenshot=str(path))
                cancelled = recover_exchange_dialog(hwnd, image, logger=logger)
                if cancelled is not None and not cancelled[0]:
                    logger.failure(cancelled[1])
                    return cancelled
                if cancelled is not None or state != "loading":
                    ok, reason = return_from_activity(hwnd, logger=logger)
                    if not ok:
                        logger.failure(reason)
                    return ok, reason
        if state == "unknown":
            draw, draw_details = recognize_skin_draw_navigation(image)
            if draw:
                path = logger.save_image(image, f"step-{step:03d}-skin-draw.png")
                logger.event(action="skin_draw_recovery", details=draw_details, screenshot=str(path))
                return return_to_home(hwnd, logger=logger, recognize_source=recognize_skin_draw_navigation,
                                      source_name="皮肤抽奖页面")
            season_state, season_details = recognize_season_navigation(image)
            if season_state != "unknown":
                path = logger.save_image(image, f"step-{step:03d}-season-{season_state}.png")
                logger.event(action="season_recovery", state=season_state, details=season_details,
                             screenshot=str(path))
                ok, reason = return_from_season(hwnd, image, logger=logger)
                if not ok:
                    logger.failure(reason)
                return ok, reason
        should_probe_return_home = state in {"unknown", "gacha_animation"} or (
            state == "blocking_ad_overlay"
            and details.get("classification_rule") == "blocking_overlay_brightness"
        )
        if should_probe_return_home:
            returnable, return_details = recognize_return_home_control(image)
            details["return_home_control"] = return_details
            if returnable:
                state = "returnable_scene"
            elif state in {"unknown", "gacha_animation"}:
                entry_state, entry_details = recognize_entry_status(image)
                details["startup_promotion_text"] = entry_details
                if entry_state == "startup_promotion":
                    state = "startup_promotion"
        path = logger.save_image(image, f"step-{step:03d}-{state}.png")
        logger.event(
            action="classify",
            step=step,
            state=state,
            screenshot=str(path),
            details=details,
        )
        if (previous_state is not None and state != previous_state
                and state not in {"unknown", "gacha_animation"}):
            last_progress_at = time.monotonic()
            poll.reset()
            logger.event(
                action="progress",
                reason="recognized_state_changed",
                previous_state=previous_state,
                state=state,
                stall_timeout=timeout,
            )
        previous_state = state
        if state == "real_home":
            reason = "returned to real_home"
            logger.event(action="stop", result="success", reason=reason)
            return True, reason
        if state == "network_timeout":
            if acknowledgement_deadline is None:
                point = details["network_timeout_text"].get("confirm")
                if point is None:
                    reason = "network timeout has no verified single confirmation"
                    logger.failure(reason)
                    return False, reason
                _click_logged_ratio(hwnd, image, point, key="network_timeout_confirm", logger=logger, attempt=1)
                acknowledgement_deadline = min(time.monotonic() + 20.0, wait_limit)
                loading_transition_pending = True
                poll.reset()
            # The fading dialog can still have fully legible text and a
            # button. Observe it without issuing a second acknowledgement.
            remaining = min(acknowledgement_deadline, last_progress_at + timeout) - time.monotonic()
            if remaining <= 0:
                reason = "network timeout persisted after acknowledgement"
                logger.failure(reason)
                return False, reason
            time.sleep(poll.next_delay(remaining=remaining))
            continue
        if state == "loading":
            loading_transition_pending = True
            last_progress_at = time.monotonic()
            time.sleep(poll.next_delay(remaining=min(timeout, wait_limit - last_progress_at)))
            continue
        if loading_transition_pending and state in {"unknown", "gacha_animation"}:
            logger.event(
                action="wait_loading_transition",
                state=state,
                reason="waiting for the post-loading promotion transition to finish",
                screenshot=str(path),
            )
            remaining = min(last_progress_at + timeout, wait_limit) - time.monotonic()
            time.sleep(poll.next_delay(remaining=remaining))
            continue
        loading_transition_pending = False

        arena_notice = state == "arena_rank_change" or (
            state == "reward_overlay"
            and recognize_arena_season_reward(image, overlay_text=details.get("reward_overlay_text", {}))
        )
        if arena_notice and (state in arena_notices_dismissed
                             or (state == "arena_rank_change" and not recognize_arena_rank_confirm(image))):
            logger.event(action="wait_arena_notice", state=state, screenshot=str(path))
            remaining = min(last_progress_at + timeout, wait_limit) - time.monotonic()
            time.sleep(poll.next_delay(remaining=remaining))
            continue

        if state == "startup_promotion":
            key = "startup_promotion"
            description = "advance startup promotion before returning home"
            promotion_before = image.copy()
        elif state == "reward_overlay":
            key = "reward_overlay_dismiss"
            description = "dismiss reward overlay before returning home"
            expected = {
                "arena_lobby",
                "arena_rank_change",
                "business_management_dialog",
                "restaurant_regular_customer_notes",
                "quick_hunt_map",
                "loading",
            }
        elif state == "business_management_dialog":
            key = "business_management_cancel"
            description = "close business-management dialog"
            expected = {"real_home", "loading"}
        elif state in {"restaurant_home", "restaurant_regular_customer_mode"}:
            key = "restaurant_home"
            description = "return home from restaurant"
            expected = {"real_home", "home_overlay", "blocking_ad_overlay", "loading"}
        elif state == "restaurant_regular_customer_notes":
            key = "restaurant_notes_back"
            description = "return from regular-customer notes"
            expected = {"restaurant_home", "restaurant_regular_customer_mode", "loading"}
        elif state == "quick_hunt_map":
            key = "quick_hunt_back"
            description = "return home from quick-hunt map"
            expected = {"real_home", "home_overlay", "blocking_ad_overlay", "loading"}
        elif state == "quick_hunt_setup":
            key = "quick_hunt_cancel"
            description = "close quick-hunt setup before returning home"
            expected = {"quick_hunt_map", "loading"}
        elif state == "gacha_result":
            key = "result_back"
            description = "return from gacha result to gacha page"
            expected = {"gacha_page", "loading"}
        elif state in {"gacha_page", "arena_cartridge_collection"}:
            key = "result_back"
            description = f"return home from {state}"
            expected = {"real_home", "home_overlay", "blocking_ad_overlay", "loading"}
        elif state in {"home_overlay", "blocking_ad_overlay"}:
            if overlay_dismissals >= MAX_OVERLAY_DISMISSALS:
                reason = f"returning home still shows an overlay after {overlay_dismissals} dismissal steps"
                logger.failure(reason)
                return False, reason
            overlay_dismissals += 1
            key = "dismiss_overlay"
            description = "dismiss home overlay"
            expected = {"real_home", "plaza", "loading"}
            overlay_before = image.copy()
        elif state == "returnable_scene":
            key = "plaza_home"
            description = "return home from fallback scene"
            expected = {"real_home", "home_overlay", "blocking_ad_overlay", "loading"}
        elif state == "plaza":
            key = "plaza_home"
            description = "return home from plaza"
            expected = {"real_home", "home_overlay", "blocking_ad_overlay", "loading"}
        elif state in {"arena_auto_battle_dialog", "arena_battle_prep"}:
            try:
                lobby = leave_arena_setup(hwnd, image, state, logger)
                return_arena_home(hwnd, lobby, logger)
            except (ValueError, RuntimeError) as exc:
                logger.failure(str(exc))
                return False, str(exc)
            return True, "returned to real_home"
        elif state == "arena_lobby":
            found, control = recognize_return_home_control(image)
            if not found:
                logger.event(action="wait_arena_lobby_controls", details=control, screenshot=str(path))
                remaining = min(last_progress_at + timeout, wait_limit) - time.monotonic()
                time.sleep(poll.next_delay(remaining=remaining))
                continue
            key = "arena_home"
            description = "return home from arena lobby"
            expected = {"real_home", "home_overlay", "blocking_ad_overlay", "loading"}
        elif state == "arena_repeat_battle_result":
            key = "arena_repeat_result_close"
            description = "close leftover arena repeat result before returning home"
            expected = {"arena_victory_result", "arena_rank_change", "arena_lobby", "loading"}
        elif state == "arena_victory_result":
            summary = details.get("arena_victory_text", {}).get("matches", {}).get("summary", [])
            key = "arena_defeat_leave" if any(label in summary for label in ("DEFEAT", "战败")) else "arena_victory_leave"
            description = "leave leftover arena result before returning home"
            expected = {"arena_repeat_battle_result", "arena_rank_change", "arena_lobby", "loading"}
        elif state == "arena_rank_change":
            key = "arena_rank_confirm"
            description = "confirm leftover arena rank change before returning home"
            expected = {"arena_lobby", "plaza", "real_home", "loading"}
        elif state in {"unknown", "gacha_animation"}:
            # A login promotion may still be playing when recovery starts in
            # a new phase, without the preceding loading frame in memory.
            # Observe only, bounded by the existing stall timeout; artwork
            # never grants permission to dismiss or skip an unknown page.
            logger.event(action="wait_unrecognized_transition", state=state,
                         screenshot=str(path))
            remaining = min(last_progress_at + timeout, wait_limit) - time.monotonic()
            time.sleep(poll.next_delay(remaining=remaining))
            continue
        else:
            reason = f"cannot safely return home from state={state}"
            logger.failure(reason)
            return False, reason

        if state == "startup_promotion":
            verify = lambda next_state, next_image: startup_promotion_transition_succeeded(
                promotion_before, next_state, next_image, logger=logger,
            )
        elif state in {"home_overlay", "blocking_ad_overlay"}:
            verify = lambda next_state, next_image: overlay_transition_succeeded(
                overlay_before, next_state, next_image,
            )
        elif state == "reward_overlay":
            # The generic classifier does not own settlement pages. The next
            # loop rechecks the destination before using its back control.
            verify = lambda next_state, frame: (
                next_state in expected or next_state == "real_home"
                or recognize_settlement_page(frame)[0] in {"daily", "challenge"}
            )
        elif state in {"arena_repeat_battle_result", "arena_victory_result", "arena_rank_change"}:
            verify = lambda next_state, frame: (
                next_state in expected
                or (next_state == "reward_overlay" and recognize_arena_season_reward(frame))
            )
        else:
            verify = lambda next_state, _image, accepted=expected: next_state in accepted

        if arena_notice:
            arena_notices_dismissed.add(state)
        ok, next_state, next_image, reason = click_with_fixed_retry(
            hwnd,
            image,
            key,
            verify=verify,
            description=description,
            dry_run=False,
            logger=logger,
            verify_timeout=timeout if state == "plaza" else 20.0,
            attempts=1 if arena_notice or state in {"plaza", "startup_promotion"} else 2,
            wait_on_unknown_transition=True,
            wait_on_transition_states=("gacha_animation", "gacha_result") if key == "startup_promotion" else (),
            wait_deadline=wait_limit if key == "startup_promotion" else None,
        )
        if not ok:
            if next_image is not None:
                entry_state, entry_details = recognize_entry_status(next_image)
                if entry_state == "age_verification_required":
                    stop_for_age_verification(logger, image=next_image, details=entry_details["verification"])
            logger.failure(reason)
            return False, reason
        last_progress_at = time.monotonic()
        poll.reset()
        previous_state = next_state
        # Loading observed during click verification also starts a transition.
        # Its next frame may contain only promotion artwork, without home UI.
        loading_transition_pending = next_state == "loading"
        logger.event(
            action="progress",
            reason="verified_click_succeeded",
            key=key,
            state=next_state,
            stall_timeout=timeout,
        )

    reason = (
        f"returning home exceeded {MAX_NON_DOWNLOAD_WAIT:.0f}s without reaching home"
        if time.monotonic() >= wait_limit else f"returning home made no progress for {timeout:.0f} seconds"
    )
    logger.failure(reason)
    return False, reason


def _require_phase(
    master: MasterLogger,
    stage: str,
    operation: Any,
    *,
    log_root: Path,
) -> str:
    master.event(stage, "start", "开始执行", log_root=str(log_root))
    try:
        ok, reason = operation(log_root=log_root)
    except MaintenanceDeferred:
        raise
    except AgeVerificationRequired as exc:
        master.event(stage, "error", str(exc), log_root=str(log_root))
        raise
    except LauncherUpdateRequired as exc:
        master.event(stage, "error", "官方启动器更新停在管理员权限请求，需在交互桌面完成更新",
                     technical_reason=str(exc), log_root=str(log_root))
        raise
    except Exception as exc:
        stage_name = MASTER_STAGE_NAMES.get(stage, stage)
        reason = f"未处理异常：{exc!r}"
        log_root.mkdir(parents=True, exist_ok=True)
        failure_path = log_root / "failure.txt"
        if not failure_path.exists():
            failure_path.write_text(reason + "\n", encoding="utf-8")
        master.event(
            stage,
            "error",
            "执行时发生异常，已停在当前界面并保留日志",
            technical_reason=reason,
            log_root=str(log_root),
        )
        raise DailyRunError(f"{stage_name}执行异常：{reason}；已保留现场",
                            repairable=not isinstance(exc, ReceiptBlocked)) from exc
    if not ok:
        stage_name = MASTER_STAGE_NAMES.get(stage, stage)
        master.event(
            stage,
            "error",
            "执行失败，已停在当前界面；请查看该步骤日志和截图",
            technical_reason=reason,
            log_root=str(log_root),
        )
        raise DailyRunError(f"{stage_name}执行失败：{reason}；已保留现场",
                            repairable=not reason.startswith(ReceiptBlocked.prefix))
    if reason.startswith("skipped:"):
        master.event(
            stage,
            "skipped",
            "当前没有可领取的奖励，已跳过",
            technical_reason=reason,
            log_root=str(log_root),
        )
    else:
        master.event(
            stage,
            "success",
            "执行完成",
            technical_reason=reason,
            log_root=str(log_root),
        )
    return reason


CURRENT_PHASE_IDS = tuple(stage.id for stage in get_current_stages(FAST_PRESET))


def daily_plan_report(preset: str | None = None) -> dict[str, Any]:
    """Return target plans plus the safe compatibility path, without side effects."""
    selected = DAILY_PRESETS if preset is None else (preset,)
    return {
        "mode": "target-plan",
        "compatibility_stage_ids": list(CURRENT_PHASE_IDS),
        "recheck_each_run": [phase for phase in CURRENT_PHASE_IDS if phase in RECHECK_PHASE_IDS],
        "presets": [daily_plan_to_dict(name) for name in selected],
    }


def _phase_log_root(run_root: Path, phase_id: str) -> Path:
    position = DAILY_STAGE_IDS.index(phase_id) + 1
    return run_root / f"{position:02d}-{phase_id.replace('_', '-')}"


def _run_free_gacha_phase(master: MasterLogger, log_root: Path) -> str:
    from daily_settlement import batch_covers
    # The transaction owner may finish a proven same-day accounting gap.
    # Component routes retain the unresolved-batch guard and never replay it.
    reason = _require_phase(master, "settlement_claim_batch",
                            lambda *, log_root: run_settlement_batch(dry_run=False, log_root=log_root),
                            log_root=log_root / "settlement-claims")
    if batch_covers("free_gacha"):
        return reason
    return _run_unbatched_free_gacha_phase(master, log_root)


def _run_unbatched_free_gacha_phase(master: MasterLogger, log_root: Path) -> str:
    _require_phase(
        master,
        "free_gacha_home",
        lambda *, log_root: ensure_home(timeout=120.0, log_root=log_root),
        log_root=log_root / "01-return-home",
    )
    action_root = log_root / "02-free-gacha"
    master.event("free_gacha", "start", "开始执行", log_root=str(action_root))
    result = run_free_gacha(
        targets=["costume", "gear"],
        timeout=360.0,
        interval=2.0,
        dry_run=False,
        test_mode=True,
        log_root=action_root,
    )
    if result.reason == "gacha has no home reward notification":
        master.event("free_gacha", "skipped", "抽抽乐没有红点，跳过免费抽卡")
        return "skipped:gacha has no home reward notification"
    if result.reason != "all requested free gacha targets completed":
        master.event(
            "free_gacha",
            "error",
            f"执行失败，当前画面：{result.state}；详细原因：{result.reason}",
            state=result.state,
        )
        raise DailyRunError(f"free_gacha: {result.reason}")
    master.event("free_gacha", "success", "人物和装备免费抽卡均已完成", state=result.state)
    _require_phase(
        master,
        "return_home",
        lambda *, log_root: ensure_home(timeout=120.0, log_root=log_root),
        log_root=log_root / "03-return-home",
    )
    return result.reason


def _execute_daily_phase(phase_id: str, *, master: MasterLogger, run_root: Path) -> str:
    log_root = _phase_log_root(run_root, phase_id)
    if phase_id == "start":
        _require_phase(
            master,
            "enter_game",
            lambda *, log_root: enter_game_logged(timeout=240.0, log_root=log_root),
            log_root=log_root / "01-enter-game",
        )
        return _require_phase(
            master,
            "prepare_home",
            lambda *, log_root: ensure_home(timeout=120.0, log_root=log_root),
            log_root=log_root / "02-prepare-home",
        )
    if phase_id == "quick_hunt":
        _require_phase(
            master,
            "prepare_home",
            lambda *, log_root: ensure_home(timeout=120.0, log_root=log_root),
            log_root=log_root / "00-prepare-home",
        )
        return _require_phase(
            master,
            "settlement_hunts",
            lambda *, log_root: run_settlement_hunts(dry_run=False, log_root=log_root),
            log_root=log_root / "01-settlement-hunts",
        )
    if phase_id == "free_gacha":
        return _run_free_gacha_phase(master, log_root)
    if phase_id == "chapter_collection":
        _require_phase(
            master,
            "prepare_home",
            lambda *, log_root: ensure_home(timeout=120.0, log_root=log_root),
            log_root=log_root / "01-return-home",
        )
        absorb_reason = _require_phase(
            master,
            "chapter_collection",
            lambda *, log_root: run_chapter_absorb(dry_run=False, log_root=log_root),
            log_root=log_root / "02-lugo-absorb",
        )
        absorb_cooling = absorb_reason.startswith("skipped:卢戈镇吸收处于已识别冷却")
        _require_phase(
            master,
            "chapter_probe_recheck",
            lambda *, log_root: run_chapter_probe_recheck(
                dry_run=False, log_root=log_root, forest_preview=True, forest_portal=True,
                forest_transfer=absorb_cooling, forest_depths_preview=absorb_cooling),
            log_root=log_root / "03-probe-recheck",
        )
        # An audit cannot turn an absorption cooldown skip into collection success.
        return absorb_reason
    if phase_id == "arena":
        return _require_phase(
            master,
            "daily_arena",
            lambda *, log_root: run_daily_arena(dry_run=False, log_root=log_root),
            log_root=log_root,
        )
    if phase_id == "season_activity":
        _require_phase(
            master,
            "prepare_home",
            lambda *, log_root: ensure_home(timeout=120.0, log_root=log_root),
            log_root=log_root / "01-return-home",
        )
        try:
            first_reason = _require_phase(
                master, "season_normal_free_quick",
                lambda *, log_root: run_season_quick(dry_run=False, log_root=log_root),
                log_root=log_root / "02-normal-free-quick",
            )
        except DailyRunError as exc:
            if exc.repairable:
                raise
            try:
                _require_phase(master, "prepare_home",
                               lambda *, log_root: ensure_home(timeout=120.0, log_root=log_root),
                               log_root=log_root / "03-recover-before-mamono")
                _require_phase(master, "mamono_preparation_recheck",
                               lambda *, log_root: run_mamono_preparation_recheck(dry_run=False, log_root=log_root),
                               log_root=log_root / "03-mamono-preparation")
            except DailyRunError as later:
                raise DailyRunError(f"{exc}；{later}", repairable=later.repairable) from later
            raise
        second_reason = _require_phase(
            master,
            "mamono_preparation_recheck",
            lambda *, log_root: run_mamono_preparation_recheck(dry_run=False, log_root=log_root),
            log_root=log_root / "03-mamono-preparation",
        )
        reasons = f"普通资格：{first_reason}；魔兽：{second_reason}"
        return "skipped:" + reasons if all(reason.startswith("skipped:") for reason in (first_reason, second_reason)) else reasons
    if phase_id == "weekly":
        _require_phase(
            master,
            "weekly_home",
            lambda *, log_root: ensure_home(timeout=120.0, log_root=log_root),
            log_root=log_root / "01-return-home",
        )
        first_reason = _require_phase(
            master,
            "weekly_cabin",
            lambda *, log_root: run_weekly_cabin(dry_run=False, log_root=log_root),
            log_root=log_root / "02-cabin-one-like",
        )
        second_reason = _require_phase(
            master,
            "weekly_cabin_second_like",
            lambda *, log_root: run_weekly_cabin_second_like(dry_run=False, log_root=log_root),
            log_root=log_root / "03-cabin-second-like",
        )
        third_reason = _require_phase(
            master,
            "weekly_cabin_third_like",
            lambda *, log_root: run_weekly_cabin_third_like(dry_run=False, log_root=log_root),
            log_root=log_root / "04-cabin-third-like",
        )
        fourth_reason = _require_phase(
            master,
            "weekly_cabin_fourth_like",
            lambda *, log_root: run_weekly_cabin_fourth_like(dry_run=False, log_root=log_root),
            log_root=log_root / "05-cabin-fourth-like",
        )
        arcade_reason = _require_phase(
            master,
            "weekly_arcade",
            lambda *, log_root: run_weekly_arcade(dry_run=False, log_root=log_root),
            log_root=log_root / "06-arcade-visit",
        )
        lastnight_reason = _require_phase(
            master,
            "weekly_lastnight",
            lambda *, log_root: run_weekly_lastnight(dry_run=False, log_root=log_root),
            log_root=log_root / "07-lastnight",
        )
        reasons = f"首次：{first_reason}；第二次：{second_reason}；第三次：{third_reason}；第四次：{fourth_reason}；街机：{arcade_reason}；末日：{lastnight_reason}"
        if all(reason.startswith("skipped:") for reason in (first_reason, second_reason, third_reason, fourth_reason, arcade_reason, lastnight_reason)):
            return f"skipped:{reasons}"
        return reasons
    if phase_id == "daily_claims":
        _require_phase(
            master,
            "business_management_home",
            lambda *, log_root: ensure_home(timeout=120.0, log_root=log_root),
            log_root=log_root / "01-return-home",
        )
        reasons, failures = [], []
        needs_recovery = False
        for stage, operation, directory in (
            ("business_management", run_business_management, "02-claim-rewards"),
            ("restaurant_decor_recheck", run_restaurant_decor_recheck, "03-decor-recheck"),
            ("plaza_prayer", run_plaza_prayer, "04-plaza-prayer"),
            ("daily_intimacy", run_daily_intimacy, "05-intimacy"),
        ):
            if needs_recovery:
                try:
                    _require_phase(master, "prepare_home",
                                   lambda *, log_root: ensure_home(timeout=120.0, log_root=log_root),
                                   log_root=log_root / f"{directory}-recovery")
                except DailyRunError as exc:
                    failures.append(exc)
                    break
            try:
                reasons.append(_require_phase(
                    master, stage,
                    lambda *, log_root, operation=operation: operation(dry_run=False, log_root=log_root),
                    log_root=log_root / directory,
                ))
                needs_recovery = False
            except DailyRunError as exc:
                failures.append(exc)
                needs_recovery = True
        if failures:
            raise DailyRunError("；".join(map(str, failures)), repairable=all(error.repairable for error in failures))
        result = "；".join(reasons)
        if any(not reason.startswith("skipped:") for reason in reasons):
            return result.removeprefix("skipped:")
        return result
    reward_operations = {
        "task_rewards": ("task_rewards", run_task_rewards),
        "activity_rewards": ("activity_rewards", run_activity_rewards),
        "pass_rewards": ("pass_rewards", run_pass_rewards),
        "mail_rewards": ("mail_rewards", run_mail_rewards),
    }
    if phase_id in reward_operations:
        stage, operation = reward_operations[phase_id]
        return _require_phase(
            master,
            stage,
            lambda *, log_root: operation(dry_run=False, log_root=log_root),
            log_root=log_root,
        )
    raise DailyRunError(f"phase has no local runner: {phase_id}")


def _initialize_unavailable_phases(store: DailyStateStore) -> None:
    for stage in get_daily_plan(FAST_PRESET):
        if store.phase_status(stage.id) != "pending" or stage.current_runnable:
            continue
        if not stage.enabled:
            store.mark_skipped(stage.id)
        else:
            store.mark_unavailable(stage.id, stage.unavailable_reason)


def _preset_blockers(preset: str) -> tuple[str, ...]:
    return tuple(
        stage.id for stage in get_daily_plan(preset) if stage.enabled and not stage.implemented
    )


def run_daily(
    *,
    project_root: Path,
    force: bool,
    network_timeout: float,
    force_phase: str | None = None,
    preset: str | None = None,
) -> int:
    os.chdir(project_root)
    started = datetime.now()
    run_date = game_day_key(started)
    run_root = project_root / "logs" / "daily" / run_date / started.strftime("%H%M%S")
    state_path = project_root / "state" / "daily_automation.json"
    master = MasterLogger(run_root)
    master.event(
        "daily",
        "start",
        "每日自动任务已启动（每天 08:00 刷新）",
        force=force,
        force_phase=force_phase,
        preset=preset or "current-compatible",
        game_day=run_date,
    )

    if preset is not None:
        blockers = _preset_blockers(preset)
        if blockers:
            message = f"preset {preset} has unavailable stages: {', '.join(blockers)}"
            master.event("daily", "error", "完整预设仍有未实现阶段，未启动游戏", blockers=blockers)
            master.summary(result="blocked", reason=message, run_root=str(run_root))
            return 2

    try:
        store = DailyStateStore.load(
            state_path, game_day=run_date, phase_ids=DAILY_STAGE_IDS
        )
    except ValueError as exc:
        raise DailyRunError(str(exc)) from exc

    state = store.state
    legacy = state.get("legacy")
    if (
        not force
        and force_phase is None
        and isinstance(legacy, dict)
        and legacy.get("status") in {"started", "failed"}
        and (legacy.get("last_started_game_day") or legacy.get("last_started_date")) == run_date
    ):
        message = "legacy failed run has no phase checkpoints; use --force-phase or --force"
        master.event("daily", "error", "旧失败记录无法安全判断断点，未自动重复执行", technical_message=message)
        master.summary(result="blocked", reason=message, legacy=legacy)
        return 2

    _initialize_unavailable_phases(store)
    if force_phase is not None and force_phase not in CURRENT_PHASE_IDS:
        message = f"phase is not available in the current PC runner: {force_phase}"
        master.event("daily", "error", "指定阶段尚无可执行的 PC 实现", technical_message=message)
        master.summary(result="blocked", reason=message)
        return 2

    failures: dict[str, str] = {}
    claims = state["phases"]["daily_claims"]
    claims_error = str(claims.get("error") or "")
    intimacy_blocker = f'{MASTER_STAGE_NAMES["daily_intimacy"]}执行失败：{ReceiptBlocked.prefix}'
    if (not force and force_phase is None and claims["status"] == "failed"
            and claims.get("repairable") is False
            and any(error.startswith(intimacy_blocker) for error in claims_error.split("；"))):
        try:
            receipt_completed = has_completed_intimacy_receipt(run_date)
        except ReceiptBlocked:
            receipt_completed = False
        if not receipt_completed:
            # Keep the original record for the entire phase while its
            # intimacy receipt is unresolved, including any earlier errors.
            failures["daily_claims"] = claims_error
            master.event("daily_claims", "deferred", "保留原失败，等待原始谈心凭据核账",
                         technical_reason=claims_error)

    resumable_phases = store.phases_to_run(force_phase=force_phase)
    phases_to_run = (
        CURRENT_PHASE_IDS
        if force
        else tuple(
            phase_id
            for phase_id in CURRENT_PHASE_IDS
            if phase_id not in failures
            and (phase_id in resumable_phases or (force_phase is None and phase_id in RECHECK_PHASE_IDS))
        )
    )
    if not phases_to_run:
        message = "all current-compatible phases are already finished for this game day"
        master.event(
            "daily",
            "skipped",
            "当前可执行阶段在本刷新周期已经完成；每天 08:00 后会重新开始",
            technical_message=message,
            game_day=run_date,
        )
        master.summary(result="skipped", reason=message, state=store.state)
        return 0

    desktop_guard: DesktopActivityGuard | None = None
    active_phase: str | None = None
    completed_phases: list[str] = []
    try:
        if not wait_for_network(master, timeout=network_timeout):
            raise DailyRunError("network check timed out")
        desktop_guard = DesktopActivityGuard()
        desktop_guard.start()

        if force_phase is None and phases_to_run[0] != "start" and not find_game_window():
            _require_phase(
                master,
                "resume_game",
                lambda *, log_root: enter_game_logged(timeout=240.0, log_root=log_root),
                log_root=run_root / "00-resume-game",
            )

        # A pending conversation or draw can leave its screen open on resume.
        needs_recovery = (bool(failures) and phases_to_run[0] != "start") or (
            force_phase is None and phases_to_run[0] == "free_gacha"
            and store.state["phases"]["free_gacha"]["status"] == "failed"
        )
        for phase_id in phases_to_run:
            if needs_recovery:
                # Preserve the original failure and its screenshots. Only a
                # verified navigation back home permits the next independent task.
                _require_phase(master, "prepare_home",
                               lambda *, log_root: ensure_home(timeout=120.0, log_root=log_root),
                               log_root=_phase_log_root(run_root, phase_id) / "00-recover-after-failure")
            active_phase = phase_id
            store.mark_running(phase_id)
            try:
                reason = _execute_daily_phase(phase_id, master=master, run_root=run_root)
            except MaintenanceDeferred:
                raise
            except Exception as exc:
                store.mark_failed(phase_id, str(exc), repairable=getattr(exc, "repairable", True))
                failures[phase_id] = str(exc)
                stops_run = phase_id == "start" or force_phase is not None or isinstance(exc, AgeVerificationRequired)
                message = ("阶段失败已记录，当前运行停止并保留现场" if stops_run
                           else "阶段失败已记录，将恢复主页后继续后续独立阶段")
                master.event(phase_id, "error", message,
                             technical_reason=str(exc), traceback=traceback.format_exc())
                active_phase = None
                if stops_run:
                    raise
                needs_recovery = True
                continue
            if reason.startswith("skipped:"):
                store.mark_skipped(phase_id)
            else:
                store.mark_completed(phase_id)
            completed_phases.append(phase_id)
            active_phase = None
            needs_recovery = False

        if failures:
            master.event("daily", "error", "后续可恢复阶段已执行，仍有失败项待修复", failures=failures)
            master.summary(result="failed", reason="；".join(failures.values()), failures=failures,
                           reached_end=True,
                           started_at=started.isoformat(timespec="seconds"),
                           completed_at=datetime.now().isoformat(timespec="seconds"),
                           completed_phases=completed_phases, run_root=str(run_root), state=store.state)
            return 2

        master.event("daily", "success", "当前 PC 已具备的日常阶段已经完成")
        master.summary(
            result="completed",
            started_at=started.isoformat(timespec="seconds"),
            completed_at=datetime.now().isoformat(timespec="seconds"),
            run_root=str(run_root),
            completed_phases=completed_phases,
            state=store.state,
        )
        return 0
    except MaintenanceDeferred as exc:
        master.event("daily", "maintenance", str(exc), **exc.details)
        master.summary(
            result="maintenance_deferred",
            maintenance=exc.details,
            run_root=str(run_root),
            state=store.state,
        )
        return MAINTENANCE_EXIT_CODE
    except Exception as exc:  # noqa: BLE001 - fatal errors must be persisted.
        reason = str(exc)
        if active_phase is not None:
            store.mark_failed(active_phase, reason, repairable=getattr(exc, "repairable", True))
        master.event("daily", "error", f"任务停止，详细原因：{reason}", traceback=traceback.format_exc())
        master.summary(
            result="failed",
            launcher_update_required=isinstance(exc, LauncherUpdateRequired),
            age_verification_required=isinstance(exc, AgeVerificationRequired),
            reason=reason,
            failures=failures,
            completed_phases=completed_phases,
            started_at=started.isoformat(timespec="seconds"),
            completed_at=datetime.now().isoformat(timespec="seconds"),
            run_root=str(run_root),
            state=store.state,
        )
        return 2
    finally:
        if desktop_guard is not None:
            desktop_guard.stop()


def check_environment(*, project_root: Path, network_timeout: float) -> int:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    logger = MasterLogger(project_root / "logs" / "daily-check" / stamp)
    logger.event("check", "start", "开始检查运行环境")
    network_ok = wait_for_network(logger, timeout=network_timeout)
    starter = Path(r"C:\ProgramData\Neowiz\Browndust2Starter\Browndust2Starter.exe")
    starter_ok = starter.exists()
    logger.event(
        "check",
        "success" if starter_ok else "error",
        "已找到游戏启动器" if starter_ok else "没有找到游戏启动器",
        path=str(starter),
    )
    result = network_ok and starter_ok
    logger.summary(result="passed" if result else "failed", network=network_ok, starter=starter_ok)
    print(f"environment_ok={result}")
    print(f"log_root={logger.root}")
    return 0 if result else 2


def main() -> None:
    parser = argparse.ArgumentParser(description="Run BrownDust II daily automation once per day.")
    force_group = parser.add_mutually_exclusive_group()
    force_group.add_argument("--force", action="store_true", help="rerun all currently available phases")
    force_group.add_argument(
        "--force-phase",
        choices=DAILY_STAGE_IDS,
        help="rerun only one currently available phase",
    )
    parser.add_argument(
        "--preset",
        choices=DAILY_PRESETS,
        help="require a complete target preset; omitted uses current PC capabilities",
    )
    parser.add_argument(
        "--show-plan",
        action="store_true",
        help="print the plan without running the game",
    )
    parser.add_argument("--check", action="store_true", help="check prerequisites without claiming today")
    parser.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--network-timeout",
        type=float,
        default=0.0,
        help="Google connectivity wait in seconds, up to 600 (0 uses 600)",
    )
    parser.add_argument("--project-root", type=Path, default=PROJECT_ROOT)
    args = parser.parse_args()
    project_root = args.project_root.resolve()

    if args.show_plan:
        print(json.dumps(daily_plan_report(args.preset), ensure_ascii=False, indent=2))
        raise SystemExit(0)

    if args.check:
        raise SystemExit(
            check_environment(project_root=project_root, network_timeout=args.network_timeout)
        )

    try:
        with SingleInstance():
            result = run_daily(
                project_root=project_root,
                force=args.force,
                network_timeout=args.network_timeout,
                force_phase=args.force_phase,
                preset=args.preset,
            )
    except DailyRunError as exc:
        print(f"[每日任务失败] 无法继续运行：{exc}", file=sys.stderr, flush=True)
        raise SystemExit(2) from exc
    raise SystemExit(result)


if __name__ == "__main__":
    main()
