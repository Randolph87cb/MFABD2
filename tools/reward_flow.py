"""Shared text-first primitives for reward-collection flows."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import numpy as np
from PIL import Image

from adaptive_wait import AdaptivePoll, MAX_NON_DOWNLOAD_WAIT
from free_gacha import CLICK_POINTS, RunLogger, classify_state, safe_capture_client
from game_text_recognition import (
    LabelRecognitionSession,
    _recognize_label_groups,
    recognize_home_labels,
    recognize_reward_overlay_labels,
)
from home_notifications import detect_home_reward_notification
from win32_windowpos_click import click_client, click_client_foreground, swipe_client, swipe_client_foreground


NormalizedRegion = tuple[float, float, float, float]
Recognition = Callable[[Image.Image], tuple[bool, dict[str, Any]]]
RETURN_HOME_TIMEOUT = 45.0
RETURN_HOME_RETRY_TIMEOUT = 12.0
MAX_RETURN_ATTEMPTS = 3
REWARD_BACK_POINT = (209 / 2304, 61 / 1296)
MAX_REWARD_DISMISS_ATTEMPTS = 2
AD_OPTION_REGION: NormalizedRegion = (846 / 1280, 143 / 720, 142 / 1280, 36 / 720)
AD_OPTION_LABELS = ("7天内不再显示", "7天內不再顯示", "7日期間不再觀看")
MAX_HOME_OVERLAY_ACTIONS = 4
REWARD_PAGE_TITLE_GROUPS = {
    "title": {"region": (0.12, 0.015, 0.14, 0.065),
              "labels": ("活动", "通行证", "任务", "邮件")},
}


def _recognize_actionable_home(image: Image.Image) -> tuple[bool, dict[str, Any]]:
    """Require both the visual state and fixed home text on the same frame."""
    state, state_details = classify_state(image)
    home_found = False
    home_details: dict[str, Any] = {}
    if state == "real_home":
        home_found, home_details = recognize_home_labels(image)
        if home_found:
            # Reward screens can leave the underlying home menus readable.
            # Isolate the foreground title instead of trusting those menus.
            grouped, _, error = _recognize_label_groups(image, REWARD_PAGE_TITLE_GROUPS)
            titles = grouped.get("title", [])
            foreground = [label for label in REWARD_PAGE_TITLE_GROUPS["title"]["labels"]
                          if any(label in "".join(text.split()) for text in titles)]
            home_details = {**home_details, "foreground_titles": titles,
                            "foreground_reward_pages": foreground, "title_error": error}
            home_found = not foreground and error is None
    return state == "real_home" and home_found, {
        "state": state,
        "state_details": state_details,
        "home_found": home_found,
        "home_details": home_details,
    }


def prepare_actionable_home(
    hwnd: int,
    *,
    logger: RunLogger,
    dry_run: bool = False,
    timeout: float = 30.0,
) -> tuple[bool, Image.Image, str]:
    """Clear only recognized home obstructions and verify an actionable home."""
    deadline = time.monotonic() + timeout
    ad_option_clicked = False
    ad_dismiss_attempts = 0
    home_dismiss_attempts = 0
    actions = 0
    while True:
        image = safe_capture_client(hwnd, logger=logger)
        actionable, details = _recognize_actionable_home(image)
        state = details["state"]
        screenshot = logger.save_image(
            image, f"prepare-home-{time.time_ns()}-{actions}-{state}.png"
        )
        logger.event(
            action="prepare_actionable_home",
            state=state,
            actionable=actionable,
            details=details,
            screenshot=str(screenshot),
        )
        if actionable:
            return True, image, "已确认可操作主页"
        if state == "real_home":
            return False, image, "主页文字未识别，不能确认可操作主页"
        if state not in {"blocking_ad_overlay", "home_overlay"}:
            return False, image, f"当前画面为{state}，不能确认可操作主页"
        if dry_run:
            return False, image, f"dry-run 遇到{state}，未点击且不能确认可操作主页"
        if time.monotonic() >= deadline or actions >= MAX_HOME_OVERLAY_ACTIONS:
            return False, image, "关闭主页遮挡超时或超过点击次数，不能确认可操作主页"

        if state == "blocking_ad_overlay" and not ad_option_clicked:
            found, recognition = recognize_text_at(image, AD_OPTION_REGION, AD_OPTION_LABELS)
            logger.event(
                action="recognize_home_ad_option",
                found=found,
                details=recognition,
                screenshot=str(screenshot),
            )
            if time.monotonic() >= deadline:
                return False, image, "识别广告弹窗后已超时，未执行点击"
            if found:
                point = (917 / 1280, 161 / 720)
                key = "home_ad_7day_option"
            else:
                if ad_dismiss_attempts >= 2:
                    return False, image, "广告弹窗关闭失败，不能确认可操作主页"
                ad_dismiss_attempts += 1
                point = CLICK_POINTS["dismiss_overlay"]
                key = "dismiss_overlay"
        else:
            if state == "blocking_ad_overlay":
                if ad_dismiss_attempts >= 2:
                    return False, image, "广告弹窗关闭失败，不能确认可操作主页"
                ad_dismiss_attempts += 1
            else:
                if home_dismiss_attempts >= 2:
                    return False, image, "主页弹窗关闭失败，不能确认可操作主页"
                home_dismiss_attempts += 1
            point = CLICK_POINTS["dismiss_overlay"]
            key = "dismiss_overlay"

        try:
            click_ratio_logged(hwnd, image, point, key=key, logger=logger)
        except Exception as exc:
            logger.event(action="prepare_home_click_failed", key=key, error=repr(exc))
            return False, image, f"关闭主页遮挡点击失败：{exc}"
        logger.event(action="prepare_home_click_result", key=key, result="sent")
        if key == "home_ad_7day_option":
            ad_option_clicked = True
        actions += 1
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(0.4, remaining))


def recognize_text_at(
    image: Image.Image,
    region: NormalizedRegion,
    labels: tuple[str, ...],
    *,
    minimum_matches: int = 1,
) -> tuple[bool, dict[str, Any]]:
    """Recognize expected text only when its OCR centre is inside ``region``."""
    grouped, matches, error = LabelRecognitionSession(image).recognize(
        {"anchor": {"region": region, "labels": labels}}
    )
    if error is not None:
        return False, error
    matched = matches.get("anchor", [])
    return len(matched) >= minimum_matches, {
        "available": True,
        "region": region,
        "texts": grouped.get("anchor", []),
        "matches": matched,
        "minimum_matches": minimum_matches,
    }


def click_ratio_logged(
    hwnd: int,
    image: Image.Image,
    point: tuple[float, float],
    *,
    key: str,
    logger: RunLogger,
    dry_run: bool = False,
    foreground: bool = False,
) -> None:
    """Click a normalized point and preserve the annotated evidence."""
    x = int(image.width * point[0])
    y = int(image.height * point[1])
    click_index = logger.next_click_index()
    marked = logger.save_click_image(
        image,
        f"click-{click_index:03d}-{key}.png",
        x=x,
        y=y,
        key=key,
        dry_run=dry_run,
    )
    logger.event(
        action="click",
        key=key,
        x=x,
        y=y,
        dry_run=dry_run,
        screenshot=str(marked),
        input_backend="foreground" if foreground else "message",
    )
    if not dry_run:
        click = click_client_foreground if foreground else click_client
        click(hwnd, x, y)


def swipe_ratio_logged(
    hwnd: int,
    image: Image.Image,
    begin: tuple[float, float],
    end: tuple[float, float],
    *,
    key: str,
    logger: RunLogger,
    dry_run: bool = False,
    duration: float = 0.5,
    end_hold: float = 0.0,
    foreground: bool = False,
) -> None:
    """Swipe between normalized points while logging the source screenshot."""
    start_x, start_y = int(image.width * begin[0]), int(image.height * begin[1])
    end_x, end_y = int(image.width * end[0]), int(image.height * end[1])
    path = logger.save_image(image, f"swipe-{key}.png")
    logger.event(
        action="swipe",
        key=key,
        begin=(start_x, start_y),
        end=(end_x, end_y),
        duration=duration,
        end_hold=end_hold,
        foreground=foreground,
        dry_run=dry_run,
        screenshot=str(path),
    )
    if not dry_run:
        swipe = swipe_client_foreground if foreground else swipe_client
        swipe(
            hwnd,
            start_x,
            start_y,
            end_x,
            end_y,
            duration=duration,
            end_hold=end_hold,
        )


def wait_for_home_notification_clear(
    hwnd: int,
    *,
    logger: RunLogger,
    target: str,
    target_name: str,
    timeout: float = 6.0,
) -> tuple[bool, str]:
    """Require home OCR and the exact target red exclamation to be gone."""

    def cleared(image: Image.Image) -> tuple[bool, dict[str, Any]]:
        is_home, home_details = _recognize_actionable_home(image)
        if not is_home:
            return False, {"home": False, "home_details": home_details}
        has_badge, badge_details = detect_home_reward_notification(image, target)
        return not has_badge, {
            "home": True,
            "home_details": home_details,
            "has_notification": has_badge,
            "notification_details": badge_details,
        }

    ok, _image, _details = wait_for_recognition(
        hwnd,
        logger=logger,
        label=f"home-{target}-notification-cleared",
        recognize=cleared,
        timeout=timeout,
    )
    if ok:
        return True, f"已确认主页{target_name}红点消失"
    return False, f"已返回主页，但{target_name}红点仍存在，不能判定该环节完成"


def recognize_destination(image: Image.Image, recognize: Recognition) -> tuple[bool, dict[str, Any]]:
    """Keep a network error distinct from both ordinary loading and a missed click."""
    found, details = recognize(image)
    if found or details.get("state") == "network_timeout":
        return found, details
    state, evidence = classify_state(image)
    if state == "network_timeout":
        return False, {**details, "state": state, "network_timeout_text": evidence["network_timeout_text"]}
    return False, {**details, "network_loading": state in {"loading", "restaurant_loading"}}


def wait_for_recognition(
    hwnd: int,
    *,
    logger: RunLogger,
    label: str,
    recognize: Recognition,
    timeout: float = 20.0,
) -> tuple[bool, Image.Image, dict[str, Any]]:
    """Poll one step until its text recognizer succeeds or its own timeout expires."""
    started = time.monotonic()
    limit = started + MAX_NON_DOWNLOAD_WAIT
    deadline = min(started + timeout, limit)
    poll = AdaptivePoll()
    last_image: Image.Image | None = None
    last_details: dict[str, Any] = {}
    sample = 0
    while sample == 0 or time.monotonic() < limit:
        image = safe_capture_client(hwnd, logger=logger)
        last_image = image
        sample += 1
        found, details = recognize(image)
        last_details = details
        screenshot = logger.save_image(image, f"{label}-{sample:02d}.png")
        now = time.monotonic()
        logger.event(
            action="wait_recognition",
            label=label,
            sample=sample,
            found=found and now < limit,
            details=details,
            screenshot=str(screenshot),
        )
        if now >= limit:
            break
        if found or details.get("state") == "network_timeout":
            return found, image, details
        if details.get("network_loading"):
            deadline = min(now + timeout, limit)
        if now >= deadline:
            break
        time.sleep(poll.next_delay(remaining=deadline - now))
    logger.event(action="wait_timeout", label=label, seconds=round(time.monotonic() - started),
                 screenshot=str(screenshot))
    return False, last_image, last_details


def wait_for_returned_home(
    hwnd: int, *, logger: RunLogger, label: str, timeout: float = RETURN_HOME_TIMEOUT,
    recognize: Recognition | None = None,
) -> tuple[bool, Image.Image, dict[str, Any]]:
    """Verify home after a return input, clearing a text-confirmed ad on the way."""
    recognize = recognize or _recognize_actionable_home
    started = time.monotonic()
    limit = started + MAX_NON_DOWNLOAD_WAIT
    deadline = min(started + timeout, limit)
    poll = AdaptivePoll()
    dismissals = 0
    sample = 0
    while sample == 0 or time.monotonic() < limit:
        image = safe_capture_client(hwnd, logger=logger)
        actionable, details = recognize(image)
        state = details.get("state", "unknown")
        sample += 1
        screenshot = logger.save_image(image, f"{label}-{sample:02d}.png")
        now = time.monotonic()
        logger.event(action="wait_recognition", label=label, sample=sample, found=actionable and now < limit,
                     details=details, screenshot=str(screenshot))
        if now >= limit:
            break
        if actionable or state == "network_timeout":
            return actionable, image, details

        if state in {"loading", "restaurant_loading"}:
            deadline = min(now + timeout, limit)
        if time.monotonic() >= deadline:
            break
        if (state == "blocking_ad_overlay" and dismissals < 2
                and details.get("state_details", {}).get("classification_rule") == "home_ad_suppression_control"):
            # Dismiss outside the ad. The seven-day preference is left alone.
            click_ratio_logged(hwnd, image, CLICK_POINTS["dismiss_overlay"],
                               key="dismiss_overlay", logger=logger)
            dismissals += 1
            poll.reset()
        time.sleep(poll.next_delay(remaining=deadline - time.monotonic()))
    logger.event(action="wait_timeout", label=label, seconds=round(time.monotonic() - started),
                 screenshot=str(screenshot))
    return False, image, details


def navigate_from_home(hwnd, image, point, *, key, recognize, label, logger,
                       dry_run=False, timeout=30.0, attempts=2, click=None, wait=None):
    """Retry navigation once only on a fresh, verified actionable source page.

    Loading is observation, never destination success. Unknown destinations
    cannot authorize another input. This helper must not wrap reward/like inputs.
    """
    click = click or click_ratio_logged
    wait = wait or wait_for_recognition

    def destination(frame):
        return recognize_destination(frame, recognize)

    for attempt in range(attempts):
        click(hwnd, image, point, key=key, logger=logger, dry_run=dry_run)
        if dry_run:
            return True, image, {"dry_run": True}
        ok, image, details = wait(
            hwnd, logger=logger, label=f"{label}-attempt-{attempt + 1}",
            recognize=destination, timeout=timeout)
        if ok or details.get("state") == "network_timeout" or attempt == attempts - 1:
            return ok, image, details
        # Capture again: the last poll may be stale after expensive OCR.
        image = safe_capture_client(hwnd, logger=logger)
        ok, details = recognize(image)
        if ok:
            return True, image, details
        source, evidence = _recognize_actionable_home(image)
        screenshot = logger.save_image(image, f"{label}-attempt-{attempt + 1}-retry-source.png")
        logger.event(action="navigation_retry_source", key=key, confirmed=source,
                     attempt=attempt + 1, label=label, details=evidence, screenshot=str(screenshot))
        if not source:
            return False, image, evidence if evidence.get("state") == "network_timeout" else details
    return False, image, details


def dismiss_reward_overlays(
    hwnd: int,
    *,
    logger: RunLogger,
    max_overlays: int = 6,
) -> tuple[bool, Image.Image, str]:
    """Dismiss consecutive OCR-confirmed reward overlays, stopping on the next page."""
    image = safe_capture_client(hwnd, logger=logger)
    for index in range(1, max_overlays + 1):
        is_overlay, details = recognize_reward_overlay_labels(image)
        logger.event(
            action="recognize_reward_overlay",
            index=index,
            found=is_overlay,
            details=details,
        )
        if not is_overlay:
            return True, image, f"dismissed {index - 1} reward overlays"
        def overlay_closed(candidate: Image.Image) -> tuple[bool, dict[str, Any]]:
            found, candidate_details = recognize_reward_overlay_labels(candidate)
            return not found, candidate_details

        closed = False
        for attempt in range(1, MAX_REWARD_DISMISS_ATTEMPTS + 1):
            click_ratio_logged(
                hwnd,
                image,
                (0.50, 0.82),
                key="reward_overlay_dismiss",
                logger=logger,
            )
            closed, image, _details = wait_for_recognition(
                hwnd,
                logger=logger,
                label=f"reward-overlay-closed-{index}-attempt-{attempt}",
                recognize=overlay_closed,
            )
            if closed:
                break
            if attempt >= MAX_REWARD_DISMISS_ATTEMPTS:
                break
            logger.event(
                action="retry_click",
                key="reward_overlay_dismiss",
                attempt=attempt + 1,
                reason="OCR-confirmed reward overlay remained after the click",
            )
        if not closed:
            return False, image, "reward overlay did not close"
    return False, image, f"more than {max_overlays} reward overlays appeared"


def _reward_back_visible(image: Image.Image) -> bool:
    """Check the undimmed white chevron against its dark button beside the title."""
    w, h = image.size
    box = (round(w * 203 / 2304), round(h * 49 / 1296),
           round(w * 216 / 2304), round(h * 73 / 1296))
    arrow = np.asarray(image.crop(box).convert("RGB"))
    return bool(arrow.size and np.mean(arrow.min(axis=2) > 210) >= .20
                and np.any(arrow.max(axis=2) < 160))


def return_to_home(
    hwnd: int,
    *,
    logger: RunLogger,
    recognize_source: Recognition,
    source_name: str,
    notification_target: str | None = None,
    notification_name: str | None = None,
) -> tuple[bool, str]:
    """Return from a verified source page, retrying only if that page remains open."""
    image = safe_capture_client(hwnd, logger=logger)
    is_source, source_details = recognize_source(image)
    logger.event(
        action="recognize_reward_return_source",
        source=source_name,
        found=is_source,
        details=source_details,
    )
    if not is_source:
        is_home, home_details = _recognize_actionable_home(image)
        logger.event(action="recognize_home", found=is_home, details=home_details)
        if is_home:
            if notification_target is None:
                return True, "already on home page"
            return wait_for_home_notification_clear(
                hwnd,
                logger=logger,
                target=notification_target,
                target_name=notification_name or notification_target,
            )
        return False, f"未识别到{source_name}，为避免误点未执行返回"

    def home_after_source_closed(candidate: Image.Image) -> tuple[bool, dict[str, Any]]:
        is_home, home_details = _recognize_actionable_home(candidate)
        source_still_open, current_source_details = recognize_source(candidate)
        return is_home and not source_still_open, {
            "home_found": is_home,
            "home": home_details,
            "source_found": source_still_open,
            "source": current_source_details,
            "requirements": "fixed home text is present and the source page is absent",
        }

    if not _reward_back_visible(image):
        logger.save_image(image, "reward-back-obscured.png")
        return False, f"{source_name}返回箭头被遮挡或无法确认，未执行返回"

    deadline = time.monotonic() + RETURN_HOME_TIMEOUT
    reached_home = False
    details = {"source_found": True}
    for attempt in range(1, MAX_RETURN_ATTEMPTS + 1):
        if attempt > 1:
            # The last poll can be several seconds old after full-frame OCR.
            image = safe_capture_client(hwnd, logger=logger)
            is_source, source_details = recognize_source(image)
            visible = _reward_back_visible(image)
            screenshot = logger.save_image(image, f"reward-back-retry-{attempt}.png")
            logger.event(action="reward_back_retry_check", source=source_name, attempt=attempt,
                         found=is_source, back_visible=visible, details=source_details,
                         screenshot=str(screenshot))
            if not is_source or not visible or time.monotonic() >= deadline:
                break
            logger.event(action="retry_click", key="reward_back", attempt=attempt,
                         reason=f"OCR-confirmed {source_name} remained after the click")
        click_ratio_logged(hwnd, image, REWARD_BACK_POINT, key="reward_back", logger=logger)
        if attempt == MAX_RETURN_ATTEMPTS:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        reached_home, image, details = wait_for_recognition(
            hwnd, logger=logger, label="reward-back-home" if attempt == 1 else f"reward-back-home-{attempt}",
            recognize=home_after_source_closed,
            timeout=min(RETURN_HOME_RETRY_TIMEOUT, remaining),
        )
        if reached_home or details.get("source_found") is not True or time.monotonic() >= deadline:
            break

    # A transition or unknown frame ends input permission, not observation.
    if not reached_home and (remaining := deadline - time.monotonic()) > 0:
        reached_home, image, details = wait_for_recognition(
            hwnd, logger=logger, label="reward-back-home-final",
            recognize=home_after_source_closed, timeout=remaining,
        )
    if reached_home:
        if notification_target is None:
            return True, f"已从{source_name}返回主页"
        cleared, clear_reason = wait_for_home_notification_clear(
            hwnd,
            logger=logger,
            target=notification_target,
            target_name=notification_name or notification_target,
        )
        if not cleared:
            return False, clear_reason
        return True, f"已从{source_name}返回主页；{clear_reason}"
    reason = f"{source_name}仍未关闭" if details.get("source_found") else "未确认可操作主页"
    return False, f"从{source_name}点击返回后，{RETURN_HOME_TIMEOUT:.0f}秒内{reason}"
