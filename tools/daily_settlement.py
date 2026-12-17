"""PC daily-settlement business rewards and shared receipt guards."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path

import numpy as np

from chapter_collection import _crop_text, _entries as _ocr_entries, _one, _write_record, game_day_key, GAME_ZONE
from free_gacha import RunLogger, safe_capture_client
from open_game import find_game_window
from quick_hunt import _rice_ocr_engine
from reward_flow import (_recognize_actionable_home, click_ratio_logged, navigate_from_home,
                         prepare_actionable_home, wait_for_recognition)


STATE_ROOT = Path(__file__).resolve().parents[1] / "state/daily_settlement"
ITEMS = ("restaurant_income", "regular_customers", "fishing_basket")
TITLES = {"restaurant_income": r"Lv\.30餐馆营业额现状",
          "regular_customers": "格鲁菲餐厅", "fishing_basket": r"Lv\.3渔笼收获情况"}
NUMBER = r"0|[1-9]\d{0,2}(?:,\d{3})*"
# The displayed cap can change, and carried balances can exceed it.
# Only settlement_hunt.resource_values validates capacities for spending.
RESOURCE_COUNTER = r"(?:0|[1-9]\d{0,2})/[1-9]\d{0,2}"


def _entries(image):
    # The PC settlement UI is upright. Automatic rotation can invert a whole
    # fraction even on an isolated crop. Keep the shared OCR engine unchanged.
    return _ocr_entries(image, engine=_rice_ocr_engine())


def _field(image, entries, pattern, box, *, crop_box=None):
    """Re-read a complete isolated field when full-frame OCR merges or drops it."""
    value = _one(entries, pattern, box)
    if value is not None:
        return value
    from PIL import ImageOps
    crop = ImageOps.autocontrast(image.crop(crop_box or box).convert("L")).convert("RGB")
    for scale in (3, 2):
        enlarged = crop.resize((crop.width * scale, crop.height * scale))
        value = _one(_entries(enlarged), pattern, (0, 0, enlarged.width, enlarged.height))
        if value is not None:
            return value
    return None


def _bright(image, box):
    pixels = np.asarray(image.convert("RGB").crop(box))
    return float(np.mean(np.min(pixels, axis=2) > 210))


def recognize_settlement_page(image):
    """Navigation identity only. Resources never authorize a battle or batch."""
    if image.size != (2304, 1296):
        return "unknown", {"error": "unverified client size"}
    try:
        title = _crop_text(image, (337, 25, 545, 95), r"每日结算|挑战玩法")
        if title is None:
            return "unknown", {"error": "settlement title missing"}
        if _bright(image, (203, 49, 216, 73)) < .20:
            return "unknown", {"error": "back control obscured"}
        entries = _entries(image)
        details = {"texts": entries}
        if any(re.search(r"购买|充值|不足|取消|确认|REWARD|点击画面|(?<!未)拥有|指南|自动派遣|正在进行每日结算", text)
               for _, _, text, score in entries if score >= .55):
            return "unknown", {**details, "error": "overlay or unsafe dialog"}
        # OCR-centre gates are narrower than the printed fields. Re-read each
        # entire pill so a larger balance can never lose a leading digit. Any
        # recognized currency glyph still fails the unique numeric-field rule.
        values = [_field(image, entries, pattern, box, crop_box=crop) for pattern, box, crop in (
            (NUMBER, (1480, 35, 1620, 90), (1480, 35, 1680, 90)),
            (RESOURCE_COUNTER, (1680, 35, 1810, 90), (1665, 35, 1840, 90)),
            (RESOURCE_COUNTER, (1860, 35, 1965, 90), (1833, 35, 1980, 90)))]
        missing = [name for name, value in zip(("potion", "rice", "torch"), values) if value is None]
        if not _one(entries, "持有物资", (1990, 30, 2140, 90)):
            missing.append("持有物资")
        if missing:
            return "unknown", {**details, "error": "resource counters unverified", "missing_fields": missing}
        resources = tuple(value.group() for value in values)
        if title.group() == "挑战玩法":
            return "challenge", {**details, "resources": resources}
        if not _one(entries, "一键进行", (1740, 1195, 1960, 1260)):
            from PIL import ImageOps
            footer = ImageOps.autocontrast(image.crop((1840, 1205, 2000, 1255)).convert("L")).convert("RGB")
            if not _crop_text(footer, (0, 0, footer.width, footer.height), "一键进行"):
                return "unknown", {**details, "error": "batch footer missing or obscured"}
        return "daily", {**details, "resources": resources}
    except Exception as exc:
        return "unknown", {"error": repr(exc)}


def _title(entries, item):
    matches = [(x, y) for x, y, text, score in entries
               if 350 <= x <= 720 and 145 <= y <= 1080 and score >= .90
               and re.fullmatch(TITLES[item], text)]
    return matches[0] if len(matches) == 1 else None


def free_hand_errors(image, y):
    """Align the fixed button art locally when its OCR title centre jitters."""
    from PIL import Image
    source = image.convert("RGB")
    candidates = [np.asarray(source.crop((2080, round(y) - 12 + shift, 2155, round(y) + 30 + shift)),
                             dtype=float) for shift in range(-3, 4)]
    errors = []
    for name in ("settlement-free-hand.png", "settlement-disabled-hand.png"):
        with Image.open(Path(__file__).parent / "assets" / name) as ref:
            template = np.asarray(ref.convert("RGB"), dtype=float)
        errors.append(min(float(np.abs(actual - template).mean()) for actual in candidates))
    return errors


def business_at_top(image, entries):
    """List position is independent of a grey reward action's OCR confidence."""
    from PIL import ImageOps
    def heading(text, y):
        if _one(entries, text, (350, y - 30, 510, y + 30)):
            return True
        crop = ImageOps.autocontrast(image.crop((353, y - 22, 355 + 31 * len(text), y + 22)).convert("L")).convert("RGB")
        return bool(_crop_text(crop, (0, 0, crop.width, crop.height), text))
    return heading("狩猎场", 160) and heading("圣石洞穴", 592)


