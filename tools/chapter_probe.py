"""Check chapter-one collection progress and the demonstrated magic-circle route."""

from __future__ import annotations

import re
import time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

import chapter_collection as chapter
from free_gacha import RunLogger, safe_capture_client
from open_game import find_game_window
from reward_flow import (_recognize_actionable_home, click_ratio_logged, prepare_actionable_home,
                         wait_for_recognition, wait_for_returned_home)
from season_activity import HOME_BALANCE_BOXES, _home_balance, recognize_season_home


CHEST_PROGRESS_FIELDS = ("chests", "limit", "percent")
MAP_PREVIEW_OBSTRUCTION = re.compile(r"购买|充值|补充|不足|确认|取消|自动移动|是否|无法使用|战斗区|魔法阵")
PREVIEW_TITLES = {
    "town": (r"安全卢戈镇", (280, 30, 510, 90)),
    "forest": (r"战斗[IΙⅠ]卢戈森林", (275, 35, 554, 90)),
    "depths": (r"战斗(?:Ⅱ|[IΙⅠ]{2})卢戈森林深处", (275, 35, 630, 90)),
}
MAP_BACK_BOX = (190, 33, 234, 88)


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


def _preview_field(image, entries, pattern, box, *, min_score=.95):
    return (chapter._one(entries, pattern, box, min_score=min_score)
            or chapter._crop_text(image, box, pattern, min_score=min_score))


def _visible_chest_progress(image, entries):
    count = _preview_field(image, entries, r"([0-3])/3", (285, 1194, 370, 1225))
    percent = _preview_field(image, entries, r"(0|[1-9][0-9]?|100)%", (645, 1170, 710, 1198))
    if not (count and percent):
        return False, {"error": "missing Lugo Forest chest progress", "texts": entries}
    chests, percentage = int(count.group(1)), int(percent.group(1))
    if chests * 100 // 3 != percentage:
        return False, {"error": "conflicting Lugo Forest chest progress", "texts": entries}
    return True, {"chests": chests, "limit": 3, "percent": percentage}


def _preview_title(image, entries, area):
    pattern, box = PREVIEW_TITLES[area]
    return _preview_field(image, entries, pattern, box, min_score=.90)


def _preview_obstruction(entries):
    return any(MAP_PREVIEW_OBSTRUCTION.search(text) for _, _, text, score in entries if score >= .55)


def _preview_labels(entries):
    return (chapter._one(entries, "此地区没有正在进行的探索。", (1100, 90, 1430, 150))
            and chapter._one(entries, "世界地图", (1900, 1170, 2130, 1240)))


def _chapter_panel_visible(image):
    # Check inside the viewport, away from the HUD. A panel has long, sharp
    # edges in both directions. A straight wall or map road can have one.
    viewport = np.asarray(image.convert("RGB").crop((390, 240, 1815, 1040)), dtype=np.int16)
    for axis in (0, 1):
        edges = (np.max(np.abs(np.diff(viewport, axis=axis)), axis=2) >= 16).astype(np.uint8)
        kernel = np.ones((1, 100) if axis == 0 else (100, 1), dtype=np.uint8)
        if not cv2.erode(edges, kernel, borderType=cv2.BORDER_CONSTANT, borderValue=0).any():
            return False
    return True


def _battle_map_layout(image, entries, area):
    if area == "forest":
        landmark, landmark_box = "卢戈森林深处", (298, 591, 397, 632)
        monster_box = (603, 38, 789, 84)
        path, path_box = "chapter-lugo-forest-path", (575, 475, 735, 602)
    else:
        landmark, landmark_box = "卢戈河", (312, 360, 385, 405)
        monster_box = (677, 38, 855, 84)
        path, path_box = "chapter-lugo-forest-depths-path", (570, 365, 785, 470)
    return (_preview_title(image, entries, area)
            and _preview_labels(entries)
            and chapter._one(entries, "出现风属性怪物", monster_box)
            and chapter._one(entries, landmark, landmark_box)
            and _matches_white_icon(image, "chapter-lugo-forest-map-prev", (263, 616, 290, 653), cutoff=225)
            and chapter._difference(image, path, path_box) < 8)


