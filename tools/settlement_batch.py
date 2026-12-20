"""One daily settlement transaction; component stages share its receipt."""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from chapter_collection import _one, _crop_text, _entries, _write_record, game_day_key, GAME_ZONE
from daily_settlement import (STATE_ROOT, ITEMS, read_business_item, _click, _load_record, _open, _page, _wait,
                              _customer_neighbors, _locked_list_end, _sample as _sample_business, _show_customers,
                              recognize_settlement_page, recognize_business_reward, return_from_settlement,
                              same_business_source, free_hand_errors, business_at_top, TITLES, _field,
                              unresolved_settlement_reason, check_batch_scope, hunt_rows, compact_hunt_rows)
from free_gacha import RunLogger, safe_capture_client
from open_game import find_game_window
from reward_flow import _recognize_actionable_home, swipe_ratio_logged
from settlement_hunt import resource_values
from season_activity import recognize_season_home
from receipt_scope import ReceiptBlocked, require_receipt_day

POTION_DAILY_LIMIT = 300  # User authorization, 2026-12-04; never buy resources.
CONTENT = ("天赋技能[一－—-]派遣", "恶魔城", "末日之书", "广场[一－—-]女神像祈祷")
CLAIM_TITLES = {"costume": "免费抽抽乐[一－—-]服装", "gear": "免费抽抽乐[一－—-]装备",
                "content": "玩法奖励", "tasks": "任务奖励"}


def _claim_headings(image, entries):
    """Locate complete titles in the title column, independently of rewards.

    Completed rows are grey and can reorder. Titles use .90 with their ROI
    and adjacent action, while numeric fields retain .95. Re-read the whole
    column when OCR merges/drops a title; do not reconstruct it from tokens
    (the separator itself can be misread as a digit).
    """
    def locate(rows, pattern):
        return [(x, y, score) for x, y, text, score in rows
                if 350 <= x <= 720 and 145 <= y <= 1020 and score >= .80
                and re.fullmatch(pattern, text)]

    result = {}
    missing = set()
    for key, pattern in CLAIM_TITLES.items():
        rows = locate(entries, pattern)
        if len(rows) > 1:
            raise ValueError("ambiguous claim row: " + key)
        if rows and rows[0][2] >= .90:
            result[key] = rows[0][:2]
        else:
            missing.add(key)
    if missing:
        left, top, right, bottom = (350, 145, 710, 1100)
        crop = ImageOps.autocontrast(image.crop((left, top, right, bottom)).convert("L")).convert("RGB")
        for scale in (2, 3):
            local = [(x / scale + left, y / scale + top, text, score)
                     for x, y, text, score in _entries(crop.resize((crop.width * scale, crop.height * scale)))]
            for key in tuple(missing):
                rows = locate(local, CLAIM_TITLES[key])
                if len(rows) > 1:
                    raise ValueError("ambiguous claim row: " + key)
                if rows and rows[0][2] >= .90:
                    result[key] = rows[0][:2]
                    missing.remove(key)
            if not missing:
                break
    if missing:
        raise ValueError("complete claim row missing: " + ", ".join(sorted(missing)))
    return result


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
    for key, (_, y) in _claim_headings(image, entries).items():
        action = _field(image, entries, "完成|抽抽乐|结算|领取", (2070, round(y) + 25, 2165, round(y) + 65))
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
    if not _locked_list_end(image, helper_y):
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


def _sample(hwnd, logger, label, *, top=False, business_items=ITEMS):
    image = safe_capture_client(hwnd, logger=logger)
    state, details = recognize_settlement_page(image)
    path = str(logger.save_image(image, label + ".png").resolve())
    if state != "daily":
        raise RuntimeError("settlement page unverified: " + str(details.get("error")))
    try:
        rows = {item: read_business_item(image, item, details) for item in business_items} if top else read_claims(image, details)
    except (ValueError, RuntimeError, KeyError) as exc:
        logger.event(action="batch_sample_rejected", label=label, reason=str(exc), screenshot=path)
        raise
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


def _list_anchors(entries):
    pattern = "|".join([*TITLES.values(), *CLAIM_TITLES.values(), "狩猎场", "圣石洞穴", "助手工作情况"])
    anchors = {}
    for x, y, text, score in entries:
        if (350 <= x <= 720 and 145 <= y <= 1160 and score >= .90
                and re.fullmatch(pattern, text)):
            key = re.sub("[一－—-]", "-", text)
            if key in anchors:
                return {}  # Ambiguous rows cannot establish a stable layout.
            anchors[key] = y
    return anchors


