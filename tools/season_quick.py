"""Already cleared normal-5 quick battles, daily free event AP only."""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from chapter_collection import _entries, _one, _crop_text, _write_record, game_day_key, GAME_ZONE
from daily_settlement import _click, recognize_business_reward
from free_gacha import RunLogger, safe_capture_client
from open_game import find_game_window
from receipt_scope import ReceiptBlocked, require_receipt_day
from reward_flow import prepare_actionable_home, swipe_ratio_logged
from season_activity import (_enter_season, _menu_target, _wait_for_season_recognition,
                             recognize_season_home, recognize_season_navigation, return_from_season)

STATE_ROOT = Path(__file__).resolve().parents[1] / "state/season_quick"
ASSETS = Path(__file__).parent / "assets"


def _asset_error(image, box, name):
    with Image.open(ASSETS / name) as ref:
        return float(np.abs(np.asarray(image.convert("RGB").crop(box), dtype=float) -
                            np.asarray(ref.convert("RGB"), dtype=float)).mean())


def _white_mask(image, threshold):
    return (np.asarray(image.convert("RGB")).min(axis=2) > threshold).astype("uint8") * 255


def _repeat_locked(image):
    # The token artwork behind the white padlock changes between events.
    with Image.open(ASSETS / "season-repeat-locked.png") as ref:
        template = _white_mask(ref, 210)
    actual = _white_mask(image.crop((2008, 199, 2037, 232)), 210)
    return cv2.matchTemplate(actual, template, cv2.TM_CCOEFF_NORMED)[0, 0] >= .98


def _quick_button_state(image):
    # Both enabled and disabled buttons retain the same OCR label. Inspect
    # the fill around it, excluding the chevron and rounded ends.
    fill = np.asarray(image.crop((1220, 1170, 1510, 1210)).convert("L"))
    if np.mean(fill >= 180) >= .80:
        return "enabled"
    if np.mean((fill >= 60) & (fill <= 120)) >= .90:
        return "disabled"
    return "unknown"


def _event_currency(image, entries):
    pattern = r"0|[1-9]\d{0,2}(?:,\d{3})*"
    box = (1960, 35, 2040, 90)
    fields = [e for e in entries if box[0] <= e[0] <= box[2] and box[1] <= e[1] <= box[3]]
    if len(fields) > 1:
        return None
    value = _one(fields, pattern, box)
    if value is not None:
        return value
    # Right-aligned amounts expand left with the pill. Require a gap wider
    # than the digit spacing before the value, never OCR a fixed-width suffix.
    mask = _white_mask(image.crop((1850, 45, 2028, 82)), 180)
    columns = np.flatnonzero(mask.any(axis=0))
    if not len(columns) or columns[-1] < mask.shape[1] - 8:
        return None
    starts = columns[np.diff(columns, prepend=-1) > 11]
    if not len(starts):
        return None
    crop = ImageOps.expand(Image.fromarray(mask[:, starts[-1]:]), border=8)
    return _crop_text(crop, (0, 0, crop.width, crop.height), pattern)


