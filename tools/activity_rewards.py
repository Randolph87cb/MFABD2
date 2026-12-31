"""Collect rewards from marked Activities entries.

Activity actions use preset labels and the current OCR text boxes, without
fixed action regions or click coordinates. Navigation and resource reads keep
their page-specific checks. Image comparison detects list movement only.
The flow never infers a page from brightness or a
button's enabled state from colour.  In particular, a paid-diamond purchase
confirmation is clicked only when *one captured frame* contains both the
fixed-position ``免费1次`` offer and the fixed-position ``购买`` confirmation.
"""

from __future__ import annotations

import argparse
import json
import re
import time
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PIL import Image

from free_gacha import RunLogger, safe_capture_client, classify_state
from game_text_recognition import (
    _recognize_label_groups,
    recognize_home_labels,
    recognize_reward_overlay_labels,
)
from home_notifications import detect_home_reward_notification, find_red_exclamation_badges
from open_game import find_game_window
from activity_targets import read_controls, center as target_center, unique_target, adjacent_toggle
from adaptive_wait import MAX_NON_DOWNLOAD_WAIT
from chapter_collection import GAME_ZONE, _write_record, game_day_key
from receipt_scope import ReceiptBlocked
from reward_flow import click_ratio_logged as _click_ratio_logged, navigate_from_home, prepare_actionable_home, return_to_home, swipe_ratio_logged


NormalizedRegion = tuple[float, float, float, float]
MatchMap = dict[str, list[str]]
SHORT_ACTIVITY_IDENTITIES = {"转盘"}


def _region(x: int, y: int, width: int, height: int) -> NormalizedRegion:
    """Convert an upstream 1280x720 fixed region to normalized coordinates."""
    return x / 1280, y / 720, width / 1280, height / 720


def _center(region: NormalizedRegion) -> tuple[float, float]:
    x, y, width, height = region
    return x + width / 2, y + height / 2


def _offset_center(
    region: NormalizedRegion,
    offset_x: int,
    offset_y: int,
) -> tuple[float, float]:
    x, y = _center(region)
    return x + offset_x / 1280, y + offset_y / 720


# Fixed geometry mirrored from upstream Activities.json.
ACTIVITY_PAGE_REGION = _region(108, 110, 529, 483)
ACTIVITY_HEADER_REGION = (0.12, 0.015, 0.10, 0.065)
# Card interiors only: exclude the selection border, badge strip and detail animation.
ACTIVITY_LIST_VISUAL_REGION = (0.175, 0.255, 0.080, 0.485)
# Current-client calibration: list-card red exclamations sit at x≈0.266.
# Keep the strip narrow so artwork elsewhere cannot satisfy the detector.
ACTIVITY_LIST_BADGE_REGION = (0.255, 0.170, 0.025, 0.620)
ACTIVITY_LIST_TEXT_REGION = (0.168, 0.245, 0.105, 0.515)
# OCR only the caption band of a card aligned to the bottom of the viewport.
# The same login labels can occur farther up the scrollable list.
ACTIVITY_LIST_END_REGION = (0.168, 0.725, 0.105, 0.035)
# Read the complete detail panel, including titles below the artwork. Exclude
# the left card list so its event name cannot masquerade as the selected detail.
ACTIVITY_DETAIL_IDENTITY_REGION = (0.285, 0.245, 0.565, 0.515)
EXCHANGE_REMAINING_REGION = (0.525, 0.281, 0.135, 0.035)
# Isolate the complete refresh-resource fraction, away from its currency icon.
EXCHANGE_REFRESH_COUNT_REGION = (0.705, 0.265, 0.032, 0.050)
EXCHANGE_STATE_ROOT = Path(__file__).resolve().parents[1] / "state/activity_token_exchange"
# Current-client calibration: identify this activity from the single-exchange
# button on the left.  The adjacent batch button dynamically uses the largest
# available exchange count, so prefer it whenever the fixed top-right balance
# proves that at least one token is available.
TOKEN_EXCHANGE_REGION = (0.290, 0.660, 0.115, 0.100)
TOKEN_EXCHANGE_BATCH_REGION = (0.405, 0.660, 0.115, 0.100)
TOKEN_CONFIRM_REGION = _region(665, 403, 85, 29)
DICE_AUTO_REGION = _region(1068, 486, 87, 37)
DICE_SWITCH_REGION = _region(1059, 517, 104, 47)
DICE_SWITCH_CONTROL_REGION = _region(1076, 534, 11, 13)
# Current desktop client renders the puzzle action above and left of the
# upstream Android position.  Keep the original button dimensions while using
# the position measured from the failed-run screenshot.
PUZZLE_UNLOCK_REGION = _region(930, 475, 120, 49)
BINGO_UNLOCK_REGION = _region(533, 518, 119, 54)
# Current roulette layout: the single-spin control is left of the ten-spin
# control.  The reference flow only handles tens; this project also consumes
# a remaining 1-9 tokens through the fixed single-spin control.
ROULETTE_SINGLE_REGION = _region(760, 493, 170, 81)
FREE_ROULETTE_REGION = ROULETTE_SINGLE_REGION
TOKEN_ROULETTE_REGION = ROULETTE_SINGLE_REGION
TOKEN_ROULETTE_TEN_REGION = _region(966, 493, 170, 81)
ROULETTE_BALANCE_REGION = (0.885, 0.020, 0.065, 0.065)
CLOTHING_OFFER_REGION = _region(320, 145, 602, 422)
CLOTHING_CLAIM_NOW_REGION = _region(320, 145, 843, 422)
# Activities_FreeClothing_Ty2 searches [1060,284,86,269], then Ty2_Ck
# expands each detected button by [-30,-30,+60,+60].  The text-only version
# stays inside that exact expanded envelope.
CLOTHING_BUTTON_TEMPLATE_REGION = _region(1060, 284, 86, 269)
CLOTHING_BUTTON_COLUMN_REGION = _region(1030, 254, 146, 329)
# Current-client calibration: the regular activity claim button is rendered at
# x≈0.773, y≈0.717.  The upstream 1280x720 search strip ends below its OCR
# centre on the desktop client, so keep this region tight around the actual
# button to avoid treating task copy elsewhere as an actionable control.
REGULAR_CLAIM_REGION = (0.700, 0.680, 0.150, 0.080)
PAID_FREE_REGION = _region(719, 515, 92, 44)
PAID_PURCHASE_REGION = _region(630, 358, 201, 136)

# Calibrated from this project's homepage layout; the reference project's
# activity-entry target is offset on the current client.
HOME_ACTIVITY_POINT = (0.467, 0.925)
TOKEN_EXCHANGE_POINT = _center(TOKEN_EXCHANGE_REGION)
TOKEN_EXCHANGE_BATCH_POINT = _center(TOKEN_EXCHANGE_BATCH_REGION)
TOKEN_CONFIRM_POINT = _center(TOKEN_CONFIRM_REGION)
DICE_AUTO_POINT = _center(DICE_AUTO_REGION)
DICE_SWITCH_POINT = _offset_center(DICE_SWITCH_CONTROL_REGION, 10, 4)
PUZZLE_UNLOCK_POINT = _center(PUZZLE_UNLOCK_REGION)
BINGO_UNLOCK_POINT = _center(BINGO_UNLOCK_REGION)
# The OCR region includes the price strip and padding below the PC button.
# The failed 2304x1296 run clicked its lower edge at y=960; aim inside instead.
FREE_ROULETTE_POINT = _offset_center(FREE_ROULETTE_REGION, 0, -20)
TOKEN_ROULETTE_POINT = _offset_center(TOKEN_ROULETTE_REGION, 0, -20)
TOKEN_ROULETTE_TEN_POINT = _center(TOKEN_ROULETTE_TEN_REGION)
CLOTHING_OPEN_POINT = (1047 / 1280, 204 / 720)
CLOTHING_CLAIM_NOW_POINT = _center(CLOTHING_CLAIM_NOW_REGION)
REGULAR_CLAIM_POINT = (0.773, 0.717)
# Upstream clicks 50 pixels above the OCR match to open the free paid-diamond
# offer, then uses the centre of the fixed confirmation region.
PAID_FREE_POINT = _offset_center(PAID_FREE_REGION, 0, -50)
PAID_PURCHASE_POINT = _center(PAID_PURCHASE_REGION)
ACTIVITY_BACK_POINT = (120 / 1280, 35 / 720)
# The current client only scrolls reliably when the drag starts in the lower
# half of an activity card and stays inside the list for the whole gesture.
SCROLL_BEGIN = (0.175, 0.700)
SCROLL_END = (0.175, 0.280)
ACTIVITY_SCROLL_DURATION = 1.2
ACTIVITY_SCROLL_END_HOLD = 0.3

STEP_TIMEOUT = 12.0
SETTLEMENT_TIMEOUT = 20.0
POLL_INTERVAL = 0.5
MAX_SCAN_CYCLES = 40
MAX_ACTION_REPEATS = 10
MAX_SETTLEMENTS = 6
MAX_SETTLEMENT_DISMISS_ATTEMPTS = 2
MAX_ACTIVITY_SWIPES = 6
MAX_ACTIVITY_ENTRY_CLICKS = 2
MAX_ACTIVITY_REENTRIES = 3
DICE_RUN_SETTLE_SECONDS = 15.0


CONTROL_GROUPS: dict[str, dict[str, Any]] = {
    "page": {"region": ACTIVITY_HEADER_REGION, "labels": ("活动",)},
    "token_exchange": {"region": TOKEN_EXCHANGE_REGION, "labels": ("兑换",)},
    "token_exchange_batch": {
        "region": TOKEN_EXCHANGE_BATCH_REGION,
        "labels": ("兑换", "全部解锁"),
    },
    "token_confirm": {"region": TOKEN_CONFIRM_REGION, "labels": ("确认",)},
    "token_refresh": {"labels": ("即刻刷新",)},
    "dice_auto": {"region": DICE_AUTO_REGION, "labels": ("自动进行",)},
    "dice_switch_on": {
        "region": DICE_SWITCH_REGION,
        "labels": ("ON", "开启", "已开启", "自动进行中"),
    },
    "dice_switch_off": {
        "region": DICE_SWITCH_REGION,
        "labels": ("OFF", "关闭", "未开启", "自动进行已关闭"),
    },
    "puzzle_unlock": {"region": PUZZLE_UNLOCK_REGION, "labels": ("全部解锁",)},
    "bingo_unlock": {"region": BINGO_UNLOCK_REGION, "labels": ("全部解锁",)},
    "free_roulette": {"region": FREE_ROULETTE_REGION, "labels": ("1次免费",)},
    "token_roulette": {"region": TOKEN_ROULETTE_REGION, "labels": ("旋转1次",)},
    "clothing_offer": {
        "region": CLOTHING_OFFER_REGION,
        "labels": ("强化免费赠送", "强化服装的机会", "+5强化"),
    },
    "clothing_claim_now": {"region": CLOTHING_CLAIM_NOW_REGION, "labels": ("立刻获得",)},
    "clothing_button": {
        "region": CLOTHING_BUTTON_COLUMN_REGION,
        "labels": ("获得", "领取", "免费"),
    },
    "regular_claim": {"region": REGULAR_CLAIM_REGION, "labels": ("全部领取",)},
    "paid_free": {"region": PAID_FREE_REGION, "labels": ("免费1次",)},
    "paid_purchase": {"region": PAID_PURCHASE_REGION, "labels": ("购买",)},
}