def _reread_list_anchors(image, anchors):
    """Recover grey titles from this frame's whole column, never the other frame's y."""
    left, top, right, bottom = 350, 120, 720, 1176
    crop = ImageOps.autocontrast(image.crop((left, top, right, bottom)).convert("L")).convert("RGB")
    local = _entries(crop.resize((crop.width * 2, crop.height * 2)))
    reread = _list_anchors((left + x / 2, top + y / 2, text, score) for x, y, text, score in local)
    if any(abs(anchors[key] - reread[key]) > 3 for key in anchors.keys() & reread.keys()):
        return {}
    # Keep the original measurements. Unexpected additional rows must also
    # fail the caller's exact layout comparison.
    return {**reread, **anchors}


def _settled_list(hwnd, logger, label):
    """Page identity can appear mid-swipe; require two matching list layouts."""
    previous = None

    def recognize(image):
        nonlocal previous
        state, details = recognize_settlement_page(image)
        anchors = _list_anchors(details.get("texts", []))
        current = (image, anchors) if state == "daily" and len(anchors) >= 2 else None
        stable = False
        if current and previous:
            prior_image, prior = previous
            shared = anchors.keys() & prior.keys()
            if len(shared) >= 2 and all(abs(anchors[k] - prior[k]) <= 3 for k in shared):
                # Full-frame OCR may join a grey title to its adjacent link icon.
                # Require every differing title on both frames, even in reverse order.
                expected = anchors.keys() | prior.keys()
                if prior.keys() != anchors.keys():
                    prior_missing = expected - prior.keys()
                    current_missing = expected - anchors.keys()
                    if prior_missing:
                        prior = _reread_list_anchors(prior_image, prior)
                    if current_missing:
                        anchors = _reread_list_anchors(image, anchors)
                    details = {**details, "list_reread": {
                        "previous": sorted(prior_missing), "current": sorted(current_missing),
                        "previous_anchors": prior}}
                stable = (anchors.keys() == prior.keys() == expected
                          and all(abs(anchors[k] - prior[k]) <= 3 for k in expected))
        previous = current
        return stable, {**details, "state": state, "list_anchors": anchors, "list_stable": stable}

    return _wait(hwnd, logger, label, recognize)


def _bottom(hwnd, logger, label="batch-list"):
    # Both pre- and post-settlement lists reorder completed rows. The bottom
    # marker plus complete row identities, rather than offsets, grant action.
    image, _ = _settled_list(hwnd, logger, label)
    for attempt in range(3):
        state, details = recognize_settlement_page(image)
        if state != "daily":
            raise RuntimeError("batch list source unverified; no scroll")
        try:
            read_claims(image, details)
            return
        except (ValueError, KeyError) as exc:
            path = logger.save_image(image, f"{label}-probe-{attempt}.png")
            logger.event(action="batch_list_probe", attempt=attempt, state=state, reason=str(exc), screenshot=str(path))
            if attempt == 2:
                raise RuntimeError("batch list bottom unverified: " + str(exc)) from exc
        swipe_ratio_logged(hwnd, image, (1010 / 2304, 1000 / 1296), (1010 / 2304, 410 / 1296),
                           key=f"{label}_bottom_{attempt}", logger=logger, foreground=True, duration=.6)
        image, _ = _settled_list(hwnd, logger, f"{label}-scroll-{attempt}")


def _hand_ready(image, y):
    errors = free_hand_errors(image, y)
    if min(errors) >= 12 or abs(errors[0] - errors[1]) < 5:
        raise RuntimeError("task reward button unknown; no batch")
    return errors[0] < errors[1]


def _top(hwnd, logger, label="batch-top", *, verify_business=True):
    image, details = _settled_list(hwnd, logger, label + "-source")
    for attempt in range(3):
        try:
            if not business_at_top(image, details["texts"]):
                raise ValueError("business list is not at verified top")
            if verify_business:
                for item in ITEMS:
                    read_business_item(image, item, details)
            return image, details
        except ValueError as exc:
            path = logger.save_image(image, f"{label}-probe-{attempt}.png")
            logger.event(action="batch_top_probe", attempt=attempt, reason=str(exc), screenshot=str(path))
            if attempt == 2 or business_at_top(image, details["texts"]):
                raise RuntimeError("batch top unverified: " + str(exc)) from exc
        swipe_ratio_logged(hwnd, image, (1000 / 2304, 340 / 1296), (1000 / 2304, 1050 / 1296),
                           key=f"{label}_{attempt}", logger=logger, foreground=True, duration=.6)
        image, details = _settled_list(hwnd, logger, f"{label}-scroll-{attempt}")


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