def read_business_item(image, item, details):
    """Only complete rows at the demonstrated top of the list grant input."""
    entries = details["texts"]
    if not business_at_top(image, entries):
        raise ValueError("business list is not at verified top")
    return _business_row(image, item, entries)


def _business_row(image, item, entries):
    target = _title(entries, item)
    if target is None:
        # After claiming customers their entire row disappears. A complete,
        # adjacent income/basket pair proves absence; a missing OCR alone does not.
        income, basket = _title(entries, "restaurant_income"), _title(entries, "fishing_basket")
        if item == "regular_customers" and income and basket and 138 <= basket[1] - income[1] <= 150:
            return {"status": "absent"}
        raise ValueError("item missing, ambiguous or partially visible")
    _, y = target
    if item == "regular_customers" and _one(entries, "完成", (2070, y + 25, 2165, y + 65)):
        if not _one(entries, "常客", (300, y + 25, 390, y + 70)):
            raise ValueError("completed customer context missing")
        return {"status": "absent", "title_y": round(y)}
    action = "回收" if item == "fishing_basket" else "结算"
    if not _field(image, entries, action, (2070, round(y) + 25, 2165, round(y) + 65)):
        raise ValueError("single-item action missing")
    # This strip is inside the free hand-icon button, above its action label.
    # A numeric cost/icon added to a future button invalidates the observed art.
    error, disabled_error = free_hand_errors(image, y)
    median = float(np.median(np.asarray(image.convert("L").crop((2080, y, 2155, y + 25)))))
    ready = error < 12 and median >= 180
    disabled = disabled_error < 12 and 50 <= median <= 130
    if not ready and not disabled:
        raise ValueError("free hand button not verified; cost unknown")
    result = {"status": "ready" if ready else "empty", "point": (2117, round(y) + 28),
              "title_y": round(y), "button_error": error}
    if item == "regular_customers":
        if not _one(entries, "常客", (300, y + 25, 390, y + 70)):
            raise ValueError("customer context missing")
    else:
        timer = _crop_text(image, (490, round(y) + 23, 625, round(y) + 70), r"\d{2}:\d{2}:\d{2}")
        if timer is None:
            raise ValueError("complete accumulation timer missing")
        hours, minutes, seconds = map(int, timer.group().split(":"))
        if hours > 24 or minutes > 59 or seconds > 59:
            raise ValueError("invalid accumulation timer")
        result["seconds"] = hours * 3600 + minutes * 60 + seconds
    return result


