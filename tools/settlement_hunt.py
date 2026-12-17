"""Single-item PC hunts using only the current daily rice/torch balance."""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from chapter_collection import _one, _crop_text, _write_record, game_day_key, GAME_ZONE
from daily_settlement import (STATE_ROOT, _click, _load_record, _open, _page, _wait,
                              batch_covers, recognize_business_reward, recognize_settlement_page, return_from_settlement)
from free_gacha import RunLogger, safe_capture_client
from open_game import find_game_window

HUNTS = {"hunting_ground": ("狩猎场", 160, 1, 180, r"1\.野猪洞穴[·>▶▸，,]?中游", "rice"),
         "crystal_cave": ("圣石洞穴", 592, 2, 60, r"[火水风光暗]之洞穴[·>▶▸]?极难", "torch")}


def _free_balance(counter, item):
    # MAX and batch accounting require verified caps even at zero balance.
    capacity = HUNTS[item][3]
    amount, _, limit = counter.partition("/")
    balance = int(amount)
    if limit != str(capacity) or not 0 <= balance <= capacity:
        raise ValueError(f"{item} free resource outside verified capacity: {counter}")
    return balance


def resource_values(details):
    potion, rice, torch = details["resources"]
    return (int(potion.replace(",", "")), _free_balance(rice, "hunting_ground"),
            _free_balance(torch, "crystal_cave"))


def read_hunt(image, item, details):
    title, y, resource, capacity, target_pattern, icon = HUNTS[item]
    entries = details["texts"]
    titles = [text for x, cy, text, score in entries if 340 <= x <= 500 and y - 25 <= cy <= y + 25
              and text == title and score >= .95]
    # The shortcut arrow can merge into the title as a spurious "2". Isolate
    # the complete word, keeping the numeric fields' confidence rules intact.
    isolated_title = None
    if len(titles) != 1:
        crop = image.crop((353, y - 22, 355 + len(title) * 31, y + 22))
        # Exhausted rows deliberately use grey text. Restore contrast only in
        # this title crop; do not lower resource/count/cost confidence.
        crop = ImageOps.autocontrast(crop.convert("L")).convert("RGB")
        isolated_title = _crop_text(crop, (0, 0, crop.width, crop.height), re.escape(title))
    if len(titles) != 1 and isolated_title is None:
        raise ValueError("hunt title/top layout not verified")
    targets = [text for x, cy, text, score in entries if 300 <= x <= 780 and y + 30 <= cy <= y + 75
               and score >= .90 and re.fullmatch(target_pattern, text)]
    if len(targets) != 1:
        raise ValueError("existing unlocked target not verified; never change/unlock it")
    count = _one(entries, r"(0|[1-9]\d?)次", (1550, y - 25, 1690, y + 25))
    action = _one(entries, r"狩猎|完成", (2070, y + 25, 2165, y + 65))
    if count is None or action is None:
        raise ValueError("complete hunt count/action missing")
    for label, x in (("MIN", 1305), ("MAX", 1935)):
        if not _one(entries, label, (x - 65, y + 30, x + 65, y + 75)):
            raise ValueError("quantity controls not verified")
    quantity = int(count.group(1))
    balance = resource_values(details)[resource]
    cost = _one(entries, r"0|[1-9]\d{0,2}", (2080, y - 10, 2165, y + 25))
    result = dict(item=item, target=re.sub(r"[·>▶▸，,]", "", targets[0]), count=quantity, balance=balance,
                  capacity=capacity, resource=resource, maximum=balance // 6,
                  max_point=(1935, y + 54), point=(2117, y + 28), cost=int(cost.group()) if cost else None)
    if balance < 6:
        if quantity != 0:
            raise ValueError("exhausted resource but nonzero quantity")
        return {**result, "status": "exhausted"}
    if quantity == 0:
        return {**result, "status": "unselected"}
    if (action.group() != "狩猎" or cost is None or int(cost.group()) != quantity * 6
            or int(cost.group()) > balance or quantity > capacity // 6):
        raise ValueError("cost/count exceeds verified free resource; no input")
    with Image.open(Path(__file__).parent / f"assets/settlement-{icon}-icon.png") as source:
        template = np.asarray(source.convert("RGB"))
    region = np.asarray(image.convert("RGB").crop((2070, y - 8, 2140, y + 34)))
    score = float(cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED).max())
    if not score >= .96:
        raise ValueError("cost resource icon unknown; no input")
    return {**result, "status": "ready", "icon_score": score}


