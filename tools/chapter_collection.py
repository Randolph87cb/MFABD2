"""One absorb in the demonstrated normal, safe Lugo town; never cross maps.

The talent card itself casts the skill. Empty shortcut slots are only used to
open that page; no shortcut configuration, upgrades or resource purchases occur.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from free_gacha import RunLogger, classify_state, safe_capture_client
from game_text_recognition import _ocr_engine, recognize_home_labels
from open_game import find_game_window
from reward_flow import click_ratio_logged, prepare_actionable_home, wait_for_recognition


ROOT = Path(__file__).resolve().parents[1]
STATE_ROOT = ROOT / "state/chapter_collection"
ASSETS = Path(__file__).parent / "assets"
GAME_ZONE = timezone(timedelta(hours=8))


def game_day_key(now=None):
    local = now or datetime.now(GAME_ZONE)
    local = local.replace(tzinfo=GAME_ZONE) if local.tzinfo is None else local.astimezone(GAME_ZONE)
    return (local - timedelta(hours=8)).date().isoformat()


def _write_record(path, record, *, reserve=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    target = path if reserve else path.with_suffix(".tmp")
    with target.open("x" if reserve else "w", encoding="utf-8") as stream:
        json.dump(record, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    if not reserve:
        target.replace(path)


def _entries(image, *, engine=None):
    if engine is None:
        engine = _ocr_engine()
    result = engine(np.asarray(image.convert("RGB")))
    boxes = result.boxes if result.boxes is not None else ()
    texts = result.txts if result.txts is not None else ()
    scores = result.scores if result.scores is not None else ()
    if not len(boxes) == len(texts) == len(scores):
        raise ValueError("incomplete OCR")
    return [(float(np.mean(box[:, 0])), float(np.mean(box[:, 1])),
             "".join(str(text).split()), float(score))
            for box, text, score in zip(boxes, texts, scores)]


def _one(entries, pattern, box, *, min_score=.95):
    left, top, right, bottom = box
    matches = [(text, score) for x, y, text, score in entries
               if left <= x <= right and top <= y <= bottom]
    if len(matches) != 1 or not matches[0][1] >= min_score:
        return None
    return re.fullmatch(pattern, matches[0][0])


def _crop_text(image, box, pattern, *, min_score=.95):
    crop = image.crop(box)
    entries = _entries(crop.resize((crop.width * 3, crop.height * 3)))
    return _one(entries, pattern, (0, 0, crop.width * 3, crop.height * 3), min_score=min_score)


def _difference(image, name, box, *, shift=False):
    with Image.open(ASSETS / (name + ".png")) as source:
        template = np.asarray(source.convert("RGB"), dtype=float)
    left, top, right, bottom = box
    # Chapter-entry captures include the same town shifted left 23px / down
    # 26px. Keep the search local and the template-error threshold unchanged.
    horizontal_offsets = range(-27, 28, 3) if shift else (0,)
    offsets = range(-60, 61, 3) if shift else (0,)
    return min(float(np.abs(np.asarray(image.crop((left + dx, top + dy, right + dx, bottom + dy)),
                                       dtype=float) - template).mean())
               for dx in horizontal_offsets for dy in offsets)


def _ground_portal_point(image):
    """Track the demonstrated ground control locally at native pixel precision.

    Camera settling moves the template by individual pixels. Keep the original
    colour error bound and return the matched control's point, not its old one.
    The caller separately verifies town identity and an unobstructed field.
    """
    left, top = 955 - 27, 610 - 60
    region = np.asarray(image.convert("RGB").crop((left, top, 1035 + 27, 690 + 60)))
    with Image.open(ASSETS / "chapter-ground-portal.png") as source:
        template = np.asarray(source.convert("RGB"))
    errors = cv2.matchTemplate(region, template, cv2.TM_SQDIFF)
    _, _, (x, y), _ = cv2.minMaxLoc(errors)
    height, width = template.shape[:2]
    error = float(np.abs(region[y:y + height, x:x + width].astype(float) - template).mean())
    return (left + x + 55, top + y + 60) if error < 10 else None


def _lugo_town_map_layout(image, entries):
    return (_one(entries, "安全卢戈镇", (280, 30, 490, 90))
            and _one(entries, "普通", (580, 30, 655, 90))
            and _one(entries, "世界地图", (1900, 1170, 2130, 1240))
            and _one(entries, "此地区没有正在进行的探索。", (1100, 90, 1430, 150))
            and _difference(image, "chapter-town-map", (590, 720, 790, 860)) < 8)


def recognize_chapter_page(image):
    """Only observed 2304x1296 PC layouts; unknowns never become safe skips."""
    if image.size != (2304, 1296):
        return "unknown", {"error": "unverified client size"}
    try:
        entries = _entries(image)
        details = {"texts": entries}
        if any(re.search(r"购买|充值|补充|不足|确认|取消|自动移动|是否|无法使用", text)
               for _, _, text, score in entries if score >= .55):
            return "unknown", {**details, "error": "unsafe or obstructing page"}
        one = lambda pattern, box: _one(entries, pattern, box)
        if one("游戏卡珍藏集", (285, 30, 505, 90)):
            # The current chapter has a play icon / 游戏中 overlay on its art.
            # Match that observed variant without relaxing the card identity.
            # Reopening the collection can retain its scroll position. Only
            # accept the two recorded layouts, with heading and art shifted
            # together, and carry their verified click point to both callers.
            for dy in (0, -118):
                heading = [(x, y) for x, y, text, score in entries
                           if 185 <= x <= 410 and 480 + dy <= y <= 545 + dy
                           and score >= .90 and re.fullmatch("剧情游戏卡20/20", text)]
                if (len(heading) == 1
                        and min(_difference(image, name, (230, 610 + dy, 410, 725 + dy))
                                for name in ("chapter-card-one", "chapter-card-one-playing")) < 8):
                    return "chapter_card", {**details, "chapter_one_point": (320, 670 + dy)}
            return "collection", details
        if _lugo_town_map_layout(image, entries):
            # Reject the nonfunctional magic-circle submenu and any other map overlay.
            if any(text in {"战斗区", "魔法阵"} for _, _, text, score in entries if score >= .55):
                return "unknown", {**details, "error": "map submenu open"}
            # A fresh absorb can show six days; accept its countdown through
            # the intervening days as well as the existing hourly format.
            value = one(r"([0-3])/3|还剩([1-6])天", (275, 1185, 375, 1230))
            if not one(r"[0-3]/3", (385, 1185, 460, 1230)):
                return "unknown", {**details, "error": "map collection counter missing"}
            if not value:
                # Below one day the observed PC countdown wraps across two
                # lines. Require both complete, confident lines in this field.
                counter = [e for e in entries if 275 <= e[0] <= 375 and 1185 <= e[1] <= 1230]
                hours = one(r"还剩([0-9]|1[0-9]|2[0-3])小", (275, 1185, 375, 1200))
                minutes = one(r"时([0-9]|[1-5][0-9])分钟", (275, 1201, 375, 1230))
                if len(counter) == 2 and hours and minutes:
                    h, m = int(hours.group(1)), int(minutes.group(1))
                    if h * 60 + m > 0:
                        return "map_cooldown", {**details, "days": None, "hours": h, "minutes": m}
                return "unknown", {**details, "error": "map collection counter missing"}
            if value.group(2):
                return "map_cooldown", {**details, "days": int(value.group(2))}
            if value.group(1) == "0":
                return "map_ready", details
            return "unknown", {**details, "error": "unverified partial collection"}
        if (one("移动魔法阵", (300, 30, 510, 90))
                and one("安全卢戈镇", (1040, 1150, 1260, 1220))):
            return "portal", details
        if one("天赋技能", (150, 805, 260, 875)):
            # PC OCR joins the three adjacent counts into one line. Require all
            # three in their exact order, rather than guessing a split digit.
            count = one(r"每日使用([0-7])/7每日使用([0-7])/7每日使用([0-7])/7",
                        (900, 1050, 1040, 1100))
            cost = _crop_text(image, (810, 1134, 845, 1160), "10")
            balance = one(r"[1-9]\d{0,2}(?:,\d{3})+|0|[1-9]\d{0,2}", (1980, 40, 2170, 95))
            # These are the same portrait during fade-in and after settling,
            # not usable/used states: a settled 0/7 frame exactly matches the
            # old post-cast portrait. Use them only to verify card identity.
            portrait = min(_difference(image, name, (790, 980, 860, 1040))
                           for name in ("chapter-absorb-portrait", "chapter-absorb-portrait-used")) < 8
            if (count and cost and balance
                    and one("吸收", (780, 1095, 870, 1132))
                    and one("传说", (780, 1170, 870, 1220))
                    and portrait):
                return "talent", {**details, "used": int(count.group(1)),
                                  "other_used": tuple(map(int, count.groups()[1:])),
                                  "balance": int(balance.group().replace(",", "")), "cost": 10}
            return "unknown", {**details, "error": "unverified absorb identity, count or cost"}
        if (one("再次挑战主线任务", (1880, 175, 2100, 220))
                and _crop_text(image, (1880, 258, 2140, 305), "立刻前往探索告示板")):
            circle = _difference(image, "chapter-circle-scene", (500, 300, 900, 460), shift=True)
            board = _difference(image, "chapter-board-scene", (450, 450, 650, 600), shift=True)
            if min(circle, board) < 10:
                scene = "circle" if circle < board else "board"
                # Only the cross is opaque RGB(128,128,128); the slot's
                # transparent background changes with the town camera.
                # Require the complete cross silhouette, not that background
                # or a small configured skill glyph. A gray-filled crop must
                # not pass merely because it contains both gray strokes.
                with Image.open(ASSETS / "chapter-empty-slot-before.png") as source:
                    cross = np.all(np.asarray(source.convert("RGB")) == 128, axis=2)
                slot = np.asarray(image.crop((1800, 1030, 1870, 1090)), dtype=float)
                gray = np.max(np.abs(slot - 128), axis=2) <= 2
                empty = float(np.mean(gray[cross])) >= .98 and float(np.mean(gray[~cross])) < .05
                hand = _difference(image, "chapter-portal-hand", (1660, 1030, 1725, 1090)) < 10
                # Nearby companions can replace the F hand with a quest icon.
                # Only this observed, unobstructed ground-circle crop permits
                # the demonstrated direct-circle input at its matched position.
                # Exclude the lower/right edge where roaming companions pass.
                portal_point = _ground_portal_point(image) if scene == "circle" else None
                ground_portal = portal_point is not None
                return "field", {**details, "scene": scene, "empty_slot": empty,
                                 "portal_hand": hand, "ground_portal": ground_portal,
                                 "portal_point": portal_point}
        return "unknown", details
    except Exception as exc:
        return "unknown", {"error": repr(exc)}


def _same_field(source, details):
    return (details.get("state") == "field" and not details.get("network_loading")
            and source.get("scene") in {"circle", "board"}
            and details.get("scene") == source["scene"]
            and details.get("empty_slot") == source.get("empty_slot"))


def _same_map_source(original, source, fresh, details):
    """A town scene alone does not prove the mini-map is still visible."""
    if not _same_field(source, details) or not _one(details.get("texts", ()), "M", (225, 275, 270, 315)):
        return False
    box = (193, 160, 295, 243)
    return bool(np.abs(np.asarray(original.crop(box), dtype=float)
                       - np.asarray(fresh.crop(box), dtype=float)).mean() < 8)


def open_lugo_map(hwnd, image, source, *, logger, key, label, recognize, fields, click, wait):
    """Retry only a lost mini-map tap. A late map is already the first read."""
    stayed_in_field = True

    def observe(candidate):
        nonlocal stayed_in_field
        found, details = recognize(candidate)
        # Loading, unknowns or another page break evidence of a lost tap,
        # even if the last poll before timeout shows the town again.
        if not found and not _same_field(source, details):
            stayed_in_field = False
        return found, details

    click(image, (247, 201), key)
    ok, frame, first = wait(hwnd, logger=logger, label=label + "-1", recognize=observe, timeout=30)
    if not ok and stayed_in_field and _same_field(source, first):
        frame = safe_capture_client(hwnd, logger=logger)
        ok, first = recognize(frame)
        retry = not ok and _same_map_source(image, source, frame, first)
        screenshot = logger.save_image(frame, label + "-entry-retry-source.png")
        logger.event(action="map_entry_check", key=key, arrived=ok, retry=retry,
                     details=first, screenshot=str(screenshot))
        if retry:
            click(frame, (247, 201), key + "_recovery")
            ok, frame, first = wait(hwnd, logger=logger, label=label + "-retry-1",
                                    recognize=recognize, timeout=30)
    if not ok:
        raise RuntimeError(f"{label}-1 未确认；停止开图")
    time.sleep(2)
    ok, frame, second = wait(hwnd, logger=logger, label=label + "-2", recognize=recognize, timeout=30)
    if not ok:
        raise RuntimeError(f"{label}-2 未确认；停止且不重试输入")
    if any(first.get(k) != second.get(k) for k in fields):
        raise RuntimeError(f"{label} 两帧读数变化")
    return frame, second


def run_chapter_absorb(*, dry_run: bool, log_root: Path, state_root=None, now=None):
    """Known chapter → two map reads → optional one cast → verified home.

    A same-day intent permits verification only, never another cast. Unresolved
    older intents still block. Completion requires verified results and home.
    """
    logger = RunLogger(log_root, annotate_clicks=True)
    state_root = Path(state_root) if state_root is not None else STATE_ROOT
    day = game_day_key(now)
    record_path = state_root / (day + ".json")
    pending = None
    try:
        for path in state_root.glob("*.json"):
            value = json.loads(path.read_text(encoding="utf-8"))
            if (type(value.get("version")) is not int or value["version"] != 1
                    or value.get("target") != "卢戈镇" or value.get("game_day") != path.stem):
                raise ValueError(f"unresolved collection record: {path.name}")
            if value.get("status") in {"completed", "skipped"}:
                if value.get("returned_home") is not True or not value.get("home_screenshot"):
                    raise ValueError(f"unresolved collection record: {path.name}")
            elif value.get("status") == "action_pending" and path == record_path:
                before = value.get("before", {})
                if (not isinstance(before, dict)
                        or type(before.get("used")) is not int or not 0 <= before["used"] < 7
                        or type(before.get("balance")) is not int or before["balance"] < 10
                        or type(before.get("cost")) is not int or before["cost"] != 10
                        or not isinstance(before.get("other_used"), list) or len(before["other_used"]) != 2
                        or any(type(count) is not int or not 0 <= count <= 7 for count in before["other_used"])
                        or not value.get("before_screenshot") or not value.get("map_before")):
                    raise ValueError(f"invalid collection intent: {path.name}")
                pending = value
            else:
                raise ValueError(f"unresolved collection record: {path.name}")
        if record_path.exists() and pending is None:
            return True, "skipped:本游戏日单章采集已记录，不重复输入"
    except Exception as exc:
        logger.failure(str(exc))
        return False, f"单章采集记录未决，停止：{exc}"
    hwnd = find_game_window()
    if not hwnd:
        return False, "game window not found"
    if dry_run:
        action = "pending Lugo absorb verification" if pending is not None else "Lugo absorb"
        return True, f"dry-run planned {action}; no input or state write"

    def stop(reason):
        raise RuntimeError(reason)

    def page(expected, *, portal_source=False):
        def recognize(candidate):
            state, details = recognize_chapter_page(candidate)
            actionable = (not portal_source or details.get("scene") == "board"
                          or details.get("portal_hand") or details.get("ground_portal"))
            found = state in expected and actionable
            if not found:
                loading, _ = classify_state(candidate)
                details = {**details, "network_loading": loading in {"loading", "restaurant_loading"}}
            return found, {**details, "state": state}
        return recognize

    def wait(expected, label, timeout=30, *, portal_source=False):
        ok, image, details = wait_for_recognition(
            hwnd, logger=logger, label=label, recognize=page(expected, portal_source=portal_source), timeout=timeout)
        if not ok:
            stop(f"{label} 未确认；停止且不重试输入")
        return image, details

    def click(image, point, key):
        click_ratio_logged(hwnd, image, (point[0] / 2304, point[1] / 1296), key=key, logger=logger)

    def two(expected, label, fields):
        readings = []
        for index in range(2):
            if index:
                time.sleep(2)
            image, details = wait(expected, f"{label}-{index + 1}")
            readings.append({key: details.get(key) for key in fields})
        if readings[0] != readings[1]:
            stop(f"{label} 两帧读数变化")
        return image, details

    record = pending if pending is not None else {
        "version": 1, "game_day": day, "target": "卢戈镇", "status": "action_pending"}
    try:
        ok, image, reason = prepare_actionable_home(hwnd, logger=logger)
        if not ok:
            stop(reason)
        click(image, (2033, 1170), "chapter_collection_entry")
        image, details = wait({"collection", "chapter_card"}, "chapter-collection")
        if details["state"] == "collection":
            click(image, (2268, 164), "chapter_story_scroll")
            image, details = wait({"chapter_card"}, "chapter-story-card")
        click(image, details["chapter_one_point"], "chapter_one")
        image, details = wait({"field"}, "chapter-arrival", timeout=90)
        # Minutes may tick down normally; state, day/hour format and hours must
        # remain stable across both reads before the cooldown skip is accepted.
        image, details = open_lugo_map(
            hwnd, image, details, logger=logger, key="chapter_map", label="chapter-map",
            recognize=page({"map_ready", "map_cooldown"}), fields=("state", "days", "hours"),
            click=click, wait=wait_for_recognition)
        if pending is not None and details["state"] != "map_cooldown":
            stop("未决吸收没有地图冷却证据；保留意图，禁止重放")
        skipped = pending is None and details["state"] == "map_cooldown"
        if pending is None:
            record["map_before"] = str(logger.save_image(image, "chapter-map-before.png"))
        click(image, (208, 60), "chapter_map_back")
        image, details = wait({"field"}, "chapter-field")
        if not skipped:
            # The two whitelisted spawns have independently demonstrated portal inputs.
            if pending is None:
                if not (details["scene"] == "board" or details["portal_hand"] or details["ground_portal"]):
                    image, details = wait({"field"}, "chapter-portal-source", portal_source=True)
                if details["scene"] == "board":
                    click(image, (748, 1235), "chapter_visible_portal")
                elif details["portal_hand"]:
                    click(image, (1694, 1064), "chapter_portal_hand")
                elif details["ground_portal"]:
                    click(image, details["portal_point"], "chapter_visible_portal")
                else:
                    stop("缺少可用传送点交互控件")
                image, _ = wait({"portal"}, "chapter-portal")
                click(image, (162, 60), "chapter_portal_back")
                image, _ = wait({"field"}, "chapter-portal-return")
            click(image, (2194, 1215), "chapter_talent_tab_three")
            image, details = wait({"field"}, "chapter-tab-three")
            if not details["empty_slot"]:
                stop("技能栏非空，不覆盖或施放已配置技能")
            click(image, (1835, 1063), "chapter_talent_page")
            if pending is None:
                image, before = two({"talent"}, "chapter-before", ("used", "other_used", "balance", "cost"))
                if before["used"] >= 7 or before["balance"] < before["cost"]:
                    stop("吸收次数耗尽或药剂不足，不施放/购买/补充")
                if game_day_key(now) != day:
                    stop("游戏日已变化，不施放")
                record["before"] = {key: before[key] for key in ("used", "other_used", "balance", "cost")}
                record["before_screenshot"] = str(logger.save_image(image, "chapter-absorb-before.png"))
                _write_record(record_path, record, reserve=True)
                logger.event(action="absorb_intent", record=record)
                # This card CASTS. Never click it again, including after capture failure.
                click(image, (823, 1118), "chapter_cast_absorb_once")
                image, details = wait({"field"}, "chapter-after-cast")
                if not details["empty_slot"]:
                    stop("施放后技能栏发生未知变化")
                click(image, (1835, 1063), "chapter_verify_talent")
            else:
                before = pending["before"]
                logger.event(action="verify_pending_absorb", record=record)
            image, after = two({"talent"}, "chapter-after", ("used", "other_used", "balance", "cost"))
            if (after["used"] != before["used"] + 1 or after["balance"] != before["balance"] - 10
                    or tuple(after["other_used"]) != tuple(before["other_used"])):
                stop("吸收结果未验证；保留意图，禁止重放")
            record["after"] = {key: after[key] for key in ("used", "balance", "cost")}
            record["after_screenshot"] = str(logger.save_image(image, "chapter-absorb-after.png"))
            click(image, (208, 60), "chapter_talent_back")
            image, details = wait({"field"}, "chapter-after-talent")
            image, _ = open_lugo_map(
                hwnd, image, details, logger=logger, key="chapter_result_map", label="chapter-result",
                recognize=page({"map_cooldown"}), fields=("state", "days", "hours"),
                click=click, wait=wait_for_recognition)
            record["map_after"] = str(logger.save_image(image, "chapter-map-after.png"))
            click(image, (208, 60), "chapter_result_map_back")
            image, _ = wait({"field"}, "chapter-result-field")
            click(image, (2008, 1214), "chapter_restore_tab_one")
            image, _ = wait({"field"}, "chapter-tab-one")
        click(image, (2157, 68), "chapter_return_home")
        ok, home_image, _ = wait_for_recognition(hwnd, logger=logger, label="chapter-home",
                                         recognize=recognize_home_labels, timeout=45)
        if not ok:
            stop("单章采集后未确认主页；保留未决记录")
        if game_day_key(now) != day:
            stop("返回后游戏日已变化；不标记完成")
        record.update(returned_home=True, home_screenshot=str(logger.save_image(home_image, "chapter-home.png")))
        record["status"] = "skipped" if skipped else "completed"
        _write_record(record_path, record, reserve=skipped)
        reason = ("skipped:卢戈镇吸收处于已识别冷却，两帧复核并返回主页" if skipped else
                  "卢戈镇仅施放一次吸收：次数+1、药剂-10、地图冷却均两帧验证并返回主页")
        if pending is not None:
            reason = "未决吸收已复核并返回主页，未再次施放：次数+1、药剂-10、地图冷却均两帧验证"
        logger.event(action="stop", result="success", record=record, reason=reason)
        return True, reason
    except Exception as exc:
        logger.failure(str(exc))
        return False, str(exc)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--log-root", type=Path, default=ROOT / "logs/chapter_collection" /
                        datetime.now().strftime("%Y-%m-%d/%H%M%S"))
    args = parser.parse_args()
    ok, reason = run_chapter_absorb(dry_run=args.dry_run, log_root=args.log_root)
    print(reason)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
