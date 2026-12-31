"""Single-item PC hunts using only the current daily rice/torch balance."""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from chapter_collection import _one, _write_record, game_day_key, GAME_ZONE
from daily_settlement import (STATE_ROOT, _click, _field, _load_record, _open, _page, _wait, hunt_rows, compact_hunt_rows,
                              batch_covers, recognize_business_reward, recognize_settlement_page, return_from_settlement)
from free_gacha import RunLogger, safe_capture_client
from open_game import find_game_window
from receipt_scope import ReceiptBlocked, require_receipt_day

HUNTS = {"hunting_ground": ("狩猎场", 1, {90, 180}, r"1\.野猪洞穴[·>▶▸，,]?(?:中游|普通)", "rice"),
         "crystal_cave": ("圣石洞穴", 2, {60, 120}, r"[火水风光暗]之洞穴[·>▶▸]?极难", "torch")}


def _free_balance(counter, item):
    # MAX and batch accounting require verified caps even at zero balance.
    capacities = HUNTS[item][2]
    match = re.fullmatch(r"(0|[1-9]\d{0,2})/([1-9]\d{0,2})", counter)
    if not match:
        raise ValueError(f"invalid free resource counter: {counter}")
    balance, capacity = map(int, match.groups())
    # A limit change can leave a carry-over balance above today's cap.
    carry_limit = max(capacities) if item == "hunting_ground" else capacity
    if capacity not in capacities or balance > carry_limit:
        raise ValueError(f"{item} free resource outside verified capacity: {counter}")
    return balance


def resource_values(details):
    potion, rice, torch = details["resources"]
    return (int(potion.replace(",", "")), _free_balance(rice, "hunting_ground"),
            _free_balance(torch, "crystal_cave"))


def read_hunt(image, item, details):
    title, resource, capacities, target_pattern, icon = HUNTS[item]
    entries = details["texts"]
    compact = compact_hunt_rows(entries, image=image)
    balance = resource_values(details)[resource]
    if compact is not None and title not in compact and balance == 0:
        # Only a zero balance and a positively identified replacement layout
        # can stand in for a completed row. This result has no action point.
        return dict(item=item, status="exhausted", balance=0, target=None, reordered=True,
                    capacity=int(details["resources"][resource].split("/")[1]))
    y = (compact if compact is not None else hunt_rows(image, entries)).get(title)
    if y is None:
        raise ValueError("hunt title/top layout not verified")
    target_box = (300, y + 30, 780, y + 75)
    targets = [text for x, cy, text, score in entries if target_box[0] <= x <= target_box[2]
               and target_box[1] <= cy <= target_box[3] and score >= .90 and re.fullmatch(target_pattern, text)]
    reread = _field(image, entries, target_pattern, target_box) if not targets else None
    if len(targets) > 1 or (not targets and reread is None):
        raise ValueError("existing unlocked target not verified; never change/unlock it")
    count = _field(image, entries, r"(0|[1-9]\d?)次", (1550, y - 25, 1690, y + 25))
    action = _field(image, entries, r"狩猎|完成", (2070, y + 25, 2165, y + 65))
    if count is None or action is None:
        raise ValueError("complete hunt count/action missing")
    for label, x in (("MIN", 1305), ("MAX", 1935)):
        if not _field(image, entries, label, (x - 65, y + 30, x + 65, y + 75)):
            raise ValueError("quantity controls not verified")
    quantity = int(count.group(1))
    cost = _one(entries, r"0|[1-9]\d{0,2}", (2080, y - 10, 2165, y + 25))
    target = targets[0] if targets else reread.group()
    result = dict(item=item, target=re.sub(r"[·>▶▸，,]", "", target), count=quantity, balance=balance,
                  capacity=int(details["resources"][resource].split("/")[1]), resource=resource, maximum=balance // 6,
                  max_point=(1935, y + 54), point=(2117, y + 28), cost=int(cost.group()) if cost else None)
    if balance < 6:
        if quantity != 0 or action.group() != "完成":
            raise ValueError("exhausted resource but completed row is unverified")
        return {**result, "status": "exhausted"}
    if quantity == 0:
        return {**result, "status": "unselected"}
    if (action.group() != "狩猎" or quantity * 6 > balance
            or quantity > max(capacities) // 6):
        raise ValueError("cost/count exceeds verified free resource; no input")
    with Image.open(Path(__file__).parent / f"assets/settlement-{icon}-icon.png") as source:
        template = np.asarray(source.convert("RGB"))
    region = np.asarray(image.convert("RGB").crop((2070, y - 8, 2140, y + 34)))
    _, score, _, (icon_x, _) = cv2.minMaxLoc(cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED))
    if not score >= .96:
        raise ValueError("cost resource icon unknown; no input")
    if cost is None:
        # The icon can be read as part of the number. Re-read only its right side.
        digits = (2070 + icon_x + template.shape[1] + 8, y - 10, 2165, y + 25)
        cost = _field(image, (), r"0|[1-9]\d{0,2}", digits)
    if cost is None:
        raise ValueError("complete hunt cost not verified; no input")
    if int(cost.group()) != quantity * 6:
        raise ValueError("cost/count exceeds verified free resource; no input")
    return {**result, "cost": int(cost.group()), "status": "ready", "icon_score": score}