def _recognize_battle_preview(image, area, *, check_background):
    if image.size != (2304, 1296):
        return False, {"error": "unverified client size"}
    if _chapter_panel_visible(image) or (check_background and not _preview_map_background_clear(image)):
        return False, {"error": "unsafe or obstructing page"}
    try:
        entries = chapter._entries(image)
        if _preview_obstruction(entries):
            return False, {"error": "unsafe or obstructing page", "texts": entries}
        if (not _battle_map_layout(image, entries, area)
                or chapter._difference(image, "chapter-lugo-forest-chest", (303, 1153, 348, 1192)) >= 8):
            return False, {"error": "unverified battle preview map or controls", "texts": entries}
        return _visible_chest_progress(image, entries)
    except Exception as exc:
        return False, {"error": repr(exc)}


def recognize_lugo_forest_preview(image):
    return _recognize_battle_preview(image, "forest", check_background=False)


def recognize_lugo_forest_depths_preview(image):
    return _recognize_battle_preview(image, "depths", check_background=True)


def _preview_map_background_clear(image, *, turning_right=False):
    # The right panel is blurred on these three map pages. Long, sharp
    # horizontal or vertical edges there indicate an overlay even without OCR.
    background = np.asarray(image.convert("RGB").crop((1035, 250, 2260, 1090)), dtype=np.int16)
    for axis in (0, 1):
        edges = np.max(np.abs(np.diff(background, axis=axis)), axis=2) >= 16
        if turning_right:
            # A right-arrow click can cast particles across the panel's left edge.
            # Exclude that small overlap only while observing a verified page turn.
            edges[318:450, :65] = False
        if edges.sum(axis=1 - axis).max() > 25:
            return False
    return True


def _recognize_preview_forest(image):
    return _recognize_battle_preview(image, "forest", check_background=True)


def _recognize_preview_town(image):
    if image.size == (2304, 1296) and (
            _chapter_panel_visible(image) or not _preview_map_background_clear(image)):
        return False, {"error": "unsafe or obstructing page"}
    found, details = recognize_probe_map(image)
    if found and _preview_obstruction(details["texts"]):
        return False, {**details, "error": "unsafe or obstructing page"}
    return found, details


def _block_preview(frame, label, logger, details):
    screenshot = logger.save_image(frame, f"{label}-blocked.png")
    logger.event(action="lugo_forest_depths_preview_blocked", label=label, details=details,
                 screenshot=str(screenshot))
    raise RuntimeError(f"{label} 页面、控件或读数未确认；停止输入")


def _observe_map_turn(image, areas, *, turning_right):
    if (image.size != (2304, 1296)
            or not _matches_white_icon(image, "chapter-portal-map-back", MAP_BACK_BOX, cutoff=225)
            or _chapter_panel_visible(image)
            or not _preview_map_background_clear(image, turning_right=turning_right)):
        return False
    entries = chapter._entries(image)
    return (not _preview_obstruction(entries)
            and _preview_labels(entries)
            and chapter._one(entries, "在战场中查看", (835, 1155, 980, 1220))
            and any(_preview_title(image, entries, area) for area in areas))


def _preview_transition(recognize, previous, previous_reading, label, logger, *,
                        expected=None, map_turn=None, turning_right=False):
    reached = False

    def observe(frame):
        nonlocal reached
        found, details = recognize(frame)
        if found and (expected is None or all(details.get(key) == value for key, value in expected.items())):
            reached = True
            return True, details
        # A page turn can update its header before the map drawing. Observe
        # that partial frame without using it for progress or another click.
        if not found and not reached:
            error = details.get("error")
            if error != "unsafe or obstructing page":
                prior, prior_details = previous(frame)
                if prior:
                    if all(prior_details.get(key) == value for key, value in previous_reading.items()):
                        return False, {}
                    _block_preview(frame, label, logger, prior_details)
            if (map_turn is not None
                    and error in {None, "unsafe or obstructing page", "unverified battle preview map or controls"}
                    and _observe_map_turn(frame, map_turn, turning_right=turning_right)):
                return False, {"page_turn_in_progress": True, "map_areas": map_turn, **details}
        _block_preview(frame, label, logger, details)

    return observe