def _page(expected):
    def recognize(image):
        state, details = recognize_settlement_page(image)
        return state == expected, {**details, "state": state}
    return recognize


def _click(hwnd, image, point, key, logger):
    click_ratio_logged(hwnd, image, (point[0] / 2304, point[1] / 1296), key=key, logger=logger)


def _wait(hwnd, logger, label, recognize):
    # The shared poller caps ordinary loading at ten minutes.
    from free_gacha import classify_state
    def destination(image):
        ok, details = recognize(image)
        if not ok:
            state, _ = classify_state(image)
            details = {**details, "network_loading": state in {"loading", "restaurant_loading"}}
        return ok, details
    ok, image, details = wait_for_recognition(hwnd, logger=logger, label=label,
                                               recognize=destination, timeout=35)
    if not ok:
        raise RuntimeError(label + " unverified; no input retry")
    return image, details


def _open(hwnd, logger, dry_run=False):
    image = safe_capture_client(hwnd, logger=logger)
    state, details = recognize_settlement_page(image)
    if state != "daily":
        ok, image, reason = prepare_actionable_home(hwnd, logger=logger, dry_run=dry_run)
        if not ok:
            raise RuntimeError(reason)
        entry = _crop_text(image, (140, 335, 260, 385), "每日结算")
        if entry is None:
            raise RuntimeError("home daily-settlement entry not verified")
        if dry_run:
            return image, {}
        # Navigation may be dropped; the helper permits one retry only after
        # freshly confirming the actionable home, never on an unknown page.
        ok, image, details = navigate_from_home(
            hwnd, image, (197 / 2304, 309 / 1296), key="daily_settlement_entry",
            recognize=_page("daily"), label="settlement-entry", logger=logger, attempts=2)
        if not ok:
            raise RuntimeError("daily-settlement entry unverified")
    if not dry_run:
        entries = details["texts"]
        # A reordered first row needs no tab reset. This only suppresses
        # navigation; the restaurant link and claim paths verify their own rows.
        income = _title(entries, "restaurant_income")
        if not _one(entries, "狩猎场", (340, 130, 450, 185)) and not (income and abs(income[1] - 160) <= 3):
            _click(hwnd, image, (209, 180), "daily_settlement_reset_tab", logger)
            image, details = _wait(hwnd, logger, "settlement-top", _page("daily"))
    return image, details


def open_daily_settlement(*, dry_run, log_root):
    logger = RunLogger(log_root, annotate_clicks=True)
    try:
        hwnd = find_game_window()
        if not hwnd:
            raise RuntimeError("game window not found")
        _open(hwnd, logger, dry_run)
        return True, "daily settlement opened" if not dry_run else "dry-run; no input"
    except Exception as exc:
        logger.failure(str(exc))
        return False, str(exc)


def return_from_settlement(hwnd, image, *, logger):
    state, _ = recognize_settlement_page(image)
    if state not in {"daily", "challenge"}:
        return False, "settlement back control unverified; no input"
    _click(hwnd, image, (208, 60), "settlement_return_home", logger)
    try:
        _wait(hwnd, logger, "settlement-home", _recognize_actionable_home)
        return True, "returned to real_home"
    except RuntimeError as exc:
        return False, str(exc)