def sample_hunt(hwnd, logger, item, label):
    image = safe_capture_client(hwnd, logger=logger)
    state, details = recognize_settlement_page(image)
    path = logger.save_image(image, label + ".png").resolve()
    if state != "daily":
        raise RuntimeError("daily settlement not verified; no hunt")
    try:
        row = read_hunt(image, item, details)
    except ValueError as exc:
        logger.event(action="hunt_sample_rejected", item=item, reason=str(exc),
                     details=details, screenshot=str(path))
        raise
    logger.event(action="hunt_sample", item=item, row=row, resources=details["resources"], screenshot=str(path))
    return image, details, row, str(path)


def verify_free_max(first, second):
    """Selection is not spending authorization until two identical free readings."""
    fields = ("item", "target", "count", "balance", "resource", "capacity", "maximum", "cost", "status", "point")
    if (first[1]["resources"] != second[1]["resources"]
            or any(first[2].get(key) != second[2].get(key) for key in fields)):
        raise RuntimeError("hunt source changed; no consumption")
    row = second[2]
    if row["status"] != "ready" or row["count"] != row["maximum"] or row["cost"] != row["count"] * 6:
        raise RuntimeError("MAX/free cost not verified; no consumption")


def _interrupted_hunt_paths(record):
    """Bind an uncheckpointed reward to its dispatch and immediate home recovery."""
    root = Path(record["log_root"]).resolve()
    run = root.parent.parent
    item, day = record["item"], record["game_day"]

    def events(folder):
        return [json.loads(line) for line in (folder / "events.jsonl").read_text(encoding="utf-8").splitlines()]

    def capture(folder, event):
        path = Path(event["screenshot"]).resolve()
        if path.parent != folder or game_day_key(datetime.fromisoformat(event["time"])) != day:
            raise ReceiptBlocked("hunt evidence outside original directory/day; never replay")
        return str(path)

    trail = events(root)
    dispatch = [i for i, e in enumerate(trail) if e.get("key") == "single_free_hunt_" + item
                and e["action"] == "click"]
    if len(dispatch) != 1 or dispatch[0] < 2:
        raise ReceiptBlocked("original hunt dispatch not unique; never replay")
    i = dispatch[0]
    click = trail[i]
    sources = trail[i - 2:i]
    clicked_at = datetime.fromisoformat(click["time"]).replace(tzinfo=GAME_ZONE)
    if (click["dry_run"] or [click["x"], click["y"]] != record["row"]["point"]
            or not datetime.fromisoformat(record["reserved_at"]).replace(microsecond=0) <= clicked_at <= datetime.now(GAME_ZONE)
            or game_day_key(clicked_at) != day
            or any(e["action"] != "hunt_sample" or e["item"] != item for e in sources)
            or capture(root, sources[1]) != record["before"]
            or any(e["action"] == "click" for e in trail[i + 1:])):
        raise ReceiptBlocked("hunt source or dispatch conflict; never replay")
    waits = [e for e in trail[i + 1:] if e["action"] == "wait_recognition"]
    if not waits or any(e["label"] != item + "-reward" for e in waits):
        raise ReceiptBlocked("original hunt reward observations missing; never replay")

    master = events(run)
    failures = [i for i, e in enumerate(master) if e["stage"] == "settlement_hunts"
                and e["status"] == "error" and Path(e["log_root"]).resolve() == root]
    if len(failures) != 1:
        raise ReceiptBlocked("original hunt failure missing or ambiguous; never replay")
    following = master[failures[0] + 1:failures[0] + 3]
    if [(e["stage"], e["status"]) for e in following] != [("quick_hunt", "error"), ("prepare_home", "start")]:
        raise ReceiptBlocked("no immediate hunt recovery; never replay")
    recovery = Path(following[-1]["log_root"]).resolve()
    if recovery.parent.parent != run or recovery.name != "00-recover-after-failure":
        raise ReceiptBlocked("unrelated hunt recovery; never replay")
    steps = events(recovery)
    if (len(steps) < 3 or steps[0].get("flow") != "ensure_home"
            or steps[1].get("state") != "reward_overlay" or steps[2]["action"] != "click"
            or steps[2]["key"] != "reward_overlay_dismiss" or steps[2]["dry_run"]):
        raise ReceiptBlocked("original reward dismissal unverified; never replay")
    observations = []
    for event in steps[3:]:
        if event["action"] == "click":
            break
        if (event["action"] == "settlement_recovery"
                or event["action"] == "verify_click" and event["key"] == "reward_overlay_dismiss"):
            observations.append(event)
    timestamps = [datetime.fromisoformat(e["time"]) for e in (*sources, click, waits[-1], steps[1], steps[2], *observations)]
    if timestamps != sorted(timestamps):
        raise ReceiptBlocked("hunt evidence out of order; never replay")
    post = [capture(recovery, e) for e in observations]
    if len(set(post)) < 2 or len(set(post)) != len(post):
        raise ReceiptBlocked("original hunt post captures incomplete; never replay")
    return capture(root, sources[0]), capture(root, waits[-1]), capture(recovery, steps[1]), post


