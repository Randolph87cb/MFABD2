import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import settlement_batch as b
import daily_settlement as s

FIXTURES = Path(__file__).parent / "fixtures/recognition"


class ListStabilityTests(unittest.TestCase):
    def compare(self, first, second):
        def wait(hwnd, logger, label, recognize):
            for index, (image, entries) in enumerate((first, second)):
                with patch.object(b, "recognize_settlement_page", return_value=("daily", {"texts": entries})):
                    ok, details = recognize(image)
                if not index:
                    self.assertFalse(ok)
            return ok, details

        with patch.object(b, "_wait", side_effect=wait):
            return b._settled_list(1, MagicMock(), "batch-list")

    def test_disputed_grey_heading_must_be_visible_in_its_own_frame(self):
        with Image.open(FIXTURES / "settlement-business-residual-dec11-1.png") as source:
            image = source.convert("RGB")
        state, details = b.recognize_settlement_page(image)
        self.assertEqual(state, "daily")
        entries = details["texts"]
        distorted = [(x, y, text + "图标" if text == "圣石洞穴" else text, score)
                     for x, y, text, score in entries]
        self.assertNotEqual(entries, distorted)
        covered = image.copy()
        covered.paste("black", (350, 565, 720, 620))
        for candidate, expected in ((image, True), (covered, False)):
            for reverse in (True, False):
                pair = [(image, entries), (candidate, distorted)]
                ok, observed = self.compare(*(pair[::-1] if reverse else pair))
                self.assertEqual(ok, expected, (candidate is covered, reverse))
                self.assertEqual(observed["list_reread"]["previous" if reverse else "current"], ["圣石洞穴"])

    def test_reread_rejects_motion_conflict_ambiguity_and_incomplete_titles(self):
        image = Image.new("RGB", (2304, 1296))
        shared = [(430, 300, "任务奖励", .99), (430, 445, "玩法奖励", .99)]
        full = shared + [(430, 590, "助手工作情况", .99)]
        # Coordinates in the 2x title column. The full frame lost the third title.
        anchor = (160, 940, "助手工作情况", .99)
        for local, stable in (([anchor], True), ([anchor, anchor], False),
                              ([(160, 950, anchor[2], .99)], False),
                              ([(160, 940, anchor[2], .89)], False),
                              ([(160, 940, "助手工作", .99)], False),
                              ([anchor, (160, 1200, "狩猎场", .99)], False),
                              ([anchor, (160, 400, "任务奖励", .99)], False)):
            with self.subTest(local=local), patch.object(b, "_entries", return_value=local):
                self.assertEqual(self.compare((image, full), (image, shared))[0], stable)
        with patch.object(b, "_entries") as reread:
            self.assertFalse(self.compare((image, full), (image, full + [full[-1]]))[0])
            self.assertFalse(self.compare((image, full), (image, shared[:1]))[0])
            reread.assert_not_called()