def recognize_quick(image):
    if image.size != (2304, 1296):
        return "unknown", {}
    try:
        entries = _entries(image)
        if any(re.search(r"购买|充值|补充|不足|是否", text) for _, _, text, score in entries if score >= .55):
            return "unknown", {"error": "resource risk"}
        ap = _one(entries, r"([0-5])/5", (2080, 40, 2165, 90))
        currency = _event_currency(image, entries)
        if ap is None or currency is None:
            return "unknown", {"error": "complete AP/currency missing", "texts": entries}
        reading = {"ap": int(ap.group(1)), "currency": int(currency.group().replace(",", ""))}
        if (_one(entries, "快速战斗", (1060, 320, 1250, 370))
                and _one(entries, "普通战斗5", (1070, 370, 1250, 410))
                and _one(entries, "仅使用免费活动AP", (770, 405, 1080, 450))
                and _one(entries, "仅使用拥有的免费活动AP。", (770, 450, 1130, 495))
                and _one(entries, "取消", (900, 945, 1020, 1005))
                and _crop_text(image, (1180, 945, 1250, 1005), "战斗")):
            count = _one(entries, r"战斗([1-5])次奖励", (1050, 515, 1260, 565))
            cost = _crop_text(image, (1275, 946, 1315, 1003), r"[1-5]")
            if not count or not cost:
                return "unknown", {"error": "quick count/cost missing"}
            if _asset_error(image, (1257, 961, 1276, 990), "season-event-ap-icon.png") >= 8:
                return "unknown", {"error": "quick cost currency unknown"}
            on = _asset_error(image, (1467, 437, 1528, 473), "season-free-ap-on.png") < 8
            off = _asset_error(image, (1467, 437, 1528, 473), "season-free-ap-off.png") < 8
            if on == off:
                return "unknown", {"error": "free AP switch unverified"}
            return "dialog", {**reading, "count": int(count.group(1)), "cost": int(cost.group()), "free_only": on}
        stage = _one(entries, r"普通战斗([1-9]\d*)", (1070, 135, 1260, 200))
        if (not stage or not _one(entries, "普通战斗", (340, 30, 490, 90))
                or not _one(entries, "反复奖励", (1950, 135, 2120, 200))
                or not _one(entries, "通关奖励", (910, 280, 1080, 340))
                or np.mean(_white_mask(image.crop((203, 49, 216, 73)), 210) > 0) <= .20
                or any(text in {"确认", "取消"} for _, _, text, score in entries if score >= .55)):
            return "unknown", {"texts": entries}
        locked = bool(_repeat_locked(image))
        quick = _one(entries, "快速战斗", (1240, 1150, 1480, 1230))
        button = _quick_button_state(image) if quick else "missing"
        reading.update(stage=int(stage.group(1)), repeat_locked=locked, quick_button=button)
        if not quick:
            if locked and _one(entries, "自动战斗", (1960, 1205, 2140, 1260)):
                return "locked", {**reading, "cleared": False}
            return "unknown", {**reading, "error": "battle controls unverified"}
        if reading["stage"] != 5 or button == "unknown":
            return "unknown", {**reading, "error": "normal-5 quick control unverified"}
        # Three demonstrated claimed badges prove existing qualification.
        scores = []
        for index, y in enumerate((339, 465, 590), 1):
            with Image.open(ASSETS / f"season-cleared-check-{index}.png") as source:
                template = np.asarray(source.convert("RGB"))
            region = np.asarray(image.convert("RGB").crop((2048, y, 2110, y + 58)))
            scores.append(float(cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED).max()))
        reading["scores"] = scores
        if locked:
            if button == "disabled" and min(scores) < .96:
                return "locked", {**reading, "cleared": False}
            return "unknown", {**reading, "error": "repeat lock conflicts with quick battle evidence"}
        if min(scores) < .96:
            return "unknown", {**reading, "error": "all three prior clear rewards not verified"}
        # A previously cleared stage is also dimmed after spending the last AP.
        if reading["ap"] and button != "enabled":
            return "unknown", {**reading, "error": "quick battle disabled despite available AP"}
        return "eligible", {**reading, "cleared": True}
    except Exception as exc:
        return "unknown", {"error": repr(exc)}


def _wait(hwnd, logger, label, states):
    def recognize(image):
        state, details = recognize_quick(image)
        # The previous locked stage can remain visible after selecting five.
        target = state == "dialog" or details.get("stage") == 5
        return state in states and target, {**details, "state": state}
    ok, image, details = _wait_for_season_recognition(hwnd, logger=logger, label=label, recognize=recognize)
    if not ok:
        raise RuntimeError(label + " unverified; no input retry")
    return image, details