def _check_hunt_post(before_details, before, expected, details, after):
    if (resource_values(details) != tuple(expected) or after["status"] != "exhausted"
            or (not after.get("reordered") and after["target"] != before["target"])
            or any(a.split("/")[-1] != b.split("/")[-1] for a, b in
                   zip(before_details["resources"][1:], details["resources"][1:]))):
        raise RuntimeError("hunt resource delta, target or exhaustion unverified; pending, never replay")


def reconcile_pending_hunt(hwnd, logger, item, day):
    """Resolve only an original free MAX, reward and two exact post frames."""
    path = STATE_ROOT / day / (item + ".json")
    record = _load_record(path, day, item)
    if not record or record["status"] != "action_pending" or game_day_key() != day:
        raise RuntimeError("pending hunt identity/day invalid; no input")
    if game_day_key(datetime.fromisoformat(record["reserved_at"])) != day:
        raise RuntimeError("pending reservation day mismatch; no input")
    before_image = Image.open(record["before"]).convert("RGB")
    state, before_details = recognize_settlement_page(before_image)
    if state != "daily":
        raise RuntimeError("pending original source unverified; no input")
    before = read_hunt(before_image, item, before_details)
    if before["status"] != "ready" or before["count"] != before["maximum"]:
        raise RuntimeError("pending original free MAX unverified; no input")
    expected = list(resource_values(before_details))
    expected[before["resource"]] -= before["cost"]
    if record.get("expected_resources") != expected:
        raise RuntimeError("pending accounting mismatch; no input")
    original_post = None
    if not record.get("reward"):
        first, reward, overlay, original_post = _interrupted_hunt_paths(record)
        first_image = Image.open(first).convert("RGB")
        state, details = recognize_settlement_page(first_image)
        if (state != "daily" or first == record["before"]
                or list(before_details["resources"]) != record["resource_counters"]
                or list(resource_values(before_details)) != record["resources"]
                or any(before[key] != record["row"][key] for key in ("target", "count", "cost", "resource"))
                or list(before["point"]) != record["row"]["point"]):
            raise ReceiptBlocked("original hunt source conflict; never replay")
        verify_free_max((first_image, details, read_hunt(first_image, item, details)),
                        (before_image, before_details, before))
        with Image.open(overlay) as image:
            found, info = recognize_business_reward(image)
        if not found:
            raise RuntimeError("hunt recovery reward unverified; never replay")
        record.update(reward=reward, reward_kinds=info["kinds"])
    with Image.open(record["reward"]) as image:
        found, info = recognize_business_reward(image)
    if not found or ("reward_kinds" in record and info["kinds"] != record["reward_kinds"]):
        raise RuntimeError("pending original reward missing or conflicting; no input")
    post = []
    if original_post:
        for screenshot in original_post:
            with Image.open(screenshot) as image:
                state, details = recognize_settlement_page(image)
                if state != "daily":
                    raise RuntimeError("original hunt recovery page unverified; never replay")
                _check_hunt_post(before_details, before, expected, details, read_hunt(image, item, details))
            post.append(screenshot)
        post = post[:2]
    else:
        for index in (1, 2):
            _, details, after, screenshot = sample_hunt(hwnd, logger, item, f"{item}-reconcile-{index}")
            _check_hunt_post(before_details, before, expected, details, after)
            post.append(screenshot)
    if game_day_key() != day:
        raise RuntimeError("game day changed; keep hunt pending")
    record.update(status="completed", post=post, verified_at=datetime.now(GAME_ZONE).isoformat(),
                  reconciliation="Original free MAX and reward plus two exact-deduction frames; no input sent")
    _write_record(path, record)
    logger.event(action="hunt_pending_reconciled", item=item, post=post, resources=expected, input_sent=False)