class BatchTests(unittest.TestCase):
    def test_unknown_list_source_never_scrolls(self):
        image = Image.new("RGB", (100, 60))
        with patch.object(b, "_wait", return_value=(image, {})), \
                patch.object(b, "recognize_settlement_page", return_value=("unknown", {})), \
                patch.object(b, "swipe_ratio_logged") as swipe:
            with self.assertRaisesRegex(RuntimeError, "source unverified; no scroll"):
                b._bottom(123, unittest.mock.MagicMock())
        swipe.assert_not_called()

    def test_short_list_uses_current_helper_heading_and_rereads_uncertain_counts(self):
        with Image.open(FIXTURES / "settlement-batch-short-list-2304x1296.png") as image:
            state, details = s.recognize_settlement_page(image)
            self.assertEqual(state, "daily")
            # Keep a low-confidence full-frame number in the field: this must
            # still trigger an isolated reread, just like an omitted number.
            details["texts"] = [(x, y, text, .5 if text == "0" else score)
                                for x, y, text, score in details["texts"]]
            rows = b.read_claims(image, details)
            self.assertEqual(rows["counts"], [0, 1, 1, 1])
            self.assertTrue(rows["tasks"]["ready"])
            b.verify_footer(image, details, {})
            for box in ((300, 885, 940, 930), (1480, 542, 1555, 583)):
                covered = image.copy()
                covered.paste("black", box)
                with self.subTest(box=box), self.assertRaises(ValueError):
                    b.read_claims(covered, details)

    def test_native_zero_price_business_scope_and_paid_preview_rejected(self):
        for label, status in (("zero-top", "ready"), ("zero-top-after", "empty")):
            with Image.open(FIXTURES / f"settlement-batch-{label}-2304x1296.png") as image:
                state, details = s.recognize_settlement_page(image)
                self.assertEqual(state, "daily")
                self.assertEqual(s.read_business_item(image, "restaurant_income", details)["status"], status)
                self.assertEqual(s.read_business_item(image, "fishing_basket", details)["status"], status)
                self.assertEqual(s.read_business_item(image, "regular_customers", details)["status"], "absent")
                b._no_hunts(details)
        for label in ("zero-before", "zero-after"):
            with Image.open(FIXTURES / f"settlement-batch-{label}-2304x1296.png") as image:
                state, details = s.recognize_settlement_page(image)
                self.assertEqual(state, "daily")
                rows = b.read_claims(image, details)
                self.assertEqual(rows["counts"], [0, 0, 0, 0])
                self.assertFalse(rows["tasks"]["ready"])
                if label == "zero-before":
                    b.verify_footer(image, details, {})
                else:
                    with self.assertRaises(RuntimeError): b.verify_footer(image, details, {})
        with Image.open(FIXTURES / "settlement-batch-before-2304x1296.png") as image:
            state, details = s.recognize_settlement_page(image)
            self.assertEqual(state, "daily")
            claims = b.read_claims(image, details)
            self.assertEqual(claims["counts"], [6, 1, 1, 1])
            self.assertTrue(claims["tasks"]["ready"])
            with self.assertRaisesRegex(RuntimeError, "fee"):
                b.verify_footer(image, details, {})
        with Image.open(FIXTURES / "settlement-batch-zero-reward-2304x1296.png") as image:
            ok, details = s.recognize_business_reward(image)
            self.assertTrue(ok); self.assertEqual(details["kinds"], 3)

    def test_completed_and_any_day_pending_precede_navigation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(b, "STATE_ROOT", root / "state"), patch.object(b, "batch_receipt", return_value={"status": "completed"}), \
                    patch.object(b, "find_game_window", return_value=1), patch.object(b, "safe_capture_client", return_value=Image.new("RGB", (2304, 1296))), \
                    patch.object(b, "_recognize_actionable_home", return_value=(True, {})), patch.object(b, "_click") as click, patch.object(b, "_open") as opening:
                self.assertTrue(b.run_settlement_batch(dry_run=False, log_root=root / "completed")[0])
                click.assert_not_called(); opening.assert_not_called()
            pending = root / "state/2026-12-03/batch.json"; pending.parent.mkdir(parents=True)
            pending.write_text(json.dumps(dict(version=1, game_day="2026-12-03", item="batch",
                                               status="action_pending", fee=30)), encoding="utf-8")
            with patch.object(b, "STATE_ROOT", root / "state"), patch.object(b, "_open") as opening, patch.object(b, "_click") as click:
                ok, reason = b.run_settlement_batch(dry_run=False, log_root=root / "pending")
                self.assertFalse(ok); self.assertIn("unresolved", reason)
                opening.assert_not_called(); click.assert_not_called()

    def test_one_transaction_failures_keep_pending_and_never_fallback(self):
        for failure in (None, "residual", "reward", "post", "customer", "home", "day", "fee",
                        "prerequisite", "no-work", "exclusive", "at-bottom", "bottom-incomplete",
                        "bottom-resource", "bottom-business", "bottom-home"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temporary, ExitStack() as stack:
                root = Path(temporary); image = Image.new("RGB", (2304, 1296)); evidence = root / "evidence.png"; image.save(evidence)
                business = {k: {"status": "empty" if failure == "no-work" else "ready", "title_y": 730, "seconds": 4000} for k in s.ITEMS}
                business["regular_customers"] = {"status": "absent"}
                after_business = {k: {"status": "empty", "title_y": 730, "seconds": 100} for k in s.ITEMS}
                after_business["regular_customers"] = {"status": "absent"}
                if failure == "residual":
                    for item in ("restaurant_income", "fishing_basket"):
                        after_business[item].update(status="ready", seconds=900)
                if failure in ("post", "bottom-business"):
                    after_business["fishing_basket"].update(status="ready", seconds=4000)
                if failure == "customer": after_business["regular_customers"]["status"] = "empty"
                details = {"resources": ("1,236,063", "0/180", "0/60"), "texts": []}
                rows = {k: {"action": "完成", "y": 500 + 144 * i}
                        for i, k in enumerate(("costume", "gear", "content"))}
                rows.update(counts=[0, 0, 0, 0], tasks={"ready": False, "y": 932})
                top = image, details, business, str(evidence)
                bottom = image, details, rows, str(evidence)
                top_image = image.copy()
                post = top_image, details, after_business, str(evidence)
                samples = [top, top, bottom, bottom, post, post, bottom, bottom]
                at_bottom = failure == "at-bottom" or (failure or "").startswith("bottom-")
                if at_bottom:
                    last_rows = {**rows, "counts": [0, 0, 0, 1]} if failure == "bottom-incomplete" else rows
                    last_details = {"resources": ("1,236,062", "0/180", "0/60")} if failure == "bottom-resource" else details
                    samples[4:] = [bottom, (image, last_details, last_rows, str(evidence)), post, post]
                if failure is None:
                    shifted_business = {k: {**v, "title_y": v["title_y"] - 1} if "title_y" in v else v
                                        for k, v in business.items()}
                    shifted_rows = {k: {**v, "y": v["y"] - 2} if isinstance(v, dict) else v
                                    for k, v in rows.items()}
                    samples[1] = image, details, shifted_business, str(evidence)
                    samples[3] = image, details, shifted_rows, str(evidence)
                def wait(hwnd, logger, label, recognize):
                    if failure == "reward": raise RuntimeError("reward missing")
                    if label == "batch-after":
                        return image, {"texts": [(430, 1084, "助手工作情况", .99)] if at_bottom else []}
                    return image, {"kinds": 3}
                stack.enter_context(patch.object(b, "STATE_ROOT", root / "state"))
                stack.enter_context(patch.object(b, "game_day_key", side_effect=["2026-12-04", "2026-12-04", "2026-12-05"] if failure == "day" else None, return_value="2026-12-04"))
                stack.enter_context(patch.object(b, "find_game_window", return_value=1))
                stack.enter_context(patch.object(b, "_open", return_value=(image, details)))
                stack.enter_context(patch.object(b, "hunt_rows", return_value={"狩猎场": 160}))
                sample = stack.enter_context(patch.object(b, "_sample", side_effect=samples))
                leave = stack.enter_context(patch.object(b, "return_from_settlement", return_value=(True, "home")))
                before = image, (191646, 121903163, 1236063), str(evidence)
                potions = 1236062 if failure in ("home", "bottom-home") else 1236063
                after = image, (191646, 121908143, potions), str(evidence)
                stack.enter_context(patch.object(b, "_home", side_effect=[before, after, after]))
                stack.enter_context(patch.object(b, "_top", return_value=(image, details)))
                stack.enter_context(patch.object(b, "_bottom"))
                stack.enter_context(patch.object(b, "_no_hunts", side_effect=RuntimeError("hunts not exhausted") if failure == "prerequisite" else None))
                stack.enter_context(patch.object(b, "verify_footer", side_effect=RuntimeError("unknown fee") if failure == "fee" else None))
                stack.enter_context(patch.object(b, "_wait", side_effect=wait))
                click = stack.enter_context(patch.object(b, "_click"))
                if failure == "exclusive": stack.enter_context(patch.object(b, "_write_record", side_effect=FileExistsError("exclusive conflict")))
                ok, _ = b.run_settlement_batch(dry_run=False, log_root=root / "first")
                completed = failure in (None, "residual", "at-bottom")
                self.assertEqual(ok, completed or failure in ("fee", "prerequisite", "no-work"))
                if failure in (None, "at-bottom"):
                    business_labels = ["batch-business-post-1", "batch-business-post-2"]
                    claim_labels = ["batch-post-1", "batch-post-2"]
                    self.assertEqual([call.args[2] for call in sample.call_args_list[4:]],
                                     claim_labels + business_labels if at_bottom else business_labels + claim_labels)
                    self.assertIs(leave.call_args.args[1], top_image if at_bottom else image)
                if failure in ("bottom-incomplete", "bottom-resource", "bottom-business"):
                    leave.assert_not_called()
                path = root / "state/2026-12-04/batch.json"
                if failure in ("fee", "prerequisite", "no-work", "exclusive"):
                    self.assertFalse(path.exists()); click.assert_not_called()
                else:
                    record = json.loads(path.read_text(encoding="utf-8"))
                    self.assertEqual(record["status"], "completed" if completed else "action_pending")
                    self.assertEqual([c.args[3] for c in click.call_args_list].count("daily_batch_once"), 0 if failure == "day" else 1)
                    if not completed:
                        click.reset_mock(); self.assertFalse(b.run_settlement_batch(dry_run=False, log_root=root / "retry")[0]); click.assert_not_called()

    def test_partial_business_coverage_does_not_skip_other_items(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(s, "STATE_ROOT", Path(temporary) / "state"), \
                patch.object(s, "batch_covers", side_effect=lambda item: item == "regular_customers"), \
                patch.object(s, "_load_record", return_value=None), patch.object(s, "find_game_window", return_value=1), \
                patch.object(s, "_open", return_value=(None, {"texts": []})), \
                patch.object(s, "hunt_rows", return_value={"狩猎场": 160}), \
                patch.object(s, "_claim_item", return_value=True) as claim, \
                patch.object(s, "safe_capture_client", return_value=Image.new("RGB", (2304, 1296))), \
                patch.object(s, "return_from_settlement", return_value=(True, "home")):
            self.assertTrue(s.run_settlement_business(dry_run=False, log_root=Path(temporary) / "partial")[0])
            self.assertEqual([c.args[2] for c in claim.call_args_list], ["restaurant_income", "fishing_basket"])

    def test_public_free_gacha_and_prayer_cannot_bypass_pending_batch(self):
        import free_gacha
        import plaza_prayer
        with tempfile.TemporaryDirectory() as temporary, patch.object(s, "batch_covers", side_effect=RuntimeError("batch input unresolved")), \
                patch.object(free_gacha, "find_game_window", return_value=1), patch.object(free_gacha, "safe_capture_client") as capture, \
                patch.object(plaza_prayer, "find_game_window") as prayer_window:
            result = free_gacha.run_free_gacha(targets=["costume", "gear"], timeout=5, interval=0,
                                              dry_run=False, test_mode=False, log_root=Path(temporary) / "gacha")
            self.assertEqual(result.state, "unknown"); self.assertIn("unresolved", result.reason)
            self.assertFalse(plaza_prayer.run_plaza_prayer(dry_run=False, log_root=Path(temporary) / "prayer")[0])
            capture.assert_not_called(); prayer_window.assert_not_called()

    def test_shared_receipt_blocks_single_routes_and_formal_fallback_is_pre_intent_only(self):
        import daily_automation as daily
        import settlement_hunt as hunt
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "2026-12-03/batch.json"; path.parent.mkdir()
            path.write_text(json.dumps(dict(version=1, game_day="2026-12-03", item="batch", status="action_pending")), encoding="utf-8")
            with patch.object(s, "STATE_ROOT", root), patch.object(hunt, "_click") as click:
                with self.assertRaisesRegex(RuntimeError, "unresolved"):
                    hunt.run_hunt_item(1, hunt.RunLogger(root / "hunt"), "hunting_ground", "2026-12-04")
                self.assertFalse(s.run_settlement_business(dry_run=False, log_root=root / "business")[0]); click.assert_not_called()
            master = daily.MasterLogger(root / "master")
            with patch("daily_settlement.batch_covers", side_effect=[False, False]), patch.object(daily, "run_settlement_batch", return_value=(True, "skipped:fee")), \
                    patch.object(daily, "_run_unbatched_free_gacha_phase", return_value="legacy-free") as legacy:
                self.assertEqual(daily._run_free_gacha_phase(master, root / "formal"), "legacy-free"); legacy.assert_called_once()
            with patch("daily_settlement.batch_covers", return_value=False), patch.object(daily, "run_settlement_batch", return_value=(False, "pending")), \
                    patch.object(daily, "_run_unbatched_free_gacha_phase") as legacy:
                with self.assertRaises(Exception): daily._run_free_gacha_phase(master, root / "failed")
                legacy.assert_not_called()


if __name__ == "__main__": unittest.main()