def _restaurant_link(hwnd, image, details, logger, label):
    """Return only the restaurant link position, never a claimable row."""
    entries = details.get("texts", [])
    income = _title(entries, "restaurant_income")
    if not income or business_at_top(image, entries):
        return image, details, read_business_item(image, "restaurant_income", details)["title_y"]

    # Completed hunts can move below the business rows. Verify the visible
    # restaurant and its neighbour twice without changing receipt eligibility.
    def position(frame, texts):
        target = _title(texts, "restaurant_income")
        if not target:
            return None
        for item in ("regular_customers", "fishing_basket"):
            neighbour = _title(texts, item)
            if neighbour and 138 <= neighbour[1] - target[1] <= 150:
                row = _business_row(frame, "restaurant_income", texts)
                return row["title_y"], item, round(neighbour[1])
        return None

    previous = position(image, entries)

    def stable(frame):
        nonlocal previous
        state, fresh = recognize_settlement_page(frame)
        same_source = state == "daily" and fresh["resources"] == details["resources"]
        current = position(frame, fresh["texts"]) if same_source else None
        ok = (current is not None and previous is not None and current[1] == previous[1]
              and all(abs(current[i] - previous[i]) <= 3 for i in (0, 2)))
        previous = current
        return ok, {**fresh, "restaurant_link": current}

    frame, fresh = _wait(hwnd, logger, label, stable)
    return frame, fresh, fresh["restaurant_link"][0]


def enter_settlement_restaurant(*, dry_run, log_root):
    logger = RunLogger(log_root, annotate_clicks=True)
    try:
        hwnd = find_game_window()
        if not hwnd:
            raise RuntimeError("game window not found")
        image, details = _open(hwnd, logger, dry_run)
        if dry_run:
            return True, "dry-run restaurant navigation; no input"
        image, details, link_y = _restaurant_link(hwnd, image, details, logger, "restaurant-link")
        from restaurant_decor import recognize_decor_balance
        def destination(frame):
            reading, info = recognize_decor_balance(frame)
            return reading is not None, {**info, "reading": reading}
        resources = details["resources"]
        for attempt in range(2):
            _click(hwnd, image, (666, link_y), "settlement_restaurant_arrow" + ("_recovery" if attempt else ""), logger)
            try:
                _wait(hwnd, logger, "settlement-restaurant", destination)
                return True, "restaurant entered without claiming"
            except RuntimeError:
                if attempt:
                    raise
                image = safe_capture_client(hwnd, logger=logger)
                found, info = destination(image)
                capture = logger.save_image(image, "restaurant-retry-source.png")
                logger.event(action="restaurant_retry_destination", found=found, details=info, screenshot=str(capture))
                if found:
                    return True, "restaurant entered without claiming"
                state, fresh = recognize_settlement_page(image)
                if state != "daily" or fresh["resources"] != resources:
                    raise RuntimeError("restaurant destination/source unverified; no retry")
                image, fresh, changed_y = _restaurant_link(hwnd, image, fresh, logger, "restaurant-link-retry")
                if abs(changed_y - link_y) > 3:
                    raise RuntimeError("restaurant row moved; no retry")
                link_y = changed_y
    except Exception as exc:
        logger.failure(str(exc))
        return False, str(exc)


def recognize_business_reward(image):
    if image.size != (2304, 1296):
        return False, {}
    try:
        entries = _ocr_entries(image)
        kinds = _one(entries, r"获得([1-9]\d?)种", (1050, 435, 1260, 480))
        ok = (kinds is not None and bool(_one(entries, "REWARD", (1070, 365, 1300, 430)))
              and bool(_one(entries, ".*点击画面即可返回。", (970, 1150, 1330, 1220))))
        return ok, {"kinds": int(kinds.group(1)) if kinds else None, "texts": entries}
    except Exception as exc:
        return False, {"error": repr(exc)}


def _load_record(path, day, item):
    if not path.exists():
        return None
    record = json.loads(path.read_text(encoding="utf-8"))
    if (record.get("version") != 1 or record.get("game_day") != day or record.get("item") != item
            or record.get("status") not in {"action_pending", "completed"}):
        raise ValueError("invalid settlement record")
    if record["status"] == "completed":
        if (not record.get("reward") or len(record.get("post", [])) != 2
                or not all(Path(p).is_file() for p in [record["reward"], *record["post"]])):
            raise ValueError("completed settlement evidence missing")
        if item == "batch" and record.get("mode") == "zero_price_claims":
            if (record.get("fee") != 0 or record.get("fee_verified") is not True
                    or len(record.get("home", [])) != 2 or len(record.get("post_business", [])) != 2
                    or not all(Path(p).is_file() for p in [*record["home"], *record["post_business"]])):
                raise ValueError("completed batch accounting/home evidence missing")
            if record.get("reconciliation") == "same_day_readonly":
                fee_post = record.get("fee_post", [])
                baseline = record.get("accounting_home_before", [])
                if (len(fee_post) != 2 or len(baseline) != 2 or len(record.get("accounting_balances", [])) != 3
                        or not all(Path(p).is_file() for p in [*fee_post, *baseline])):
                    raise ValueError("completed batch reconciliation evidence missing")
    return record


