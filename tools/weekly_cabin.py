"""Four separately recorded free cabin likes per UTC+8 game week."""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

from chapter_collection import _crop_text, _entries, _one
from free_gacha import RunLogger
from game_text_recognition import _ocr_engine
from open_game import find_game_window
from reward_flow import (click_ratio_logged, navigate_from_home, prepare_actionable_home,
                         wait_for_recognition, wait_for_returned_home)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
STATE_ROOT = PROJECT_ROOT / "state" / "weekly_cabin"
SECOND_STATE_ROOT = PROJECT_ROOT / "state" / "weekly_cabin_second"
THIRD_STATE_ROOT = PROJECT_ROOT / "state" / "weekly_cabin_third"
FOURTH_STATE_ROOT = PROJECT_ROOT / "state" / "weekly_cabin_fourth"
GAME_TIMEZONE = timezone(timedelta(hours=8))
LIKE_BOX = (2077, 112, 2130, 162)
LIKE_COUNT_BOX = (2030, 165, 2170, 215)
LIKE_COUNT_PATTERN = r"0|[1-9]\d{0,8}"


def game_week_key(now: datetime | None = None) -> str:
    """Monday 08:00 in UTC+8; naive test values represent the same game zone."""
    local = now or datetime.now(GAME_TIMEZONE)
    local = local.replace(tzinfo=GAME_TIMEZONE) if local.tzinfo is None else local.astimezone(GAME_TIMEZONE)
    day = (local - timedelta(hours=8)).date()
    return (day - timedelta(days=day.weekday())).isoformat()


