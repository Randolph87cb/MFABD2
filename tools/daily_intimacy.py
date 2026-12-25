"""Use one daily conversation for the PC-verified Rubia costume."""

from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np
from PIL import Image

from chapter_collection import _crop_text, _entries, _one, _write_record, game_day_key
from free_gacha import RunLogger
from open_game import find_game_window
from receipt_scope import ReceiptBlocked
from reward_flow import (
    REWARD_BACK_POINT,
    _reward_back_visible,
    click_ratio_logged,
    prepare_actionable_home,
    recognize_destination,
    return_to_home,
    wait_for_recognition,
)
from season_activity import recognize_season_home


STATE_ROOT = Path(__file__).resolve().parents[1] / "state/daily_intimacy"
CHARACTER = "露比雅"
COSTUME = "沙漠之刺"
TARGET = f"{CHARACTER}／{COSTUME}"
SIZE = (2304, 1296)
DAILY_COUNT = r"今日剩余谈心次数[|｜]([0-3])"
BACK = (208, 59)
CONFIRM_PANEL = (793, 444, 1510, 852)
CONFIRM_TEMPLATE = Path(__file__).with_name("assets") / "intimacy-confirm-panel.png"
RISK = re.compile(r"购买|充值|付费|消耗|不足|兑换|赠送|钻石|金币|礼物|补充|确认|取消")


def _white_fraction(image, box, threshold=220):
    return (np.asarray(image.crop(box).convert("RGB")).min(axis=2) > threshold).mean()


def _blue_fill(image, box):
    red, green, blue = np.moveaxis(np.asarray(image.crop(box).convert("RGB")), -1, 0)
    return float(((red < 155) & (green > 150) & (blue > 205)).mean())


def _matches_free_panel(image):
    current = np.asarray(image.crop(CONFIRM_PANEL).convert("RGB"), dtype=np.int16)
    with Image.open(CONFIRM_TEMPLATE) as reference:
        difference = np.abs(current - np.asarray(reference.convert("RGB"), dtype=np.int16))
    # Only the digit of the separately OCR-verified daily counter can change.
    # Compare all other pixels, including the spaces where an extra fee could appear.
    left, top, _, _ = CONFIRM_PANEL
    difference[689 - top:724 - top, 1262 - left:1286 - left] = 0
    return difference.max() <= 8