def unresolved_settlement_reason(path, record, day):
    """Report the same batch blocker at the owner and its component entries."""
    batch = path.name == "batch.json"
    kind = "batch" if batch else "settlement"
    reason = "read-only accounting required"
    if batch and path.parent.name != day:
        reason = "cross-day batch accounting unavailable"
    context = (f"{kind} input unresolved; {reason}, never replay; "
               f"journal={path}; day={record.get('game_day')}; status={record.get('status')}; "
               f"reserved_at={record.get('reserved_at')}; current_day={day}")
    if batch and record.get("mode") == "zero_price_claims":
        # Partial samples can exist in the logs before the final journal write.
        absent = [key for key in ("reward", "post_business", "post", "home") if not record.get(key)]
        context += f"; reward_kinds={record.get('reward_kinds')}; absent_from_journal={absent}"
    return context


def batch_covers(item):
    """All settlement executors share unresolved-batch and coverage gates."""
    day = game_day_key()
    current = None
    for path in STATE_ROOT.glob("*/batch.json"):
        record = _load_record(path, path.parent.name, "batch")
        if record["status"] != "completed":
            raise RuntimeError(unresolved_settlement_reason(path, record, day))
        if path.parent.name == day:
            current = record
    return bool(current and item in current.get("coverage", []))


def _sample(hwnd, logger, item, label):
    image = safe_capture_client(hwnd, logger=logger)
    state, details = recognize_settlement_page(image)
    path = logger.save_image(image, label + ".png")
    if state != "daily":
        raise RuntimeError("settlement page unverified; no claim")
    row = read_business_item(image, item, details)
    logger.event(action="settlement_sample", item=item, row=row,
                 resources=details["resources"], screenshot=str(path))
    return image, details, row, str(path.resolve())


def same_business_source(first, second):
    """Compare business state with bounded native-pixel OCR jitter.

    Each row has already passed its own text, timer and free-button checks.
    Recognition scores/template errors are diagnostics, not business identity.
    """
    if first["status"] != second["status"]:
        return False
    for field in ("title_y", "point"):
        a, b = first.get(field), second.get(field)
        if a is None or b is None:
            if a != b:
                return False
        elif field == "point":
            if len(a) != len(b) or any(abs(x - y) > 3 for x, y in zip(a, b)):
                return False
        elif abs(a - b) > 3:
            return False
    return True