ACTION_CONTROL_GROUPS = {
    "activity_regular_claim_all": "regular_claim", "activity_puzzle_unlock_all": "puzzle_unlock",
    "activity_bingo_unlock_all": "bingo_unlock", "activity_free_roulette": "free_roulette",
    "activity_token_exchange": "token_exchange", "activity_token_exchange_batch": "token_exchange_batch",
    "activity_token_confirm": "token_confirm", "activity_clothing_claim_now": "clothing_claim_now",
    "activity_clothing_claim_button": "clothing_button", "activity_clothing_open": "clothing_claim_now",
    "activity_paid_free_open": "paid_free", "activity_paid_free_confirm": "paid_purchase",
    "activity_token_roulette_1": "token_roulette", "activity_token_roulette_10": "token_roulette_ten",
    "activity_token_roulette_1_balance_unreadable": "token_roulette",
    "activity_dice_auto": "dice_auto", "activity_dice_switch_on": "dice_auto",
}


def recognize_activity_controls(image: Image.Image) -> tuple[MatchMap, dict[str, Any]]:
    """Exact action labels anywhere on the current frame; retain their OCR boxes."""
    try:
        groups = {**CONTROL_GROUPS, "token_roulette_ten": {"labels": ("旋转10次",)}}
        groups["token_exchange"] = {"labels": ("兑换", "兑换1次")}
        groups["token_exchange_batch"] = {"labels": ("全部解锁",), "pattern": r"兑换(?:[2-9]|[1-9]\d+)次"}
        anchors, observations = read_controls(image, groups)
        matches = {name: [entry["text"] for entry in entries] for name, entries in anchors.items()}
        texts = {name: list(values) for name, values in matches.items()}
        # Keep nearby price/fee copy in the purchase gate; exact button matching
        # must not discard the context that distinguishes free from paid.
        for purchase in anchors.get("paid_purchase", []):
            box = np.asarray(purchase["box"])
            cx, cy = box.mean(axis=0)
            width, height = np.ptp(box, axis=0)
            for entry in observations:
                ex, ey = np.asarray(entry["box"]).mean(axis=0)
                if abs(ex-cx) <= width*3 and abs(ey-cy) <= height*12 and entry["text"] != "免费1次":
                    texts["paid_purchase"].append(entry["text"])
        return matches, {"available": True, "texts": texts, "matches": matches,
                         "anchors": anchors, "observations": observations}
    except Exception as exc:
        return {}, {"available": False, "error": repr(exc)}


def click_ratio_logged(hwnd, image, point, *, key, logger, **kwargs):
    """Action keys never fall back to their legacy planned coordinates."""
    group = ACTION_CONTROL_GROUPS.get(key)
    if group:
        _matches, details = recognize_activity_controls(image)
        entry = unique_target(details.get("anchors", {}), group, image,
                              first=group == "clothing_button")
        if key == "activity_paid_free_confirm" and not paid_confirmation_is_safe(_matches, details):
            raise ValueError("purchase target failed same-frame free-offer gate")
        if key == "activity_paid_free_open" and not paid_free_offer_is_safe(_matches, details):
            raise ValueError("free offer target was not verified")
        point = target_center(entry, image)
        if group == "dice_auto":
            toggle = adjacent_toggle(image, entry)
            if toggle["state"] == "on":
                logger.event(action="control_already_enabled", key=key, toggle=toggle)
                return
            point = toggle["point"]
        logger.event(action="ocr_action_target", key=key, text=entry["text"], box=entry["box"], point=point)
    return _click_ratio_logged(hwnd, image, point, key=key, logger=logger, **kwargs)


def classify_activity_from_matches(matches: MatchMap) -> str:
    """Dispatch an activity from verified action labels and page semantics.

    More specific controls precede broad free-clothing copy. A purchase
    label without the free offer is explicitly unsafe rather than unknown.
    """
    if matches.get("paid_purchase") and not matches.get("paid_free"):
        return "unsafe_paid"
    if matches.get("paid_free"):
        return "paid_diamonds"
    for group, kind in (
        ("token_exchange", "token_exchange"),
        ("dice_auto", "dice_auto"),
        ("puzzle_unlock", "puzzle"),
        ("bingo_unlock", "bingo"),
        ("free_roulette", "free_roulette"),
        ("token_roulette", "token_roulette"),
        # An exact action label is stronger than broad activity copy.
        # In particular, ordinary Pickup tasks contain text such as
        # "强化…服装", which can fuzzily resemble the free-clothing
        # "+5强化" marker.
        ("regular_claim", "regular"),
        ("clothing_claim_now", "free_clothing_style_1"),
        ("clothing_button", "free_clothing_style_2"),
        ("clothing_offer", "free_clothing"),
    ):
        if matches.get(group):
            return kind
    return "unknown"


def recognize_activity_kind(image: Image.Image) -> tuple[str, dict[str, Any]]:
    matches, details = recognize_activity_controls(image)
    return classify_activity_from_matches(matches), details


def _normalized_ui_text(value: object) -> str:
    return re.sub(r"\s+", "", str(value)).replace("：", ":")


def paid_confirmation_is_safe(matches: MatchMap, details: dict[str, Any]) -> bool:
    """Require exact free/purchase text from one immutable OCR frame."""
    anchors = details.get("anchors")
    if anchors is not None:
        free, purchase = anchors.get("paid_free", []), anchors.get("paid_purchase", [])
        if len(free) != 1 or len(purchase) != 1:
            return False
        fb, pb = np.asarray(free[0]["box"]), np.asarray(purchase[0]["box"])
        distance = np.abs(fb.mean(axis=0)-pb.mean(axis=0))
        size = np.maximum(np.ptp(fb, axis=0), np.ptp(pb, axis=0))
        if distance[0] > size[0]*3 or distance[1] > size[1]*12:
            return False
    grouped = details.get("texts")
    if not isinstance(grouped, dict):
        return False
    free_texts = {_normalized_ui_text(text) for text in grouped.get("paid_free", [])}
    purchase_texts = {
        _normalized_ui_text(text) for text in grouped.get("paid_purchase", [])
    }
    unsafe_purchase_copy = any(
        re.search(r"[1-9]\d*", text) or any(word in text for word in ("付费", "钻石", "有偿", "价格"))
        for text in purchase_texts
        if text != "购买"
    )
    return bool(
        matches.get("paid_free")
        and matches.get("paid_purchase")
        and "免费1次" in free_texts
        and "购买" in purchase_texts
        and not unsafe_purchase_copy
    )


def paid_free_offer_is_safe(matches: MatchMap, details: dict[str, Any]) -> bool:
    """Require exact free-offer OCR before even opening the confirmation."""
    grouped = details.get("texts")
    if not isinstance(grouped, dict):
        return False
    free_texts = {_normalized_ui_text(text) for text in grouped.get("paid_free", [])}
    unsafe_copy = any(
        re.search(r"[1-9]\d*", text) or any(word in text for word in ("付费", "钻石", "有偿", "价格"))
        for text in free_texts
        if text != "免费1次"
    )
    return bool(matches.get("paid_free") and "免费1次" in free_texts and not unsafe_copy)


def _dice_switch_state(image: Image.Image) -> tuple[str, dict[str, Any]]:
    _matches, details = recognize_activity_controls(image)
    try:
        entry = unique_target(details.get("anchors", {}), "dice_auto", image)
        toggle = adjacent_toggle(image, entry)
        return toggle["state"], {**details, "toggle": toggle}
    except ValueError as exc:
        return "unknown", {**details, "error": str(exc)}


def _read_texts_at(image: Image.Image, region: NormalizedRegion) -> tuple[list[str], dict[str, Any]]:
    groups = {"identity": {"region": region, "labels": ()}}
    # A full-image OCR box may merge card art, countdowns and adjacent details.
    # Isolate identity regions before recognition rather than filtering the
    # centres of those merged boxes afterwards.
    grouped, _matches, error = _recognize_label_groups(image, groups)
    if error is not None:
        return [], error
    texts = grouped.get("identity", [])
    return texts, {"available": True, "texts": texts}


def _normalized_activity_identity(value: object) -> str:
    text = re.sub(r"[^0-9A-Za-z\u3400-\u9fff]+", "", str(value)).upper()
    text = re.sub(r"D\d+", "", text)
    for generic in ("活动", "任务", "EVENT"):
        text = text.replace(generic, "")
    return text


def _usable_activity_identity(value: object) -> bool:
    normalized = _normalized_activity_identity(value)
    return len(normalized) >= 4 or normalized in SHORT_ACTIVITY_IDENTITIES


def _activity_identity_matches(list_texts: list[str], detail_texts: list[str]) -> bool:
    sources = [
        _normalized_activity_identity(text)
        for text in list_texts
        if _usable_activity_identity(text)
    ]
    targets = [
        value
        for text in detail_texts
        if len(value := _normalized_activity_identity(text)) >= 2
    ]
    for source in sources:
        for target in targets:
            if source in target or target in source:
                return True
            if SequenceMatcher(None, source, target).ratio() >= 0.72:
                return True
    return False


def _repeatable_selected_activity_kind(card_texts: list[str]) -> str | None:
    """Return a kind whose exact card label safely permits same-page reuse."""
    labels = {_normalized_ui_text(text) for text in card_texts}
    # Desktop Bingo is recognized by its fixed single-exchange control.  A
    # batch unlock can leave tokens and the same marked card selected, even
    # after the board resets; require the exact card label before reusing it.
    if "活动兑换所" in labels or "宾果" in labels:
        return "token_exchange"
    if "Pickup活动任务" in labels:
        return "regular"
    if "拼图活动" in labels:
        return "puzzle"
    # Settling the free spin leaves the same marked roulette selected while
    # event tokens remain.  Reuse only the token controls on an exact card.
    if "转盘" in labels:
        return "token_roulette"
    return None


def _distinct_activity_identity_matches(
    card_texts: list[str],
    detail_texts: list[str],
) -> bool:
    """Match an event name while excluding the generic exchange-card label."""
    distinctive = [
        text
        for text in card_texts
        if _normalized_ui_text(text) != "活动兑换所"
    ]
    return _activity_identity_matches(distinctive, detail_texts)


def _activity_list_identity(image: Image.Image) -> tuple[str, ...]:
    """Read stable activity names from the fixed left-hand list area."""
    texts, _details = _read_texts_at(image, ACTIVITY_LIST_TEXT_REGION)
    values = {
        re.sub(r"\d+", "", value)
        for text in texts
        if len(value := _normalized_activity_identity(text)) >= 4
    }
    return tuple(sorted(value for value in values if len(value) >= 4))