def run_lugo_forest_depths_preview(image, forest, *, click, two, logger):
    """Read Battle II's visible chest panel and restore the Battle I preview."""
    label = "lugo-forest-depths-preview"
    if not _matches_white_icon(image, "chapter-lugo-map-next", (977, 616, 1004, 653), cutoff=225):
        _block_preview(image, label, logger, {"error": "forest right arrow missing"})
    click(image, (990, 634), "lugo_forest_depths_next")
    observe = _preview_transition(recognize_lugo_forest_depths_preview, _recognize_preview_forest,
                                  forest, label, logger, map_turn=("forest", "depths"), turning_right=True)
    image, reading = two(observe, label, CHEST_PROGRESS_FIELDS)
    click(image, (276, 634), "lugo_forest_depths_previous")
    label = "lugo-forest-depths-restored-forest"
    observe = _preview_transition(_recognize_preview_forest, recognize_lugo_forest_depths_preview,
                                  reading, label, logger, expected=forest, map_turn=("depths", "forest"))
    image, _ = two(observe, label, CHEST_PROGRESS_FIELDS)
    logger.event(action="lugo_forest_depths_preview_readonly", area="战斗 II 卢戈森林深处",
                 visible_chest_progress=reading, forest_restored=True)
    return image


def run_lugo_forest_preview(image, town, *, click, two, logger, depths_preview=False):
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
    town_fields = ("collected", "limit", "state") if depths_preview else ("collected", "limit")
    town_reading = {key: town[key] for key in town_fields}
    forest_observer = guarded(recognize_lugo_forest_preview, preview)
    if depths_preview:
        if not _preview_map_background_clear(image):
            _block_preview(image, preview, logger, {"error": "obstructed town map"})
        forest_observer = _preview_transition(_recognize_preview_forest, _recognize_preview_town,
                                              town_reading, preview, logger, map_turn=("town", "forest"),
                                              turning_right=True)
    click(image, (990, 634), "lugo_forest_preview_next")
    image, progress = two(forest_observer, preview, CHEST_PROGRESS_FIELDS)
    town_observer = guarded(recognize_probe_map, restored_town)
    if depths_preview:
        image = run_lugo_forest_depths_preview(image, progress, click=click, two=two, logger=logger)
        town_observer = _preview_transition(_recognize_preview_town, _recognize_preview_forest,
                                            progress, restored_town, logger, expected=town_reading,
                                            map_turn=("forest", "town"))
    click(image, (276, 634), "lugo_forest_preview_previous")
    image, restored = two(town_observer, restored_town, town_fields)
    if (restored["collected"], restored["limit"]) != (town["collected"], town["limit"]):
        raise RuntimeError("返回卢戈镇后探查计数变化；停止输入")
    return image, restored, progress