def _load(day):
    path = STATE_ROOT / (day + ".json")
    if path.exists():
        record = json.loads(path.read_text(encoding="utf-8"))
        context = (f"journal={path}; day={record.get('game_day')}; status={record.get('status')}; "
                   f"reserved_at={record.get('reserved_at')}; current_day={day}")
        if record.get("version") != 1 or record.get("game_day") != path.stem or record.get("stage") != 5:
            raise ReceiptBlocked("invalid season quick record; " + context)
        if record.get("status") != "completed":
            raise ReceiptBlocked("season quick input pending; read-only accounting required, no replay; " + context)
        missing = _missing_evidence(record)
        if len(record.get("post", [])) != 2 or missing:
            raise ReceiptBlocked("season quick evidence missing; never replay; " + context +
                               f"; post_count={len(record.get('post', []))}; missing_evidence=" + " | ".join(missing))
        return record
    return None


def _missing_evidence(record):
    files = [record.get("reward", ""), record.get("home_screenshot", ""), *record.get("post", [])]
    return [p for p in files if not Path(p).is_file()]


def _prior_unverified(day):
    for path in sorted(STATE_ROOT.glob("*.json"), reverse=True):
        require_receipt_day(path.stem, day)
        if path.stem == day:
            continue
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("version") != 1 or record.get("game_day") != path.stem or record.get("stage") != 5:
            raise ReceiptBlocked(f"invalid season record: {path}")
        if (record.get("status") == "completed" and len(record.get("post", [])) == 2
                and not _missing_evidence(record)):
            return None
        return path, record.get("season_end_day")
    return None


def _season_end_day(day, home):
    badge = home.get("season_countdown", "")
    match = re.fullmatch(r"D-(\d{1,2}|DAY)", badge)
    if match:
        days = 0 if match[1] == "DAY" else int(match[1])
        return (date.fromisoformat(day) + timedelta(days=days)).isoformat()
    return None


def verify_source(first, second):
    if first != second or not second["free_only"] or not 1 <= second["count"] == second["cost"] == second["ap"] <= 5:
        raise RuntimeError("two-frame free AP/count/cost mismatch; no battle")


def stage_five_point(image):
    # The selected first row has a white digit and a blue glow. Keep its
    # bright strokes separate from the dim, unselected number mask.
    for name, y, thresholds in (("one", 175, ((100, .96), (190, .90))),
                                ("five", 654, ((100, .96), (120, .95)))):
        with Image.open(ASSETS / f"season-stage-{name}-mask.png") as source:
            template = np.asarray(source.convert("L"))
        crop = image.crop((295, y - 45, 375, y + 45))
        for threshold, minimum in thresholds:
            match = cv2.matchTemplate(_white_mask(crop, threshold), template, cv2.TM_CCOEFF_NORMED)
            _, score, _, (x, top) = cv2.minMaxLoc(match)
            if (score >= minimum and abs(295 + x + template.shape[1] / 2 - 326) <= 3
                    and abs(top + template.shape[0] / 2 - 45) <= 4):
                break
        else:
            raise RuntimeError(f"normal list {name} stroke identity unverified; no stage input")
    return (326, 654)


