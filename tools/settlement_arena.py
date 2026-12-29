"""Run Mirror Wars from the live free balance on every visit."""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from chapter_collection import _entries, _one, _crop_text, game_day_key
from daily_settlement import SettlementNetworkTimeout, _bright, _open, _click, _wait, recognize_settlement_page
from free_gacha import RunLogger, _click_ratio, safe_capture_client, classify_state
from game_text_recognition import recognize_arena_season_reward, recognize_return_home_control
from open_game import find_game_window
from reward_flow import wait_for_recognition, wait_for_returned_home

WINE_CAP = 40


def _control(image, box, name):
    """Locate one complete control within its label row, retaining the original error bound."""
    with Image.open(Path(__file__).parent / "assets" / name) as source:
        template = np.asarray(source.convert("RGB"))
    region = np.asarray(image.crop(box).convert("RGB"))
    _, _, (x, y), _ = cv2.minMaxLoc(cv2.matchTemplate(region, template, cv2.TM_SQDIFF))
    h, w = template.shape[:2]
    if np.mean(cv2.absdiff(region[y:y + h, x:x + w], template)) < 8:
        return box[0] + x + w // 2, box[1] + y + h // 2
    return None


def _anchor(entries, label, box):
    if not _one(entries, label, box):
        raise ValueError(f"arena dialog label unverified: {label}")
    left, top, right, bottom = box
    return next((round(x), round(y)) for x, y, _, _ in entries if left <= x <= right and top <= y <= bottom)


def _dialog_buttons(image):
    """Navigation identity only. A failed option reading must not prevent cancellation."""
    if image.size != (2304, 1296):
        raise ValueError("unverified arena size")
    entries = _entries(image)
    _anchor(entries, "自动战斗", (710, 285, 910, 365))
    maximum = _anchor(entries, "MAX", (1410, 725, 1550, 810))
    cancel = _anchor(entries, "取消", (900, 935, 1030, 1020))
    start = _anchor(entries, "战斗开始", (1150, 935, 1275, 1020))
    x, y = cancel
    button = image.crop((x - 60, y - 20, x + 60, y + 20)).convert("L")
    if abs(start[1] - y) > 4 or np.median(np.asarray(button)) < 180:
        raise ValueError("arena dialog buttons obscured or misaligned")
    return entries, cancel, start, maximum


def read_dialog(image):
    entries, _, start, maximum = _dialog_buttons(image)
    # Wrapped explanations shift the upper rows and the footer independently.
    _, free_y = _anchor(entries, "仅使用免费鲜血鸡尾酒", (1240, 285, 1530, 365))
    _, settings_y = _anchor(entries, "设置鲜血鸡尾酒消耗量", (710, 350, 1080, 425))
    _anchor(entries, "自动跳过战斗", (710, 470, 1000, 525))
    _, background_y = _anchor(entries, "后台模式", (710, 560, 940, 655))
    free_box = (1520, free_y - 28, 1610, free_y + 28)
    on = _control(image, free_box, "arena-free-wine-on.png")
    off = _control(image, free_box, "arena-free-wine-off.png")
    if bool(on) == bool(off):
        raise ValueError("free wine switch unknown or ambiguous")
    background = _control(image, (1520, background_y - 20, 1610, background_y + 45), "arena-background-off.png")
    if not background or abs(background[0] - (on or off)[0]) > 4:
        raise ValueError("arena foreground mode unverified")
    y = start[1]
    currency = _control(image, (1275, y - 23, 1307, y + 27), "arena-wine-cost.png")
    if not currency:
        raise ValueError("arena cost currency unknown")
    multiplier = _crop_text(image, (1470, settings_y - 1, 1557, settings_y + 50), "1倍")
    # Grey caption and white count split in OCR; isolate the complete numeric
    # field instead of joining unrelated boxes or lowering its confidence.
    count = _crop_text(image, (1170, y - 171, 1265, y - 111), r"([1-9]\d?)次")
    x = currency[0]
    crop = ImageOps.autocontrast(image.crop((x + 13, y - 25, x + 59, y + 25)).convert("L")).convert("RGB")
    cost = _crop_text(crop, (0, 0, crop.width, crop.height), r"[1-9]\d?")
    wine = _crop_text(image, (1940, 40, 2035, 95), r"(0|[1-9]\d?)/40")
    if not wine:
        wine = _crop_text(image, (1940, 47, 2035, 90), r"(0|[1-9]\d?)/40")
    if not multiplier or not count or not cost or not wine:
        raise ValueError("arena multiplier/count/cost/free balance unverified")
    return dict(free_only=bool(on), count=int(count.group(1)), cost=int(cost.group()), wine=int(wine.group(1)),
                multiplier=1, free_point=on or off, start_point=start, max_point=maximum)