def recognize_lugo_portal_page(image):
    """Read the demonstrated town or forest page of the field's magic circle."""
    state, details = chapter.recognize_chapter_page(image)
    if details.get("error"):
        return "unknown", details
    entries = details["texts"]
    if not chapter._one(entries, "移动魔法阵", (300, 30, 510, 90)):
        return "unknown", {}

    def matches(name, box):
        return chapter._difference(image, "chapter-portal-" + name, box) < 8

    if not _matches_white_icon(image, "chapter-portal-back", (143, 34, 184, 87), cutoff=190):
        return "unknown", {"error": "magic circle back control unverified"}
    if state == "portal":
        if (chapter._one(entries, "村长家", (1210, 398, 1280, 430))
                and chapter._one(entries, "小镇广场", (1180, 585, 1260, 614))
                and _matches_white_icon(image, "chapter-portal-next", (1825, 587, 1873, 660), cutoff=190)):
            if (matches("town-destination", (981, 561, 1047, 663))
                    and _matches_white_icon(image, "chapter-transfer-town-key", (1002, 634, 1026, 664),
                                            cutoff=225)):
                return "town_waypoint", {"numbered_waypoint": 1}
            return "town", {}
        return "unknown", {"error": "town magic circle layout unverified"}
    if (chapter._one(entries, r"战斗[IΙⅠ]卢戈森林", (1030, 1150, 1280, 1215), min_score=.90)
            and chapter._one(entries, "卢戈森林深处", (865, 576, 970, 612))
            and chapter._one(entries, "草药田", (1315, 583, 1400, 617))
            and _matches_white_icon(image, "chapter-portal-previous", (432, 587, 480, 660), cutoff=190)
            and matches("grey", (1215, 760, 1277, 825))):
        if (matches("numbered", (932, 603, 1017, 731))
                and _matches_white_icon(image, "chapter-transfer-forest-key", (963, 703, 988, 731), cutoff=225)):
            return "forest", {"numbered_waypoint": 1, "grey_waypoints": 1}
        if matches("forest-occupied", (950, 642, 997, 695)):
            return "forest_here", {}
    return "unknown", {"error": "forest magic circle identity, controls or markers unverified"}


def _matches_white_icon(image, name, box, *, cutoff):
    # The white strokes stay fixed as the scene behind the control changes.
    with Image.open(chapter.ASSETS / (name + ".png")) as source:
        expected = np.min(np.asarray(source.convert("RGB")), axis=2) >= cutoff
    actual = np.min(np.asarray(image.convert("RGB").crop(box)), axis=2) >= cutoff
    union = np.count_nonzero(actual | expected)
    return union > 0 and np.count_nonzero(actual & expected) >= .95 * union


def _match_town_home_icon(image):
    return _matches_white_icon(image, "chapter-portal-home", (2133, 50, 2176, 94), cutoff=225)


def _field_balances(image, entries):
    boxes = ((895, 45, 1018, 95), (1066, 45, 1255, 95), (1305, 45, 1453, 95))
    values = [_home_balance(image, entries, box) for box in boxes]
    if all(values):
        return tuple(int(value.group().replace(",", "")) for value in values)
    return None


def recognize_lugo_forest_arrival(image):
    state, details = chapter.recognize_chapter_page(image)
    if details.get("error") or state != "unknown":
        return False, details
    if (chapter._difference(image, "chapter-transfer-forest-minimap", (103, 143, 299, 249)) >= 8
            or chapter._difference(image, "chapter-transfer-forest-scenery", (920, 304, 1040, 404)) >= 8):
        return False, {}
    entries = details["texts"]
    if (not chapter._one(entries, "M", (225, 275, 270, 315))
            or chapter._difference(image, "chapter-transfer-forest-ground", (990, 674, 1080, 799)) >= 8):
        return False, {"error": "Lugo Forest field controls unverified"}
    balances = _field_balances(image, entries)
    if balances is None:
        return False, {"error": "Lugo Forest field balances unverified"}
    return True, {"balances": balances}


def recognize_lugo_forest_current_map(image):
    found, progress = recognize_lugo_forest_preview(image)
    if not found:
        return False, progress
    if (chapter._difference(image, "chapter-transfer-forest-map-location", (397, 684, 430, 719)) >= 8
            or chapter._difference(image, "chapter-portal-map-back", (190, 33, 234, 88)) >= 8):
        return False, {"error": "Lugo Forest current position or map back control unverified"}
    return True, progress


def _portal_page(expected):
    def read(frame):
        state, details = recognize_lugo_portal_page(frame)
        return state == expected, details
    return read