def _card_point(entries):
    # Three rows of the observed grid. Match the complete costume and character
    # labels within the same card so reordering cannot select a neighbouring card.
    matches = []
    for x, y, name, score in entries:
        if name != COSTUME or not score >= .95 or not 220 <= x < 2009:
            continue
        for top in (209, 468, 726):
            if not top + 166 <= y <= top + 194:
                continue
            left = 220 + int((x - 220) // 138) * 138
            if (_one(entries, CHARACTER, (left, top + 195, left + 133, top + 223))
                    and not _one(entries, "未拥有", (left, top + 40, left + 133, top + 165))):
                matches.append((left + 66, top + 137))
    return matches[0] if len(matches) == 1 else None


def recognize_intimacy(image):
    """Identify only the demonstrated PC catalogue, costume and talk screens."""
    if image.size != SIZE:
        return "unknown", {}
    entries = _entries(image)
    if _one(entries, "亲密度", (335, 35, 465, 85)):
        if _white_fraction(image, (193, 38, 222, 82)) < .08:
            # The underlying title and costume stay OCR-readable when dimmed.
            fields = [entry for entry in entries if 792 < entry[0] < 1513 and 440 < entry[1] < 857]
            expected = (
                ("谈心", (1090, 452, 1210, 500)),
                (f"将与{COSTUME}进行谈心。?", (970, 550, 1330, 605)),
                ("已完成的谈心可在谈心记录中再次查看。?", (880, 606, 1430, 645)),
                (DAILY_COUNT, (990, 685, 1320, 727)),
                ("取消", (950, 758, 1090, 821)),
                ("确认", (1220, 758, 1350, 821)),
            )
            checks = [_one(fields, pattern, box) for pattern, box in expected]
            if (len(fields) == len(expected) and all(checks)
                    and _one(entries, CHARACTER, (1095, 113, 1220, 155))
                    and _one(entries, COSTUME, (1095, 154, 1240, 199))
                    and _matches_free_panel(image)):
                return "confirm", {"daily": int(checks[3].group(1))}
            return "unknown", {"error": "unverified talk confirmation"}

        if any(RISK.search(text) and score >= .55 and 790 < x < 1515 and 435 < y < 860
               for x, y, text, score in entries):
            return "unknown", {"error": "obstructed intimacy page"}
        grid_daily = _one(entries, DAILY_COUNT, (1870, 39, 2140, 85))
        if (grid_daily and _one(entries, "亲密度增益", (1430, 38, 1595, 86))
                and _white_fraction(image, (2081, 125, 2124, 172), 205) > .5):
            return "catalogue", {"daily": int(grid_daily.group(1)), "point": _card_point(entries)}

        detail_daily = _one(entries, DAILY_COUNT, (1709, 42, 1962, 92))
        available = _one(entries, r"([01])/1", (1860, 1173, 1910, 1210))
        count = _one(entries, r"谈心记录(1[0-5]|[0-9])/15", (1100, 288, 1310, 340))
        level = _one(entries, r"LV\.([1-9][0-9]?)", (1130, 206, 1191, 241))
        xp = _one(entries, r"(\d{1,4})/([1-9]\d{0,3})\((\d{1,3})%\)", (1840, 209, 1962, 244))
        if (all((detail_daily, available, count, level, xp))
                and int(xp.group(1)) <= int(xp.group(2)) and int(xp.group(3)) <= 100
                and _one(entries, CHARACTER, (1095, 113, 1220, 155))
                and _one(entries, COSTUME, (1095, 154, 1240, 199))
                and _one(entries, "谈心", (1750, 1167, 1840, 1214))
                and _one(entries, "快速谈心", (1984, 1167, 2111, 1214))
                and _white_fraction(image, (1110, 98, 1947, 113)) > .7):
            return "detail", {"daily": int(detail_daily.group(1)), "available": int(available.group(1)),
                              "record_count": int(count.group(1)), "bond_level": int(level.group(1)),
                              "bond_xp": int(xp.group(1)),
                              "enabled": _blue_fill(image, (1722, 1170, 1760, 1211)) > .90}
        return "unknown", {"error": "intimacy identity or counters unverified"}

    # The in-conversation HUD changes when the two response rows appear.
    # Only used after the runner has confirmed the target's free conversation.
    if (any(RISK.search(text) for _, _, text, score in entries if score >= .55)
            or _white_fraction(image, (2092, 112, 2130, 140)) < .55):
        return "unknown", {}
    if (_white_fraction(image, (1807, 112, 1841, 140)) > .55
            and _white_fraction(image, (1950, 112, 1986, 140)) > .55
            and .15 < _white_fraction(image, (1938, 45, 1998, 95)) < .30
            and any(y > 985 and score >= .9 for _, y, _, score in entries)):
        return "dialogue", {}
    if (_white_fraction(image, (1807, 112, 1841, 140)) < .08
            and _white_fraction(image, (1950, 112, 1986, 140)) > .55
            and all(_white_fraction(image, box) > .4 for box in ((381, 572, 403, 601), (381, 696, 403, 726)))
            and all(_one(entries, r"[\u4e00-\u9fff，。！？、…]{2,40}", box)
                    for box in ((550, 552, 1750, 611), (550, 682, 1750, 737)))):
        # Both rows have continuous separators across this PC layout.
        def has_border(y):
            band = np.asarray(image.crop((410, y - 2, 1880, y + 3)).convert("RGB"), dtype=float)
            return np.abs(np.diff(band, axis=0)).mean(axis=(1, 2)).max() > 75

        if all(map(has_border, (544, 627, 669, 752))):
            return "choice", {}
    return "unknown", {}


def _verified_result(before, after):
    return (after["daily"] == before["daily"] - 1
            and after["available"] == 0
            and after["record_count"] in {before["record_count"], before["record_count"] + 1}
            and (after["bond_level"], after["bond_xp"]) > (before["bond_level"], before["bond_xp"]))


def recognize_intimacy_navigation(image):
    """Identify arrow navigation from the title and the controls on each page."""
    if image.size != SIZE:
        return "unknown"
    title = _crop_text(image, (279, 30, 519, 91), "亲密度", min_score=.85)
    panel_labels = set()
    # The confirmation can dim the title out of the crop, or fade before
    # the buttons disappear. Read the foreground independently in either case.
    if title or _white_fraction(image, (800, 500, 1090, 730), 205) > .55:
        panel_labels = {text for _, _, text, score in _entries(image.crop(CONFIRM_PANEL)) if score >= .85}
        if {"谈心", "取消", "确认"} <= panel_labels:
            return "blocked"
    if not title:
        return "unknown"
    if not _reward_back_visible(image) or panel_labels & {"取消", "确认"}:
        return "blocked"
    if (_white_fraction(image, (2081, 125, 2124, 172), 205) > .5
            and _crop_text(image, (1465, 30, 1579, 91), "亲密度增益")):
        return "catalogue"
    if (_white_fraction(image, (1110, 98, 1947, 113)) > .7
            and _crop_text(image, (1722, 1167, 1847, 1214), "谈心")
            and _crop_text(image, (1964, 1167, 2125, 1214), "快速谈心")):
        return "detail"
    return "blocked"


def return_from_intimacy(hwnd, image, state, *, logger):
    def catalogue(frame):
        current = recognize_intimacy_navigation(frame)
        return current == "catalogue", {"intimacy_navigation": current}

    if state == "detail":
        click_ratio_logged(hwnd, image, REWARD_BACK_POINT, key="intimacy_recovery_detail_back", logger=logger)
        ok, _, _ = wait_for_recognition(
            hwnd, logger=logger, label="intimacy-recovery-catalogue",
            recognize=lambda frame: recognize_destination(frame, catalogue),
        )
        if not ok:
            return False, "亲密度详情返回后未确认列表"
    return return_to_home(hwnd, logger=logger, recognize_source=catalogue, source_name="亲密度列表")


def _finish_conversation(wait, click, before):
    image, step = wait("intimacy-started", "dialogue", "choice", "detail", result_from=before)
    if step["state"] == "dialogue":
        click(image, (1970, 73), "intimacy_skip_intro")
        image, step = wait("intimacy-response", "choice", "detail", result_from=before)
    if step["state"] == "choice":
        click(image, (1149, 582), "intimacy_first_response")
        image, step = wait("intimacy-after-choice", "dialogue", "detail", result_from=before)
        if step["state"] == "dialogue":
            click(image, (1970, 73), "intimacy_skip_outro")


def has_completed_intimacy_receipt(day: str) -> bool:
    path = STATE_ROOT / f"{day}.json"
    try:
        receipt = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError) as exc:
        raise ReceiptBlocked("今日谈心回执无法读取") from exc
    if (isinstance(receipt, dict) and receipt.get("version") == 1 and receipt.get("game_day") == day
            and receipt.get("target") == TARGET and receipt.get("status") == "completed"
            and receipt.get("returned_home") is True):
        return True
    raise ReceiptBlocked("今日谈心有未决或无法核实的意图")


