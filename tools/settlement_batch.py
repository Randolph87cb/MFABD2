"""One daily settlement transaction; component stages share its receipt."""
from __future__ import annotations

import json
import re
from datetime import datetime

import numpy as np
from PIL import Image, ImageOps

from chapter_collection import _one, _crop_text, _entries, _write_record, game_day_key, GAME_ZONE
from daily_settlement import (STATE_ROOT, ITEMS, read_business_item, _click, _load_record, _open, _page, _wait,
                              recognize_settlement_page, recognize_business_reward, return_from_settlement,
                              same_business_source, free_hand_errors)
from free_gacha import RunLogger, safe_capture_client
from open_game import find_game_window
from reward_flow import _recognize_actionable_home, swipe_ratio_logged
from settlement_hunt import resource_values
from season_activity import recognize_season_home

POTION_DAILY_LIMIT = 300  # User authorization, 2026-12-04; never buy resources.
CONTENT = ("天赋技能[一－—-]派遣", "恶魔城", "末日之书", "广场[一－—-]女神像祈祷")


def _content_count(image, entries, box, label):
    counter = _one(entries, r"[0-6]", box)
    if counter is not None:
        return int(counter.group())
    # Thin native digits can remain low-confidence at 3x. Isolate the field
    # before increasing scale; never lower numeric confidence or extract a
    # digit from a merged caption. The caller still compares two live frames.
    crop = ImageOps.autocontrast(image.crop(box).convert("L")).convert("RGB")
    for scale in (3, 5):
        enlarged = crop.resize((crop.width * scale, crop.height * scale))
        counter = _one(_entries(enlarged), r"[0-6]", (0, 0, enlarged.width, enlarged.height))
        if counter is not None:
            return int(counter.group())
    # Values are right aligned. Remove excess horizontal padding without
    # clipping the complete native digit; thin strokes need a different OCR
    # context, not progressively larger copies of the same wide field.
    left, top, right, bottom = box
    narrow = image.crop((left + 25, top, right - 10, bottom)).convert("L")
    for source in (narrow, ImageOps.autocontrast(narrow)):
        for scale in (3, 5):
            enlarged = source.convert("RGB").resize((source.width * scale, source.height * scale))
            counter = _one(_entries(enlarged), r"[0-6]", (0, 0, enlarged.width, enlarged.height))
            if counter is not None:
                return int(counter.group())
    raise ValueError(f"content count missing: {label}; roi={box}")


def batch_receipt(day=None):
    day = day or game_day_key()
    return _load_record(STATE_ROOT / day / "batch.json", day, "batch")


def verify_footer(image, details, hunts):
    """Only the native blank price strip is enabled, even within the 300 cap.

    The earlier mixed-reward 30 preview is not a gross-fee reconciliation.
    A business-only zero-price PC transaction proved unchanged home potions.
    """
    numbers = []
    for x, y, text, score in details["texts"]:
        if not (1690 <= x <= 2170 and 1195 <= y <= 1265):
            continue
        if text != "一键进行" and not re.fullmatch(r"\d+", text):
            raise RuntimeError("unknown batch cost label; no input")
        if re.fullmatch(r"\d+", text):
            if score < .95:
                raise RuntimeError("uncertain batch cost")
            numbers.append(int(text))
    price = np.asarray(image.convert("RGB").crop((2030, 1210, 2150, 1248)), dtype=float)
    if numbers or any(row.get("cost") for row in hunts.values()) or price.std(axis=(0, 1)).max() >= 3 or price.mean() < 180:
        raise RuntimeError("unknown batch cost or nonzero fee; no input")