def _pending_sources(record, day):
    """Re-read original transaction evidence before permitting accounting navigation."""
    if record.get("mode") != "zero_price_claims" or record.get("fee") != 0:
        raise ReceiptBlocked("batch input unresolved; original zero-price scope missing; never replay")
    reserved = datetime.fromisoformat(record["reserved_at"])
    if reserved.tzinfo is None or game_day_key(reserved) != day or reserved > datetime.now(GAME_ZONE):
        raise ReceiptBlocked("batch reservation day/time invalid; never replay")
    with Image.open(record["home_before"]) as image:
        found, details = recognize_season_home(image)
    balances = tuple(record["home_balances"])
    if not found or tuple(details["balances"]) != balances:
        raise RuntimeError("batch original home balances unverified; never replay")
    with Image.open(record["before"]) as image:
        state, details = recognize_settlement_page(image)
        if state != "daily" or resource_values(details) != (balances[2], 0, 0):
            raise RuntimeError("batch original resources unverified; never replay")
        verify_footer(image, details, {})
        if not same_claim_source(read_claims(image, details), record["rows"]):
            raise RuntimeError("batch original claim source conflict; never replay")
    with Image.open(record["business_before"]) as image:
        state, details = recognize_settlement_page(image)
        if state != "daily":
            raise RuntimeError("batch original business page unverified; never replay")
        _no_hunts(details)
        for item in ITEMS:
            actual, prior = read_business_item(image, item, details), record["business"][item]
            if not same_business_source(actual, prior) or actual.get("seconds") != prior.get("seconds"):
                raise RuntimeError("batch original business source conflict; never replay")
    with Image.open(record["reward"]) as image:
        found, details = recognize_business_reward(image)
    if not found or details["kinds"] != record["reward_kinds"]:
        raise RuntimeError("batch original reward unverified; never replay")
    return balances, reserved


def _original_fee_post(record):
    """Re-read two original post-input captures, before later reward stages.

    Older pending receipts did not checkpoint these paths. Resolve them from
    their own transaction's events, taking only the last use of each filename
    because early loggers overwrote repeated wait labels.
    """
    root = Path(record["reward"]).resolve().parent
    candidates = {}
    dispatches = 0
    dismissed = False
    for line in (root / "events.jsonl").read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        if event.get("action") == "click":
            if event.get("key") == "daily_batch_once":
                dispatches += 1
                dismissed = False
                candidates.clear()
            elif event.get("key") == "batch_dismiss_reward" and dispatches == 1:
                dismissed = True
        if event.get("action") != "wait_recognition" or not event.get("screenshot"):
            continue
        path = Path(event["screenshot"]).resolve()
        # Repeated waits may overwrite captures. Timeout events only refer to
        # the last saved frame and do not replace it.
        candidates.pop(path, None)
        details = event.get("details") or {}
        label = event.get("label", "")
        if (dismissed and path.parent == root
                and (label == "batch-after" or label.startswith(("batch-post-top", "batch-post-list"))
                     or details.get("state") == "daily")):
            candidates[path] = details.get("resources")
    if dispatches != 1:
        raise ReceiptBlocked("batch original dispatch evidence invalid; never replay")
    existing = [path for path in candidates if path.is_file()]
    if len(existing) < 2:
        raise ReceiptBlocked("batch original post-fee captures missing; never replay")
    expected = (record["home_balances"][2], 0, 0)
    verified = []
    for path, logged in candidates.items():
        if not path.is_file():
            continue
        with Image.open(path) as image:
            state, details = recognize_settlement_page(image)
        if state == "daily":
            if resource_values(details) != expected or (logged and details["resources"] != tuple(logged)):
                raise RuntimeError("batch original post-fee resources changed/conflicting; never replay")
            verified.append(str(path))
    if len(verified) < 2:
        raise RuntimeError("batch original post-fee evidence missing/conflicting; never replay")
    return verified[:2]