def read_lobby(image, *, state=None):
    if state is None:
        state, _ = classify_state(image)
    if state != "arena_lobby":
        raise ValueError("arena lobby unverified")
    sx, sy = image.width / 2304, image.height / 1296
    wine = _crop_text(image, (round(985 * sx), round(42 * sy), round(1077 * sx), round(95 * sy)),
                      rf"(0|[1-9]\d?)/{WINE_CAP}")
    if not wine:
        raise ValueError("complete arena lobby free wine balance missing")
    # Keep the token amount as diagnostic evidence. Localize the text line
    # without the surrounding HUD, which can split a single amount into boxes.
    try:
        tokens = _crop_text(image, (round(1250 * sx), round(54 * sy), round(1365 * sx), round(85 * sy)),
                            r"0|[1-9]\d{0,2}(?:,\d{3})*")
    except ValueError:
        tokens = None
    return {"wine": int(wine.group(1)), "tokens": int(tokens.group().replace(",", "")) if tokens else None}


def return_arena_home(hwnd, image, logger):
    if classify_state(image)[0] != "arena_lobby":
        raise ValueError("arena lobby unverified")
    found, _ = recognize_return_home_control(image)
    if not found:
        raise RuntimeError("arena home control unverified")
    _click(hwnd, image, (2157, 70), "arena_return_home", logger)
    ok, image, details = wait_for_returned_home(hwnd, logger=logger, label="arena-home", timeout=35)
    if not ok:
        if details["state"] == "network_timeout":
            raise SettlementNetworkTimeout("arena-home")
        raise RuntimeError("arena-home unverified; no input retry")
    return image


def verify_source(first, second):
    fields = ("free_only", "count", "cost", "wine", "multiplier")
    # The start button shows the per-battle wine cost even after selecting MAX.
    if (any(first[k] != second[k] for k in fields) or not second["free_only"]
            or second["multiplier"] != 1 or second["cost"] != 1
            or not 0 < second["count"] <= second["wine"]):
        raise RuntimeError("free battle count/cost not verified; no input")
    for key in ("free_point", "start_point"):
        if any(abs(a - b) > 3 for a, b in zip(first[key], second[key])):
            raise RuntimeError("arena controls moved; no input")


def leave_arena_setup(hwnd, image, state, logger):
    """Cancel setup without starting a battle."""
    def destination(*expected):
        def recognize(frame):
            current, _ = classify_state(frame)
            return current in expected, {"state": current}
        return recognize

    if state == "arena_auto_battle_dialog":
        _, cancel, _, _ = _dialog_buttons(image)
        _click(hwnd, image, cancel, "arena_cancel_setup", logger)
        image, details = _wait(hwnd, logger, "arena-cancelled", destination("arena_battle_prep", "arena_lobby"))
        state = details["state"]
    if state == "arena_battle_prep":
        if image.size != (2304, 1296) or _bright(image, (128, 55, 146, 80)) < .20:
            raise ValueError("arena preparation back control obscured")
        _click(hwnd, image, (137, 67), "arena_leave_prep", logger)
        image, _ = _wait(hwnd, logger, "arena-back-lobby", destination("arena_lobby"))
    elif state != "arena_lobby":
        raise ValueError("arena setup unverified; no input")
    return image