def _lugo_town_field(frame):
    _, details = recognize_probe_map(frame)
    found = (details.get("state") == "field" and details.get("scene") == "circle"
             and not details.get("network_loading"))
    return found, details


def _lugo_home_source(frame):
    found, details = _lugo_town_field(frame)
    if found or details.get("error"):
        return found, details
    # The foreground home click can hide the HUD while the town and loading
    # indicator are still visible. This observation only permits waiting.
    return (chapter._difference(frame, "chapter-circle-scene", (500, 300, 900, 460), shift=True) < 10
            and chapter._difference(frame, "chapter-transfer-home-loading", (1125, 502, 1179, 554)) < 8), details


def _transfer_observer(read, previous, label, logger, *, expected=None):
    unsafe = {"unsafe or obstructing page", "map submenu open", "conflicting Lugo Forest chest progress"}

    def observe(frame):
        found, details = read(frame)
        if found and (expected is None or all(details.get(key) == value for key, value in expected.items())):
            return True, details
        # A sent input can leave the source visible until the game responds.
        # Wait only on that source or a recognized loading frame without input.
        if not found and details.get("error") not in unsafe:
            still_previous, previous_details = previous(frame)
            if still_previous:
                return False, {}
            if previous_details.get("error") not in unsafe:
                state, loading = chapter.classify_state(frame)
                if state == "loading" and (loading.get("low_information_frame")
                                           or loading.get("classification_rule") == "game_loading_text"):
                    return False, {}
            else:
                details = previous_details
        screenshot = logger.save_image(frame, f"{label}-blocked.png")
        logger.event(action="lugo_forest_transfer_blocked", label=label, details=details, screenshot=str(screenshot))
        raise RuntimeError(f"{label} 未确认或读数变化；停止输入")

    return observe


def run_lugo_forest_transfer(image, *, click, wait, two, progress, balances, logger):
    """Transfer once in each direction between the two evidenced active circles."""
    def town_arrival(frame):
        found, details = _lugo_town_field(frame)
        if not found:
            return False, details
        values = _field_balances(frame, details["texts"])
        if values is None:
            return False, {"error": "Lugo town field balances unverified"}
        return True, {**details, "balances": values}

    def following(read, previous, label, *, keys=(), expected=None):
        observe = _transfer_observer(read, previous, label, logger, expected=expected)
        if keys:
            return two(observe, label, keys)
        return wait(observe, label)

    field = recognize_lugo_forest_arrival
    forest_map = recognize_lugo_forest_current_map
    balance_keys = ("balances",)
    expected_balances = {"balances": balances}
    click(image, (975, 668), "lugo_transfer_to_forest")
    image, _ = following(field, _portal_page("forest"), "lugo-transfer-forest", keys=balance_keys,
                         expected=expected_balances)
    click(image, (248, 198), "lugo_transfer_open_forest_map")
    image, _ = following(forest_map, field, "lugo-transfer-current-map",
                         keys=("chests", "limit", "percent"), expected=progress)
    click(image, (207, 62), "lugo_transfer_close_forest_map")
    image, _ = following(field, forest_map, "lugo-transfer-forest-circle")
    click(image, (1035, 747), "lugo_transfer_open_forest_circle")
    image, _ = following(_portal_page("forest_here"), field, "lugo-transfer-forest-portal")
    click(image, (455, 624), "lugo_transfer_show_town")
    image, _ = following(_portal_page("town_waypoint"), _portal_page("forest_here"), "lugo-transfer-town-waypoint",
                         keys=("numbered_waypoint",))
    click(image, (1014, 600), "lugo_transfer_to_town")
    return following(town_arrival, _portal_page("town_waypoint"), "lugo-transfer-town", keys=balance_keys,
                     expected=expected_balances)