def _activity_list_progressed(before: tuple[str, ...], after: tuple[str, ...]) -> bool:
    """Require both an old item to leave and a new item to enter the OCR list."""
    if not before or not after:
        return False

    def has_match(value: str, candidates: tuple[str, ...]) -> bool:
        return any(
            value in candidate
            or candidate in value
            or SequenceMatcher(None, value, candidate).ratio() >= 0.82
            for candidate in candidates
        )

    old_left = any(not has_match(value, after) for value in before)
    new_entered = any(not has_match(value, before) for value in after)
    return old_left and new_entered


def _activity_list_visual_progress(before: Image.Image, after: Image.Image) -> tuple[bool, dict[str, Any]]:
    """Require widespread changes inside list cards, ignoring right-side animation."""
    if before.size != after.size:
        return False, {"error": "client size changed"}
    x, y, w, h = ACTIVITY_LIST_VISUAL_REGION
    box = tuple(round(v) for v in (before.width*x, before.height*y,
                                    before.width*(x+w), before.height*(y+h)))
    def pixels(image):
        return np.asarray(image.convert("RGB").crop(box).resize((64, 160)), dtype=np.float32)
    delta = np.mean(np.abs(pixels(before) - pixels(after)), axis=2)
    changed = delta > 18
    # Several bands must change: a single blinking badge or local text update
    # is insufficient to establish that the list moved.
    band_fractions = [float(band.mean()) for band in np.array_split(changed, 5)]
    changed_bands = sum(fraction >= .15 for fraction in band_fractions)
    progressed = float(changed.mean()) >= .20 and changed_bands >= 3
    return progressed, {"mean_difference": float(delta.mean()),
                        "changed_fraction": float(changed.mean()),
                        "band_fractions": band_fractions, "region": ACTIVITY_LIST_VISUAL_REGION}


def _activity_detail_progressed(before_texts: list[str], after_texts: list[str]) -> bool:
    """Confirm a detail-page change when a stylized card title cannot be linked."""

    def stable_values(texts: list[str]) -> tuple[str, ...]:
        values = {
            normalized
            for text in texts
            if len(normalized := _normalized_activity_identity(text)) >= 4
            and sum(character.isalpha() for character in normalized) >= 4
        }
        return tuple(sorted(values))

    return _activity_list_progressed(
        stable_values(before_texts),
        stable_values(after_texts),
    )