def recognize_arena_rank_confirm(frame):
    # The caller already established rank context. Isolate the current button
    # so partial or merged text cannot authorize an acknowledgement.
    width, height = frame.size
    box = (round(.46 * width), round(.915 * height),
           round(.54 * width), round(.952 * height))
    return bool(_crop_text(frame, box, "确认"))


def _arena_arrival(frame, *, dismissed=()):
    state, evidence = classify_state(frame)
    details = {"state": state}
    if state in dismissed:
        return False, details
    if state == "arena_rank_change":
        details["confirm_verified"] = recognize_arena_rank_confirm(frame)
        return details["confirm_verified"], details
    if state == "arena_lobby":
        ready, details["home_control"] = recognize_return_home_control(frame)
        return ready, details
    if state != "reward_overlay":
        details["network_loading"] = state in {"loading", "restaurant_loading"}
        return False, details

    # The shared overlay classifier also accepts a return hint alone. Only
    # dismiss a season result with complete labels in both of its text regions.
    overlay_text = evidence.get("reward_overlay_text", {})
    details["reward_texts"] = overlay_text.get("texts", {})
    return recognize_arena_season_reward(frame, overlay_text=overlay_text), details


def _enter(hwnd, logger, dry_run):
    image = safe_capture_client(hwnd, logger=logger)
    state, evidence = classify_state(image)
    season_reward = state == "reward_overlay" and recognize_arena_season_reward(
        image, overlay_text=evidence.get("reward_overlay_text", {})
    )
    if state in {"arena_lobby", "arena_rank_change"} or season_reward:
        return None if dry_run else _balance(hwnd, logger)
    if state in {"arena_auto_battle_dialog", "arena_battle_prep"}:
        if dry_run:
            return None
        leave_arena_setup(hwnd, image, state, logger)
        return _balance(hwnd, logger)
    if not dry_run and state in {"arena_repeat_battle_result", "arena_victory_result"}:
        from daily_automation import ensure_home
        ok, reason = ensure_home(timeout=120, log_root=logger.root / "recover")
        if not ok:
            raise RuntimeError(reason)
    image, _ = _open(hwnd, logger, dry_run)
    if dry_run:
        return None
    _click(hwnd, image, (209, 301), "arena_challenge_tab", logger)
    image, _ = _wait(hwnd, logger, "arena-challenge-hub", recognize_challenge_row)
    _click(hwnd, image, (2050, 186), "arena_challenge_entry", logger)
    return _balance(hwnd, logger)


def recognize_challenge_row(image):
    state, details = recognize_settlement_page(image)
    matched = (state == "challenge" and _crop_text(image, (355, 130, 510, 190), "镜中之战")
               and _crop_text(image, (2005, 157, 2145, 220), "立刻前往"))
    return bool(matched), details


