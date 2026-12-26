"""Read chapter-one collection progress without travelling or using skills."""

from __future__ import annotations

import re
import time
from pathlib import Path

import chapter_collection as chapter
from free_gacha import RunLogger, safe_capture_client
from open_game import find_game_window
from reward_flow import _recognize_actionable_home, click_ratio_logged, prepare_actionable_home, wait_for_recognition
from season_activity import HOME_BALANCE_BOXES, _home_balance, recognize_season_home


def recognize_probe_map(image):
    state, details = chapter.recognize_chapter_page(image)
    details = {**details, "state": state}
    if state == "field":
        # A loading indicator can leave the town and mini-map visible behind it.
        loading, _ = chapter.classify_state(image)
        details["network_loading"] = loading in {"loading", "restaurant_loading"}
    if state not in {"map_ready", "map_cooldown"}:
        return False, details
    count = chapter._one(details["texts"], r"([0-3])/3", (385, 1185, 460, 1230))
    if not count:
        return False, {**details, "error": "unverified probe collection counter"}
    return True, {**details, "collected": int(count.group(1)), "limit": 3}


def recognize_lugo_forest_preview(image):
    if image.size != (2304, 1296):
        return False, {"error": "unverified client size"}
    try:
        entries = chapter._entries(image)
        if any(re.search(r"购买|充值|补充|不足|确认|取消|自动移动|是否|无法使用|战斗区|魔法阵", text)
               for _, _, text, score in entries if score >= .55):
            return False, {"error": "unsafe or obstructing page", "texts": entries}
        if not (
            chapter._one(entries, r"战斗[IΙⅠ]卢戈森林", (280, 35, 557, 90), min_score=.90)
            and chapter._one(entries, "出现风属性怪物", (603, 38, 789, 84))
            and chapter._one(entries, "此地区没有正在进行的探索。", (1100, 90, 1430, 150))
            and chapter._one(entries, "卢戈森林深处", (298, 591, 397, 632))
            and chapter._one(entries, "世界地图", (1900, 1170, 2130, 1240))
            and chapter._difference(image, "chapter-lugo-forest-map-prev", (263, 616, 290, 653)) < 8
            and chapter._difference(image, "chapter-lugo-forest-chest", (303, 1153, 348, 1192)) < 8
            and chapter._difference(image, "chapter-lugo-forest-path", (575, 475, 735, 602)) < 8
        ):
            return False, {"error": "unverified Lugo Forest preview or controls", "texts": entries}
        count = chapter._one(entries, r"([0-3])/3", (285, 1194, 370, 1225))
        percent = chapter._one(entries, r"(0|[1-9][0-9]?|100)%", (645, 1170, 710, 1198))
        if not (count and percent):
            return False, {"error": "missing Lugo Forest chest progress", "texts": entries}
        if int(count.group(1)) * 100 // 3 != int(percent.group(1)):
            return False, {"error": "conflicting Lugo Forest chest progress", "texts": entries}
        return True, {"chests": int(count.group(1)), "limit": 3, "percent": int(percent.group(1))}
    except Exception as exc:
        return False, {"error": repr(exc)}


def run_lugo_forest_preview(image, town, *, click, two, logger):
    """Read the adjacent forest preview and restore the verified town map."""
    def guarded(recognize, label):
        def observe(candidate):
            found, details = recognize(candidate)
            error = details.get("error")
            if error in {"unsafe or obstructing page", "map submenu open", "conflicting Lugo Forest chest progress"}:
                screenshot = logger.save_image(candidate, f"{label}-blocked.png")
                logger.event(action="lugo_forest_preview_blocked", label=label, details=details,
                             screenshot=str(screenshot))
                raise RuntimeError(f"{label} 已停止输入：{error}")
            return found, details
        return observe

    if chapter._difference(image, "chapter-lugo-map-next", (977, 616, 1004, 653)) >= 8:
        raise RuntimeError("卢戈镇地图翻页箭头未确认；停止输入")
    preview = "lugo-forest-preview"
    restored_town = "lugo-forest-restored-town"
    click(image, (990, 634), "lugo_forest_preview_next")
    image, progress = two(guarded(recognize_lugo_forest_preview, preview), preview, ("chests", "limit", "percent"))
    click(image, (276, 634), "lugo_forest_preview_previous")
    image, restored = two(guarded(recognize_probe_map, restored_town), restored_town, ("collected", "limit"))
    if (restored["collected"], restored["limit"]) != (town["collected"], town["limit"]):
        raise RuntimeError("返回卢戈镇后探查计数变化；停止输入")
    return image, restored, progress