def run_lugo_forest_portal_recheck(image, source, town, *, click, wait, two, logger,
                                  transfer_progress=None, balances=None):
    """Read the two portal pages and restore the original town map."""
    def guarded(read, label):
        def observe(frame):
            found, details = read(frame)
            if error := details.get("error"):
                screenshot = logger.save_image(frame, f"{label}-blocked.png")
                logger.event(action="lugo_forest_portal_blocked", label=label, error=error, screenshot=str(screenshot))
                raise RuntimeError(f"{label} 已停止输入：{error}")
            return found, details
        return observe

    def transition(read, previous, label, *, expected=None):
        if transfer_progress is None:
            return guarded(read, label)
        return _transfer_observer(read, previous, label, logger, expected=expected)

    def require_control(frame, name, matched):
        if not matched:
            screenshot = logger.save_image(frame, f"lugo-portal-{name}-blocked.png")
            logger.event(action="lugo_forest_portal_blocked", control=name, screenshot=str(screenshot))
            raise RuntimeError(f"移动魔法阵返回路径的 {name} 控件未确认；停止输入")

    # The direct ground control was exercised in this spawn. Other safe town
    # spawns can continue the existing return path without opening a portal.
    def ground_point(frame, details):
        if details.get("ground_portal"):
            return details["portal_point"]
        if transfer_progress is not None and chapter._difference(
                frame, "chapter-transfer-town-ground", (987, 643, 1053, 722)) < 8:
            return (1021, 684)
        return None

    if source.get("scene") != "circle" or ground_point(image, source) is None:
        logger.event(action="lugo_forest_portal_skipped", reason="verified ground circle not available")
        return image, None
    found, observed = _lugo_town_field(image)
    point = ground_point(image, observed) if found else None
    if point is None:
        raise RuntimeError("卢戈镇魔法阵来源未确认；停止输入")

    click(image, point, "lugo_portal_open")
    town_portal = _portal_page("town")
    label = "lugo-portal-town"
    image, _ = wait(transition(town_portal, _lugo_town_field, label), label)
    click(image, (1845, 625), "lugo_portal_next")
    fields = ("numbered_waypoint", "grey_waypoints")
    label = "lugo-portal-forest"
    image, reading = two(transition(_portal_page("forest"), town_portal, label), label, fields)
    if transfer_progress is None:
        click(image, (455, 624), "lugo_portal_previous")
        image, _ = wait(guarded(town_portal, "lugo-portal-restored-town"), "lugo-portal-restored-town")
        click(image, (161, 59), "lugo_portal_close")
        image, field = wait(guarded(_lugo_town_field, "lugo-portal-return-field"), "lugo-portal-return-field")
        minimap = "chapter-portal-minimap"
    else:
        image, field = run_lugo_forest_transfer(image, click=click, wait=wait, two=two,
                                                progress=transfer_progress, balances=balances, logger=logger)
        minimap = "chapter-transfer-town-minimap"
        reading["travelled"] = True
    if not chapter._one(field["texts"], "M", (225, 275, 270, 315)):
        raise RuntimeError("关闭移动魔法阵后小地图控件未确认；停止输入")
    require_control(image, "minimap",
                    chapter._difference(image, minimap, (193, 160, 295, 243)) < 8)
    click(image, (248, 198), "lugo_portal_verify_map")
    label = "lugo-portal-verify-map"
    counters = ("collected", "limit")
    expected = {key: town[key] for key in counters}
    image, restored = two(transition(recognize_probe_map, _lugo_town_field, label, expected=expected), label, counters)
    if any(restored[key] != town[key] for key in counters):
        raise RuntimeError("关闭移动魔法阵后探查计数变化；停止输入")
    require_control(image, "map-back",
                    chapter._difference(image, "chapter-portal-map-back", (190, 33, 234, 88)) < 8)
    click(image, (207, 62), "lugo_portal_verify_map_back")
    label = "lugo-portal-final-field"
    image, _ = wait(transition(_lugo_town_field, recognize_probe_map, label), label)
    require_control(image, "home", _match_town_home_icon(image))
    return image, reading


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