def _claim_item(hwnd, logger, item, path, day):
    samples = [_sample(hwnd, logger, item, f"{item}-before-{i}") for i in (1, 2)]
    image, details, row, screenshot = samples[-1]
    first = samples[0]
    if first[1]["resources"] != details["resources"] or not same_business_source(first[2], row):
        raise RuntimeError("inconsistent source; no claim")
    if row["status"] in {"absent", "empty"}:
        return False
    if "seconds" in row:
        elapsed = row["seconds"] - first[2]["seconds"]
        if not 0 <= elapsed <= 60:
            raise RuntimeError("accumulation changed unexpectedly; no claim")
        if row["seconds"] < 120:
            return False  # Too little accumulation to prove a reset safely.
    if game_day_key() != day:
        raise RuntimeError("game day changed; no claim")
    record = {"version": 1, "game_day": day, "item": item, "status": "action_pending",
              "reserved_at": datetime.now(GAME_ZONE).isoformat(), "before": screenshot,
              "resources": details["resources"], "row": row, "log_root": str(logger.root.resolve())}
    _write_record(path, record, reserve=True)
    if game_day_key() != day:
        raise RuntimeError("game day changed after reservation; no claim")
    _click(hwnd, image, row["point"], "single_" + item, logger)
    # No retries after a reward input, including a lost click or screenshot failure.
    image, reward = _wait(hwnd, logger, item + "-reward", recognize_business_reward)
    record["reward"] = str(logger.save_image(image, item + "-reward-verified.png").resolve())
    record["reward_kinds"] = reward["kinds"]
    _write_record(path, record)
    _click(hwnd, image, (900, 1120), "dismiss_" + item, logger)
    _wait(hwnd, logger, item + "-after", _page("daily"))
    post = []
    for index in (1, 2):
        _, after, changed, capture = _sample(hwnd, logger, item, f"{item}-post-{index}")
        if after["resources"] != details["resources"]:
            raise RuntimeError("resources changed after single settlement; pending, no replay")
        if item == "regular_customers":
            if changed["status"] != "absent":
                raise RuntimeError("customer row not removed; pending, no replay")
        elif changed["seconds"] >= row["seconds"] or changed["seconds"] > 1800:
            raise RuntimeError("accumulation did not reset; pending, no replay")
        post.append(capture)
    record.update(status="completed", post=post, verified_at=datetime.now(GAME_ZONE).isoformat())
    _write_record(path, record)
    return True


def run_settlement_business(*, dry_run, log_root):
    """One independently journaled claim per item/day; never fall back to legacy."""
    logger = RunLogger(log_root, annotate_clicks=True)
    logger.event(action="start", flow="settlement_business", dry_run=dry_run)
    try:
        day = game_day_key()
        covered = {item: batch_covers(item) for item in ITEMS}
        if all(covered.values()):
            from settlement_batch import run_settlement_batch
            return run_settlement_batch(dry_run=dry_run, log_root=logger.root / "batch-receipt")
        # An unresolved dispatch does not become replayable just because 08:00 passed.
        for prior in STATE_ROOT.glob("*/*.json"):
            if prior.parent.name != day and prior.stem in ITEMS:
                old = json.loads(prior.read_text(encoding="utf-8"))
                if old.get("status") != "completed":
                    raise RuntimeError("prior settlement input unresolved; read-only accounting required: " + str(prior))
        records = {item: _load_record(STATE_ROOT / day / (item + ".json"), day, item) for item in ITEMS}
        if any(record and record["status"] == "action_pending" for record in records.values()):
            # Only capture for accounting. Never dismiss, navigate or re-send.
            hwnd = find_game_window()
            if hwnd:
                image = safe_capture_client(hwnd, logger=logger)
                logger.save_image(image, "pending-readonly.png")
            raise RuntimeError("settlement input pending; read-only accounting required, no replay or legacy fallback")
        hwnd = find_game_window()
        if not hwnd:
            raise RuntimeError("game window not found")
        if all(records[item] or covered[item] for item in ITEMS):
            reason = "skipped:all business settlements already verified today"
            if dry_run:
                reason += "; dry-run, no input"
                logger.event(action="stop", result="skipped", reason=reason)
                return True, reason
            image = safe_capture_client(hwnd, logger=logger)
            if not _recognize_actionable_home(image)[0]:
                ok, return_reason = return_from_settlement(hwnd, image, logger=logger)
                if not ok:
                    raise RuntimeError(return_reason)
            logger.event(action="stop", result="skipped", reason=reason)
            return True, reason
        _open(hwnd, logger, dry_run)
        if dry_run:
            return True, "dry-run business settlement; no input or journal write"
        claimed = []
        for item in ITEMS:
            if not covered[item] and records[item] is None and _claim_item(hwnd, logger, item, STATE_ROOT / day / (item + ".json"), day):
                claimed.append(item)
        image = safe_capture_client(hwnd, logger=logger)
        ok, reason = return_from_settlement(hwnd, image, logger=logger)
        if not ok:
            raise RuntimeError(reason)
        reason = "business settlement verified: " + ",".join(claimed) if claimed else "skipped:no unclaimed business rewards"
        logger.event(action="stop", result="success", reason=reason)
        return True, reason
    except Exception as exc:
        logger.failure(str(exc))
        return False, str(exc)
