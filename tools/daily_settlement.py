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
from receipt_scope import ReceiptBlocked, require_receipt_day
from reward_flow import (_recognize_actionable_home, click_ratio_logged, navigate_from_home,
                         prepare_actionable_home, recognize_destination, swipe_ratio_logged,
                         wait_for_recognition)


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
        # A link icon can be joined to the customer heading. Isolate the
        # actual title before using it as a neighbor or a claim anchor.
        title = TITLES["regular_customers"]
        for i, (x, y, text, score) in enumerate(entries):
            if (350 <= x <= 520 and 145 <= y <= 1080 and title in text and text != title
                    and _field(image, [], title, (350, round(y) - 22, 522, round(y) + 22))):
                entries[i] = (x, y, title, score)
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


HUNT_HEADINGS = ("狩猎场", "哥布林遗迹", "史莱姆王国", "圣石洞穴")
CUSTOMER_NEIGHBOR_HEADINGS = (*HUNT_HEADINGS, TITLES["restaurant_income"],
                             TITLES["fishing_basket"], "任务奖励", "玩法奖励",
                             r"免费抽抽乐[一－—-]服装", r"免费抽抽乐[一－—-]装备")


def hunt_rows(image, entries):
    """Locate the contiguous complete battle rows in either settlement order."""
    from PIL import ImageOps
    def heading(text, y):
        if _one(entries, text, (350, y - 30, 510, y + 30)):
            return True
        crop = ImageOps.autocontrast(image.crop((353, y - 22, 355 + 31 * len(text), y + 22)).convert("L")).convert("RGB")
        return bool(_crop_text(crop, (0, 0, crop.width, crop.height), text))
    matching = []
    for start in (160, 304, 448, 592):
        rows = {title: start + index * 144 for index, title in enumerate(HUNT_HEADINGS)}
        if all(heading(title, y) for title, y in rows.items()):
            matching.append(rows)
    return matching[0] if len(matching) == 1 else {}


def compact_hunt_rows(entries, *, business_only=False, image=None):
    """Prove active slots at the top; trailing completed hunts add no action slots."""
    rows = _customer_scan_rows(entries)
    income = rows.get(TITLES["restaurant_income"])
    if income is None:
        return None
    visible = {title: rows[title] for title in HUNT_HEADINGS if title in rows}
    if abs(income - 160) <= 4:
        hunts = {}
    elif abs(income - 304) <= 4 and abs(visible.get("圣石洞穴", 0) - 160) <= 4:
        hunts = {"圣石洞穴": 160}
    else:
        return None
    # Require an uninterrupted sequence, including the row below the basket.
    following = [TITLES["fishing_basket"]]
    if TITLES["regular_customers"] in rows:
        following.insert(0, TITLES["regular_customers"])
    for index, title in enumerate(following, 1):
        if abs(rows.get(title, 0) - income - 144 * index) > 5:
            return None
    next_y = income + 144 * (len(following) + 1)
    rewards = ("任务奖励", "玩法奖励", r"免费抽抽乐[一－—-]服装", r"免费抽抽乐[一－—-]装备")
    if not any(abs(rows.get(title, 0) - next_y) <= 5 for title in rewards):
        return None
    trailing = sorted(y for title, y in visible.items() if title not in hunts)
    if business_only:
        return hunts if all(y >= next_y + 137 for y in trailing) else None
    for y in trailing:
        while any(abs(rows.get(title, 0) - next_y) <= 5 for title in rewards):
            next_y += 144
        if (image is None or abs(y - next_y) > 5
                or not _field(image, entries, "0次", (1550, y - 25, 1690, y + 25))
                or not _field(image, entries, "完成", (2070, y + 25, 2165, y + 65))):
            return None
        next_y += 144
    return hunts


def business_at_top(image, entries):
    return compact_hunt_rows(entries, business_only=True) is not None or bool(hunt_rows(image, entries))