def _navigate_normal_five(hwnd, image, home, logger):
    def main(frame):
        state, details = recognize_season_navigation(frame)
        return state == "main", details
    image, menu = _enter_season(hwnd, image, logger=logger, key="season_quick_entry", label="season-quick-main",
                                recognize=main, balances=home["balances"])
    _click(hwnd, image, _menu_target(menu, "普通战斗", (748, 1120, 878, 1180)), "season_quick_normal", logger)
    def selection(frame):
        state, details = recognize_season_navigation(frame)
        quick, q = recognize_quick(frame)
        return state in {"normal_selection", "normal_locked"} or quick in {"eligible", "locked"}, {**details, **q}
    ok, image, details = _wait_for_season_recognition(hwnd, logger=logger, label="season-normal", recognize=selection)
    if not ok:
        raise RuntimeError("normal selection unverified")
    # Scroll only the demonstrated stage list, then locate the current 5
    # label. Clicking a stage never authorizes its battle.
    swipe_ratio_logged(hwnd, image, (375 / 2304, 320 / 1296), (375 / 2304, 1010 / 1296),
                       key="season_normal_list_top", logger=logger, foreground=True, duration=.8)
    def list_source(frame):
        source_state, source_details = recognize_season_navigation(frame)
        if source_state not in {"normal_selection", "normal_locked"}:
            return False, {"error": "normal selection source unverified after scroll"}
        if source_details.get("navigation_stage") != 5:
            try:
                point = stage_five_point(frame)
            except RuntimeError as exc:
                return False, {"error": str(exc)}
            source_details = {**source_details, "five_point": point}
        return True, source_details
    # Unity continues moving the list after release. Wait on fresh source and
    # digit evidence; never click a coordinate from an in-flight list frame.
    ok, image, source_details = _wait_for_season_recognition(
        hwnd, logger=logger, label="season-list-source", recognize=list_source)
    if not ok:
        raise RuntimeError("normal selection source unverified after scroll; no stage click")
    if source_details.get("navigation_stage") != 5:
        _click(hwnd, image, source_details["five_point"], "season_normal_five_selection", logger)
    image, first = _wait(hwnd, logger, "season-five-1", {"eligible", "locked"})
    image, second = _wait(hwnd, logger, "season-five-2", {"eligible", "locked"})
    if any(first.get(k) != second.get(k) for k in ("stage", "ap", "currency", "state", "quick_button")):
        raise RuntimeError("normal-5 source changed")
    if second.get("stage") != 5:
        raise RuntimeError("target stage differs from normal-5; no battle")
    return image, second