def read_claims(image, details):
    """Require both free gacha rows, all four content counters and locked helper."""
    entries = details["texts"]
    result = {}
    for key, pattern in (("costume", "免费抽抽乐[一－—-]服装"), ("gear", "免费抽抽乐[一－—-]装备"),
                         ("content", "玩法奖励"), ("tasks", "任务奖励")):
        rows = []
        for x, y, text, score in entries:
            if not (350 <= x <= 720 and 145 <= y <= 1020 and score >= .80 and re.fullmatch(pattern, text)):
                continue
            if score < .95:
                crop = ImageOps.autocontrast(image.crop((350, y - 24, 710, y + 24)).convert("L")).convert("RGB")
                if not _crop_text(crop, (0, 0, crop.width, crop.height), pattern):
                    local = _entries(crop.resize((crop.width * 3, crop.height * 3)))
                    expected = {"gear": ["免费抽抽乐", "装备"], "costume": ["免费抽抽乐", "服装"]}.get(key)
                    ordered = sorted(local, key=lambda row: row[0])
                    if (expected is None or [row[2] for row in ordered] != expected
                            or any(row[3] < .95 for row in ordered)
                            or abs(ordered[0][1] - ordered[1][1]) > 6):
                        continue
            rows.append((x, y))
        if len(rows) != 1:
            raise ValueError("complete claim row missing: " + key)
        y = rows[0][1]
        action = _one(entries, "完成|抽抽乐|结算|领取", (2070, y + 25, 2165, y + 65))
        if action is None:
            raise ValueError("claim action missing: " + key)
        result[key] = {"y": round(y), "action": action.group()}
        if key == "tasks":
            result[key]["ready"] = _hand_ready(image, round(y))
    helpers = [(x, y) for x, y, text, score in entries
               if 350 <= x <= 720 and max(row["y"] for row in result.values()) < y <= 1100
               and score >= .90 and text == "助手工作情况"]
    if len(helpers) != 1:
        raise ValueError("list bottom not verified")
    # Claimed customer rows disappear, changing the list height. The locked
    # assistant text belongs to its current heading, not an old screen offset.
    helper_y = round(helpers[0][1])
    if not _crop_text(image, (300, helper_y + 35, 940, helper_y + 75),
                      "在.*奇幻广场.*领地中为助手分配工作后解锁。"):
        raise ValueError("assistant unlocked/unknown; outside migrated scope")
    counts = []
    for pattern in CONTENT:
        found = [(x, y) for x, y, text, score in entries
                 if 1080 <= x <= 1900 and result["content"]["y"] - 20 <= y <= result["content"]["y"] + 85
                 and score >= .90
                 and re.fullmatch(pattern, text)]
        if len(found) != 1:
            raise ValueError("content counter context missing: " + pattern)
        x, y = found[0]
        right = x > 1550
        box = (1980 if right else 1480, y - 20, 2050 if right else 1555, y + 20)
        counts.append(_content_count(image, entries, box, pattern))
    if any(count > maximum for count, maximum in zip(counts, (6, 1, 1, 1))):
        raise ValueError("unverified content quantity")
    result["counts"] = counts
    return result


def _sample(hwnd, logger, label, *, top=False):
    image = safe_capture_client(hwnd, logger=logger)
    state, details = recognize_settlement_page(image)
    path = str(logger.save_image(image, label + ".png").resolve())
    if state != "daily":
        raise RuntimeError("settlement page unverified: " + str(details.get("error")))
    rows = {item: read_business_item(image, item, details) for item in ITEMS} if top else read_claims(image, details)
    logger.event(action="batch_sample", label=label, rows=rows, resources=details["resources"], screenshot=path)
    return image, details, rows, path


def same_claim_source(first, second):
    """Keep actions/counts exact while allowing three native pixels of OCR jitter."""
    if first.keys() != second.keys() or first["counts"] != second["counts"]:
        return False
    for key in ("costume", "gear", "content", "tasks"):
        a, b = first[key], second[key]
        if {k: v for k, v in a.items() if k != "y"} != {k: v for k, v in b.items() if k != "y"}:
            return False
        if abs(a.get("y", 0) - b.get("y", 0)) > 3:
            return False
    return True


def _bottom(hwnd, logger):
    # Both pre- and post-settlement lists reorder completed rows. The bottom
    # marker plus complete row identities, rather than offsets, grant action.
    image, _ = _wait(hwnd, logger, "batch-list", _page("daily"))
    for attempt in range(3):
        state, details = recognize_settlement_page(image)
        if state != "daily":
            raise RuntimeError("batch list source unverified; no scroll")
        try:
            read_claims(image, details)
            return
        except (ValueError, KeyError) as exc:
            path = logger.save_image(image, f"batch-list-probe-{attempt}.png")
            logger.event(action="batch_list_probe", attempt=attempt, state=state, reason=str(exc), screenshot=str(path))
            if attempt == 2:
                raise RuntimeError("batch list bottom unverified: " + str(exc)) from exc
        swipe_ratio_logged(hwnd, image, (1010 / 2304, 1000 / 1296), (1010 / 2304, 410 / 1296),
                           key=f"batch_list_bottom_{attempt}", logger=logger, foreground=True, duration=.6)
        image, _ = _wait(hwnd, logger, f"batch-scroll-{attempt}", _page("daily"))