def recognize_chapter_navigation(image):
    """Recognize exits independently of the collection counts being audited."""
    if image.size != (2304, 1296):
        return "unknown", {}
    try:
        if _chapter_panel_visible(image):
            return "unknown", {"error": "chapter viewport obstructed"}
        if _match_town_home_icon(image):
            found, details = recognize_probe_return_field(image)
            if found and not _preview_obstruction(details.get("texts", ())):
                return "town_field", {"scene": details.get("scene")}
        if (_matches_white_icon(image, "chapter-portal-map-back", MAP_BACK_BOX, cutoff=225)
                and _preview_map_background_clear(image)):
            entries = chapter._entries(image)
            if not _preview_obstruction(entries) and _preview_labels(entries):
                if chapter._lugo_town_map_layout(image, entries):
                    return "town_map", {}
                for area in ("forest", "depths"):
                    if _battle_map_layout(image, entries, area):
                        return f"{area}_map", {}
    except Exception as exc:
        return "unknown", {"error": repr(exc)}
    return "unknown", {}


def return_from_chapter(hwnd, image, state, *, logger):
    """Unwind a recognized map back to the field and verify the actionable home."""
    steps = {
        "depths_map": ((276, 634), "forest_map"),
        "forest_map": ((276, 634), "town_map"),
        "town_map": ((208, 60), "town_field"),
    }

    def recognize_next(frame):
        # Foreground dialogs take precedence over chapter landmarks behind them.
        screen_state, _ = chapter.classify_state(frame)
        if screen_state not in {"unknown", "gacha_animation"}:
            return False, {"state": screen_state}
        current, details = recognize_chapter_navigation(frame)
        return current == destination, {**details, "state": current}

    while state in steps:
        point, destination = steps[state]
        click_ratio_logged(hwnd, image, (point[0] / 2304, point[1] / 1296),
                           key=f"chapter_recovery_{state}", logger=logger)
        ok, image, _ = wait_for_recognition(
            hwnd, logger=logger, label=f"chapter-recovery-{destination}", timeout=30,
            recognize=recognize_next)
        if not ok:
            return False, f"章节恢复未确认 {destination}；停止输入"
        state = destination
    if state != "town_field":
        return False, "章节恢复未确认返回控件；停止输入"
    click_ratio_logged(hwnd, image, (2157 / 2304, 68 / 1296), key="chapter_recovery_home", logger=logger)
    ok, _, _ = wait_for_returned_home(hwnd, logger=logger, label="chapter-recovery-home")
    return ok, "已从章节返回主页" if ok else "章节恢复未确认无遮挡主页"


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


def _recognize_depths_tab_source(image):
    found, details = recognize_probe_return_field(image)
    return (found and chapter._difference(image, "chapter-depths-tab-one-inactive", (1985, 1190, 2027, 1232)) < 8
            and chapter._difference(image, "chapter-depths-tab-three-active", (2167, 1190, 2210, 1230)) < 8,
            details)


def _recognize_depths_tab_restored(image):
    found, details = recognize_probe_return_field(image)
    return (found and _match_town_home_icon(image)
            and min(chapter._difference(image, name, (1985, 1190, 2027, 1232))
                    for name in ("chapter-depths-tab-one-active", "chapter-depths-tab-one-pressed")) < 8,
            details)


def _recognize_depths_home_source(image):
    if image.size == (2304, 1296) and _matches_white_icon(
        image, "chapter-depths-home-load-logo", (985, 597, 1320, 704), cutoff=45
    ):
        return True, {}
    return _recognize_depths_tab_restored(image)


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