def _account_business(hwnd, logger, record, balances):
    top_image, top_details = _top(hwnd, logger, label="batch-post-top", verify_business=False)
    reordered = hunt_rows(top_image, top_details["texts"]).get("狩猎场", 160) != 160
    post_business = []
    previous = None
    for index in (1, 2):
        if reordered:
            sample = _sample(hwnd, logger, f"batch-business-post-{index}", top=True,
                             business_items=("restaurant_income", "fishing_basket"))
        else:
            sample = _sample(hwnd, logger, f"batch-business-post-{index}", top=True)
        if resource_values(sample[1]) != (balances[2], 0, 0):
            raise RuntimeError("batch post resources changed; pending, never replay")
        for item, changed in sample[2].items():
            prior = record["business"][item]
            # A free button can remain enabled with residual accumulation even
            # immediately after settlement. Both first and resumed accounting
            # require the same two-frame timer reset, not a disabled button.
            # A newly enabled row without an original timed claim is no proof.
            if changed["status"] == "ready" and (prior["status"] != "ready" or "seconds" not in prior):
                raise RuntimeError("business reward still ready; pending, never replay")
            if item == "regular_customers" and changed["status"] != "absent":
                raise RuntimeError("customer settlement not completed/absent; pending, never replay")
            if prior["status"] == "ready" and "seconds" in prior:
                seconds = changed.get("seconds", prior["seconds"])
                if seconds >= prior["seconds"]:
                    raise RuntimeError("business accumulation did not reset; pending, never replay")
            if previous is not None:
                earlier = previous[item]
                if (not same_business_source(earlier, changed) or ("seconds" in changed and
                        not 0 <= changed["seconds"] - earlier["seconds"] <= 60)):
                    raise RuntimeError("business accounting frames changed; pending, never replay")
        previous = sample[2]
        post_business.append(sample[3])
    if reordered:
        neighbors = None
        prior_y = record["business"]["regular_customers"].get("title_y")
        if prior_y:
            with Image.open(record["business_before"]) as original:
                neighbors = _customer_neighbors(_entries(original), prior_y)
        image, customer_details = _show_customers(hwnd, sample[0], sample[1], logger, neighbors=neighbors)
        scan_post = customer_details.get("customer_scan_post")
        if scan_post:
            if resource_values(customer_details) != (balances[2], 0, 0):
                raise RuntimeError("reordered customer scan resources changed; pending, never replay")
            record["post_customers"] = scan_post
            return image, post_business
        post_customers = []
        for index in (1, 2):
            image, details, row, capture = _sample_business(
                hwnd, logger, "regular_customers", f"batch-customer-post-{index}",
                scrolled=True, customer_neighbors=neighbors)
            if row["status"] != "absent" or resource_values(details) != (balances[2], 0, 0):
                raise RuntimeError("reordered customer state or resources not settled; pending, never replay")
            post_customers.append(capture)
        record["post_customers"] = post_customers
        return image, post_business
    return sample[0], post_business


def _account_claims(hwnd, logger, balances):
    _bottom(hwnd, logger, label="batch-post-list")
    post = []
    for index in (1, 2):
        sample = _sample(hwnd, logger, f"batch-post-{index}")
        rows = sample[2]
        if (resource_values(sample[1]) != (balances[2], 0, 0) or rows["counts"] != [0, 0, 0, 0]
                or any(rows[k]["action"] != "完成" for k in ("costume", "gear", "content"))):
            raise RuntimeError("batch result incomplete; pending, never replay")
        # New task rewards can unlock after settlement. The independent task
        # stage always rechecks; its current hand state is not batch coverage.
        post.append(sample[3])
    return sample[0], post