def sample_hunt(hwnd, logger, item, label):
    image = safe_capture_client(hwnd, logger=logger)
    state, details = recognize_settlement_page(image)
    path = logger.save_image(image, label + ".png").resolve()
    if state != "daily":
        raise RuntimeError("daily settlement not verified; no hunt")
    try:
        row = read_hunt(image, item, details)
    except ValueError as exc:
        logger.event(action="hunt_sample_rejected", item=item, reason=str(exc),
                     details=details, screenshot=str(path))
        raise
    logger.event(action="hunt_sample", item=item, row=row, resources=details["resources"], screenshot=str(path))
    return image, details, row, str(path)


def verify_free_max(first, second):
    """Selection is not spending authorization until two identical free readings."""
    fields = ("item", "target", "count", "balance", "resource", "maximum", "cost", "status")
    if (resource_values(first[1]) != resource_values(second[1])
            or any(first[2].get(key) != second[2].get(key) for key in fields)):
        raise RuntimeError("hunt source changed; no consumption")
    row = second[2]
    if row["status"] != "ready" or row["count"] != row["maximum"] or row["cost"] != row["count"] * 6:
        raise RuntimeError("MAX/free cost not verified; no consumption")


def reconcile_pending_hunt(hwnd, logger, item, day):
    """Only original reward + exact deduction + two current frames can resolve intent."""
    path = STATE_ROOT / day / (item + ".json")
    record = _load_record(path, day, item)
    if not record or record["status"] != "action_pending" or game_day_key() != day:
        raise RuntimeError("pending hunt identity/day invalid; no input")
    if game_day_key(datetime.fromisoformat(record["reserved_at"])) != day:
        raise RuntimeError("pending reservation day mismatch; no input")
    before_image = Image.open(record["before"]).convert("RGB")
    state, before_details = recognize_settlement_page(before_image)
    if state != "daily":
        raise RuntimeError("pending original source unverified; no input")
    before = read_hunt(before_image, item, before_details)
    if before["status"] != "ready" or before["count"] != before["maximum"]:
        raise RuntimeError("pending original free MAX unverified; no input")
    expected = list(resource_values(before_details))
    expected[before["resource"]] -= before["cost"]
    if record.get("expected_resources") != expected:
        raise RuntimeError("pending accounting mismatch; no input")
    reward_image = Image.open(record["reward"]).convert("RGB")
    if not recognize_business_reward(reward_image)[0]:
        raise RuntimeError("pending original reward missing; no input")
    post = []
    for index in (1, 2):
        _, details, after, screenshot = sample_hunt(hwnd, logger, item, f"{item}-reconcile-{index}")
        if (resource_values(details) != tuple(expected) or after["target"] != before["target"]
                or after["status"] != "exhausted"):
            raise RuntimeError("pending result not reconciled; never replay")
        post.append(screenshot)
    record.update(status="completed", post=post, verified_at=datetime.now(GAME_ZONE).isoformat(),
                  reconciliation="Original free MAX and reward plus two exact-deduction frames; no input sent")
    _write_record(path, record)
    logger.event(action="hunt_pending_reconciled", item=item, post=post, resources=expected, input_sent=False)