def _customer_neighbors(entries, y):
    titles = [(text, position) for x, position, text, score in entries
              if 330 <= x <= 720 and 145 <= position <= 1080 and score >= .90
              and re.fullmatch("|".join(CUSTOMER_NEIGHBOR_HEADINGS), text)]
    before = [text for text, position in titles if abs(position - (y - 144)) <= 7]
    after = [text for text, position in titles if abs(position - (y + 144)) <= 7]
    return (before[0], after[0]) if len(before) == len(after) == 1 and before != after else None


def _customer_neighbors_joined(entries, neighbors):
    if not neighbors:
        return False
    rows = [[y for x, y, text, score in entries if 330 <= x <= 720 and 145 <= y <= 1080
             and score >= .90 and text == heading] for heading in neighbors]
    return all(len(row) == 1 for row in rows) and 137 <= rows[1][0] - rows[0][0] <= 151


def read_business_item(image, item, details, *, scrolled=False, customer_neighbors=None):
    """Only complete rows at the demonstrated top of the list grant input."""
    entries = details["texts"]
    if not scrolled and not business_at_top(image, entries):
        raise ValueError("business list is not at verified top")
    target = _title(entries, item)
    if target is None:
        # After claiming customers their entire row disappears. A complete,
        # adjacent income/basket pair proves absence; a missing OCR alone does not.
        income, basket = _title(entries, "restaurant_income"), _title(entries, "fishing_basket")
        if item == "regular_customers":
            if ((income and basket and income[1] > 590 and 138 <= basket[1] - income[1] <= 150)
                    or _customer_neighbors_joined(entries, customer_neighbors)):
                return {"status": "absent"}
        raise ValueError("item missing, ambiguous or partially visible")
    _, y = target
    if item == "regular_customers" and _field(image, entries, "完成", (2070, y + 25, 2165, y + 65)):
        if not _field(image, entries, "常客", (300, y + 25, 390, y + 70)):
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
            # A narrow leading digit can be detected twice in the 3x crop.
            # Keep whitespace on both sides and require one complete reading.
            crop = image.crop((485, round(y) + 23, 635, round(y) + 70)).resize((300, 94))
            timer = _one(_entries(crop), r"\d{2}:\d{2}:\d{2}", (0, 0, crop.width, crop.height))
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


class SettlementNetworkTimeout(RuntimeError):
    """A confirmed server timeout cannot be retried as a dropped navigation click."""

    def __init__(self, label):
        super().__init__(f"{label} interrupted by network_timeout; no input retry")


def _wait(hwnd, logger, label, recognize):
    # The shared poller caps ordinary loading at ten minutes.
    def destination(image):
        return recognize_destination(image, recognize)
    ok, image, details = wait_for_recognition(hwnd, logger=logger, label=label,
                                               recognize=destination, timeout=35)
    if not ok:
        if details.get("state") == "network_timeout":
            raise SettlementNetworkTimeout(label)
        raise RuntimeError(label + " unverified; no input retry")
    return image, details