def _write_record(path: Path, record: dict[str, Any], *, reserve: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    target = path if reserve else path.with_suffix(".tmp")
    # Exclusive creation claims this week before input. Even a partial write
    # blocks subsequent attempts rather than allowing a second like.
    with target.open("x" if reserve else "w", encoding="utf-8") as stream:
        json.dump(record, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    if not reserve:
        target.replace(path)


def recognize_cabin_page(image: Image.Image, *, navigation_only=False) -> tuple[str, dict[str, Any]]:
    """Only the observed PC layout; own/popular/loading pages cannot send likes."""
    if image.size != (2304, 1296):
        return "unknown", {"error": "unverified client size"}
    try:
        rows = _entries(image, engine=_ocr_engine())
        entries = [(x, y, text) for x, y, text, score in rows if score >= .95]
    except Exception as exc:
        return "unknown", {"error": repr(exc)}

    def find(pattern: str, region: tuple[int, int, int, int]):
        left, top, right, bottom = region
        matches = [(x, y, text) for x, y, text in entries
                   if left <= x <= right and top <= y <= bottom and re.fullmatch(pattern, text)]
        return matches[0] if len(matches) == 1 else None

    details: dict[str, Any] = {"texts": entries}
    if any(850 <= x <= 1450 and 650 <= y <= 830
           and re.fullmatch(r"载入中[.…。]*\d{1,3}%", text) for x, y, text in entries):
        return "unknown", {**details, "network_loading": True}
    own = find("我的小屋", (330, 25, 500, 90))
    edit = find("编辑房间", (1850, 1160, 2150, 1240))
    frame = np.asarray(image.convert("RGB"))
    # A navigation identity must also have an unobstructed back arrow.
    if navigation_only and float(np.mean(np.min(frame[49:73, 203:216], axis=2) > 210)) < .20:
        return "unknown", {**details, "error": "back control obscured"}
    if own and edit and frame[1180:1220, 1950:2050].mean() > 150:
        return "own_cabin", details
    title = find("参观", (330, 25, 420, 90))
    again = find("再次探查", (1850, 1160, 2150, 1240))
    random = find("随机", (285, 240, 360, 290))
    if not (title and again and random):
        return "unknown", details
    if frame[1180:1220, 1950:2050].mean() <= 150:
        return "unknown", {**details, "error": "dimmed cabin controls"}
    selected = float(np.mean(np.min(frame[253:278, 294:345], axis=2) > 210))
    details["random_highlight"] = selected
    if selected < 0.10:
        # A known visit page only permits switching the category, never liking.
        return "visit_other", details
    if navigation_only:
        return "visit_random", details
    identity = find(r"[^\s]{1,32}", (1000, 1175, 1310, 1220))
    left, top, right, bottom = LIKE_COUNT_BOX
    count_rows = [row for row in rows if left <= row[0] <= right and top <= row[1] <= bottom]
    counter = _one(count_rows, LIKE_COUNT_PATTERN, LIKE_COUNT_BOX)
    details["like_count_texts"] = [(text, score) for _, _, text, score in count_rows]
    if not counter and len(count_rows) <= 1:
        details["like_count_crop_reread"] = True
        try:
            counter = _crop_text(image, LIKE_COUNT_BOX, LIKE_COUNT_PATTERN)
        except Exception as exc:
            details["like_count_crop_error"] = repr(exc)
    if not (identity and counter):
        return "unknown", {**details, "error": "unverified cabin identity or like count",
                           "identity_missing": identity is None, "count_verified": counter is not None}
    details.update(identity=identity[2], count=int(counter.group()))
    icon = np.asarray(image.convert("RGB").crop(LIKE_BOX)).astype(int)
    with Image.open(Path(__file__).parent / "assets" / "cabin-like.png") as template:
        expected = np.min(np.asarray(template.convert("RGB")), axis=2) > 210
    white = np.min(icon, axis=2) > 210
    blue = ((icon[:, :, 2] > 170) & (icon[:, :, 1] > 90)
            & (icon[:, :, 2] - icon[:, :, 0] > 70))
    def overlap(mask):
        return float(np.sum(mask & expected) / max(1, np.sum(mask | expected)))
    details.update(white_match=overlap(white), blue_match=overlap(blue))
    if details["white_match"] >= 0.90 and details["blue_match"] < 0.10:
        return "like_ready", details
    if details["blue_match"] >= 0.90 and details["white_match"] < 0.10:
        return "like_done", details
    return "unknown", details


def recognize_cabin_navigation(image):
    """Page/back identity only; never grant permission to like a cabin."""
    return recognize_cabin_page(image, navigation_only=True)


def cabin_entry_point(image):
    """Pair the current complete cabin label with its actual house control."""
    box = (130, 210, 275, 260)
    crop = image.crop(box)
    labels = [(x + box[0], y + box[1]) for x, y, text, score in _entries(crop)
              if text == "我的小屋" and score >= .90]
    if len(labels) != 1:
        raise RuntimeError("小屋入口文字缺失或歧义；未输入")
    x, y = labels[0]
    left, top = round(x - 65), round(y - 110)
    region = np.asarray(image.convert("RGB").crop((left, top, round(x + 65), round(y - 20))))
    with Image.open(Path(__file__).parent / "assets/cabin-home-icon.png") as source:
        template = np.min(np.asarray(source.convert("RGB")), axis=2) > 210
    # Bright artwork shows through the translucent button. Isolate the white
    # strokes again, keeping competing locations from both masks for rejection.
    white = np.min(region, axis=2)
    scores = np.maximum.reduce([
        cv2.matchTemplate((white > cutoff).astype("uint8"), template.astype("uint8"), cv2.TM_CCOEFF_NORMED)
        for cutoff in (210, 230)
    ])
    _, score, _, (dx, dy) = cv2.minMaxLoc(scores)
    rows, columns = np.where(scores >= .90)
    if score < .90 or any(abs(px - dx) > 15 or abs(py - dy) > 15 for px, py in zip(columns, rows)):
        raise RuntimeError("小屋房形图标缺失或歧义；未输入")
    return (left + dx + template.shape[1] // 2, top + dy + template.shape[0] // 2)


def return_from_cabin(hwnd, image, *, logger):
    state, details = recognize_cabin_navigation(image)
    if state not in {"own_cabin", "visit_other", "visit_random"}:
        return False, "小屋返回控件未确认；未输入"
    logger.event(action="cabin_navigation_recovery", state=state, details=details)
    click_ratio_logged(hwnd, image, (208 / 2304, 60 / 1296), key="cabin_return_home", logger=logger)
    ok, _, _ = wait_for_returned_home(hwnd, logger=logger, label="cabin-recovery-home", timeout=45)
    return ok, "returned to real_home" if ok else "小屋返回主页未确认；停止输入"


def next_readable_cabin(hwnd, image, details, *, logger):
    """Browse at most two next cabins when only the owner text is unreadable."""
    for attempt in range(2):
        if not (details.get("identity_missing") and details.get("count_verified")):
            break
        state, navigation = recognize_cabin_navigation(image)
        if state != "visit_random":
            break
        # The fixed PC next arrow is navigation, independent of the like icon.
        box = (1420, 1160, 1505, 1240)
        with Image.open(Path(__file__).parent / "assets/cabin-next.png") as source:
            expected = np.min(np.asarray(source.convert("RGB")), axis=2) > 210
        actual = np.min(np.asarray(image.convert("RGB").crop(box)), axis=2) > 210
        overlap = float(np.sum(actual & expected) / max(1, np.sum(actual | expected)))
        logger.event(action="cabin_next_control", attempt=attempt + 1, overlap=overlap,
                     navigation=navigation)
        if overlap < .90:
            break
        click_ratio_logged(hwnd, image, (1464 / 2304, 1200 / 1296),
                           key="cabin_next_unreadable_owner", logger=logger)
        def readable(frame):
            current, evidence = recognize_cabin_page(frame)
            return current in {"like_ready", "like_done"}, {**evidence, "state": current}
        ok, image, details = wait_for_recognition(hwnd, logger=logger, recognize=readable,
                                                 label=f"next-cabin-{attempt + 1}", timeout=30)
        if ok:
            return True, image, details
    return False, image, details


def run_weekly_cabin(*, dry_run: bool, log_root: Path,
                     state_root: Path | None = None,
                     excluded_identity: str | None = None,
                     excluded_identities: tuple[str, ...] = (),
                     expected_week: str | None = None) -> tuple[bool, str]:
    logger = RunLogger(log_root, annotate_clicks=True)
    week = game_week_key()
    state_path = (state_root if state_root is not None else STATE_ROOT) / f"{week}.json"
    logger.event(action="start", flow="weekly_cabin", week=week, dry_run=dry_run)

    def stop(reason: str) -> tuple[bool, str]:
        logger.failure(reason)
        return False, reason

    if expected_week is not None and week != expected_week:
        return stop("进入追加点赞时跨越游戏周，未输入")
    if state_path.exists():
        try:
            record = json.loads(state_path.read_text(encoding="utf-8"))
            if (record.get("version") != 1 or record.get("week") != week
                    or record.get("status") not in {"completed", "action_pending"}):
                raise ValueError("invalid weekly cabin record")
            if excluded_identity is not None and (
                record.get("excluded_identity") != excluded_identity
                or record.get("identity") == excluded_identity
            ):
                raise ValueError("second like record does not match the first cabin")
            if excluded_identities and (
                record.get("excluded_identities") != list(excluded_identities)
                or record.get("identity") in excluded_identities
                or (record.get("status") == "completed" and type(record.get("after_count")) is not int)
            ):
                raise ValueError("additional like record does not match the prior cabins")
            if record["status"] == "completed" and (
                not isinstance(record.get("identity"), str) or not record["identity"]
                or type(record.get("before_count")) is not int
                or record["before_count"] < 0
                or record.get("after_count") != record["before_count"] + 1
            ):
                raise ValueError("completed record lacks the verified like change")
        except (OSError, ValueError, AttributeError) as exc:
            return stop(f"周常小屋记录异常，禁止输入：{exc}")
        if record["status"] == "completed":
            reason = f"skipped:小屋一次点赞在游戏周 {week} 已验证完成"
            logger.event(action="stop", result="success", reason=reason)
            return True, reason
        return stop("本游戏周小屋点赞输入未决，禁止自动重放；需核对原始证据")

    hwnd = find_game_window()
    if not hwnd:
        return stop("game window not found")

    def wait_page(expected: set[str], label: str, *, identity=None, count=None):
        def recognize(candidate: Image.Image):
            state, details = recognize_cabin_page(candidate)
            matches = (state in expected and (identity is None or details.get("identity") == identity)
                       and (count is None or details.get("count") == count))
            return matches, {**details, "state": state}
        return wait_for_recognition(hwnd, logger=logger, recognize=recognize,
                                    label=label, timeout=30.0)

    ok, image, reason = prepare_actionable_home(hwnd, logger=logger, dry_run=dry_run)
    if not ok:
        return stop(reason)
    if image.size != (2304, 1296):
        return stop("unverified client size; no cabin input")
    def own_cabin(frame):
        state, details = recognize_cabin_page(frame)
        return state == "own_cabin", {**details, "state": state}

    def click_entry(hwnd, frame, _point, **kwargs):
        point = cabin_entry_point(frame)
        logger.event(action="cabin_entry_control", point=point)
        click_ratio_logged(hwnd, frame, (point[0] / frame.width, point[1] / frame.height), **kwargs)

    try:
        ok, image, _details = navigate_from_home(
            hwnd, image, None, key="weekly_cabin_entry",
            logger=logger, dry_run=dry_run, recognize=own_cabin, label="own-cabin",
            click=click_entry, wait=wait_for_recognition)
    except RuntimeError as exc:
        return stop(str(exc))
    if dry_run:
        return True, "dry-run planned cabin entry; no like or weekly record written"
    if not ok:
        return stop("未确认自家小屋，不进入参观")
    click_ratio_logged(hwnd, image, (209 / 2304, 299 / 1296), key="cabin_visit", logger=logger)
    ok, image, details = wait_page({"visit_other", "like_ready", "like_done"}, "cabin-visit")
    if not ok:
        return stop("参观页未知，不点赞")
    if details["state"] == "visit_other":
        click_ratio_logged(hwnd, image, (323 / 2304, 265 / 1296), key="cabin_random", logger=logger)
        ok, image, details = wait_page({"like_ready", "like_done"}, "random-cabin")
        if not ok:
            ok, image, details = next_readable_cabin(hwnd, image, details, logger=logger)
            if not ok:
                return stop("未确认随机小屋、身份与点赞状态")
    liked = details["state"] == "like_ready"
    identity, before = details["identity"], details["count"]
    if liked and identity == excluded_identity:
        return stop("随机到本周首次已点赞小屋但按钮为白色，状态冲突；不追加点赞")
    if liked and identity in excluded_identities:
        return stop("随机到本周此前已点赞小屋但按钮为白色，状态冲突；不追加点赞")
    if liked:
        if game_week_key() != week:
            return stop("跨越游戏周刷新边界，未点赞")
        record = {"version": 1, "week": week, "status": "action_pending",
                  "identity": identity, "before_count": before, "log_root": str(log_root),
                  "reserved_at": datetime.now(GAME_TIMEZONE).isoformat()}
        if excluded_identity is not None:
            record["excluded_identity"] = excluded_identity
        if excluded_identities:
            record["excluded_identities"] = list(excluded_identities)
        try:
            _write_record(state_path, record, reserve=True)
        except OSError as exc:
            return stop(f"无法独占持久化本周点赞意图，未输入：{exc}")
        if game_week_key() != week:
            return stop("持久化意图后跨越游戏周，未点赞")
        click_ratio_logged(hwnd, image, (2101 / 2304, 139 / 1296), key="one_free_cabin_like", logger=logger)
    # Never retry/toggle a like, even when the click appears lost.
    for sample in range(2):
        if sample:
            time.sleep(2.0)
        ok, image, details = wait_page({"like_done"}, f"cabin-liked-{sample + 1}",
                                       identity=identity, count=before + 1 if liked else before)
        if not ok:
            return stop("点赞后未确认同一小屋蓝色按钮与精确计数；禁止重试")
    click_ratio_logged(hwnd, image, (208 / 2304, 60 / 1296), key="cabin_return_home", logger=logger)
    ok, _image, _details = wait_for_returned_home(hwnd, logger=logger, label="cabin-home", timeout=45.0)
    if not ok:
        return stop("小屋点赞后未确认返回主页")
    if liked:
        record.update(status="completed", after_count=before + 1,
                      completed_at=datetime.now(GAME_TIMEZONE).isoformat())
        try:
            _write_record(state_path, record, reserve=False)
        except OSError as exc:
            return stop(f"点赞已验证但周完成记录写入失败，禁止重放：{exc}")
        reason = "小屋单次免费点赞、同身份计数 +1 两帧与主页均已确认"
    else:
        reason = "skipped:随机小屋已为蓝色点赞，未输入；不推断本周任务完成"
    logger.event(action="stop", result="success", reason=reason, week=week)
    return True, reason


def run_weekly_cabin_second_like(*, dry_run: bool, log_root: Path) -> tuple[bool, str]:
    """Add one distinct cabin only after the first like is verified this week."""
    logger = RunLogger(log_root, annotate_clicks=True)
    week = game_week_key()
    first_path = STATE_ROOT / f"{week}.json"
    try:
        first = json.loads(first_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if (SECOND_STATE_ROOT / f"{week}.json").exists():
            reason = "第二次点赞已有记录但首次记录丢失，禁止输入"
            logger.failure(reason)
            return False, reason
        reason = "skipped:本游戏周首次点赞尚无完成记录，未追加第二次"
        logger.event(action="stop", result="success", reason=reason, week=week)
        return True, reason
    except (OSError, ValueError) as exc:
        reason = f"首次小屋周记录不可读，禁止追加点赞：{exc}"
        logger.failure(reason)
        return False, reason
    if (not isinstance(first, dict) or first.get("version") != 1
            or first.get("week") != week or first.get("status") != "completed"
            or not isinstance(first.get("identity"), str) or not first["identity"]
            or type(first.get("before_count")) is not int or first["before_count"] < 0
            or type(first.get("after_count")) is not int
            or first["after_count"] != first["before_count"] + 1):
        reason = "首次小屋点赞未决或完成证据异常，禁止追加第二次"
        logger.failure(reason)
        return False, reason
    if game_week_key() != week:
        reason = "读取首次记录时跨越游戏周，未追加第二次"
        logger.failure(reason)
        return False, reason
    ok, reason = run_weekly_cabin(
        dry_run=dry_run, log_root=log_root / "second-like",
        state_root=SECOND_STATE_ROOT, excluded_identity=first["identity"], expected_week=week,
    )
    logger.event(action="stop", result="success" if ok else "failed", reason=reason, week=week)
    return ok, reason


def run_weekly_cabin_third_like(*, dry_run: bool, log_root: Path) -> tuple[bool, str]:
    """One third, distinct cabin, bound to both verified likes this game week."""
    logger = RunLogger(log_root, annotate_clicks=True)
    week = game_week_key()
    prior_paths = [STATE_ROOT / f"{week}.json", SECOND_STATE_ROOT / f"{week}.json"]
    third_path = THIRD_STATE_ROOT / f"{week}.json"
    identities: list[str] = []
    for index, path in enumerate(prior_paths):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            if third_path.exists() or any(p.exists() for p in prior_paths[index + 1:]):
                reason = "追加点赞已有记录但前置周记录丢失，禁止第三次输入"
                logger.failure(reason)
                return False, reason
            reason = "skipped:本游戏周前两次点赞尚无完整记录，未追加第三次"
            logger.event(action="stop", result="success", reason=reason, week=week)
            return True, reason
        except (OSError, ValueError) as exc:
            reason = f"前置小屋周记录不可读，禁止第三次点赞：{exc}"
            logger.failure(reason)
            return False, reason
        if (not isinstance(record, dict) or record.get("version") != 1
                or record.get("week") != week or record.get("status") != "completed"
                or not isinstance(record.get("identity"), str) or not record["identity"]
                or type(record.get("before_count")) is not int or record["before_count"] < 0
                or type(record.get("after_count")) is not int
                or record["after_count"] != record["before_count"] + 1
                or record["identity"] in identities
                or (index == 1 and record.get("excluded_identity") != identities[0])):
            reason = "前两次点赞未决、证据异常或身份绑定冲突，禁止第三次点赞"
            logger.failure(reason)
            return False, reason
        identities.append(record["identity"])
    if game_week_key() != week:
        reason = "读取前置记录时跨越游戏周，未追加第三次"
        logger.failure(reason)
        return False, reason
    ok, reason = run_weekly_cabin(
        dry_run=dry_run, log_root=log_root / "third-like", state_root=THIRD_STATE_ROOT,
        excluded_identities=tuple(identities), expected_week=week,
    )
    logger.event(action="stop", result="success" if ok else "failed", reason=reason, week=week)
    return ok, reason


def run_weekly_cabin_fourth_like(*, dry_run: bool, log_root: Path) -> tuple[bool, str]:
    """One fourth, distinct cabin, bound to all three verified likes this week."""
    logger = RunLogger(log_root, annotate_clicks=True)
    week = game_week_key()
    prior_paths = [STATE_ROOT / f"{week}.json", SECOND_STATE_ROOT / f"{week}.json",
                   THIRD_STATE_ROOT / f"{week}.json"]
    fourth_path = FOURTH_STATE_ROOT / f"{week}.json"
    identities: list[str] = []
    for index, path in enumerate(prior_paths):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            if fourth_path.exists() or any(p.exists() for p in prior_paths[index + 1:]):
                reason = "追加点赞已有记录但前置周记录丢失，禁止第四次输入"
                logger.failure(reason)
                return False, reason
            reason = "skipped:本游戏周前三次点赞尚无完整记录，未追加第四次"
            logger.event(action="stop", result="success", reason=reason, week=week)
            return True, reason
        except (OSError, ValueError) as exc:
            reason = f"前置小屋周记录不可读，禁止第四次点赞：{exc}"
            logger.failure(reason)
            return False, reason
        if (not isinstance(record, dict) or record.get("version") != 1
                or record.get("week") != week or record.get("status") != "completed"
                or not isinstance(record.get("identity"), str) or not record["identity"]
                or type(record.get("before_count")) is not int or record["before_count"] < 0
                or type(record.get("after_count")) is not int
                or record["after_count"] != record["before_count"] + 1
                or record["identity"] in identities
                or (index == 1 and record.get("excluded_identity") != identities[0])
                or (index == 2 and record.get("excluded_identities") != identities)):
            reason = "前三次点赞未决、证据异常或身份绑定冲突，禁止第四次点赞"
            logger.failure(reason)
            return False, reason
        identities.append(record["identity"])
    if game_week_key() != week:
        reason = "读取前置记录时跨越游戏周，未追加第四次"
        logger.failure(reason)
        return False, reason
    ok, reason = run_weekly_cabin(
        dry_run=dry_run, log_root=log_root / "fourth-like", state_root=FOURTH_STATE_ROOT,
        excluded_identities=tuple(identities), expected_week=week,
    )
    logger.event(action="stop", result="success" if ok else "failed", reason=reason, week=week)
    return ok, reason
