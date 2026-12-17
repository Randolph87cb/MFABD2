"""New challenge-hub navigation and one journaled free Mirror Wars battle."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from chapter_collection import _entries, _one, _crop_text, _write_record, game_day_key, GAME_ZONE
from daily_settlement import _open, _click, _wait, _page, recognize_settlement_page
from free_gacha import RunLogger, safe_capture_client, classify_state
from open_game import find_game_window
from receipt_scope import ReceiptBlocked, require_receipt_day

WINE_CAP = 40
from reward_flow import prepare_actionable_home

STATE_ROOT = Path(__file__).resolve().parents[1] / "state/settlement_arena"


def _error(image, box, name):
    with Image.open(Path(__file__).parent / "assets" / name) as source:
        return float(np.abs(np.asarray(image.convert("RGB").crop(box), dtype=float) -
                            np.asarray(source.convert("RGB"), dtype=float)).mean())


def read_dialog(image):
    if image.size != (2304, 1296):
        raise ValueError("unverified arena size")
    entries = _entries(image)
    anchors = (("自动战斗", (710, 295, 910, 355)),
               ("仅使用免费鲜血鸡尾酒", (1240, 295, 1530, 355)),
               ("设置鲜血鸡尾酒消耗量", (710, 360, 1080, 415)),
               ("自动跳过战斗", (710, 470, 1000, 525)),
               ("后台模式", (710, 580, 940, 635)),
               ("取消", (900, 955, 1030, 1020)))
    if not all(_one(entries, text, box) for text, box in anchors):
        raise ValueError("new arena dialog controls unverified")
    multiplier = _crop_text(image, (1500, 386, 1557, 437), "1倍")
    # Grey caption and white count split in OCR; isolate the complete numeric
    # field instead of joining unrelated boxes or lowering its confidence.
    count = _crop_text(image, (1180, 815, 1248, 875), r"([1-9]\d?)次")
    crop = ImageOps.autocontrast(image.crop((1304, 960, 1340, 1010)).convert("L")).convert("RGB")
    cost = _crop_text(crop, (0, 0, crop.width, crop.height), r"[1-9]\d?")
    wine = _crop_text(image, (1940, 40, 2035, 95), r"(0|[1-9]\d?)/40")
    if not multiplier or not count or not cost or not wine:
        raise ValueError("arena multiplier/count/cost/free balance unverified")
    if not _crop_text(image, (1165, 960, 1275, 1010), "战斗开始"):
        raise ValueError("arena start action unverified")
    on = _error(image, (1534, 309, 1596, 343), "arena-free-wine-on.png") < 8
    off = _error(image, (1534, 309, 1596, 343), "arena-free-wine-off.png") < 8
    if on == off or _error(image, (1534, 595, 1596, 630), "arena-background-off.png") >= 8:
        raise ValueError("free-only or foreground-mode switch unknown")
    if _error(image, (1280, 974, 1302, 1004), "arena-wine-cost.png") >= 8:
        raise ValueError("arena cost currency unknown")
    return dict(free_only=on, count=int(count.group(1)), cost=int(cost.group()), wine=int(wine.group(1)), multiplier=1)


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
    if first != second or not second["free_only"] or second["count"] != 1 or second["cost"] != 1 or second["wine"] < 1:
        raise RuntimeError("one battle/one free wine not verified; no input")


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


def _enter(hwnd, logger, dry_run):
    image = safe_capture_client(hwnd, logger=logger)
    if classify_state(image)[0] == "arena_lobby":
        return image
    image, _ = _open(hwnd, logger, dry_run)
    if dry_run:
        return image
    _click(hwnd, image, (209, 301), "arena_challenge_tab", logger)
    image, details = _wait(hwnd, logger, "arena-challenge-hub", recognize_challenge_row)
    _click(hwnd, image, (2050, 186), "arena_challenge_entry", logger)
    image, _ = _wait(hwnd, logger, "arena-lobby", lambda frame: (classify_state(frame)[0] == "arena_lobby", {}))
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
        image = safe_capture_client(hwnd, logger=logger)
        options = read_dialog(image)
        if not options["free_only"]:
            _click(hwnd, image, (1565, 326), "arena_new_free_only", logger)
            _wait(hwnd, logger, "arena-free-only", lambda frame: (_read_safe(frame), {}))
        image = safe_capture_client(hwnd, logger=logger)
        first = read_dialog(image)
        image = safe_capture_client(hwnd, logger=logger)
        second = read_dialog(image)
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
        _click(hwnd, image, (1250, 988), "arena_one_free_battle", logger)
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