def run_hunt_item(hwnd, logger, item, day):
    if batch_covers(item):
        logger.event(action="hunt_skip", item=item, reason="covered by verified batch receipt")
        return False
    path = STATE_ROOT / day / (item + ".json")
    record = _load_record(path, day, item)
    if record:
        if record["status"] != "completed":
            raise RuntimeError("hunt input pending; read-only accounting required, never replay")
        logger.event(action="hunt_skip", item=item, reason="already verified today")
        return False
    initial = sample_hunt(hwnd, logger, item, item + "-initial")
    if initial[2]["status"] == "exhausted":
        second = sample_hunt(hwnd, logger, item, item + "-exhausted-2")
        if (initial[1]["resources"] != second[1]["resources"] or second[2]["status"] != "exhausted"
                or initial[2].get("target") != second[2].get("target")):
            raise RuntimeError("exhausted balance changed; no input")
        return False
    _click(hwnd, initial[0], initial[2]["max_point"], "set_free_max_" + item, logger)
    _wait(hwnd, logger, item + "-selected", _page("daily"))
    first = sample_hunt(hwnd, logger, item, item + "-before-1")
    second = sample_hunt(hwnd, logger, item, item + "-before-2")
    verify_free_max(first, second)
    image, details, row, screenshot = second
    before = resource_values(details)
    if (details["resources"] != initial[1]["resources"] or row["target"] != initial[2]["target"]
            or row["point"] != initial[2]["point"]):
        raise RuntimeError("resources changed while selecting quantity; no input")
    if game_day_key() != day:
        raise RuntimeError("game day changed; no input")
    expected = list(before)
    expected[row["resource"]] -= row["cost"]
    record = dict(version=1, game_day=day, item=item, status="action_pending", before=screenshot,
                  resources=before, expected_resources=expected, row=row,
                  resource_counters=details["resources"],
                  reserved_at=datetime.now(GAME_ZONE).isoformat(), log_root=str(logger.root.resolve()))
    _write_record(path, record, reserve=True)
    if game_day_key() != day:
        raise RuntimeError("game day changed after reservation; no input")
    _click(hwnd, image, row["point"], "single_free_hunt_" + item, logger)
    image, reward = _wait(hwnd, logger, item + "-reward", recognize_business_reward)
    record.update(reward=str(logger.save_image(image, item + "-reward-verified.png").resolve()),
                  reward_kinds=reward["kinds"])
    _write_record(path, record)
    _click(hwnd, image, (900, 1120), "dismiss_hunt_" + item, logger)
    _wait(hwnd, logger, item + "-after", _page("daily"))
    post = []
    for index in (1, 2):
        _, after, changed, capture = sample_hunt(hwnd, logger, item, f"{item}-post-{index}")
        _check_hunt_post(details, row, expected, after, changed)
        post.append(capture)
    record.update(status="completed", post=post, verified_at=datetime.now(GAME_ZONE).isoformat())
    _write_record(path, record)
    return True


