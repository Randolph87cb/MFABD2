"""New challenge-hub navigation and one journaled free Mirror Wars battle."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from chapter_collection import _entries, _one, _crop_text, _write_record, game_day_key, GAME_ZONE
from daily_settlement import _bright, _open, _click, _wait, recognize_settlement_page
from free_gacha import RunLogger, _click_ratio, safe_capture_client, classify_state
from open_game import find_game_window
from receipt_scope import ReceiptBlocked, require_receipt_day

WINE_CAP = 40
STATE_ROOT = Path(__file__).resolve().parents[1] / "state/settlement_arena"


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
    _anchor(entries, "MAX", (1410, 725, 1550, 810))
    cancel = _anchor(entries, "取消", (900, 935, 1030, 1020))
    start = _anchor(entries, "战斗开始", (1150, 935, 1275, 1020))
    x, y = cancel
    button = image.crop((x - 60, y - 20, x + 60, y + 20)).convert("L")
    if abs(start[1] - y) > 4 or np.median(np.asarray(button)) < 180:
        raise ValueError("arena dialog buttons obscured or misaligned")
    return entries, cancel, start


def read_dialog(image):
    entries, _, start = _dialog_buttons(image)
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
    if not multiplier or not count or not cost or not wine:
        raise ValueError("arena multiplier/count/cost/free balance unverified")
    return dict(free_only=bool(on), count=int(count.group(1)), cost=int(cost.group()), wine=int(wine.group(1)),
                multiplier=1, free_point=on or off, start_point=start)


def read_lobby(image):
    if classify_state(image)[0] != "arena_lobby":
        raise ValueError("arena lobby unverified")
    wine = _crop_text(image, (985, 42, 1077, 95), rf"(0|[1-9]\d?)/{WINE_CAP}")
    tokens = _crop_text(image, (1245, 42, 1370, 95), r"0|[1-9]\d{0,2}(?:,\d{3})*")
    if not wine or not tokens:
        raise ValueError("complete arena lobby currency missing")
    return {"wine": int(wine.group(1)), "tokens": int(tokens.group().replace(",", ""))}


def return_arena_home(hwnd, image, logger):
    read_lobby(image)
    from game_text_recognition import recognize_return_home_control
    found, _ = recognize_return_home_control(image)
    if not found:
        raise RuntimeError("arena home control unverified")
    _click(hwnd, image, (2157, 70), "arena_return_home", logger)
    from reward_flow import _recognize_actionable_home
    image, _ = _wait(hwnd, logger, "arena-home", _recognize_actionable_home)
    return image


def verify_source(first, second):
    fields = ("free_only", "count", "cost", "wine", "multiplier")
    if (any(first[k] != second[k] for k in fields) or not second["free_only"]
            or second["count"] != 1 or second["cost"] != 1 or second["multiplier"] != 1 or second["wine"] < 1):
        raise RuntimeError("one battle/one free wine not verified; no input")
    for key in ("free_point", "start_point"):
        if any(abs(a - b) > 3 for a, b in zip(first[key], second[key])):
            raise RuntimeError("arena controls moved; no input")


def _load(day):
    path = STATE_ROOT / (day + ".json")
    if path.exists():
        value = json.loads(path.read_text(encoding="utf-8"))
        if value.get("version") != 1 or value.get("game_day") != path.stem or value.get("status") != "completed":
            source = value.get("source")
            missing_source = (f"; missing_source_file={source}"
                              if isinstance(source, str) and source and not Path(source).is_file() else "")
            missing = [key for key in ("result", "post", "home_screenshot") if not value.get(key)]
            raise ReceiptBlocked("arena input pending/invalid; read-only accounting required, never replay; "
                               f"journal={path}; day={value.get('game_day')}; status={value.get('status')}; "
                               f"reserved_at={value.get('reserved_at')}; current_day={day}; "
                               f"missing_evidence={missing}{missing_source}")
        files = [value.get("result", ""), value.get("home_screenshot", ""), *value.get("post", [])]
        if len(value.get("post", [])) != 2 or not all(Path(p).is_file() for p in files):
            raise ReceiptBlocked(f"arena completion evidence missing: {path}")
        return value
    return None


def _prior_wine_baseline(day):
    for path in sorted(STATE_ROOT.glob("*.json"), reverse=True):
        require_receipt_day(path.stem, day)
        if path.stem == day:
            continue
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("version") != 1 or record.get("game_day") != path.stem:
            raise ReceiptBlocked(f"invalid arena ledger identity: {path}")
        if record.get("status") == "completed":
            if (len(record.get("post", [])) == 2 and all(
                    Path(p).is_file() for p in [record.get("result", ""), record.get("home_screenshot", ""), *record["post"]])):
                return None
        wine = (record.get("before") or {}).get("wine")
        if type(wine) is not int or wine < 1:
            raise ReceiptBlocked(f"missing arena baseline: {path}")
        return path, wine
    return None


def leave_arena_setup(hwnd, image, state, logger):
    """Cancel setup without changing options or touching any battle receipt."""
    def destination(*expected):
        def recognize(frame):
            current, _ = classify_state(frame)
            return current in expected, {"state": current}
        return recognize

    if state == "arena_auto_battle_dialog":
        _, cancel, _ = _dialog_buttons(image)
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


def _arena_arrival(frame, *, allow_reward):
    state, evidence = classify_state(frame)
    details = {"state": state}
    if state != "reward_overlay":
        return state == "arena_lobby", details

    # The shared overlay classifier also accepts a return hint alone. Only
    # dismiss a season result with complete labels in both of its text regions.
    texts = evidence.get("reward_overlay_text", {}).get("texts", {})
    details["reward_texts"] = texts
    title = any("赛季奖励" in "".join(text.split()) for text in texts.get("header", ()))
    footer = any(hint in "".join(text.split()) for text in texts.get("footer", ())
                 for hint in ("点击画面即可返回", "奖励已发放至背包"))
    return allow_reward and title and footer, details


def _enter(hwnd, logger, dry_run):
    image = safe_capture_client(hwnd, logger=logger)
    state = classify_state(image)[0]
    if state == "arena_lobby":
        return image
    if state in {"arena_auto_battle_dialog", "arena_battle_prep"}:
        return image if dry_run else leave_arena_setup(hwnd, image, state, logger)
    image, _ = _open(hwnd, logger, dry_run)
    if dry_run:
        return image
    _click(hwnd, image, (209, 301), "arena_challenge_tab", logger)
    image, details = _wait(hwnd, logger, "arena-challenge-hub", recognize_challenge_row)
    _click(hwnd, image, (2050, 186), "arena_challenge_entry", logger)
    image, details = _wait(hwnd, logger, "arena-lobby", lambda frame: _arena_arrival(frame, allow_reward=True))
    if details["state"] == "reward_overlay":
        _click_ratio(hwnd, image, "reward_overlay_dismiss", dry_run=False, logger=logger)
        image, _ = _wait(hwnd, logger, "arena-lobby-after-reward",
                         lambda frame: _arena_arrival(frame, allow_reward=False))
    return image


def recognize_challenge_row(image):
    state, details = recognize_settlement_page(image)
    matched = (state == "challenge" and _crop_text(image, (355, 130, 510, 190), "镜中之战")
               and _crop_text(image, (2005, 157, 2145, 220), "立刻前往"))
    return bool(matched), details


def run_settlement_arena(*, dry_run, log_root):
    logger = RunLogger(log_root, annotate_clicks=True)
    logger.event(action="start", flow="settlement_arena", dry_run=dry_run)
    try:
        day = game_day_key()
        if _load(day):
            return True, "skipped:one free Mirror Wars battle already verified today"
        baseline = _prior_wine_baseline(day)
        hwnd = find_game_window()
        if not hwnd:
            raise RuntimeError("game window not found")
        image = _enter(hwnd, logger, dry_run)
        if dry_run:
            return True, "dry-run challenge hub/free arena; no input or journal"
        before = read_lobby(image)
        image = safe_capture_client(hwnd, logger=logger)
        if read_lobby(image) != before:
            raise RuntimeError("arena lobby balance changed")
        if before["wine"] == 0:
            return_arena_home(hwnd, image, logger)
            return True, "skipped:free arena wine exhausted; returned home"
        if baseline:
            journal, prior_wine = baseline
            logger.event(action="arena_free_wine_scope", earlier_journal=str(journal),
                         earlier_wine=prior_wine, current_wine=before["wine"], game_day=day)
            if before["wine"] != WINE_CAP and before["wine"] <= prior_wine:
                return_arena_home(hwnd, image, logger)
                raise ReceiptBlocked(f"arena wine neither full nor replenished: {before['wine']} <= {prior_wine}; {journal}")
        from daily_arena import enter_battle_prep, open_auto_battle, wait_and_close_repeat_result, leave_arena_victory, confirm_optional_rank_change
        for operation, name in ((enter_battle_prep, "prepare"), (open_auto_battle, "dialog")):
            ok, reason = operation(dry_run=False, log_root=log_root / name)
            if not ok:
                raise RuntimeError(reason)

        def sample(label):
            frame = safe_capture_client(hwnd, logger=logger)
            try:
                return frame, read_dialog(frame)
            except ValueError:
                logger.save_image(frame, f"arena-{label}-rejected.png")
                raise

        image, options = sample("options")
        if not options["free_only"]:
            _click(hwnd, image, options["free_point"], "arena_new_free_only", logger)
            _wait(hwnd, logger, "arena-free-only", lambda frame: (_read_safe(frame), {}))
        _, first = sample("first")
        image, second = sample("second")
        verify_source(first, second)
        if second["wine"] != before["wine"] or game_day_key() != day:
            raise RuntimeError("arena source/day changed; no battle")
        record = dict(version=1, game_day=day, status="action_pending", before=before, options=second,
                      source=str(logger.save_image(image, "arena-one-free-source.png").resolve()),
                      reserved_at=datetime.now(GAME_ZONE).isoformat())
        path = STATE_ROOT / (day + ".json")
        _write_record(path, record, reserve=True)
        if game_day_key() != day:
            raise RuntimeError("day changed after arena reservation")
        _click(hwnd, image, second["start_point"], "arena_one_free_battle", logger)
        ok, reason = wait_and_close_repeat_result(dry_run=False, log_root=log_root / "result", require_repeat=True)
        if not ok:
            raise RuntimeError(reason)
        def actual_result(frame):
            state, details = classify_state(frame)
            return state in {"arena_victory_result", "arena_rank_change"}, {**details, "state": state}
        image, _ = _wait(hwnd, logger, "arena-actual-result", actual_result)
        record["result"] = str(logger.save_image(image, "arena-result-verified.png").resolve())
        _write_record(path, record)
        for operation, name in ((leave_arena_victory, "leave"), (confirm_optional_rank_change, "rank")):
            ok, reason = operation(dry_run=False, log_root=log_root / name)
            if not ok:
                raise RuntimeError(reason)
        post = []
        for index in (1, 2):
            image = safe_capture_client(hwnd, logger=logger)
            after = read_lobby(image)
            if after["wine"] != before["wine"] - 1:
                raise RuntimeError("arena free wine deduction mismatch; pending, never replay")
            post.append(str(logger.save_image(image, f"arena-post-{index}.png").resolve()))
        image = return_arena_home(hwnd, image, logger)
        record.update(status="completed", post=post, after=after, returned_home=True,
                      home_screenshot=str(logger.save_image(image, "arena-home.png").resolve()),
                      verified_at=datetime.now(GAME_ZONE).isoformat())
        _write_record(path, record)
        return True, "one free Mirror Wars battle, result and wine deduction verified; returned home"
    except Exception as exc:
        logger.failure(str(exc))
        return False, str(exc)


def _read_safe(image):
    try:
        options = read_dialog(image)
        return options["free_only"]
    except ValueError:
        return False