def run_chapter_probe_recheck(*, dry_run: bool, log_root: Path, forest_preview: bool = False,
                              forest_portal: bool = False, forest_transfer: bool = False,
                              forest_depths_preview: bool = False):
    """Home → known town/map → basic probe card → unchanged map/home.

    The official cooldown path can also verify the single zero-cost round trip.
    This audit does not write collection state or use skills.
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
        if forest_transfer and not (forest_preview and forest_portal):
            stop("传送验证需要地图预览和魔法阵复核")
        if forest_depths_preview and not forest_preview:
            stop("卢戈森林深处预览需要先验证卢戈森林预览")
        ok, image, reason = prepare_actionable_home(hwnd, logger=logger, dry_run=dry_run)
        if not ok:
            stop(reason)
        full_balance_check = forest_preview or forest_portal
        recognize_home = recognize_season_home if full_balance_check else recognize_probe_home
        home_field = "balances" if full_balance_check else "balance"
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
        home_potions = home_before["balances"][2] if full_balance_check else home_before["balance"]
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
        visited_depths = forest_depths_preview and after["state"] == "map_cooldown"
        if forest_preview:
            image, after, progress = run_lugo_forest_preview(
                image, after, click=click, two=two, logger=logger, depths_preview=visited_depths)
        if visited_depths:
            label = "lugo-forest-depths-return-field"
            if not _matches_white_icon(image, "chapter-portal-map-back", MAP_BACK_BOX, cutoff=225):
                _block_preview(image, label, logger, {"error": "town map back control missing"})
            observe = _preview_transition(_recognize_depths_tab_source, _recognize_preview_town,
                                          {key: after[key] for key in ("collected", "limit", "state")},
                                          label, logger)
            click(image, (208, 60), "lugo_forest_depths_close_map")
            image, _ = wait(observe, label)
            recognize_tab_one = _preview_transition(_recognize_depths_tab_restored, _recognize_depths_tab_source,
                                                    {}, "probe-tab-one", logger)
        else:
            image, _ = return_probe_map(hwnd, image, logger=logger, expected=after)
            recognize_tab_one = recognize_probe_return_field
        click(image, (2008, 1214), "probe_restore_tab_one")
        image, source = wait(recognize_tab_one, "probe-tab-one")
        portal_reading = None
        if forest_portal:
            image, portal_reading = run_lugo_forest_portal_recheck(
                image, source, after, click=click, wait=wait, two=two, logger=logger,
                transfer_progress=progress if forest_transfer and after["state"] == "map_cooldown" else None,
                balances=home_before[home_field])
        travelled = bool(portal_reading and portal_reading.get("travelled"))
        if travelled:
            # The returned town HUD was actionable through the verified foreground backend.
            click_ratio_logged(hwnd, image, (2157 / 2304, 67 / 1296), key="lugo_transfer_return_home",
                               foreground=True, logger=logger)
            recognize_home = _transfer_observer(recognize_home, _lugo_home_source, "probe-home", logger,
                                                expected={home_field: home_before[home_field]})
        else:
            if visited_depths:
                if not _match_town_home_icon(image):
                    _block_preview(image, "probe-home", logger, {"error": "town home control missing"})
                recognize_home = _preview_transition(recognize_home, _recognize_depths_home_source, {},
                                                     "probe-home", logger,
                                                     expected={home_field: home_before[home_field]})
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
        if visited_depths:
            reason += "；已复核卢戈森林深处预览、逐页复位并核对主页余额"
        if portal_reading is not None:
            logger.event(action="lugo_forest_transfer_verified" if travelled else "lugo_forest_portal_readonly",
                         area="战斗 I 卢戈森林", numbered_waypoint=portal_reading["numbered_waypoint"],
                         grey_waypoints=portal_reading["grey_waypoints"], travelled=travelled, returned_home=True)
            reason += (f"；卢戈森林移动魔法阵显示编号 {portal_reading['numbered_waypoint']} "
                       f"与 {portal_reading['grey_waypoints']} 个灰色点位")
            if travelled:
                reason += "；已完成双向免费传送并核对森林落点、宝箱、原镇计数与主页余额"
        logger.event(action="stop", result="success", reason=reason, cast=False)
        return True, reason
    except Exception as exc:
        logger.failure(str(exc))
        return False, str(exc)