def _hand_ready(image, y):
    errors = free_hand_errors(image, y)
    if min(errors) >= 12 or abs(errors[0] - errors[1]) < 5:
        raise RuntimeError("task reward button unknown; no batch")
    return errors[0] < errors[1]


def _top(hwnd, logger):
    image, details = _wait(hwnd, logger, "batch-top-source", _page("daily"))
    for attempt in range(3):
        try:
            for item in ITEMS:
                read_business_item(image, item, details)
            return
        except ValueError:
            if attempt == 2:
                raise RuntimeError("batch top unverified")
        swipe_ratio_logged(hwnd, image, (1000 / 2304, 340 / 1296), (1000 / 2304, 1050 / 1296),
                           key=f"batch_top_{attempt}", logger=logger, foreground=True, duration=.6)
        image, details = _wait(hwnd, logger, "batch-top-scroll", _page("daily"))


def _no_hunts(details):
    if resource_values(details)[1:] != (0, 0):
        raise RuntimeError("free hunts must finish before claim-only batch")
    if not all(_one(details["texts"], "完成", (2070, y, 2165, y + 55)) for y in (180, 324, 468, 612)):
        raise RuntimeError("all four battle rows must be completed; no combined battle input")


def _home(hwnd, logger, label):
    image, details = _wait(hwnd, logger, label, recognize_season_home)
    return image, details["balances"], str(logger.save_image(image, label + "-verified.png").resolve())


def _done(logger, reason):
    logger.event(action="stop", result="skipped" if reason.startswith("skipped:") else "success", reason=reason)
    return True, reason