def _open(hwnd, logger, dry_run=False, *, for_restaurant=False):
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
            if details.get("state") == "network_timeout":
                raise SettlementNetworkTimeout("daily-settlement entry")
            raise RuntimeError("daily-settlement entry unverified")
    if not dry_run:
        entries = details["texts"]
        # Avoid resetting an already open list. Its consumers still verify their own rows.
        income = _title(entries, "restaurant_income")
        restaurant_visible = income and (for_restaurant or abs(income[1] - 160) <= 3)
        if not restaurant_visible and not business_at_top(image, entries):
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
    def position(texts):
        target = _title(texts, "restaurant_income")
        if target:
            for item in ("regular_customers", "fishing_basket"):
                neighbor = _title(texts, item)
                if neighbor and 138 <= neighbor[1] - target[1] <= 150:
                    return round(target[1]), item, round(neighbor[1])
        return None

    if not _title(details["texts"], "restaurant_income"):
        raise RuntimeError("complete restaurant income heading unverified")
    previous = position(details["texts"])

    def stable(frame):
        nonlocal previous
        state, fresh = recognize_settlement_page(frame)
        same_source = state == "daily" and fresh["resources"] == details["resources"]
        current = position(fresh["texts"]) if same_source else None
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
        image, details = _open(hwnd, logger, dry_run, for_restaurant=True)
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
            except SettlementNetworkTimeout:
                raise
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
        kinds = _field(image, entries, r"获得([1-9]\d?)种", (1050, 435, 1260, 480))
        # The dimmed task row can still be read just above the return prompt.
        ok = (kinds is not None and bool(_field(image, entries, "REWARD", (1070, 365, 1300, 430),
                                                crop_box=(1035, 360, 1270, 435)))
              and bool(_field(image, entries, "点击画面即可返回。", (1035, 1170, 1280, 1210))))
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
            raise ReceiptBlocked(f"completed settlement evidence missing: {path}")
        if item == "batch" and record.get("mode") == "zero_price_claims":
            if (record.get("fee") != 0 or record.get("fee_verified") is not True
                    or len(record.get("home", [])) != 2 or len(record.get("post_business", [])) != 2
                    or not all(Path(p).is_file() for p in [*record["home"], *record["post_business"]])):
                raise ReceiptBlocked(f"completed batch accounting/home evidence missing: {path}")
            if "post_customers" in record and (len(record["post_customers"]) != 2
                    or not all(Path(p).is_file() for p in record["post_customers"])):
                raise ReceiptBlocked(f"completed reordered batch customer evidence missing: {path}")
            if record.get("reconciliation") == "same_day_readonly":
                fee_post = record.get("fee_post", [])
                baseline = record.get("accounting_home_before", [])
                if (len(fee_post) != 2 or len(baseline) != 2 or len(record.get("accounting_balances", [])) != 3
                        or not all(Path(p).is_file() for p in [*fee_post, *baseline])):
                    raise ReceiptBlocked(f"completed batch reconciliation evidence missing: {path}")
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
    """Share a receipt across components within its original daily reset."""
    day = game_day_key()
    check_batch_scope(day, STATE_ROOT)
    path = STATE_ROOT / day / "batch.json"
    current = _load_record(path, day, "batch")
    if current and current["status"] != "completed":
        # The owner remains able to attempt same-day read-only reconciliation.
        raise ReceiptBlocked(unresolved_settlement_reason(path, current, day))
    return bool(current and item in current.get("coverage", []))


def check_batch_scope(day, root):
    for path in root.glob("*/batch.json"):
        prior_day = path.parent.name
        require_receipt_day(prior_day, day)
        if prior_day == day:
            continue
        earlier = json.loads(path.read_text(encoding="utf-8"))
        if (earlier.get("version") != 1 or earlier.get("game_day") != prior_day
                or earlier.get("item") != "batch" or earlier.get("status") not in {"completed", "action_pending"}):
            raise ReceiptBlocked(f"invalid prior batch identity: {path}")
        if earlier["status"] == "action_pending" and (
                earlier.get("mode") != "zero_price_claims" or earlier.get("fee") != 0):
            raise ReceiptBlocked(unresolved_settlement_reason(path, earlier, day))


def _sample(hwnd, logger, item, label, *, scrolled=False, customer_neighbors=None):
    image = safe_capture_client(hwnd, logger=logger)
    state, details = recognize_settlement_page(image)
    path = logger.save_image(image, label + ".png")
    if state != "daily":
        raise RuntimeError("settlement page unverified; no claim")
    row = (read_business_item(image, item, details, scrolled=True, customer_neighbors=customer_neighbors)
           if scrolled else read_business_item(image, item, details))
    logger.event(action="settlement_sample", item=item, row=row,
                 resources=details["resources"], screenshot=str(path))
    return image, details, row, str(path.resolve())