def run_season_quick(*, dry_run, log_root):
    logger = RunLogger(log_root, annotate_clicks=True)
    logger.event(action="start", flow="season_quick", dry_run=dry_run)
    try:
        day = game_day_key()
        if _load(day):
            return True, "skipped:normal-5 free quick battles already verified today"
        prior = _prior_unverified(day)
        hwnd = find_game_window()
        if not hwnd:
            raise RuntimeError("game window not found")
        ok, image, reason = prepare_actionable_home(hwnd, logger=logger, dry_run=dry_run)
        if not ok:
            raise RuntimeError(reason)
        found, home = recognize_season_home(image, entry=True)
        logger.event(action="season_home_check", found=found, details=home)
        if not found:
            raise RuntimeError("season home/balances unverified")
        season_end = _season_end_day(day, home)
        if dry_run:
            return True, "dry-run normal-5 qualification; no input or journal"
        distinct_season = False
        if prior and prior[1] and season_end and prior[1] < day:
            fresh = safe_capture_client(hwnd, logger=logger)
            found, current_home = recognize_season_home(fresh, entry=True)
            if found and current_home.get("balances") == home["balances"]:
                distinct_season = _season_end_day(day, current_home) == season_end and season_end > day
                image, home = fresh, current_home
        image, second = _navigate_normal_five(hwnd, image, home, logger)
        if second["state"] == "locked":
            ok, reason = return_from_season(hwnd, image, logger=logger)
            if not ok:
                raise RuntimeError(reason)
            return True, "skipped:normal-5 repeat reward explicitly locked; no unlock battle; returned home"
        if second["ap"] == 0:
            ok, reason = return_from_season(hwnd, image, logger=logger)
            if not ok:
                raise RuntimeError(reason)
            return True, "skipped:normal-5 daily free AP exhausted; returned home"
        if prior:
            path, old_end = prior
            logger.event(action="season_ap_scope", earlier_journal=str(path), game_day=day,
                         season_end_day=season_end, distinct_season=distinct_season, current_ap=second["ap"])
            if not distinct_season and second["ap"] != 5:
                ok, reason = return_from_season(hwnd, image, logger=logger)
                if not ok:
                    raise RuntimeError(reason)
                raise ReceiptBlocked(f"new full daily free AP not established: {second['ap']}/5; {path}")
        _click(hwnd, image, (1340, 1190), "season_quick_dialog", logger)
        image, options = _wait(hwnd, logger, "season-quick-options", {"dialog"})
        if not options["free_only"]:
            _click(hwnd, image, (1496, 454), "season_quick_free_only", logger)
            image, options = _wait(hwnd, logger, "season-free-only", {"dialog"})
            if not options["free_only"]:
                raise RuntimeError("free AP switch not enabled")
        _click(hwnd, image, (1403, 712), "season_quick_free_max", logger)
        image, first = _wait(hwnd, logger, "season-quick-before-1", {"dialog"})
        image, second = _wait(hwnd, logger, "season-quick-before-2", {"dialog"})
        verify_source(first, second)
        if prior and not distinct_season and second["ap"] != 5:
            raise ReceiptBlocked("confirmed fresh daily AP changed before dispatch")
        if game_day_key() != day:
            raise RuntimeError("game day changed; no battle")
        record = dict(version=1, game_day=day, season_end_day=season_end, stage=5, status="action_pending", free_only=True,
                      ap_before=second["ap"], count=second["count"], ap_cost=second["cost"],
                      currency_before=second["currency"], reserved_at=datetime.now(GAME_ZONE).isoformat(),
                      before=str(logger.save_image(image, "season-quick-source.png").resolve()))
        path = STATE_ROOT / (day + ".json")
        _write_record(path, record, reserve=True)
        if game_day_key() != day:
            raise RuntimeError("game day changed after reservation")
        _click(hwnd, image, (1250, 974), "season_quick_once", logger)
        ok, image, reward = _wait_for_season_recognition(hwnd, logger=logger, label="season-quick-reward", recognize=recognize_business_reward)
        if not ok or reward.get("kinds") != 1:
            raise RuntimeError("season quick reward missing; pending, never replay")
        amount = _crop_text(image, (1140, 682, 1210, 725), r"[1-9]\d{0,2}(?:,\d{3})*")
        if not amount:
            raise RuntimeError("complete actual quick reward amount missing")
        actual = int(amount.group().replace(",", ""))
        record.update(reward=str(logger.save_image(image, "season-quick-reward-verified.png").resolve()), actual_reward=actual)
        _write_record(path, record)
        _click(hwnd, image, (900, 1120), "dismiss_season_quick_reward", logger)
        post = []
        for index in (1, 2):
            image, after = _wait(hwnd, logger, f"season-quick-post-{index}", {"eligible"})
            if after["ap"] != 0 or after["currency"] != record["currency_before"] + actual:
                raise RuntimeError("AP/reward delta not verified; pending, no replay")
            post.append(str(logger.save_image(image, f"season-quick-post-{index}.png").resolve()))
        ok, reason = return_from_season(hwnd, image, logger=logger)
        if not ok:
            raise RuntimeError(reason)
        image = safe_capture_client(hwnd, logger=logger)
        found, after_home = recognize_season_home(image)
        if not found or home["balances"] != after_home["balances"]:
            raise RuntimeError("home resources changed after free AP quick battle")
        record.update(status="completed", post=post, returned_home=True,
                      home_screenshot=str(logger.save_image(image, "season-quick-home.png").resolve()),
                      verified_at=datetime.now(GAME_ZONE).isoformat())
        _write_record(path, record)
        return True, "normal-5 daily free quick battles and reward delta verified; returned home"
    except Exception as exc:
        logger.failure(str(exc))
        return False, str(exc)


def audit_season_quick(*, log_root):
    """Read qualification through the production navigator; never open a battle dialog."""
    logger = RunLogger(log_root, annotate_clicks=True)
    try:
        _load(game_day_key())
        hwnd = find_game_window()
        if not hwnd:
            raise RuntimeError("game window not found")
        ok, image, reason = prepare_actionable_home(hwnd, logger=logger)
        if not ok:
            raise RuntimeError(reason)
        found, home = recognize_season_home(image, entry=True)
        if not found:
            raise RuntimeError("season home unverified")
        image, reading = _navigate_normal_five(hwnd, image, home, logger)
        logger.event(action="normal_five_readonly", reading=reading, battle=False)
        ok, reason = return_from_season(hwnd, image, logger=logger)
        if not ok:
            raise RuntimeError(reason)
        return True, "normal-5 qualification audited and returned home; no battle"
    except Exception as exc:
        logger.failure(str(exc))
        return False, str(exc)