def recognize_probe_talent(image):
    if image.size != (2304, 1296):
        return False, {"error": "unverified client size"}
    try:
        entries = chapter._entries(image)
        details = {"texts": entries}
        if any(re.search(r"购买|充值|补充|不足|确认|取消|是否|无法使用", text)
               for _, _, text, score in entries if score >= .55):
            return False, {**details, "error": "unsafe or obstructing page"}
        one = lambda pattern, box: chapter._one(entries, pattern, box)
        balance = one(r"[1-9]\d{0,2}(?:,\d{3})+|0|[1-9]\d{0,2}", (1980, 40, 2170, 95))
        if not (one("天赋技能", (150, 805, 260, 875))
                and one("探查", (1220, 1095, 1320, 1132))
                and one("初级", (1220, 1170, 1320, 1205))
                and chapter._crop_text(image, (1250, 1131, 1292, 1166), "2")
                and balance
                and chapter._difference(image, "chapter-probe-portrait", (1225, 980, 1315, 1050)) < 8):
            return False, {**details, "error": "unverified basic probe identity, cost or balance"}
        return True, {**details, "cost": 2, "balance": int(balance.group().replace(",", ""))}
    except Exception as exc:
        return False, {"error": repr(exc)}


def recognize_probe_return_field(image):
    """Only used for return navigation, never to open or cast a skill.

    The native E key glyph can merge into the quest OCR after the talent page.
    Crop it out while retaining the known town scene and complete quest label.
    """
    state, details = chapter.recognize_chapter_page(image)
    if state == "field":
        return True, details
    if image.size != (2304, 1296) or details.get("error"):
        return False, details
    try:
        entries = details.get("texts", ())
        found = (chapter._one(entries, "再次挑战主线任务", (1880, 175, 2100, 220))
                 and chapter._crop_text(image, (1905, 258, 2140, 305), "立刻前往探索告示板")
                 and min(chapter._difference(image, name, box, shift=True) for name, box in (
                     ("chapter-circle-scene", (500, 300, 900, 460)),
                     ("chapter-board-scene", (450, 450, 650, 600)))) < 10)
        return bool(found), details
    except Exception as exc:
        return False, {"error": repr(exc)}


def recognize_probe_home(image):
    found, details = _recognize_actionable_home(image)
    if not found or image.size != (2304, 1296):
        return False, details
    try:
        entries = chapter._entries(image)
        balance = _home_balance(image, entries, HOME_BALANCE_BOXES[2])
        return bool(balance), {**details, "balance": int(balance.group().replace(",", "")) if balance else None,
                               "balance_box": HOME_BALANCE_BOXES[2]}
    except Exception as exc:
        return False, {"error": repr(exc)}


def return_probe_map(hwnd, image, *, logger, expected):
    """One bounded navigation recovery only on a fresh identical safe map."""
    for attempt in range(2):
        click_ratio_logged(hwnd, image, (208 / 2304, 60 / 1296),
                           key="probe_verify_map_back" if attempt == 0 else "probe_verify_map_back_recovery", logger=logger)
        ok, image, details = wait_for_recognition(hwnd, logger=logger, label="probe-final-field",
                                                recognize=recognize_probe_return_field, timeout=30)
        if ok:
            return image, details
        if attempt:
            break
        image = safe_capture_client(hwnd, logger=logger)
        found, source = recognize_probe_map(image)
        screenshot = str(logger.save_image(image, "probe-map-retry-source.png"))
        same = found and all(source.get(k) == expected.get(k) for k in ("collected", "limit"))
        logger.event(action="probe_map_retry_source", confirmed=same, details=source, screenshot=screenshot)
        if not same:
            break
    raise RuntimeError("probe-final-field unverified; no further input")