def _account_batch(hwnd, logger, record, path, day, *, claims_first=False):
    """Only inspect postconditions and navigate; never dispatch a claim here."""
    balances = record.get("accounting_balances", record["home_balances"])
    logger.event(action="batch_accounting_order", claims_first=claims_first)
    if claims_first:
        _, post = _account_claims(hwnd, logger, balances)
        image, post_business = _account_business(hwnd, logger, record, balances)
    else:
        _, post_business = _account_business(hwnd, logger, record, balances)
        image, post = _account_claims(hwnd, logger, balances)
    ok, reason = return_from_settlement(hwnd, image, logger=logger)
    if not ok:
        raise RuntimeError(reason)
    home = [_home(hwnd, logger, f"batch-home-after-{i}") for i in (1, 2)]
    if (home[0][1] != home[1][1] or home[-1][1][2] != balances[2]
            or any(after < prior for after, prior in zip(home[-1][1], balances))):
        raise RuntimeError("home balances decreased/changed; pending, never replay")
    if game_day_key() != day:
        raise RuntimeError("game day changed; keep pending")
    record.update(status="completed", fee_verified=True, post=post, post_business=post_business, home=[x[2] for x in home],
                  home_after=home[-1][1], coverage=[*ITEMS, "free_gacha", "plaza_prayer", "earned_content"],
                  verified_at=datetime.now(GAME_ZONE).isoformat())
    _write_record(path, record)
    return _done(logger, "zero-price batch claims verified; tasks remain eligible for later recheck")


def run_settlement_batch(*, dry_run, log_root):
    """One zero-price claim transaction after free hunts; never a combat batch.

    A receipt gates every component. Only a same-day intent with re-read source
    and reward evidence can resume accounting; it never dispatches again.
    """
    logger = RunLogger(log_root, annotate_clicks=True)
    logger.event(action="start", flow="settlement_batch", dry_run=dry_run, potion_limit=POTION_DAILY_LIMIT,
                 enabled_fee=0, combined_battles=False)
    try:
        day = game_day_key()
        check_batch_scope(day, STATE_ROOT)
        for path in STATE_ROOT.glob("*/*.json"):
            require_receipt_day(path.parent.name, day)
        for path in (STATE_ROOT / day).glob("*.json"):
            prior = json.loads(path.read_text(encoding="utf-8"))
            if (prior.get("status") != "completed"
                    and path != STATE_ROOT / day / "batch.json"):
                raise ReceiptBlocked(unresolved_settlement_reason(path, prior, day))
        receipt = batch_receipt(day)
        if receipt and receipt["status"] == "action_pending":
            try:
                _pending_sources(receipt, day)
                fee_post = _original_fee_post(receipt)
            except (OSError, KeyError) as exc:
                raise ReceiptBlocked(f"{unresolved_settlement_reason(STATE_ROOT / day / 'batch.json', receipt, day)}: {exc}") from exc
            if dry_run:
                return _done(logger, "dry-run pending batch evidence verified; no navigation or journal change")
            hwnd = find_game_window()
            if not hwnd:
                raise RuntimeError("game window not found")
            homes = [_home(hwnd, logger, f"batch-accounting-home-before-{i}") for i in (1, 2)]
            balances = homes[-1][1]
            if homes[0][1] != balances or any(after < prior for after, prior in zip(balances, receipt["home_balances"])):
                raise RuntimeError("batch accounting home decreased/changed; keep pending")
            if game_day_key() != day:
                raise RuntimeError("game day changed; keep pending")
            logger.event(action="batch_accounting_baseline", original_balances=receipt["home_balances"],
                         balances=balances, home=[sample[2] for sample in homes], fee_post=fee_post)
            _open(hwnd, logger)
            logger.event(action="batch_accounting_resume", reserved_at=receipt["reserved_at"], claim_input=False)
            accounting = {**receipt, "reconciliation": "same_day_readonly", "fee_post": fee_post,
                          "accounting_home_before": [sample[2] for sample in homes], "accounting_balances": balances}
            return _account_batch(hwnd, logger, accounting, STATE_ROOT / day / "batch.json", day)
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
        image, details = _open(hwnd, logger)
        rows = hunt_rows(image, details["texts"])
        if (rows and rows["狩猎场"] != 160) or compact_hunt_rows(details["texts"], business_only=True) is not None:
            ok, reason = return_from_settlement(hwnd, image, logger=logger)
            if not ok:
                raise RuntimeError(reason)
            return _done(logger, "skipped:reordered list requires individual claims; no batch intent/input")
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
        _, after = _wait(hwnd, logger, "batch-after", _page("daily"))
        # Dismissing the reward can leave us at the bottom. The helper heading
        # only selects the order. Both sections still need a settled layout
        # and two fresh samples, including the full locked-helper check.
        claims_first = "助手工作情况" in _list_anchors(after["texts"])
        return _account_batch(hwnd, logger, record, path, day, claims_first=claims_first)
    except Exception as exc:
        logger.failure(str(exc))
        return False, str(exc)