def run_settlement_batch(*, dry_run, log_root):
    """One zero-price claim transaction after free hunts; never a combat batch.

    A receipt gates every component. Any unresolved intent blocks before all
    navigation, including on the next game day. The task page still rechecks.
    """
    logger = RunLogger(log_root, annotate_clicks=True)
    logger.event(action="start", flow="settlement_batch", dry_run=dry_run, potion_limit=POTION_DAILY_LIMIT,
                 enabled_fee=0, combined_battles=False)
    try:
        day = game_day_key()
        for path in STATE_ROOT.glob("*/*.json"):
            if json.loads(path.read_text(encoding="utf-8")).get("status") != "completed":
                raise RuntimeError("settlement input unresolved; read-only accounting required, never replay")
        receipt = batch_receipt(day)
        hwnd = find_game_window()
        if not hwnd:
            raise RuntimeError("game window not found")
        if receipt:
            if not dry_run:
                image = safe_capture_client(hwnd, logger=logger)
                logger.save_image(image, "completed-readonly.png")
                if not _recognize_actionable_home(image)[0]:
                    ok, reason = return_from_settlement(hwnd, image, logger=logger)
                    if not ok:
                        raise RuntimeError(reason)
            return _done(logger, "skipped:batch coverage recorded; no component replay")
        if dry_run:
            return _done(logger, "dry-run zero-price claim batch; no input or journal")
        if any((STATE_ROOT / day / (item + ".json")).exists() for item in ITEMS):
            return _done(logger, "skipped:single-item business already started; retain canonical item records")
        home_image, balances, home_path = _home(hwnd, logger, "batch-home-before")
        _open(hwnd, logger)
        _top(hwnd, logger)
        top = [_sample(hwnd, logger, f"batch-business-before-{i}", top=True) for i in (1, 2)]
        try:
            for sample in top:
                _no_hunts(sample[1])
        except RuntimeError:
            ok, reason = return_from_settlement(hwnd, top[-1][0], logger=logger)
            if not ok:
                raise RuntimeError(reason)
            return _done(logger, "skipped:claim-only batch prerequisites unmet; no intent/input; individual paths retained")
        for item in ITEMS:
            a, z = (sample[2][item] for sample in top)
            if not same_business_source(a, z):
                raise RuntimeError("business source changed; no batch")
            if z["status"] == "ready" and "seconds" in z and not (z["seconds"] >= 120 and 0 <= z["seconds"] - a["seconds"] <= 60):
                raise RuntimeError("business accumulation not stable; no batch")
        _bottom(hwnd, logger)
        # A nonzero or stale 30 preview remains blocked, regardless of budget.
        sources = [_sample(hwnd, logger, f"batch-before-{i}") for i in (1, 2)]
        before = sources[-1]
        if not same_claim_source(sources[0][2], before[2]) or any(resource_values(s[1]) != (balances[2], 0, 0) for s in sources):
            raise RuntimeError("claim source/resources changed; no batch")
        work = (any(row["status"] == "ready" for row in top[-1][2].values())
                or any(before[2][key]["action"] != "完成" for key in ("costume", "gear", "content"))
                or before[2]["tasks"]["ready"])
        if not work:
            ok, reason = return_from_settlement(hwnd, before[0], logger=logger)
            if not ok:
                raise RuntimeError(reason)
            return _done(logger, "skipped:no batch rewards; no journal or claim input")
        try:
            for sample in sources:
                verify_footer(sample[0], sample[1], {})
        except RuntimeError:
            ok, reason = return_from_settlement(hwnd, before[0], logger=logger)
            if not ok:
                raise RuntimeError(reason)
            return _done(logger, "skipped:batch fee nonzero or unknown; no batch intent/input; individual paths retained")
        if game_day_key() != day:
            raise RuntimeError("game day changed; no batch")
        path = STATE_ROOT / day / "batch.json"
        record = dict(version=1, item="batch", game_day=day, status="action_pending", mode="zero_price_claims", fee=0, fee_verified=False,
                      before=before[3], business_before=top[-1][3], rows=before[2], business=top[-1][2],
                      home_before=home_path, home_balances=balances, reserved_at=datetime.now(GAME_ZONE).isoformat())
        _write_record(path, record, reserve=True)
        if game_day_key() != day:
            raise RuntimeError("game day changed after reservation; no input")
        _click(hwnd, before[0], (1845, 1231), "daily_batch_once", logger)
        image, reward = _wait(hwnd, logger, "batch-reward", recognize_business_reward)
        record.update(reward=str(logger.save_image(image, "batch-reward-verified.png").resolve()), reward_kinds=reward["kinds"])
        _write_record(path, record)
        _click(hwnd, image, (900, 1120), "batch_dismiss_reward", logger)
        _wait(hwnd, logger, "batch-after", _page("daily"))
        _top(hwnd, logger)
        post_business = []
        for index in (1, 2):
            sample = _sample(hwnd, logger, f"batch-business-post-{index}", top=True)
            for item, changed in sample[2].items():
                prior = top[-1][2][item]
                if changed["status"] == "ready":
                    raise RuntimeError("business reward still ready; pending, never replay")
                if item == "regular_customers" and changed["status"] != "absent":
                    raise RuntimeError("customer settlement not completed/absent; pending, never replay")
                if prior["status"] == "ready" and "seconds" in prior and changed.get("seconds", prior["seconds"]) >= prior["seconds"]:
                    raise RuntimeError("business accumulation did not reset; pending, never replay")
            post_business.append(sample[3])
        _bottom(hwnd, logger)
        post = []
        for index in (1, 2):
            sample = _sample(hwnd, logger, f"batch-post-{index}")
            rows = sample[2]
            if rows["counts"] != [0, 0, 0, 0] or any(rows[k]["action"] != "完成" for k in ("costume", "gear", "content")) or rows["tasks"]["ready"]:
                raise RuntimeError("batch result incomplete; pending, never replay")
            post.append(sample[3])
        ok, reason = return_from_settlement(hwnd, sample[0], logger=logger)
        if not ok:
            raise RuntimeError(reason)
        home = [_home(hwnd, logger, f"batch-home-after-{i}") for i in (1, 2)]
        if home[0][1] != home[1][1] or any(after < prior for after, prior in zip(home[-1][1], balances)):
            raise RuntimeError("home balances decreased/changed; pending, never replay")
        if game_day_key() != day:
            raise RuntimeError("game day changed; keep pending")
        record.update(status="completed", fee_verified=True, post=post, post_business=post_business, home=[x[2] for x in home],
                      home_after=home[-1][1], coverage=[*ITEMS, "free_gacha", "plaza_prayer", "earned_content"],
                      verified_at=datetime.now(GAME_ZONE).isoformat())
        _write_record(path, record)
        return _done(logger, "zero-price batch claims verified; tasks remain eligible for later recheck")
    except Exception as exc:
        logger.failure(str(exc))
        return False, str(exc)