def run_hunt_item(hwnd, logger, item, day):
    if batch_covers(item):
        logger.event(action="hunt_skip", item=item, reason="covered by verified batch receipt")
        return False
    path = STATE_ROOT / day / (item + ".json")
    record = _load_record(path, day, item)
    if record:
        if record["status"] != "completed":
            raise RuntimeError("hunt input pending; read-only accounting required, never replay")
        logger.event(action="hunt_skip", item=item, reason="already verified today")
        return False
    initial = sample_hunt(hwnd, logger, item, item + "-initial")
    if initial[2]["status"] == "exhausted":
        second = sample_hunt(hwnd, logger, item, item + "-exhausted-2")
        if resource_values(initial[1]) != resource_values(second[1]) or second[2]["status"] != "exhausted":
            raise RuntimeError("exhausted balance changed; no input")
        return False
    _click(hwnd, initial[0], initial[2]["max_point"], "set_free_max_" + item, logger)
    _wait(hwnd, logger, item + "-selected", _page("daily"))
    first = sample_hunt(hwnd, logger, item, item + "-before-1")
    second = sample_hunt(hwnd, logger, item, item + "-before-2")
    verify_free_max(first, second)
    image, details, row, screenshot = second
    before = resource_values(details)
    if before != resource_values(initial[1]):
        raise RuntimeError("resources changed while selecting quantity; no input")
    if game_day_key() != day:
        raise RuntimeError("game day changed; no input")
    expected = list(before)
    expected[row["resource"]] -= row["cost"]
    record = dict(version=1, game_day=day, item=item, status="action_pending", before=screenshot,
                  resources=before, expected_resources=expected, row=row,
                  reserved_at=datetime.now(GAME_ZONE).isoformat(), log_root=str(logger.root.resolve()))
    _write_record(path, record, reserve=True)
    if game_day_key() != day:
        raise RuntimeError("game day changed after reservation; no input")
    _click(hwnd, image, row["point"], "single_free_hunt_" + item, logger)
    image, reward = _wait(hwnd, logger, item + "-reward", recognize_business_reward)
    record.update(reward=str(logger.save_image(image, item + "-reward-verified.png").resolve()),
                  reward_kinds=reward["kinds"])
    _write_record(path, record)
    _click(hwnd, image, (900, 1120), "dismiss_hunt_" + item, logger)
    _wait(hwnd, logger, item + "-after", _page("daily"))
    post = []
    for index in (1, 2):
        _, after, changed, capture = sample_hunt(hwnd, logger, item, f"{item}-post-{index}")
        if tuple(expected) != resource_values(after) or changed["target"] != row["target"]:
            raise RuntimeError("hunt resource delta or target changed; pending, no replay")
        if changed["status"] != "exhausted":
            raise RuntimeError("free MAX did not exhaust available complete runs; pending, no replay")
        post.append(capture)
    record.update(status="completed", post=post, verified_at=datetime.now(GAME_ZONE).isoformat())
    _write_record(path, record)
    return True


def run_settlement_hunts(*, dry_run, log_root):
    logger = RunLogger(log_root, annotate_clicks=True)
    logger.event(action="start", flow="settlement_hunts", dry_run=dry_run)
    try:
        day = game_day_key()
        if any(batch_covers(item) for item in HUNTS):
            from settlement_batch import run_settlement_batch
            return run_settlement_batch(dry_run=dry_run, log_root=logger.root / "batch-receipt")
        pending = []
        for path in STATE_ROOT.glob("*/*.json"):
            if path.stem in HUNTS:
                record = json.loads(path.read_text(encoding="utf-8"))
                if record.get("status") != "completed":
                    if path.parent.name != day or record.get("status") != "action_pending":
                        raise RuntimeError("unresolved hunt intent; read-only accounting required: " + str(path))
                    pending.append(path.stem)
        hwnd = find_game_window()
        if not hwnd:
            raise RuntimeError("game window not found")
        if pending and dry_run:
            raise RuntimeError("pending hunt requires accounting; dry-run makes no journal changes")
        for item in pending:
            reconcile_pending_hunt(hwnd, logger, item, day)
        _open(hwnd, logger, dry_run)
        if dry_run:
            return True, "dry-run free hunts; no input or journal"
        hunted = run_hunt_item(hwnd, logger, "hunting_ground", day)
        # The existing policy gives hunting-ground first use of free rice.
        # Gold/slime share it; audit the actual remainder, never navigate to old maps.
        readings = []
        for index in (1, 2):
            image, details, row, _ = sample_hunt(hwnd, logger, "hunting_ground", f"rice-route-recheck-{index}")
            readings.append(resource_values(details))
            for title, y in (("哥布林遗迹", 304), ("史莱姆王国", 448)):
                if not _one(details["texts"], title, (340, y - 25, 530, y + 25)):
                    raise RuntimeError("gold/slime audit title unverified")
        if readings[0] != readings[1] or readings[-1][1] >= 6:
            raise RuntimeError("remaining free rice requires separate review; no route consumption")
        logger.event(action="route_rice_readonly", free_rice=readings[-1][1], capacity=180,
                     reason="insufficient free rice for another 6-cost run; no gold/slime input")
        cave = run_hunt_item(hwnd, logger, "crystal_cave", day)
        image = safe_capture_client(hwnd, logger=logger)
        ok, reason = return_from_settlement(hwnd, image, logger=logger)
        if not ok:
            raise RuntimeError(reason)
        reason = "free hunting/cave settlement verified" if hunted or cave else "skipped:daily free hunts already verified or exhausted"
        logger.event(action="stop", result="success", reason=reason)
        return True, reason
    except Exception as exc:
        logger.failure(str(exc))
        return False, str(exc)