def _customer_scan_rows(entries):
    """Collect complete, uniquely recognized headings for list coverage."""
    patterns = (*CUSTOMER_NEIGHBOR_HEADINGS, TITLES["regular_customers"], "助手工作情况")
    headings = {}
    for x, y, text, score in entries:
        limit = 1100 if text == "助手工作情况" else 1080
        if 330 <= x <= 720 and 145 <= y <= limit and score >= .90:
            for pattern in patterns:
                if re.fullmatch(pattern, text):
                    if pattern in headings:
                        return {}
                    headings[pattern] = round(y)
                    break
    return headings


def _locked_list_end(image, y):
    return bool(_crop_text(image, (300, y + 35, 940, y + 75),
                           "在.*奇幻广场.*领地中为助手分配工作后解锁。"))


def _customer_list_covers_absence(start, edges):
    """Every known non-customer row must link from the verified top to the helper."""
    required = {*CUSTOMER_NEIGHBOR_HEADINGS, "助手工作情况"}
    current, seen = start, set()
    while current in required - seen:
        seen.add(current)
        if current == "助手工作情况":
            return seen == required
        destinations = edges.get(current, set())
        if len(destinations) != 1:
            return False
        current = next(iter(destinations))
    return False


def _show_customers(hwnd, image, details, logger, *, neighbors=None):
    """Read a full customer row or prove absence across overlapping list views."""
    def read(frame, info):
        try:
            read_business_item(frame, "regular_customers", info, scrolled=True, customer_neighbors=neighbors)
        except ValueError:
            return False
        return True

    if read(image, details):
        return image, details
    if not business_at_top(image, details["texts"]):
        raise RuntimeError("customer scroll source unverified")
    resources = details["resources"]
    previous = _customer_scan_rows(details["texts"])
    start = next((name for name, y in previous.items() if abs(y - 160) <= 5), None)
    edges = {}
    customer_seen = False

    def observe(rows):
        nonlocal customer_seen
        customer_seen |= TITLES["regular_customers"] in rows
        ordered = sorted(rows.items(), key=lambda entry: entry[1])
        for (first, y), (second, next_y) in zip(ordered, ordered[1:]):
            if 137 <= next_y - y <= 151:
                edges.setdefault(first, set()).add(second)

    observe(previous)
    for attempt in range(3):
        swipe_ratio_logged(hwnd, image, (1000 / 2304, 870 / 1296), (1000 / 2304, 560 / 1296),
                           key=f"settlement_reordered_customers_{attempt}", logger=logger,
                           foreground=True, duration=.6)
        earlier = None
        earlier_frame = None

        def settled(frame):
            nonlocal earlier, earlier_frame
            state, info = recognize_settlement_page(frame)
            if state != "daily" or info["resources"] != resources:
                earlier = earlier_frame = None
                return False, info
            rows = _customer_scan_rows(info["texts"])
            stable = (earlier is not None and len(rows) >= 2 and rows.keys() == earlier.keys()
                      and all(abs(y - earlier[name]) <= 3 for name, y in rows.items()))
            first, first_rows = earlier_frame, earlier
            earlier, earlier_frame = rows, frame
            if not stable:
                return False, info
            overlap = set(rows).intersection(previous)
            shifts = [previous[name] - rows[name] for name in overlap]
            contiguous = len(overlap) >= 2 and max(shifts) - min(shifts) <= 6 and min(shifts) >= -3
            if read(frame, info):
                return True, info
            if contiguous:
                observe(rows)
            end = rows.get("助手工作情况")
            if (contiguous and not customer_seen and end and _customer_list_covers_absence(start, edges)
                    and _locked_list_end(first, first_rows["助手工作情况"]) and _locked_list_end(frame, end)):
                paths = [str(logger.save_image(item, f"customer-list-absent-{index}.png").resolve())
                         for index, item in enumerate((first, frame), 1)]
                logger.event(action="customer_list_absent", screenshot_paths=paths, rows=rows)
                return True, {**info, "customer_scan_post": paths}
            return True, info

        image, details = _wait(hwnd, logger, "settlement-customers-visible", settled)
        if details.get("customer_scan_post") or read(image, details):
            return image, details
        previous = _customer_scan_rows(details["texts"])
    raise RuntimeError("customer row or continuous settlement list unverified")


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


