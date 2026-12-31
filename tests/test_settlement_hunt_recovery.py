"""Offline settlement reward, list reordering and receipt recovery."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import daily_automation as daily
import daily_settlement as settlement
import settlement_hunt as hunt


class HuntRecoveryTests(unittest.TestCase):
    def test_lower_hunts_do_not_hide_business_top_or_grant_hunt_permission(self):
        titles = ["Lv.30餐馆营业额现状", "格鲁菲餐厅", "Lv.3渔笼收获情况",
                  "玩法奖励", "任务奖励", "狩猎场", "哥布林遗迹"]
        entries = [(430, 160 + 144 * index, title, .99) for index, title in enumerate(titles)]
        self.assertTrue(settlement.business_at_top(None, entries))
        self.assertIsNone(settlement.compact_hunt_rows(entries))
        for invalid in (entries[1:], entries[:1] + entries[2:], entries[:3] + entries[4:],
                        entries[:5] + [(430, 592, "狩猎场", .99)]):
            self.assertIsNone(settlement.compact_hunt_rows(invalid, business_only=True))

    def test_only_completed_trailing_rows_are_readonly_evidence(self):
        image = Image.new("RGB", (2304, 1296))
        titles = ["圣石洞穴", "Lv.30餐馆营业额现状", "格鲁菲餐厅", "Lv.3渔笼收获情况",
                  "玩法奖励", "任务奖励", "狩猎场"]
        entries = [(430, 160 + 144 * index, title, .99) for index, title in enumerate(titles)]
        entries += [(1620, 1024, "0次", .99), (2116, 1070, "完成", .99)]
        details = dict(texts=entries, resources=("1", "0/90", "60/60"))
        compact = settlement.compact_hunt_rows(entries, image=image)
        self.assertEqual(compact, {"圣石洞穴": 160})
        rice = hunt.read_hunt(image, "hunting_ground", details)
        self.assertEqual(rice["status"], "exhausted")
        self.assertNotIn("point", rice)
        self.assertIsNone(settlement.compact_hunt_rows(entries[:-1], image=image))
        self.assertIsNone(settlement.compact_hunt_rows(entries[:5] + entries[6:], image=image))
        for balance in ("6/90", "90/90"):
            with self.assertRaises(ValueError):
                hunt.read_hunt(image, "hunting_ground", {**details, "resources": ("1", balance, "60/60")})
        after = [(x, y - 144, text, score) for x, y, text, score in entries[1:]]
        after += [(430, 1024, "圣石洞穴", .99), (1620, 1024, "0次", .99), (2116, 1070, "完成", .99)]
        cave = hunt.read_hunt(image, "crystal_cave", dict(texts=after, resources=("1", "0/90", "0/60")))
        self.assertEqual(cave["status"], "exhausted")
        self.assertNotIn("point", cave)

    def test_background_text_and_merged_prompt_require_real_reward_controls(self):
        source = Path(__file__).parent / "fixtures/recognition/settlement-income-reward-2304x1296.png"
        entries = [(1150, 402, "REWARD", .99), (1150, 459, "获得2种", .99),
                   (1120, 1164, "每日任务", .99), (1145, 1187, "任务点击画面即可返回。", .99)]
        original = settlement._ocr_entries
        with Image.open(source) as frame, patch.object(
                settlement, "_ocr_entries", side_effect=lambda im, **kw: entries if im.size == frame.size else original(im, **kw)):
            self.assertTrue(settlement.recognize_business_reward(frame)[0])
            covered = frame.copy()
            covered.paste("black", (1000, 1170, 1300, 1210))
            self.assertFalse(settlement.recognize_business_reward(covered)[0])

    def test_reordered_rows_prove_zero_only_and_relocate_cave(self):
        image = Image.new("RGB", (2304, 1296))
        rows = ["圣石洞穴", "Lv.30餐馆营业额现状", "格鲁菲餐厅", "Lv.3渔笼收获情况", "免费抽抽乐一服装"]
        entries = [(430, 160 + 144 * i, name, .99) for i, name in enumerate(rows)]
        details = dict(resources=("1", "0/90", "120/120"), texts=entries + [
            (390, 210, "风之洞穴极难", .99), (1620, 158, "0次", .99), (2115, 206, "狩猎", .99),
            (1305, 214, "MIN", .99), (1935, 214, "MAX", .99)])
        result = hunt.read_hunt(image, "hunting_ground", details)
        self.assertEqual(result["status"], "exhausted")
        self.assertNotIn("point", result)
        cave = hunt.read_hunt(image, "crystal_cave", details)
        self.assertEqual((cave["status"], cave["max_point"]), ("unselected", (1935, 214)))
        with self.assertRaises(ValueError):
            hunt.read_hunt(image, "hunting_ground", dict(details, resources=("1", "6/90", "120/120")))
        self.assertIsNone(settlement.compact_hunt_rows(entries[:-1]))
        self.assertIsNone(settlement.compact_hunt_rows(entries + [entries[0]]))
        after = [(x, y - 144, t, score) for x, y, t, score in entries[1:]]
        result = hunt.read_hunt(image, "crystal_cave", dict(resources=("1", "0/90", "0/120"), texts=after))
        self.assertEqual(result["status"], "exhausted")
        self.assertNotIn("point", result)

    def test_reward_dismissal_rechecks_settlement_before_leaving(self):
        overlay, page = [Image.new("RGB", (16, 16)) for _ in range(2)]

        def dismiss(hwnd, image, key, *, verify, **kwargs):
            self.assertEqual(key, "reward_overlay_dismiss")
            self.assertFalse(verify("unknown", overlay))
            self.assertTrue(verify("unknown", page))
            return True, "unknown", page, "settlement"

        with tempfile.TemporaryDirectory() as tmp, patch("open_game.find_game_window", return_value=1), \
                patch.object(daily, "safe_capture_client", side_effect=[overlay, page]), \
                patch.object(daily, "classify_state", side_effect=[("reward_overlay", {}), ("unknown", {})]), \
                patch.object(daily, "recognize_settlement_page",
                             side_effect=lambda im: ("daily" if im is page else "unknown", {})), \
                patch.object(daily, "click_with_fixed_retry", side_effect=dismiss) as click, \
                patch.object(daily, "return_from_settlement", return_value=(True, "home")) as leave:
            self.assertTrue(daily.ensure_home(timeout=10, log_root=Path(tmp))[0])
            click.assert_called_once()
            self.assertIs(leave.call_args.args[1], page)

    def test_interrupted_reward_needs_same_dispatch_and_two_distinct_post_frames(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        flow = root / "hunt" / "transaction"
        recovery = root / "next" / "00-recover-after-failure"
        flow.mkdir(parents=True)
        recovery.mkdir(parents=True)
        item = "hunting_ground"
        stamp = "2026-12-04T10:00:01"
        record = dict(log_root=str(flow), item=item, game_day="2026-12-04", row=dict(point=[1, 2]),
                      reserved_at=stamp + "+08:00", before=str(flow / "second.png"))

        def write(folder, events):
            (folder / "events.jsonl").write_text("".join(json.dumps(dict(time=stamp, **e)) + "\n"
                                                         for e in events), encoding="utf-8")

        write(root, [dict(stage="settlement_hunts", status="error", log_root=str(flow)),
                     dict(stage="quick_hunt", status="error"),
                     dict(stage="prepare_home", status="start", log_root=str(recovery))])
        dispatch = dict(action="click", key="single_free_hunt_" + item, dry_run=False, x=1, y=2)
        trail = [dict(action="hunt_sample", item=item, screenshot=str(flow / name))
                 for name in ("first.png", "second.png")]
        trail += [dispatch, dict(action="wait_recognition", label=item + "-reward",
                                 screenshot=str(flow / "reward.png"))]
        write(flow, trail)
        steps = [dict(action="start", flow="ensure_home"),
                 dict(action="classify", state="reward_overlay", screenshot=str(recovery / "overlay.png")),
                 dict(action="click", key="reward_overlay_dismiss", dry_run=False),
                 dict(action="verify_click", key="reward_overlay_dismiss", screenshot=str(recovery / "one.png")),
                 dict(action="settlement_recovery", screenshot=str(recovery / "two.png"))]
        write(recovery, steps)
        self.assertEqual(hunt._interrupted_hunt_paths(record)[-1], [str(recovery / name)
                                                                  for name in ("one.png", "two.png")])
        for bad in (steps[:-1], steps[:-1] + [steps[-2]], steps[:3] + [dispatch] + steps[3:]):
            write(recovery, bad)
            with self.assertRaises(hunt.ReceiptBlocked):
                hunt._interrupted_hunt_paths(record)
        write(recovery, steps)
        write(flow, trail + [dispatch])
        with self.assertRaises(hunt.ReceiptBlocked):
            hunt._interrupted_hunt_paths(record)

    def test_recovered_receipt_never_replays_or_uses_later_resources(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        day, item = "2026-12-04", "hunting_ground"
        path = root / day / (item + ".json")
        path.parent.mkdir()
        files = [str(root / f"frame-{i}.png") for i in range(6)]
        for filename in files:
            Image.new("RGB", (16, 16)).save(filename)
        source = dict(resources=("1", "90/90", "0/120"))
        row = dict(item=item, status="ready", maximum=15, count=15, target="verified",
                   cost=90, resource=1, point=[2117, 188])
        record = dict(version=1, game_day=day, item=item, status="action_pending", before=files[1],
                      reserved_at=day + "T10:00:01+08:00", row=row, resources=[1, 90, 0],
                      resource_counters=source["resources"], expected_resources=[1, 0, 0])
        post = dict(resources=("1", "0/90", "0/120"))
        exhausted = dict(status="exhausted", reordered=True, target=None, capacity=90)
        self.enterContext(patch.object(hunt, "STATE_ROOT", root))
        self.enterContext(patch.object(hunt, "game_day_key", return_value=day))
        self.enterContext(patch.object(hunt, "batch_covers", return_value=False))
        self.enterContext(patch.object(hunt, "find_game_window", return_value=1))
        self.enterContext(patch.object(hunt, "_interrupted_hunt_paths",
                                       return_value=(files[0], files[2], files[3], files[4:])))
        self.enterContext(patch.object(hunt, "recognize_business_reward", return_value=(True, dict(kinds=2))))
        click = self.enterContext(patch.object(hunt, "_click"))
        self.enterContext(patch.object(hunt, "safe_capture_client", return_value=None))
        self.enterContext(patch.object(hunt, "return_from_settlement", return_value=(True, "home")))
        for wrong in (True, False):
            path.write_text(json.dumps(record), encoding="utf-8")
            last = dict(resources=("2", "0/90", "0/120")) if wrong else post
            samples = [(None, post, exhausted, "rice")] * 2 + [(None, post, exhausted, "cave")] * 2
            with patch.object(hunt, "recognize_settlement_page",
                              side_effect=[("daily", frame) for frame in (source, source, post, last)]), \
                    patch.object(hunt, "read_hunt", side_effect=[row, row, exhausted, exhausted]), \
                    patch.object(hunt, "_open") as enter, patch.object(hunt, "sample_hunt", side_effect=samples) as sample:
                ok, reason = hunt.run_settlement_hunts(dry_run=False, log_root=root / ("conflict" if wrong else "verified"))
                self.assertEqual(ok, not wrong, reason)
                receipt = json.loads(path.read_text(encoding="utf-8"))
                if wrong:
                    self.assertEqual(receipt, json.loads(json.dumps(record)))
                    enter.assert_not_called()
                    sample.assert_not_called()
                else:
                    self.assertEqual(receipt["post"], files[4:])
                    self.assertEqual(receipt["reward"], files[2])
                    self.assertEqual(receipt["status"], "completed")
                    self.assertEqual([c.args[2] for c in sample.call_args_list], [item] * 2 + ["crystal_cave"] * 2)
                click.assert_not_called()