def run_settlement_hunts(*, dry_run, log_root):
    logger = RunLogger(log_root, annotate_clicks=True)
    logger.event(action="start", flow="settlement_hunts", dry_run=dry_run)
    try:
        day = game_day_key()
        batch = _load_record(STATE_ROOT / day / "batch.json", day, "batch")
        if batch and batch["status"] == "action_pending":
            from settlement_batch import run_settlement_batch
            ok, reason = run_settlement_batch(dry_run=dry_run, log_root=logger.root / "batch-receipt")
            if not ok or dry_run:
                return ok, reason
        if any(batch_covers(item) for item in HUNTS):
            from settlement_batch import run_settlement_batch
            return run_settlement_batch(dry_run=dry_run, log_root=logger.root / "batch-receipt")
        pending = []
        for path in STATE_ROOT.glob("*/*.json"):
            if path.stem in HUNTS:
                require_receipt_day(path.parent.name, day)
                if path.parent.name != day:
                    continue
                record = json.loads(path.read_text(encoding="utf-8"))
                if record.get("status") != "completed":
                    pending.append((path.stem, bool(record.get("reward"))))
        hwnd = find_game_window()
        if not hwnd:
            raise RuntimeError("game window not found")
        if pending and dry_run:
            raise RuntimeError("pending hunt requires accounting; dry-run makes no journal changes")
        opened = False
        for item, has_reward in pending:
            try:
                # A checkpointed reward needs fresh settlement samples. When
                # the reward was missed, verify the entire old trail first.
                if has_reward and not opened:
                    _open(hwnd, logger)
                    opened = True
                reconcile_pending_hunt(hwnd, logger, item, day)
            except (OSError, KeyError) as exc:
                raise ReceiptBlocked(f"original hunt accounting evidence unavailable for {day}/{item}: {exc}") from exc
        if not opened:
            _open(hwnd, logger, dry_run)
        if dry_run:
            return True, "dry-run free hunts; no input or journal"
        hunted = run_hunt_item(hwnd, logger, "hunting_ground", day)
        # The existing policy gives hunting-ground first use of free rice.
        # Gold/slime share it; audit the actual remainder, never navigate to old maps.
        readings = []
        for index in (1, 2):
            _, details, row, _ = sample_hunt(hwnd, logger, "hunting_ground", f"rice-route-recheck-{index}")
            readings.append(resource_values(details))
        if readings[0] != readings[1] or readings[-1][1] >= 6:
            raise RuntimeError("remaining free rice requires separate review; no route consumption")
        logger.event(action="route_rice_readonly", free_rice=readings[-1][1], capacity=row["capacity"],
                     reason="insufficient free rice for another 6-cost run; no gold/slime input")
        cave = run_hunt_item(hwnd, logger, "crystal_cave", day)
        image = safe_capture_client(hwnd, logger=logger)
        ok, reason = return_from_settlement(hwnd, image, logger=logger)
        if not ok:
            raise RuntimeError(reason)
        reason = "free hunting/cave settlement verified" if hunted or cave else "skipped:daily free hunts already verified or exhausted"
        logger.event(action="stop", result="success", reason=reason)
        return True, reason
    except Exception as exc:
        logger.failure(str(exc))
        return False, str(exc)