def run_chapter_probe_recheck(*, dry_run: bool, log_root: Path, forest_preview: bool = False):
    """Home → known town/map → basic probe card → unchanged map/home.

    The official run also reads the adjacent forest map preview before returning
    from town. These audits never write collection state or click a skill card.
    """
    logger = RunLogger(log_root, annotate_clicks=True)
    logger.event(action="start", flow="chapter_probe_recheck", dry_run=dry_run)
    hwnd = find_game_window()
    if not hwnd:
        return False, "game window not found"

    def stop(reason):
        raise RuntimeError(reason)

    def wait(recognize, label, timeout=30):
        ok, image, details = wait_for_recognition(hwnd, logger=logger, label=label,
                                                recognize=recognize, timeout=timeout)
        if not ok:
            stop(f"{label} 未确认；停止且不重试输入")
        return image, details

    def page(expected):
        def recognize(image):
            state, details = chapter.recognize_chapter_page(image)
            return state in expected, {**details, "state": state}
        return recognize

    def two(recognize, label, fields):
        image, first = wait(recognize, label + "-1")
        time.sleep(2)
        image, second = wait(recognize, label + "-2")
        if any(first.get(key) != second.get(key) for key in fields):
            stop(label + " 两帧读数变化")
        return image, second

    def click(image, point, key):
        click_ratio_logged(hwnd, image, (point[0] / 2304, point[1] / 1296), key=key, logger=logger)

    def read_map(image, source, key, label):
        return chapter.open_lugo_map(
            hwnd, image, source, logger=logger, key=key, label=label,
            recognize=recognize_probe_map, fields=("collected", "limit"),
            click=click, wait=wait_for_recognition)

    try:
        ok, image, reason = prepare_actionable_home(hwnd, logger=logger, dry_run=dry_run)
        if not ok:
            stop(reason)
        recognize_home = recognize_season_home if forest_preview else recognize_probe_home
        home_field = "balances" if forest_preview else "balance"
        found, home_before = recognize_home(image)
        logger.event(action="probe_home_check", found=found, details=home_before)
        if not found:
            stop("主页余额或尺寸未确认")
        if dry_run:
            return True, "dry-run planned Lugo probe read-only recheck; no input or state write"
        time.sleep(2)
        image, home_stable = wait(recognize_home, "probe-home-before")
        if home_stable[home_field] != home_before[home_field]:
            stop("探查复核前主页两帧余额变化")
        home_potions = home_before["balances"][2] if forest_preview else home_before["balance"]
        click(image, (2033, 1170), "probe_collection_entry")
        image, details = wait(page({"collection", "chapter_card"}), "probe-collection")
        if details["state"] == "collection":
            click(image, (2268, 164), "probe_story_scroll")
            image, details = wait(page({"chapter_card"}), "probe-story-card")
        click(image, details["chapter_one_point"], "probe_chapter_one")
        image, source = wait(page({"field"}), "probe-arrival", timeout=90)
        image, before = read_map(image, source, "probe_map", "probe-map")
        click(image, (208, 60), "probe_map_back")
        image, _ = wait(page({"field"}), "probe-field")
        click(image, (2194, 1215), "probe_tab_three")
        image, details = wait(page({"field"}), "probe-tab-three")
        if not details.get("empty_slot"):
            stop("第3页技能栏非空，不打开已配置技能")
        click(image, (1835, 1063), "probe_talent_page")
        image, talent = two(recognize_probe_talent, "probe-talent", ("cost", "balance"))
        if talent["balance"] != home_potions:
            stop("探查复核药剂余额与初始主页不同")
        logger.event(action="probe_readonly", collected=before["collected"], limit=before["limit"],
                     cost=talent["cost"], balance=talent["balance"], cast=False)
        # The card label itself casts the skill. Only the top-left back is allowed.
        click(image, (208, 60), "probe_talent_back")
        image, source = wait(recognize_probe_return_field, "probe-return-field")
        image, after = read_map(image, source, "probe_verify_map", "probe-map-after")
        if any(before[key] != after[key] for key in ("collected", "limit")):
            stop("探查采集计数发生变化，不记只读完成")
        if forest_preview:
            image, after, progress = run_lugo_forest_preview(image, after, click=click, two=two, logger=logger)
        image, _ = return_probe_map(hwnd, image, logger=logger, expected=after)
        click(image, (2008, 1214), "probe_restore_tab_one")
        image, _ = wait(recognize_probe_return_field, "probe-tab-one")
        click(image, (2157, 68), "probe_return_home")
        image, home_after = two(recognize_home, "probe-home", (home_field,))
        if home_after[home_field] != home_before[home_field]:
            stop("只读返回后主页余额变化")
        reason = (f"卢戈镇探查只读复核：采集 {before['collected']}/{before['limit']}，"
                  f"初级费用 {talent['cost']}，药剂 {talent['balance']}；已返回主页，未施放或拾取")
        if forest_preview:
            logger.event(action="lugo_forest_preview_readonly", area="战斗 I 卢戈森林",
                         **progress, teleport_verified=False, returned_home=True)
            reason += f"；卢戈森林地图预览宝箱 {progress['chests']}/{progress['limit']}（{progress['percent']}%）"
        logger.event(action="stop", result="success", reason=reason, cast=False)
        return True, reason
    except Exception as exc:
        logger.failure(str(exc))
        return False, str(exc)