def _free_batch(hwnd, logger, log_root, day, wine):
    from daily_arena import enter_battle_prep, open_auto_battle, wait_and_close_repeat_result, leave_arena_victory

    def run(operation, name, **kwargs):
        ok, reason = operation(dry_run=False, log_root=log_root / name, **kwargs)
        if not ok:
            raise RuntimeError(reason)

    def sample(label):
        frame = safe_capture_client(hwnd, logger=logger)
        try:
            return frame, read_dialog(frame)
        except ValueError:
            logger.save_image(frame, f"arena-{label}-rejected.png")
            raise

    run(enter_battle_prep, "prepare")
    run(open_auto_battle, "dialog")
    image, options = sample("options")
    if not options["free_only"]:
        _click(hwnd, image, options["free_point"], "arena_new_free_only", logger)
        image, _ = _wait(hwnd, logger, "arena-free-only", lambda frame: (_read_safe(frame), {}))
        options = read_dialog(image)
    if not options["free_only"] or options["wine"] != wine:
        raise RuntimeError("arena free balance changed before selection")
    if options["count"] < wine:
        _click(hwnd, image, options["max_point"], "arena_free_max", logger)

        def selected(frame):
            try:
                current = read_dialog(frame)
            except ValueError as exc:
                return False, {"error": str(exc)}
            return current["count"] > options["count"], current

        _, first = _wait(hwnd, logger, "arena-max-selected", selected)
    else:
        first = options
    image, second = sample("second")
    verify_source(first, second)
    if second["wine"] != wine or game_day_key() != day:
        raise RuntimeError("arena source/day changed; no battle")
    logger.event(action="arena_free_batch", options=second,
                 source=str(logger.save_image(image, f"arena-free-{wine}-source.png")))
    _click(hwnd, image, second["start_point"], "arena_free_battle", logger)
    run(wait_and_close_repeat_result, "result", require_repeat=True, battle_count=second["count"])
    run(leave_arena_victory, "leave")
    return second["count"] * second["cost"]


def _balance(hwnd, logger, *, label="arena-lobby", timeout=35):
    buttons = {"arena_rank_change": "arena_rank_confirm", "reward_overlay": "reward_overlay_dismiss"}
    dismissed = set()
    previous_wine = None

    def stable_lobby(frame):
        nonlocal previous_wine
        found, details = _arena_arrival(frame, dismissed=dismissed)
        state = details["state"]
        if not found or state != "arena_lobby":
            previous_wine = None
            return found, details
        try:
            balance = read_lobby(frame, state=state)
        except ValueError as exc:
            previous_wine = None
            return False, {**details, "error": str(exc)}
        stable = balance["wine"] == previous_wine
        previous_wine = balance["wine"]
        return stable, {**details, **balance, "stable": stable}

    while True:
        ok, image, details = wait_for_recognition(
            hwnd, logger=logger, label=label, recognize=stable_lobby, timeout=timeout
        )
        state = details["state"]
        if not ok:
            if state == "network_timeout":
                raise SettlementNetworkTimeout(label)
            raise RuntimeError(f"{label} unverified; last state={state}; no input retry")
        if state == "arena_lobby":
            wine = details["wine"]
            logger.event(action="arena_balance", wine=wine, tokens=details["tokens"],
                         screenshot=str(logger.save_image(image, f"arena-balance-{wine}.png")))
            return image, wine
        _click_ratio(hwnd, image, buttons[state], dry_run=False, logger=logger)
        dismissed.add(state)
        label = f"{label}-after-{state}"


def run_settlement_arena(*, dry_run, log_root):
    logger = RunLogger(log_root, annotate_clicks=True)
    logger.event(action="start", flow="settlement_arena", dry_run=dry_run)
    try:
        day = game_day_key()
        hwnd = find_game_window()
        if not hwnd:
            raise RuntimeError("game window not found")
        lobby = _enter(hwnd, logger, dry_run)
        if dry_run:
            return True, "dry-run challenge hub/free arena; no input"
        image, wine = lobby
        consumed = 0
        while wine:
            cost = _free_batch(hwnd, logger, log_root / f"batch-{wine}", day, wine)
            image, remaining = _balance(hwnd, logger, label=f"arena-lobby-after-batch-{wine}", timeout=120)
            if remaining >= wine:
                raise RuntimeError(f"arena free wine did not decrease: {wine} -> {remaining}")
            consumed += wine - remaining
            logger.event(action="arena_free_consumption", before=wine, requested=cost, remaining=remaining)
            wine = remaining
        return_arena_home(hwnd, image, logger)
        return True, f"free arena wine used={consumed}, remaining=0; returned home"
    except Exception as exc:
        logger.failure(str(exc))
        return False, str(exc)


def _read_safe(image):
    try:
        options = read_dialog(image)
        return options["free_only"]
    except ValueError:
        return False