def _activity_list_at_end(
    image: Image.Image, *, unchanged_from: Image.Image | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Require a complete bottom-aligned card and stable caption after a swipe."""
    texts, details = _read_texts_at(image, ACTIVITY_LIST_END_REGION)
    normalized = [_normalized_ui_text(text) for text in texts]
    markers = ("登录加成", "登录活动", "pickup活动任务")
    candidate = len(normalized) == 1 and normalized[0].lower() in markers
    edges = _activity_bottom_card_edges(image) if candidate else []
    aligned = bool(edges) and min(edges) >= .60
    previous = []
    if aligned and unchanged_from is not None and min(_activity_bottom_card_edges(unchanged_from)) >= .60:
        before_texts, _ = _read_texts_at(unchanged_from, ACTIVITY_LIST_END_REGION)
        previous = [_normalized_ui_text(text) for text in before_texts]
    found = aligned and normalized == previous
    return found, {**details, "region": ACTIVITY_LIST_END_REGION,
                   "markers": markers, "normalized_texts": normalized,
                   "footer_candidate": candidate, "bottom_card_edges": edges,
                   "stationary_swipe": unchanged_from is not None,
                   "previous_footer": previous}


def _activity_bottom_card_edges(image: Image.Image) -> list[float]:
    # The lower edge of the previous card, the last card's upper edge and
    # its lower edge must all be visible. A clipped card can inherit the
    # viewport's lower edge but won't have the corresponding full-card gap.
    left, right = (round(image.width * x) for x in (.172, .265))
    bands = []
    for y in (.658, .675, .756):
        top, bottom = (round(image.height * edge) for edge in (y - .004, y + .004))
        pixels = np.asarray(image.crop((left, top, right, bottom)).convert("RGB"), dtype=np.int16)
        edges = np.max(np.abs(np.diff(pixels, axis=0)), axis=2) > 15
        bands.append(float(edges.mean(axis=1).max()) if edges.size else 0.0)
    return bands


def _read_activity_card_identity(
    image: Image.Image,
    badge: dict[str, Any],
) -> tuple[list[str], dict[str, Any]]:
    _x, center_y = badge["center"]
    # The badge is at the card's top-right; its title is rendered near the
    # bottom edge.  Reading around the badge can pick up the previous card.
    region = (0.075, min(0.900, float(center_y) + 0.015), 0.190, 0.080)
    return _read_texts_at(image, region)


def _visible_activity_badges(badges):
    # Badge detection reaches the viewport edge; the card title is below it.
    # A clipped bottom card must be scrolled into view before any card input.
    return [badge for badge in badges if float(badge["center"][1]) + .095 <= .760]


def _unchanged_activity_target(before, current, badge, expected_identity, before_detail_texts):
    """Grant one navigation retry only from the same marked card/source detail."""
    badges = _visible_activity_badges(find_red_exclamation_badges(current, ACTIVITY_LIST_BADGE_REGION))
    nearby = [item for item in badges if max(abs(a-b) for a, b in zip(item["center"], badge["center"])) <= .005]
    if len(nearby) != 1:
        return None
    # Use the fresh card's complete OCR label as the target, including on the
    # foreground retry. No legacy point is permitted when its label is absent.
    y = float(nearby[0]["center"][1])
    box = (round(current.width * .168), round(current.height * (y + .015)),
           round(current.width * .273), round(current.height * (y + .095)))
    crop = current.crop(box)
    _anchors, observations = read_controls(crop, {})
    labels = {_normalized_ui_text(text) for text in expected_identity}
    targets = [entry for entry in observations if entry["text"] in labels
               and not re.fullmatch(r"D-?\d+", entry["text"])]
    if not targets or not _is_activity_page(current)[0]:
        return None
    current_identity, _ = _read_activity_card_identity(current, nearby[0])
    current_labels = {_normalized_ui_text(text) for text in current_identity}
    card_labels = {text for text in labels if re.search(r"活动|任务|转盘|宾果", text)}
    if (not _activity_identity_matches(expected_identity, current_identity)
            or not card_labels.issubset(current_labels)):
        return None
    if card_labels:
        targets = [entry for entry in targets if entry["text"] in card_labels]
    if len(targets) != 1:
        return None
    detail_texts, _ = _read_texts_at(current, ACTIVITY_DETAIL_IDENTITY_REGION)
    if not before_detail_texts or not detail_texts or _activity_detail_progressed(before_detail_texts, detail_texts):
        return None
    source_kind = recognize_activity_kind(before)[0]
    if source_kind in {"unknown", "unsafe_paid"} or source_kind != recognize_activity_kind(current)[0]:
        return None
    progressed, _ = _activity_list_visual_progress(before, current)
    if progressed:
        return None
    cx, cy = target_center(targets[0], crop)
    return ((box[0] + cx * crop.width) / current.width,
            (box[1] + cy * crop.height) / current.height)


def recognize_activity_navigation(image: Image.Image) -> tuple[bool, dict[str, Any]]:
    """Use the fixed upper-left page title, not activity copy in the body."""
    grouped, _matches, error = _recognize_label_groups(image, {"page": CONTROL_GROUPS["page"]})
    if error is not None:
        return False, error
    titles = grouped.get("page", [])
    found = any("活动" in "".join(title.split()) for title in titles)
    return found, {"titles": titles, "region": ACTIVITY_HEADER_REGION}


def _is_activity_page(image: Image.Image) -> tuple[bool, dict[str, Any]]:
    return recognize_activity_navigation(image)


def return_from_activity(hwnd: int, *, logger: RunLogger) -> tuple[bool, str]:
    # Recovery only closes the page; it must not mark incomplete rewards as claimed.
    return return_to_home(hwnd, logger=logger, recognize_source=recognize_activity_navigation,
                          source_name="活动页面")


def _wait_for_image(
    hwnd: int,
    *,
    logger: RunLogger,
    label: str,
    predicate: Callable[[Image.Image], bool],
    timeout: float = STEP_TIMEOUT,
    extend_loading: bool = True,
    step_limit: float | None = None,
) -> tuple[bool, Image.Image]:
    started = time.monotonic()
    limit = started + MAX_NON_DOWNLOAD_WAIT
    if step_limit is not None:
        limit = min(limit, step_limit)
    deadline = min(started + timeout, limit)
    sample = 0
    while True:
        image = safe_capture_client(hwnd, logger=logger)
        sample += 1
        found = predicate(image)
        path = logger.save_image(image, f"{label}-{sample:02d}.png")
        logger.event(
            action="wait_activity_step",
            label=label,
            sample=sample,
            found=found,
            screenshot=str(path),
        )
        if found:
            return True, image
        now = time.monotonic()
        if extend_loading and classify_state(image)[0] in {"loading", "restaurant_loading"}:
            deadline = min(now + timeout, limit)
        if now >= deadline:
            logger.event(action="wait_timeout", label=label, seconds=round(now - started),
                         screenshot=str(path))
            return False, image
        time.sleep(min(POLL_INTERVAL, deadline - now))


def _dismiss_settlements(
    hwnd: int,
    image: Image.Image,
    *,
    logger: RunLogger,
    dry_run: bool,
) -> tuple[bool, Image.Image, str]:
    """Close a bounded sequence of OCR-confirmed reward result overlays."""
    current = image
    for index in range(1, MAX_SETTLEMENTS + 1):
        overlay, details = recognize_reward_overlay_labels(current)
        logger.event(action="recognize_activity_settlement", index=index, found=overlay, details=details)
        if not overlay:
            return True, current, f"closed {index - 1} settlements"
        closed = False
        for attempt in range(1, MAX_SETTLEMENT_DISMISS_ATTEMPTS + 1):
            click_ratio_logged(
                hwnd,
                current,
                (0.50, 0.82),
                key="activity_settlement_close",
                logger=logger,
                dry_run=dry_run,
            )
            if dry_run:
                return True, current, "dry-run planned settlement close"
            closed, current = _wait_for_image(
                hwnd,
                logger=logger,
                label=f"activity-settlement-closed-{index}-attempt-{attempt}",
                predicate=lambda candidate: not recognize_reward_overlay_labels(candidate)[0],
                timeout=SETTLEMENT_TIMEOUT,
            )
            if closed:
                break
            still_overlay, retry_details = recognize_reward_overlay_labels(current)
            logger.event(
                action="activity_settlement_retry_check",
                attempt=attempt,
                found=still_overlay,
                details=retry_details,
            )
            if not still_overlay:
                break
            if attempt >= MAX_SETTLEMENT_DISMISS_ATTEMPTS:
                break
            logger.event(
                action="retry_click",
                key="activity_settlement_close",
                attempt=attempt + 1,
                reason="OCR-confirmed activity settlement remained after the click",
            )
        if not closed:
            return False, current, "activity reward settlement did not close before timeout"
    if recognize_reward_overlay_labels(current)[0]:
        return False, current, f"more than {MAX_SETTLEMENTS} activity settlements appeared"
    return True, current, f"closed {MAX_SETTLEMENTS} settlements"


def _return_to_activity_index(
    hwnd: int,
    image: Image.Image,
    *,
    logger: RunLogger,
    dry_run: bool,
) -> tuple[bool, Image.Image, str]:
    ok, current, reason = _dismiss_settlements(
        hwnd,
        image,
        logger=logger,
        dry_run=dry_run,
    )
    if not ok or dry_run:
        return ok, current, reason
    if _is_activity_page(current)[0]:
        return True, current, reason
    click_ratio_logged(
        hwnd,
        current,
        ACTIVITY_BACK_POINT,
        key="activity_result_back",
        logger=logger,
    )
    returned, current = _wait_for_image(
        hwnd,
        logger=logger,
        label="activity-index-returned",
        predicate=lambda candidate: _is_activity_page(candidate)[0],
    )
    if not returned:
        return False, current, "activity result did not return to the activity index before timeout"
    return True, current, reason


def _same_regular_claim(before: Image.Image, current: Image.Image) -> bool:
    """Permit a single free claim retry only on the same marked task detail."""
    if before.size != current.size or not _is_activity_page(current)[0]:
        return False

    def source(frame):
        kind, details = recognize_activity_kind(frame)
        buttons = details.get("anchors", {}).get("regular_claim", [])
        if kind != "regular" or len(buttons) != 1:
            return None
        badges = _visible_activity_badges(find_red_exclamation_badges(frame, ACTIVITY_LIST_BADGE_REGION))
        if not badges:
            return None
        box = np.asarray(buttons[0]["box"])
        x, y = box.mean(axis=0)
        width, height = np.ptp(box, axis=0)
        button = frame.crop((round(x - width), round(y - height), round(x + width), round(y + height)))
        return (round(x), round(y), sorted(b["bounds"] for b in badges), button.tobytes())

    original = source(before)
    if original is None or source(current) != original:
        return False
    # Several cards can have identical task titles and buttons. Require the
    # list and task panel to remain visually unchanged apart from animation.
    if _activity_list_visual_progress(before, current)[0]:
        return False
    x, y, w, h = ACTIVITY_DETAIL_IDENTITY_REGION
    box = (round(x * before.width), round(y * before.height),
           round((x + w) * before.width), round((y + h) * before.height))
    delta = np.abs(np.asarray(before.crop(box), dtype=float) - np.asarray(current.crop(box), dtype=float))
    return float(np.mean(delta > 18)) < .005


def _click_then_return(
    hwnd: int,
    image: Image.Image,
    point: tuple[float, float],
    *,
    key: str,
    logger: RunLogger,
    dry_run: bool,
) -> tuple[bool, Image.Image, str]:
    click_ratio_logged(hwnd, image, point, key=key, logger=logger, dry_run=dry_run)
    if dry_run:
        return True, image, f"dry-run planned {key}"

    label = f"{key}-effect-{time.time_ns()}"
    step_limit = time.monotonic() + MAX_NON_DOWNLOAD_WAIT

    def wait_effect(attempt):
        return _wait_for_image(
            hwnd, logger=logger, label=f"{label}-attempt-{attempt}",
            predicate=lambda candidate: recognize_reward_overlay_labels(candidate)[0],
            timeout=SETTLEMENT_TIMEOUT, step_limit=step_limit,
        )

    changed, current = wait_effect(1)
    if (not changed and key == "activity_regular_claim_all" and time.monotonic() < step_limit
            and _same_regular_claim(image, current) and time.monotonic() < step_limit):
        logger.event(action="retry_click", key=key, attempt=2, reason="unchanged marked task detail")
        click_ratio_logged(hwnd, current, point, key=key, logger=logger, foreground=True)
        changed, current = wait_effect(2)
    if not changed:
        return False, current, f"{key}：点击后未在单步超时内识别到奖励结算，点击未确认生效"
    return _return_to_activity_index(hwnd, current, logger=logger, dry_run=False)


def _exchange_remaining(image: Image.Image) -> tuple[tuple[int, int] | None, dict[str, Any]]:
    x, y, width, height = EXCHANGE_REMAINING_REGION
    crop = image.crop((round(image.width * x), round(image.height * y),
                       round(image.width * (x + width)), round(image.height * (y + height))))
    try:
        _matches, observations = read_controls(crop, {})
    except ValueError as exc:
        return None, {"error": str(exc)}
    # An isolated complete field, including its caption and denominator. Never
    # extract a zero from reward tiles or accept low-confidence numeric OCR.
    text = re.sub(r"[\s•·]+", "", "".join(entry["text"] for entry in observations))
    match = re.fullmatch(r"剩[余餘][数數]量[:：]?(0|[1-9][0-9]*)[/／]([1-9][0-9]*)", text)
    value = None
    if match and all(entry["score"] >= .95 for entry in observations):
        numerator, denominator = map(int, match.groups())
        if numerator <= denominator:
            value = (numerator, denominator)
    return value, {"text": text, "observations": observations, "remaining": value}


def _exchange_dialog(image, matches=None, details=None):
    if matches is None:
        matches, details = recognize_activity_controls(image)
    observations = details.get("observations", [])
    dialog = [(entry["text"], target_center(entry, image)) for entry in observations
              if entry["score"] >= .90 and .40 <= target_center(entry, image)[0] <= .60
              and .40 <= target_center(entry, image)[1] <= .63]
    titles = [point for text, point in dialog if text == "兑换"]
    prompts = [(match, point) for text, point in dialog if (match := re.fullmatch(
        r"是否进行([1-9]\d*)次兑换[？?]", _normalized_ui_text(text)
    ))]
    cancels = [point for text, point in dialog if text == "取消"]
    try:
        confirmation = unique_target(details.get("anchors", {}), "token_confirm", image)
    except ValueError:
        return None
    point = target_center(confirmation, image)
    if (not matches.get("page") or matches.get("paid_purchase") or len(titles) != 1
            or len(prompts) != 1 or len(cancels) != 1):
        return None
    count, prompt = prompts[0]
    cancel = cancels[0]
    if not (.04 <= prompt[1] - titles[0][1] <= .06 and .06 <= point[1] - prompt[1] <= .08
            and abs(cancel[1] - point[1]) <= .006 and .075 <= point[0] - cancel[0] <= .10):
        return None
    uses = int(count[1])
    group = "token_exchange" if uses == 1 else "token_exchange_batch"
    if matches.get(group, []).count(f"兑换{uses}次") != 1:
        return None
    return uses, point, cancel


def _same_exchange_dialog(previous, current):
    return (previous is not None and current is not None and previous[0] == current[0]
            and np.allclose(previous[1:], current[1:], atol=.004, rtol=0))


def recover_exchange_dialog(hwnd, image, *, logger):
    """Cancel a stable activity dialog and independently verify the return to its board."""
    matches, details = recognize_activity_controls(image)
    if not matches.get("token_confirm"):
        return None
    first = _exchange_dialog(image, matches, details)
    if first is None:
        return False, "活动弹窗内容不明，未点击"
    fresh = safe_capture_client(hwnd, logger=logger)
    current = _exchange_dialog(fresh)
    path = logger.save_image(fresh, "exchange-recovery-check.png")
    logger.event(action="exchange_recovery_check", first=first, current=current, screenshot=str(path))
    if not _same_exchange_dialog(first, current):
        return False, "兑换弹窗位置或内容变化，未点击"
    click_ratio_logged(hwnd, fresh, current[2], key="activity_token_cancel", logger=logger)

    def closed(frame):
        controls, _ = recognize_activity_controls(frame)
        return (_is_activity_page(frame)[0] and "兑换1次" in controls.get("token_exchange", [])
                and not controls.get("token_confirm"))

    ok, _ = _wait_for_image(hwnd, logger=logger, label="exchange-cancelled", predicate=closed,
                            extend_loading=False)
    return (True, "兑换已取消") if ok else (False, "未确认返回活动兑换页")


def _archive_exchange(path, record):
    path.rename(path.with_name("completed-" + record["id"] + ".json"))


def _pending_exchange():
    path = EXCHANGE_STATE_ROOT / "pending.json"
    if not path.exists():
        return None, None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ReceiptBlocked(f"activity token receipt cannot be read: {path}") from exc
    if not isinstance(record, dict):
        raise ReceiptBlocked(f"invalid activity token receipt: {path}")
    if record.get("status") == "completed":
        if len(record.get("post", [])) == 2 and all(
                Path(file).is_file() for file in [record["reward"], *record["post"]]):
            _archive_exchange(path, record)
            return None, None
        raise ReceiptBlocked(f"activity token completion evidence missing: {path}")
    if record.get("status") != "action_pending":
        raise ReceiptBlocked(f"invalid activity token receipt: {path}")
    return path, record


def _exchange_cost(image, group, *, require_stock):
    """Read the selected button and its printed token cost on the current board."""
    matches, details = recognize_activity_controls(image)
    if (not matches.get("page") or not matches.get("token_exchange") or matches.get("token_confirm")
            or matches.get("paid_purchase")):
        return None
    try:
        entry = unique_target(details.get("anchors", {}), group, image)
    except ValueError:
        return None
    x, y = target_center(entry, image)
    price = image.crop((round(image.width * x), round(image.height * (y + .011)),
                        round(image.width * (x + .051)), round(image.height * (y + .051))))
    try:
        _, observations = read_controls(price, {})
    except ValueError:
        return None
    costs = [int(entry["text"]) for entry in observations
             if entry["score"] >= .95 and re.fullmatch(r"[1-9][0-9]*", entry["text"])]
    balance, balance_details = _activity_token_balance(image)
    remaining, _ = _exchange_remaining(image)
    if (len(costs) != 1 or balance is None or balance_details.get("parsed_values") != [balance]
            or costs[0] > balance):
        return None
    if entry["text"] != "全部解锁":
        if entry["text"] != f"兑换{costs[0]}次" or (require_stock and remaining is None):
            return None
        if remaining is not None and costs[0] > remaining[0]:
            return None
    return costs[0], balance, remaining, (x, y)


def _same_exchange_board(before, after):
    """Compare only the event artwork, away from counters, controls and rewards."""
    def artwork(frame):
        box = tuple(round(ratio * size) for ratio, size in zip(
            (.315, .306, .485, .544), (*frame.size, *frame.size)))
        crop = frame.convert("RGB").crop(box).resize((192, 144), Image.Resampling.BILINEAR)
        return np.asarray(crop, dtype=np.float32)

    return float(np.abs(artwork(before) - artwork(after)).mean()) <= 8


def _exchange_end_day(image, day):
    texts, _ = _read_texts_at(image, (.285, .45, .22, .23))
    countdowns = [match for text in texts if (match := re.fullmatch(
        r"活动还剩([1-9]\d?)天", _normalized_ui_text(text)
    ))]
    if len(countdowns) == 1:
        return (date.fromisoformat(day) + timedelta(days=int(countdowns[0][1]))).isoformat()
    return None


def _exchange_scope_expired(hwnd, image, record, logger):
    old_end = record.get("event_end_day")
    day = game_day_key()
    if not old_end or day <= (date.fromisoformat(old_end) + timedelta(days=1)).isoformat():
        return False
    new_end = _exchange_end_day(image, day)
    if not new_end or not record.get("before") or not Path(record["before"]).is_file():
        return False
    fresh = safe_capture_client(hwnd, logger=logger)
    if not _same_exchange_board(image, fresh) or _exchange_end_day(fresh, day) != new_end:
        return False
    with Image.open(record["before"]) as original:
        return not _same_exchange_board(original, image)


def _archive_expired_exchange(hwnd, image, path, record, logger):
    if not _exchange_scope_expired(hwnd, image, record, logger):
        return False
    archive = path.with_name("unresolved-" + record["id"] + ".json")
    path.rename(archive)
    logger.event(action="activity_exchange_period_expired", historical_receipt=str(archive))
    return True


def _account_exchange(hwnd, frame, path, record, logger):
    """Close a proven token dispatch using its original reward and two balance frames."""
    source = record.get("before")
    reward = record.get("reward")
    if not source or not reward or not Path(source).is_file() or not Path(reward).is_file():
        return False, frame, str(ReceiptBlocked(f"活动兑换缺少原始来源或奖励，保留未决：{path}"))
    with Image.open(reward) as original:
        if not recognize_reward_overlay_labels(original)[0]:
            return False, frame, "活动兑换原奖励识别未通过，保留未决"
    observed = []
    with Image.open(source) as original:
        for index, sample in enumerate((frame, safe_capture_client(hwnd, logger=logger)), 1):
            capture = str(logger.save_image(sample, f"exchange-post-{record['id']}-{index}-{time.time_ns()}.png").resolve())
            matches, _ = recognize_activity_controls(sample)
            balance, details = _activity_token_balance(sample)
            observed.append(capture)
            record["post_observations"] = observed
            _write_record(path, record)
            if (not matches.get("page") or not matches.get("token_exchange") or matches.get("token_confirm")
                    or not _same_exchange_board(original, sample) or details.get("parsed_values") != [balance]
                    or balance != record["balance"] - record["count"]):
                return False, sample, "活动兑换同一活动和准确扣减未核实，保留未决"
    record.update(status="completed", post=observed)
    _write_record(path, record)
    _archive_exchange(path, record)
    return True, sample, "活动兑换奖励及两帧准确扣减已核实"


def _accept_exchange_reward(hwnd, frame, path, record, logger):
    record["reward"] = str(logger.save_image(frame, "exchange-reward-" + record["id"] + ".png").resolve())
    _write_record(path, record)
    ok, frame, reason = _return_to_activity_index(hwnd, frame, logger=logger, dry_run=False)
    if not ok:
        return False, frame, reason
    return _account_exchange(hwnd, frame, path, record, logger)


def _confirm_token_exchange(hwnd, path, record, logger):
    previous = None
    dialog = None
    count, balance = record["count"], record["balance"]

    def settled(frame):
        nonlocal previous, dialog
        current = _exchange_dialog(frame)
        reading = _activity_token_balance(frame) if current and current[0] == count else (None, {})
        same = _same_exchange_dialog(previous, current)
        previous = current if reading[0] == balance and reading[1].get("parsed_values") == [balance] else None
        if same and previous is not None:
            dialog = current
            return True
        return False

    ready, frame = _wait_for_image(hwnd, logger=logger, label="activity-token-dialog-stable",
                                  predicate=settled, extend_loading=False)
    if not ready:
        return False, frame, str(ReceiptBlocked(f"活动兑换确认未稳定，保留原输入的未决记录：{path}"))
    record["dialog"] = str(logger.save_image(frame, "exchange-dialog-" + record["id"] + ".png").resolve())
    _write_record(path, record)
    if game_day_key() != record["game_day"]:
        return False, frame, str(ReceiptBlocked(f"game day changed after activity reservation: {path}"))
    click_ratio_logged(hwnd, frame, dialog[1], key="activity_token_confirm", logger=logger)
    rewarded, frame = _wait_for_image(
        hwnd, logger=logger, label="activity_token_confirm-effect",
        predicate=lambda candidate: recognize_reward_overlay_labels(candidate)[0],
        timeout=SETTLEMENT_TIMEOUT, extend_loading=False,
    )
    if not rewarded:
        frame = safe_capture_client(hwnd, logger=logger)
        if not recognize_reward_overlay_labels(frame)[0]:
            unchanged = _exchange_dialog(frame)
            if _same_exchange_dialog(dialog, unchanged) and _activity_token_balance(frame)[0] == balance:
                recovery = recover_exchange_dialog(hwnd, frame, logger=logger)
                if recovery and recovery[0]:
                    frame = safe_capture_client(hwnd, logger=logger)
            return False, frame, str(ReceiptBlocked(f"活动兑换未核实奖励，保留未决并禁止再次确认：{path}"))
    return _accept_exchange_reward(hwnd, frame, path, record, logger)


def _hold_legacy_exchange(image, logger):
    # The 21:44:54 confirmation on 17 December predates the durable journal.
    # The original wait timed out at 603 seconds. Keep this board unresolved.
    evidence = Path(__file__).resolve().parents[1] / "tests/fixtures/recognition"
    source = evidence / "activity-exchange-available.png"
    if not source.is_file():
        return None
    with Image.open(source) as original:
        if not _same_exchange_board(original, image):
            return None
    path = EXCHANGE_STATE_ROOT / "pending.json"
    record = {"status": "action_pending", "id": "2026-12-17T214454-legacy",
              "game_day": "2026-12-17", "event_end_day": "2026-12-30", "count": 95, "balance": 595,
              "before": str(source), "dialog": str(evidence / "activity-exchange-confirmation.png"),
              "original_run": "logs/daily/2026-12-17/214051/11-activity-rewards/events.jsonl"}
    _write_record(path, record, reserve=True)
    logger.event(action="activity_legacy_exchange_unresolved", receipt=str(path), record=record)
    return str(ReceiptBlocked(f"12 月 17 日活动兑换缺少原始奖励，保留未决：{path}"))


def _handle_token_exchange(hwnd, image, *, logger, dry_run):
    if not dry_run:
        try:
            pending, record = _pending_exchange()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return False, image, str(ReceiptBlocked(f"活动兑换账本无法读取：{exc}"))
        if pending and not _archive_expired_exchange(hwnd, image, pending, record, logger):
            return _account_exchange(hwnd, image, pending, record, logger)
    remaining, details = _exchange_remaining(image)
    if remaining is not None and remaining[0] == 0:
        logger.event(action="exchange_pool_exhausted", details=details)
        return False, image, "deferred:活动兑换池剩余数量为 0，未点击兑换或刷新"
    if not dry_run:
        legacy = _hold_legacy_exchange(image, logger)
        if legacy:
            return False, image, legacy
    balance, _ = _activity_token_balance(image)
    if balance is None or balance <= 0:
        return False, image, "活动代币余额无法证实大于零，未点击兑换"
    batch = balance > 1
    group = "token_exchange_batch" if batch else "token_exchange"
    key = "activity_token_exchange_batch" if batch else "activity_token_exchange"
    offer = _exchange_cost(image, group, require_stock=True)
    if offer is None:
        return False, image, "活动兑换来源按钮、代币费用或库存未验证"
    if dry_run:
        click_ratio_logged(hwnd, image, offer[3], key=key, logger=logger, dry_run=True)
        return True, image, "dry-run planned token exchange; no journal"
    fresh = safe_capture_client(hwnd, logger=logger)
    second = _exchange_cost(fresh, group, require_stock=True)
    if (second is None or second[:3] != offer[:3] or not _same_exchange_board(image, fresh)
            or any(abs(a - b) > .004 for a, b in zip(offer[3], second[3]))):
        return False, fresh, "活动兑换来源两帧变化，未点击兑换"
    now = datetime.now(GAME_ZONE)
    identifier = now.strftime("%Y-%m-%dT%H%M%S-%f")
    path = EXCHANGE_STATE_ROOT / "pending.json"
    end_day = _exchange_end_day(image, game_day_key(now))
    if end_day != _exchange_end_day(fresh, game_day_key(now)):
        end_day = None
    record = {"status": "action_pending", "id": identifier, "game_day": game_day_key(now),
              "event_end_day": end_day,
              "count": second[0], "balance": second[1],
              "before": str(logger.save_image(fresh, "exchange-board-before-" + identifier + ".png").resolve())}
    _write_record(path, record, reserve=True)
    if game_day_key() != record["game_day"]:
        return False, fresh, str(ReceiptBlocked(f"game day changed after activity reservation: {path}"))
    click_ratio_logged(hwnd, fresh, second[3], key=key, logger=logger)
    changed, frame = _wait_for_image(
        hwnd, logger=logger, label="activity-token-result",
        predicate=lambda candidate: (recognize_reward_overlay_labels(candidate)[0]
                                     or bool(recognize_activity_controls(candidate)[0].get("token_confirm"))),
        extend_loading=False,
    )
    if not changed:
        return False, frame, str(ReceiptBlocked(f"活动兑换首击未得到结算或确认，保留未决：{path}"))
    if recognize_reward_overlay_labels(frame)[0]:
        return _accept_exchange_reward(hwnd, frame, path, record, logger)
    return _confirm_token_exchange(hwnd, path, record, logger)


def _verify_inactive_exchange(hwnd, image, *, logger):
    """Two matching empty-pool/no-refresh observations permit a no-input skip."""
    def observe(frame):
        remaining, pool_details = _exchange_remaining(frame)
        matches, controls = recognize_activity_controls(frame)
        page, _ = _is_activity_page(frame)
        signature = None
        evidence = {"pool": pool_details, "page": page, "controls": controls}
        if (not page or classify_activity_from_matches(matches) != "token_exchange"
                or remaining is None or remaining[0] != 0
                or matches.get("token_confirm") or recognize_reward_overlay_labels(frame)[0]
                or len(controls.get("anchors", {}).get("token_refresh", [])) != 1):
            return signature, evidence
        x, y, width, height = EXCHANGE_REFRESH_COUNT_REGION
        crop = frame.crop((round(frame.width * x), round(frame.height * y),
                           round(frame.width * (x + width)), round(frame.height * (y + height))))
        try:
            _, entries = read_controls(crop, {})
        except ValueError as exc:
            return None, {**evidence, "refresh_error": str(exc)}
        # No resources means no refresh is possible. This never authorizes a
        # refresh or infers its currency from the button's disabled colour.
        refresh_absent = (len(entries) == 1 and entries[0]["score"] >= .95
                          and re.fullmatch(r"0[/／]1", entries[0]["text"]) is not None)
        texts, _ = _read_texts_at(frame, ACTIVITY_DETAIL_IDENTITY_REGION)
        identity = tuple(sorted({_normalized_activity_identity(text) for text in texts
                                 if sum(character.isalpha() for character in text) >= 4}))
        if refresh_absent and identity:
            signature = (remaining, identity)
        return signature, {**evidence, "refresh": entries, "identity": identity}

    first, before = observe(image)
    stamp = time.time_ns()
    source = logger.save_image(image, f"exchange-inactive-{stamp}-source.png")
    if first is None:
        logger.event(action="exchange_inactive_check", verified=False, before=before, screenshot=str(source))
        return False, image
    time.sleep(POLL_INTERVAL)
    current = safe_capture_client(hwnd, logger=logger)
    second, after = observe(current)
    post = logger.save_image(current, f"exchange-inactive-{stamp}-second.png")
    verified = first == second
    logger.event(action="exchange_inactive_check", verified=verified, before=before, after=after,
                 screenshots=[str(source), str(post)], input_sent=False)
    return verified, current


def _same_checked_activity_card(source, current, y):
    """Only an unchanged card interior can reuse a viewport-local no-action check."""
    if source.size != current.size:
        return False
    box = (round(current.width * .175), round(current.height * (y + .015)),
           round(current.width * .260), round(current.height * (y + .090)))
    before = np.asarray(source.convert("RGB").crop(box))
    after = np.asarray(current.convert("RGB").crop(box))
    # Cache reuse can affect completion, so "not enough change to prove a
    # scroll" is insufficient. Any card change requires a fresh check.
    return np.array_equal(before, after)


def _handle_dice_auto(
    hwnd: int, image: Image.Image, *, logger: RunLogger, dry_run: bool
) -> tuple[bool, Image.Image, str]:
    """Locate automatic play by text; enable only a verified adjacent OFF toggle."""
    click_ratio_logged(
        hwnd,
        image,
        DICE_AUTO_POINT,
        key="activity_dice_auto",
        logger=logger,
        dry_run=dry_run,
    )
    if dry_run:
        return True, image, "dry-run planned dice auto entry; switch was not clicked"

    recognized, current = _wait_for_image(
        hwnd,
        logger=logger,
        label="activity-dice-switch-state",
        predicate=lambda candidate: _dice_switch_state(candidate)[0] in {"on", "off"},
    )
    if not recognized:
        return False, current, (
            "dice auto switch state was not confirmed near the OCR label; "
            "switch was not clicked"
        )
    state, details = _dice_switch_state(current)
    logger.event(action="recognize_dice_switch", state=state, details=details)
    if state == "off":
        click_ratio_logged(
            hwnd,
            current,
            DICE_SWITCH_POINT,
            key="activity_dice_switch_on",
            logger=logger,
        )
        enabled, current = _wait_for_image(
            hwnd,
            logger=logger,
            label="activity-dice-switch-enabled",
            predicate=lambda candidate: _dice_switch_state(candidate)[0] == "on",
        )
        if not enabled:
            return False, current, "dice auto switch did not reach OCR-confirmed ON state"

    # Activities_GetRoll_AutoOn waits for the automatic run before returning
    # to the activity index.  Preserve that settle interval, then require the
    # fixed-position activity title (or a reward overlay that is closed below).
    time.sleep(DICE_RUN_SETTLE_SECONDS)
    returned, current = _wait_for_image(
        hwnd,
        logger=logger,
        label="activity-dice-auto-return",
        predicate=lambda candidate: (
            _is_activity_page(candidate)[0]
            or recognize_reward_overlay_labels(candidate)[0]
        ),
        timeout=SETTLEMENT_TIMEOUT,
    )
    if not returned:
        return False, current, "dice automatic run did not return before timeout"
    return _return_to_activity_index(hwnd, current, logger=logger, dry_run=False)


def _handle_free_clothing(
    hwnd: int, image: Image.Image, *, logger: RunLogger, dry_run: bool
) -> tuple[bool, Image.Image, str]:
    click_ratio_logged(
        hwnd, image, CLOTHING_OPEN_POINT, key="activity_clothing_open", logger=logger, dry_run=dry_run
    )
    if dry_run:
        return True, image, "dry-run planned free clothing entry"
    found, current = _wait_for_image(
        hwnd,
        logger=logger,
        label="activity-clothing-style",
        predicate=lambda candidate: (
            _is_activity_page(candidate)[0]
            and classify_activity_from_matches(
                recognize_activity_controls(candidate)[0]
            ) in {"free_clothing_style_1", "free_clothing_style_2"}
        ),
    )
    if not found:
        return False, current, "free clothing claim style was not recognized before timeout"
    kind, _details = recognize_activity_kind(current)
    return _handle_activity(kind, hwnd, current, logger=logger, dry_run=False)


def _clothing_style_2_rows(image: Image.Image) -> tuple[list[int], dict[str, Any] | None]:
    _matches, details = recognize_activity_controls(image)
    if not details.get("available"):
        return [], details
    return list(range(len(details.get("anchors", {}).get("clothing_button", [])))), None


def _handle_clothing_style_2(
    hwnd: int, image: Image.Image, *, logger: RunLogger, dry_run: bool
) -> tuple[bool, Image.Image, str]:
    current = image
    for repeat in range(1, MAX_ACTION_REPEATS + 1):
        matches, details = recognize_activity_controls(current)
        matched_rows, row_error = _clothing_style_2_rows(current)
        logger.event(
            action="recognize_clothing_style_2",
            repeat=repeat,
            found=bool(matches.get("clothing_button") and matched_rows),
            matched_rows=matched_rows,
            details=details,
            row_error=row_error,
        )
        if not matches.get("clothing_button"):
            return _return_to_activity_index(hwnd, current, logger=logger, dry_run=dry_run)
        if not matched_rows:
            return False, current, "free clothing style 2 button row could not be fixed safely"
        row = matched_rows[0]
        click_ratio_logged(
            hwnd,
            current,
            ((1030 + 73) / 1280, (254 + row * 65 + 32.5) / 720),
            key="activity_clothing_claim_button",
            logger=logger,
            dry_run=dry_run,
        )
        if dry_run:
            return True, current, "dry-run planned free clothing style 2 claim"
        changed, current = _wait_for_image(
            hwnd,
            logger=logger,
            label=f"activity-clothing-row-{row}-effect",
            predicate=lambda candidate, claimed_row=row: (
                recognize_reward_overlay_labels(candidate)[0]
                or (
                    _is_activity_page(candidate)[0]
                    and claimed_row not in _clothing_style_2_rows(candidate)[0]
                )
            ),
            timeout=SETTLEMENT_TIMEOUT,
        )
        if not changed:
            return False, current, (
                "free clothing style 2 claim produced no fixed-position OCR "
                "state change before timeout"
            )
        ok, current, reason = _dismiss_settlements(
            hwnd, current, logger=logger, dry_run=False
        )
        if not ok:
            return False, current, reason
    return False, current, f"free clothing style 2 exceeded {MAX_ACTION_REPEATS} claim clicks"


def _handle_paid_diamonds(
    hwnd: int, image: Image.Image, *, logger: RunLogger, dry_run: bool
) -> tuple[bool, Image.Image, str]:
    initial_matches, initial_details = recognize_activity_controls(image)
    if initial_matches.get("paid_purchase"):
        safe = paid_confirmation_is_safe(initial_matches, initial_details)
        logger.event(
            action="paid_confirmation_safety_gate",
            safe=safe,
            resumed=True,
            details=initial_details,
        )
        if not safe:
            return False, image, (
                "unsafe paid-diamond confirmation: the same frame did not contain both "
                "'免费1次' and '购买'; purchase was not clicked"
            )
        return _click_then_return(
            hwnd,
            image,
            PAID_PURCHASE_POINT,
            key="activity_paid_free_confirm",
            logger=logger,
            dry_run=dry_run,
        )

    offer_safe = paid_free_offer_is_safe(initial_matches, initial_details)
    logger.event(
        action="paid_free_offer_safety_gate",
        safe=offer_safe,
        details=initial_details,
    )
    if not offer_safe:
        return False, image, (
            "unsafe paid-diamond offer: fixed-position OCR did not contain exact "
            "'免费1次'; offer was not clicked"
        )

    # Opening the exact free offer is not the purchase confirmation.  The
    # latter gets its own same-frame safety gate below.
    click_ratio_logged(
        hwnd, image, PAID_FREE_POINT, key="activity_paid_free_open", logger=logger, dry_run=dry_run
    )
    if dry_run:
        return True, image, "dry-run stopped before paid-diamond purchase confirmation"
    appeared, dialog = _wait_for_image(
        hwnd,
        logger=logger,
        label="activity-paid-free-confirmation",
        predicate=lambda candidate: bool(recognize_activity_controls(candidate)[0].get("paid_purchase")),
    )
    if not appeared:
        return False, dialog, "paid-diamond purchase confirmation did not appear before timeout"

    # One OCR call over one immutable screenshot proves both labels coexist.
    matches, details = recognize_activity_controls(dialog)
    safe = paid_confirmation_is_safe(matches, details)
    logger.event(action="paid_confirmation_safety_gate", safe=safe, details=details)
    if not safe:
        return False, dialog, (
            "unsafe paid-diamond confirmation: the same frame did not contain both "
            "'免费1次' and '购买'; purchase was not clicked"
        )
    return _click_then_return(
        hwnd,
        dialog,
        PAID_PURCHASE_POINT,
        key="activity_paid_free_confirm",
        logger=logger,
        dry_run=False,
    )


def _activity_token_balance(image: Image.Image) -> tuple[int | None, dict[str, Any]]:
    texts, details = _read_texts_at(image, ROULETTE_BALANCE_REGION)
    values = []
    for text in texts:
        compact = str(text).replace(",", "").replace(" ", "")
        if compact.isdigit():
            values.append(int(compact))
    balance = max(values) if values else None
    return balance, {**details, "parsed_values": values, "balance": balance}


def _handle_token_roulette(
    hwnd: int,
    image: Image.Image,
    *,
    logger: RunLogger,
    dry_run: bool,
) -> tuple[bool, Image.Image, str]:
    balance, details = _activity_token_balance(image)
    logger.event(action="recognize_roulette_token_balance", balance=balance, details=details)
    if balance is None:
        logger.event(
            action="roulette_balance_fallback",
            reason="顶部单个数字未识别，仅尝试固定位置的单次按钮",
        )
        point = TOKEN_ROULETTE_POINT
        key = "activity_token_roulette_1_balance_unreadable"
        return _click_then_return(
            hwnd,
            image,
            point,
            key=key,
            logger=logger,
            dry_run=dry_run,
        )
    if balance <= 0:
        return False, image, "活动代币为 0，未点击转盘"
    if balance >= 10:
        point = TOKEN_ROULETTE_TEN_POINT
        key = "activity_token_roulette_10"
    else:
        point = TOKEN_ROULETTE_POINT
        key = "activity_token_roulette_1"
    return _click_then_return(
        hwnd,
        image,
        point,
        key=key,
        logger=logger,
        dry_run=dry_run,
    )


def _handle_activity(
    kind: str,
    hwnd: int,
    image: Image.Image,
    *,
    logger: RunLogger,
    dry_run: bool,
) -> tuple[bool, Image.Image, str]:
    logger.event(action="dispatch_activity", kind=kind)
    if kind == "unsafe_paid":
        return False, image, "unsafe or ordinary paid state detected; purchase was not clicked"
    if kind == "token_exchange":
        return _handle_token_exchange(hwnd, image, logger=logger, dry_run=dry_run)
    if kind == "dice_auto":
        return _handle_dice_auto(hwnd, image, logger=logger, dry_run=dry_run)
    if kind == "free_clothing":
        return _handle_free_clothing(hwnd, image, logger=logger, dry_run=dry_run)
    if kind == "free_clothing_style_2":
        return _handle_clothing_style_2(hwnd, image, logger=logger, dry_run=dry_run)
    if kind == "paid_diamonds":
        return _handle_paid_diamonds(hwnd, image, logger=logger, dry_run=dry_run)
    if kind == "token_roulette":
        return _handle_token_roulette(hwnd, image, logger=logger, dry_run=dry_run)

    actions = {
        "regular": (REGULAR_CLAIM_POINT, "activity_regular_claim_all", "regular_claim"),
        "puzzle": (PUZZLE_UNLOCK_POINT, "activity_puzzle_unlock_all", "puzzle_unlock"),
        "bingo": (BINGO_UNLOCK_POINT, "activity_bingo_unlock_all", "bingo_unlock"),
        "free_roulette": (FREE_ROULETTE_POINT, "activity_free_roulette", "free_roulette"),
        "free_clothing_style_1": (
            CLOTHING_CLAIM_NOW_POINT,
            "activity_clothing_claim_now",
            "clothing_claim_now",
        ),
    }
    if kind not in actions:
        return False, image, "marked activity type could not be recognized safely"
    point, key, _trigger_group = actions[kind]
    return _click_then_return(
        hwnd,
        image,
        point,
        key=key,
        logger=logger,
        dry_run=dry_run,
    )


def _click_marked_activity(
    hwnd: int,
    image: Image.Image,
    badge: dict[str, Any],
    *,
    logger: RunLogger,
    dry_run: bool,
    selection_label: str = "activity-selected",
) -> tuple[bool, Image.Image, str]:
    badge_x, badge_y = badge["center"]
    expected_identity, identity_details = _read_activity_card_identity(image, badge)
    logger.event(
        action="recognize_activity_card_identity",
        texts=expected_identity,
        details=identity_details,
    )
    if not any(_usable_activity_identity(text) for text in expected_identity):
        return False, image, "带红色感叹号的活动名称未能在固定位置识别，未点击"
    before_detail_texts, before_detail_details = _read_texts_at(
        image,
        ACTIVITY_DETAIL_IDENTITY_REGION,
    )
    logger.event(
        action="recognize_activity_detail_before_selection",
        texts=before_detail_texts,
        details=before_detail_details,
    )
    before_identity_matched = _activity_identity_matches(
        expected_identity,
        before_detail_texts,
    )
    repeatable_kind = _repeatable_selected_activity_kind(expected_identity)
    before_kind = "unknown"
    before_distinct_identity_matched = False
    if before_identity_matched and repeatable_kind is not None:
        before_kind, _details = recognize_activity_kind(image)
        before_distinct_identity_matched = _distinct_activity_identity_matches(
            expected_identity,
            before_detail_texts,
        )
    point = (max(0.0, badge_x - 50 / 1280), min(1.0, badge_y + 10 / 720))
    click_ratio_logged(
        hwnd, image, point, key="activity_marked_list_entry", logger=logger, dry_run=dry_run
    )
    if dry_run:
        return True, image, "dry-run planned marked activity selection"

    def selection_confirmed(candidate: Image.Image) -> bool:
        if not _is_activity_page(candidate)[0]:
            return False
        detail_texts, _details = _read_texts_at(candidate, ACTIVITY_DETAIL_IDENTITY_REGION)
        identity_matched = _activity_identity_matches(expected_identity, detail_texts)
        # A related activity can expose the same event name and words such as
        # “兑换所” before the clicked card has finished loading.  Only a new
        # match can prove selection; otherwise require the detail OCR to move.
        identity_newly_matched = identity_matched and not before_identity_matched
        detail_progressed = _activity_detail_progressed(
            before_detail_texts,
            detail_texts,
        )
        kind, _details = recognize_activity_kind(candidate)
        same_activity_remains_selected = (
            repeatable_kind is not None
            and before_kind == repeatable_kind == kind
            and before_distinct_identity_matched
            and _distinct_activity_identity_matches(expected_identity, detail_texts)
        )
        confirmed = bool(
            kind != "unknown"
            and (repeatable_kind is None or kind == repeatable_kind)
            and (
                identity_newly_matched
                or detail_progressed
                or same_activity_remains_selected
            )
        )
        logger.event(action="recognize_activity_selection", label=selection_label,
                     expected_identity=expected_identity, detail_texts=detail_texts,
                     expected_kind=repeatable_kind, kind=kind,
                     identity_matched=identity_matched, identity_newly_matched=identity_newly_matched,
                     detail_progressed=detail_progressed, same_activity=same_activity_remains_selected,
                     confirmed=confirmed)
        return confirmed

    changed, current = _wait_for_image(
        hwnd,
        logger=logger,
        label=selection_label,
        predicate=selection_confirmed,
    )
    if not changed:
        # The final observation is the retry source, never the pre-click frame.
        # A new/unknown detail must never replay the selection.
        logger.save_image(current, selection_label + "-retry-source.png")
        point = _unchanged_activity_target(image, current, badge, expected_identity, before_detail_texts)
        logger.event(action="activity_selection_retry_check", permitted=point is not None, point=point)
        if point is not None:
            click_ratio_logged(hwnd, current, point, key="activity_marked_list_entry_retry",
                               logger=logger, foreground=True)
            changed, current = _wait_for_image(
                hwnd, logger=logger, label=selection_label + "-retry", predicate=selection_confirmed)
    if not changed:
        return False, current, (
            "点击带红色感叹号的活动后，详情标题未与列表名称匹配，或活动类型未识别"
        )
    return True, current, "selected marked activity"


def _finish_at_home(
    hwnd: int,
    *,
    logger: RunLogger,
    completed: int,
) -> tuple[bool, str]:
    """Execute Activities_Fin and require fixed-position home OCR before success."""
    returned, reason = return_to_home(
        hwnd,
        logger=logger,
        recognize_source=_is_activity_page,
        source_name="活动页面",
        notification_target="events",
        notification_name="活动",
    )
    if not returned:
        return False, reason
    if completed:
        return True, f"completed: processed {completed} marked activities; {reason}"
    return True, f"skipped: activity page had no actionable red exclamation; {reason}"


def _run_activity_rewards_impl(*, dry_run: bool, log_root: Path) -> tuple[bool, str]:
    """Collect every supported marked activity reward with bounded loops."""
    logger = RunLogger(log_root, annotate_clicks=True)
    logger.event(action="start", flow="activity_rewards", dry_run=dry_run)
    hwnd = find_game_window()
    if not hwnd:
        reason = "game window not found"
        logger.failure(reason)
        return False, reason

    image = safe_capture_client(hwnd, logger=logger)
    is_home, home_details = recognize_home_labels(image)
    logger.event(action="recognize_home_before_activity", found=is_home, details=home_details)
    opened, activity_page_details = (
        (False, {"skipped": "home OCR already confirmed"})
        if is_home
        else _is_activity_page(image)
    )
    if opened:
        logger.event(
            action="resume_activity_page",
            reason="fixed-position activity title already recognized",
            details=activity_page_details,
        )
        if dry_run:
            return True, "completed: dry-run resumed at activity page without clicking"
    else:
        home_ready, image, home_reason = prepare_actionable_home(
            hwnd, logger=logger, dry_run=dry_run
        )
        if not home_ready:
            logger.failure(home_reason)
            return False, home_reason
        has_notification, notification_details = detect_home_reward_notification(image, "events")
        logger.event(
            action="detect_notification",
            target="events",
            found=has_notification,
            details=notification_details,
        )
        if not has_notification:
            pending, _ = _pending_exchange() if not dry_run else (None, None)
            if not pending:
                return True, "skipped: home activity icon has no red exclamation"
            logger.event(action="activity_open_for_readonly_accounting", receipt=str(pending))

        opened, image, entry_details = navigate_from_home(
            hwnd, image, HOME_ACTIVITY_POINT, key="home_activity",
            recognize=_is_activity_page, label="activity-index-opened",
            logger=logger, dry_run=dry_run, timeout=STEP_TIMEOUT,
            attempts=MAX_ACTIVITY_ENTRY_CLICKS, click=click_ratio_logged,
        )
        if dry_run:
            return True, "completed: dry-run planned activity entry; no purchase confirmation was clicked"
        if not opened:
            logger.event(action="activity_entry_failed", details=entry_details)
            reason = "点击活动后固定位置文字仍未确认活动页；仅在新截图确认可操作主页时有限重试"
            logger.failure(reason)
            return False, reason

    completed = 0
    swipes = 0
    reentries = 0
    action_hits: dict[str, int] = {}
    deferred: list[str] = []
    deferred_cards: list[tuple[float, Image.Image, bool]] = []
    inactive_exchanges = 0
    unchanged_from = None
    for cycle in range(1, MAX_SCAN_CYCLES + 1):
        is_page, page_details = _is_activity_page(image)
        logger.event(
            action="recognize_activity_page",
            cycle=cycle,
            found=is_page,
            details=page_details,
        )
        if not is_page:
            reason = "activity loop lost the fixed-position activity title"
            logger.failure(reason)
            return False, reason

        all_badges = find_red_exclamation_badges(image, ACTIVITY_LIST_BADGE_REGION)
        visible_badges = _visible_activity_badges(all_badges)
        def deferred_here(badge):
            y = float(badge["center"][1])
            for old_y, source, _inactive in deferred_cards:
                # Suppress only this viewport's unchanged card list. A scroll
                # invalidates these positions; names can repeat across cards.
                if abs(y - old_y) <= .005 and _same_checked_activity_card(source, image, y):
                    return True
            return False
        badges = [badge for badge in visible_badges if not deferred_here(badge)]
        logger.event(action="scan_activity_badges", cycle=cycle, count=len(badges), badges=badges,
                     clipped=len(all_badges) - len(visible_badges), deferred=len(visible_badges) - len(badges))
        if badges:
            unchanged_from = None
            selected, image, reason = _click_marked_activity(
                hwnd, image, badges[0], logger=logger, dry_run=False,
                selection_label=f"activity-selected-{cycle}",
            )
            if not selected:
                logger.failure(reason)
                return False, reason
            kind, details = recognize_activity_kind(image)
            logger.event(action="recognize_activity_kind", cycle=cycle, kind=kind, details=details)
            action_hits[kind] = action_hits.get(kind, 0) + 1
            action_limit = MAX_SCAN_CYCLES if kind == "token_exchange" else MAX_ACTION_REPEATS
            if action_hits[kind] > action_limit:
                reason = (
                    f"activity {kind} exceeded per-action hard limit "
                    f"{action_limit}"
                )
                logger.failure(reason)
                return False, reason
            ok, image, reason = _handle_activity(
                kind, hwnd, image, logger=logger, dry_run=False
            )
            if not ok:
                if kind == "token_exchange" and reason.startswith(ReceiptBlocked.prefix):
                    visible, _ = recognize_activity_kind(image)
                    matches, _ = recognize_activity_controls(image)
                    if visible == "token_exchange" and not matches.get("token_confirm"):
                        logger.failure(reason)
                        deferred.append(reason)
                        deferred_cards.append((float(badges[0]["center"][1]), image.copy(), False))
                        continue
                if kind == "token_exchange" and reason.startswith("deferred:"):
                    verified, image = _verify_inactive_exchange(hwnd, image, logger=logger)
                    if verified:
                        inactive_exchanges += 1
                        deferred_cards.append((float(badges[0]["center"][1]), image.copy(), True))
                        logger.event(action="activity_skipped_inactive_exchange", cycle=cycle,
                                     reason="two frames: empty pool and no refresh resource; no input")
                        continue
                    logger.failure(reason)
                    deferred.append(reason)
                    deferred_cards.append((float(badges[0]["center"][1]), image.copy(), False))
                    logger.event(action="activity_deferred", reason=reason, cycle=cycle)
                    continue
                logger.failure(reason)
                return False, reason
            completed += 1
            # A reward may grant refresh resources. Earlier no-action evidence
            # cannot exempt its badge after that settlement: check it again.
            inactive_exchanges = 0
            deferred_cards = [card for card in deferred_cards if not card[2]]
            continue

        at_end, end_details = _activity_list_at_end(image, unchanged_from=unchanged_from)
        if len(all_badges) > len(visible_badges):
            at_end = False  # A clipped marked card still requires inspection.
        logger.event(
            action="recognize_activity_list_end",
            cycle=cycle,
            found=at_end,
            details=end_details,
        )
        if at_end:
            pending, record = _pending_exchange()
            if pending:
                pending_reason = str(ReceiptBlocked(f"活动扫描已结束，仍缺兑换核账凭据：{pending}"))
                controls, _ = recognize_activity_controls(image)
                if (controls.get("page") and controls.get("token_exchange") and not controls.get("token_confirm")):
                    if _archive_expired_exchange(hwnd, image, pending, record, logger):
                        pending = None
                    elif record.get("reward") and record.get("before") and Path(record["before"]).is_file():
                        with Image.open(record["before"]) as original:
                            same_board = _same_exchange_board(original, image)
                        if same_board:
                            verified, image, pending_reason = _account_exchange(hwnd, image, pending, record, logger)
                            if verified:
                                pending = None
                if pending:
                    deferred.append(pending_reason)
            if deferred:
                # Check independent activities first, then preserve the original
                # unresolved pool and its badge; navigation is not completion.
                returned, home_reason = return_to_home(
                    hwnd, logger=logger, recognize_source=_is_activity_page, source_name="活动页面")
                reason = "; ".join(dict.fromkeys(deferred)) + f"；其他活动已扫描；{home_reason}"
                if not returned or any(not item.startswith(ReceiptBlocked.prefix) for item in deferred):
                    reason = "活动扫描或返回未核实：" + reason
                logger.event(action="activity_deferred_scan_finished", returned_home=returned, reason=reason)
                logger.failure(reason)
                return False, reason
            if inactive_exchanges:
                returned, home_reason = return_to_home(
                    hwnd, logger=logger, recognize_source=_is_activity_page, source_name="活动页面")
                reason = (f"{'completed' if completed else 'skipped'}: scanned activity list; "
                          f"{inactive_exchanges} empty exchanges have no refresh resource; "
                          f"processed {completed} activities; {home_reason}")
                logger.event(action="activity_inactive_scan_finished", returned_home=returned,
                             inactive_exchanges=inactive_exchanges, processed=completed, reason=reason)
                if not returned:
                    logger.failure(reason)
                return returned, reason
            finished, reason = _finish_at_home(
                hwnd,
                logger=logger,
                completed=completed,
            )
            if finished:
                return True, reason

            # The game can keep the homepage Activities badge after one list
            # pass.  Upstream returns through Activities_InIndex in this state,
            # because reopening the page refreshes the list and can expose the
            # remaining marked entry.  Only retry when both fixed home OCR and
            # the exact Activities badge independently confirm that state.
            is_home, image, home_reason = prepare_actionable_home(
                hwnd,
                logger=logger,
                dry_run=False,
            )
            home_details = {"reason": home_reason}
            has_notification = False
            notification_details: dict[str, Any] = {
                "skipped": "fixed-position home OCR was not confirmed"
            }
            if is_home:
                has_notification, notification_details = (
                    detect_home_reward_notification(image, "events")
                )
            logger.event(
                action="activity_completion_retry_check",
                home=is_home,
                home_details=home_details,
                notification=has_notification,
                notification_details=notification_details,
                reentries=reentries,
            )
            if is_home and not has_notification:
                prefix = "completed" if completed else "skipped"
                return True, (
                    f"{prefix}: homepage activity notification cleared "
                    "after the completion wait"
                )
            if not (is_home and has_notification):
                logger.failure(reason)
                return False, reason
            if reentries >= MAX_ACTIVITY_REENTRIES:
                retry_reason = (
                    "主页活动红点在重新扫描 "
                    f"{MAX_ACTIVITY_REENTRIES} 次后仍存在，不能判定该环节完成"
                )
                logger.failure(retry_reason)
                return False, retry_reason

            opened, image, entry_details = navigate_from_home(
                hwnd, image, HOME_ACTIVITY_POINT, key="home_activity_reentry",
                recognize=_is_activity_page,
                label=f"activity-index-reopened-{reentries + 1}",
                logger=logger, timeout=STEP_TIMEOUT,
                attempts=MAX_ACTIVITY_ENTRY_CLICKS, click=click_ratio_logged,
            )
            if not opened:
                logger.event(action="activity_reentry_failed", details=entry_details)
                retry_reason = "主页活动红点仍存在，但重新进入活动页未成功"
                logger.failure(retry_reason)
                return False, retry_reason
            reentries += 1
            swipes = 0
            unchanged_from = None
            logger.event(
                action="activity_scan_reentered",
                reentries=reentries,
                reason="homepage activity notification remained after a full list scan",
            )
            continue
        if swipes >= MAX_ACTIVITY_SWIPES:
            reason = (
                f"活动列表已滑动 {MAX_ACTIVITY_SWIPES} 次，但未识别到列表底部文字，"
                "为避免漏领未判定完成"
            )
            logger.failure(reason)
            return False, reason
        before_identity = _activity_list_identity(image)
        before_scroll = image.copy()
        before_path = logger.save_image(before_scroll, f"scroll-{cycle}-before.png")
        end_probe = False
        for attempt in range(1, 4):
            begin, end = SCROLL_BEGIN, SCROLL_END
            if end_probe:
                card_x = ACTIVITY_LIST_VISUAL_REGION[0] + ACTIVITY_LIST_VISUAL_REGION[2] / 2
                begin, end = (card_x, begin[1]), (card_x, end[1])
            swipe_ratio_logged(
                hwnd,
                image,
                begin,
                end,
                key=f"activity_list_scroll_{cycle}_attempt_{attempt}",
                logger=logger,
                duration=ACTIVITY_SCROLL_DURATION,
                end_hold=ACTIVITY_SCROLL_END_HOLD,
                foreground=True,
            )
            swipes += 1
            time.sleep(POLL_INTERVAL)
            image = safe_capture_client(hwnd, logger=logger)
            if not _is_activity_page(image)[0]:
                reason = "activity title was lost while scrolling the activity list"
                logger.failure(reason)
                return False, reason
            next_badges = find_red_exclamation_badges(image, ACTIVITY_LIST_BADGE_REGION)
            after_identity = _activity_list_identity(image)
            progressed, visual_details = _activity_list_visual_progress(before_scroll, image)
            stationary = (
                not progressed
                and visual_details.get("mean_difference", float("inf")) <= 3
                and visual_details.get("changed_fraction", float("inf")) <= .02
            )
            # A probe at the end does not invalidate checks on cards that
            # remained in the same viewport. Movement still invalidates them.
            if not stationary:
                deferred_cards.clear()
            after_path = logger.save_image(image, f"scroll-{cycle}-attempt-{attempt}-after.png")
            candidate, end_details = _activity_list_at_end(image, unchanged_from=before_scroll if stationary else None)
            at_end = candidate and end_probe
            unchanged_from = before_scroll if at_end else None
            logger.event(
                action="activity_scroll_result",
                cycle=cycle,
                swipes=swipes,
                next_badges=len(next_badges),
                before_identity=before_identity,
                after_identity=after_identity,
                progressed=progressed,
                visual_details=visual_details,
                before_screenshot=str(before_path),
                after_screenshot=str(after_path),
                at_end=at_end,
                end_candidate=candidate,
                end_details=end_details,
            )
            has_unhandled_badge = any(not deferred_here(badge) for badge in next_badges)
            if not has_unhandled_badge and not progressed and not at_end:
                if (attempt < 2 or (attempt < 3 and candidate)) and swipes < MAX_ACTIVITY_SWIPES:
                    logger.event(action="retry_swipe", cycle=cycle, attempt=attempt + 1,
                                 reason=("confirm stationary end from the card interior" if candidate else
                                         "activity title confirmed but movement and end are unverified"))
                    end_probe = candidate
                    before_scroll = image.copy()
                    before_identity = after_identity
                    before_path = after_path
                    continue
                reason = "活动列表滑动后卡片区域图像未确认变化，未判定完成"
                logger.failure(reason)
                return False, reason
            break

    reason = f"activity scan exceeded hard limit {MAX_SCAN_CYCLES}"
    logger.failure(reason)
    return False, reason


def run_activity_rewards(*, dry_run: bool, log_root: Path) -> tuple[bool, str]:
    """Persist unexpected direct-entry failures using the common flow contract."""
    try:
        return _run_activity_rewards_impl(dry_run=dry_run, log_root=log_root)
    except Exception as exc:  # noqa: BLE001 - keep the game open and preserve diagnostics.
        reason = str(exc) if isinstance(exc, ReceiptBlocked) else f"activity rewards failed: {exc!r}"
        RunLogger(log_root, annotate_clicks=True).failure(reason)
        return False, reason


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect BrownDust II activity rewards.")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--log-root", type=Path, required=True)
    args = parser.parse_args()
    from daily_automation import DailyRunError, SingleInstance
    try:
        with SingleInstance():
            ok, reason = run_activity_rewards(dry_run=args.dry_run, log_root=args.log_root)
    except DailyRunError as exc:
        ok, reason = False, str(exc)
    print(f"success={ok}")
    print(f"reason={reason}")
    if not ok:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