def _claim_item(hwnd, logger, item, path, day, *, scrolled=False):
    neighbors = None
    def sample(label):
        if scrolled:
            return _sample(hwnd, logger, item, label, scrolled=True, customer_neighbors=neighbors)
        return _sample(hwnd, logger, item, label)
    samples = [sample(f"{item}-before-{i}") for i in (1, 2)]
    image, details, row, screenshot = samples[-1]
    first = samples[0]
    if first[1]["resources"] != details["resources"] or not same_business_source(first[2], row):
        raise RuntimeError("inconsistent source; no claim")
    if row["status"] in {"absent", "empty"}:
        return False
    if scrolled and item == "regular_customers":
        neighbors = _customer_neighbors(details["texts"], row["title_y"])
        if not neighbors or neighbors != _customer_neighbors(first[1]["texts"], first[2]["title_y"]):
            raise RuntimeError("customer neighboring rows not verified before input")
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
    after_image, after_page = _wait(hwnd, logger, item + "-after", _page("daily"))
    if scrolled and item == "regular_customers":
        _, after_page = _show_customers(hwnd, after_image, after_page, logger, neighbors=neighbors)
        scan_post = after_page.get("customer_scan_post")
        if scan_post:
            if after_page["resources"] != details["resources"]:
                raise RuntimeError("resources changed after single settlement; pending, no replay")
            record.update(status="completed", post=scan_post, verified_at=datetime.now(GAME_ZONE).isoformat())
            _write_record(path, record)
            return True
    post = []
    for index in (1, 2):
        _, after, changed, capture = sample(f"{item}-post-{index}")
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
        # Settle only what the current rows actually offer. Older records are retained.
        for prior in STATE_ROOT.glob("*/*.json"):
            if prior.stem in ITEMS:
                require_receipt_day(prior.parent.name, day)
        records = {item: _load_record(STATE_ROOT / day / (item + ".json"), day, item) for item in ITEMS}
        if any(record and record["status"] == "action_pending" for record in records.values()):
            # Only capture for accounting. Never dismiss, navigate or re-send.
            hwnd = find_game_window()
            if hwnd:
                image = safe_capture_client(hwnd, logger=logger)
                logger.save_image(image, "pending-readonly.png")
            raise ReceiptBlocked("settlement input pending; read-only accounting required, no replay or legacy fallback")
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
        opened = _open(hwnd, logger, dry_run)
        if dry_run:
            return True, "dry-run business settlement; no input or journal write"
        image, details = opened
        claimed = []
        rows = hunt_rows(image, details["texts"])
        reordered = (rows.get("狩猎场", 160) != 160
                     or compact_hunt_rows(details["texts"], business_only=True) is not None)
        items = ("restaurant_income", "fishing_basket", "regular_customers") if reordered else ITEMS
        for item in items:
            if covered[item] or records[item] is not None:
                continue
            path = STATE_ROOT / day / (item + ".json")
            if reordered and item == "regular_customers":
                current = safe_capture_client(hwnd, logger=logger)
                state, fresh = recognize_settlement_page(current)
                if state != "daily" or not business_at_top(current, fresh["texts"]):
                    raise RuntimeError("customer scroll source unverified")
                _, customer_details = _show_customers(hwnd, current, fresh, logger)
                if not customer_details.get("customer_scan_post") and _claim_item(
                        hwnd, logger, item, path, day, scrolled=True):
                    claimed.append(item)
            elif _claim_item(hwnd, logger, item, path, day):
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