def run_daily_intimacy(*, dry_run: bool, log_root: Path) -> tuple[bool, str]:
    logger = RunLogger(log_root, annotate_clicks=True)
    logger.event(action="start", flow="daily_intimacy", dry_run=dry_run)
    reserved = False
    try:
        day = game_day_key()
        path = STATE_ROOT / f"{day}.json"
        if has_completed_intimacy_receipt(day):
            return True, "skipped:今日的一次免费谈心已有完成回执"
        hwnd = find_game_window()
        if not hwnd:
            raise RuntimeError("游戏窗口未找到")
        ok, image, reason = prepare_actionable_home(hwnd, logger=logger, dry_run=dry_run)
        if not ok:
            raise RuntimeError(reason)
        found, home = recognize_season_home(image)
        label_box = (390, 338, 479, 390)
        if not found or not (_one(home["texts"], "亲密度", label_box)
                             or _crop_text(image, label_box, "亲密度")):
            raise RuntimeError("主页亲密度入口或余额未确认")
        if dry_run:
            return True, "dry-run 亲密度入口已识别"

        def click(frame, point, key):
            click_ratio_logged(hwnd, frame, (point[0] / SIZE[0], point[1] / SIZE[1]), key=key, logger=logger)

        def wait(label, *states, result_from=None):
            def check(frame):
                state, details = recognize_intimacy(frame)
                # The detail page can reappear with the original counts for a
                # frame between confirmation dismissal and the dialogue.
                if state == "detail" and result_from is not None and not _verified_result(result_from, details):
                    return False, {**details, "state": state, "result_verified": False}
                return state in states, {**details, "state": state}

            ok, frame, details = wait_for_recognition(hwnd, logger=logger, label=label, recognize=check)
            if not ok:
                raise RuntimeError(f"谈心页面未确认：{label}")
            return frame, details

        click(image, (435, 308), "intimacy_catalogue")
        image, catalogue = wait("intimacy-catalogue", "catalogue")
        if catalogue["daily"] and catalogue["point"]:
            click(image, catalogue["point"], "intimacy_costume")
            image, first = wait("intimacy-detail-1", "detail")
            image, before = wait("intimacy-detail-2", "detail")
            if before != first or before["daily"] != catalogue["daily"]:
                raise RuntimeError("谈心对象或次数的连续读数不一致")
            if before["available"] and before["record_count"] < 15:
                if not before["enabled"]:
                    raise RuntimeError("单次谈心按钮状态未确认")
                source = str(logger.save_image(image, "intimacy-source.png").resolve())
                click(image, (1797, 1190), "intimacy_preview")
                image, first = wait("intimacy-confirm-1", "confirm")
                image, confirm = wait("intimacy-confirm-2", "confirm")
                if confirm != first or confirm["daily"] != before["daily"] or game_day_key() != day:
                    raise RuntimeError("免费次数确认与来源不一致或游戏日已变更")
                record = dict(version=1, game_day=day, target=TARGET, status="action_pending", before=before,
                              source=[source], confirm=str(logger.save_image(image, "intimacy-confirm.png").resolve()))
                _write_record(path, record, reserve=True)
                reserved = True
                if game_day_key() != day:
                    raise RuntimeError("保留谈心意图后游戏日已变更")
                click(image, (1285, 790), "intimacy_confirm_once")
                _finish_conversation(wait, click, before)
                image, after = wait("intimacy-detail-post-1", "detail", result_from=before)
                post1 = str(logger.save_image(image, "intimacy-result-1.png").resolve())
                image, after_second = wait("intimacy-detail-post-2", "detail")
                if after != after_second or not _verified_result(before, after):
                    raise RuntimeError("未验证只扣一次免费谈心及亲密度增加")
                record.update(after=after, post=[post1, str(logger.save_image(image, "intimacy-result-2.png").resolve())])
            click(image, BACK, "intimacy_back_to_catalogue")
            image, returned = wait("intimacy-return-catalogue", "catalogue")
            if returned["daily"] != catalogue["daily"] - int(reserved):
                raise RuntimeError("回到谈心列表后免费次数与预期不一致")
        click(image, BACK, "intimacy_back_to_home")
        ok, image, after_home = wait_for_recognition(
            hwnd, logger=logger, label="intimacy-return-home", recognize=recognize_season_home,
        )
        if not ok or after_home["balances"] != home["balances"]:
            raise RuntimeError("未确认返回主页及资源余额一致")
        if not reserved:
            return True, "skipped:未见可用的已验证服装谈心机会，已返回主页"
        if game_day_key() != day:
            raise RuntimeError("谈心返回时游戏日已变更")
        record.update(status="completed", returned_home=True,
                      home_screenshot=str(logger.save_image(image, "intimacy-home.png").resolve()))
        _write_record(path, record)
        return True, "已核实一次免费谈心及亲密度增加，并返回主页"
    except Exception as exc:
        if not isinstance(exc, ReceiptBlocked) and (reserved or isinstance(exc, FileExistsError)):
            exc = ReceiptBlocked(f"谈心意图未完成核对，保留现场：{exc}")
        logger.failure(str(exc))
        return False, str(exc)
