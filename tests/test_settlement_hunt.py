import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import settlement_hunt as s
from daily_settlement import recognize_settlement_page

FIXTURES = Path(__file__).parent / "fixtures/recognition"


class HuntTests(unittest.TestCase):
    def setUp(self):
        # The shared batch guard must never read the user's real pending inputs.
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("daily_settlement.STATE_ROOT", root / "settlement"))

    def test_native_free_costs_and_adjacent_settings(self):
        for name, item, count, cost in (("zero", "hunting_ground", 0, None),
                                       ("one", "hunting_ground", 1, 6),
                                       ("max", "hunting_ground", 30, 180),
                                       ("cave-max", "crystal_cave", 10, 60),
                                       ("cave-icon-ocr", "crystal_cave", 0, None),
                                       ("cave-exhausted", "crystal_cave", 0, None)):
            with self.subTest(name=name):
                image = Image.open(FIXTURES / f"settlement-hunt-{name}-2304x1296.png").convert("RGB")
                state, details = recognize_settlement_page(image)
                self.assertEqual(state, "daily")
                reading = s.read_hunt(image, item, details)
                self.assertEqual((reading["count"], reading["cost"]), (count, cost))
                if name == "one":
                    with self.assertRaisesRegex(RuntimeError, "MAX"):
                        sample = image, details, reading, ""
                        s.verify_free_max(sample, sample)
                if name in {"max", "cave-max"}:
                    sample = image, details, reading, ""
                    s.verify_free_max(sample, sample)
        image = Image.open(FIXTURES / "settlement-hunt-settings-2304x1296.png")
        self.assertEqual(recognize_settlement_page(image)[0], "unknown")

    def test_wrong_cost_currency_and_balance_cannot_authorize_input(self):
        image = Image.open(FIXTURES / "settlement-hunt-max-2304x1296.png").convert("RGB")
        _, details = recognize_settlement_page(image)
        # The actual potion icon from the same UI is a wrong-currency negative.
        potion = image.crop((1445, 43, 1476, 76)).resize((35, 34))
        image.paste(potion, (2070, 151))
        with self.assertRaisesRegex(ValueError, "icon unknown"):
            s.read_hunt(image, "hunting_ground", details)
        original = Image.open(FIXTURES / "settlement-hunt-max-2304x1296.png").convert("RGB")
        with self.assertRaisesRegex(ValueError, "free resource"):
            s.read_hunt(original, "hunting_ground", {**details, "resources": ("1,235,513", "6/180", "60/60")})
        with self.assertRaisesRegex(ValueError, "capacity"):
            s.resource_values({"resources": ("1", "181/180", "60/60")})

    def test_merged_cost_is_reread_to_the_right_of_the_verified_icon(self):
        for name, item, merged, expected in (
            ("cave-max", "crystal_cave", "à60", 60),
            ("max", "hunting_ground", "图标180", 180),
        ):
            with self.subTest(item=item):
                image = Image.open(FIXTURES / f"settlement-hunt-{name}-2304x1296.png").convert("RGB")
                _, details = recognize_settlement_page(image)
                details["texts"] = [(x, y, merged if 2080 <= x <= 2165 and text == str(expected) else text, score)
                                    for x, y, text, score in details["texts"]]
                row = s.read_hunt(image, item, details)
                self.assertEqual(row["cost"], expected)
                s.verify_free_max((image, details, row), (image, details, row))
                _, y = row["point"]
                image.paste("#ddd9cf", (2111, y - 35, 2158, y - 6))
                with self.assertRaisesRegex(ValueError, "complete hunt cost"):
                    s.read_hunt(image, item, details)

    def test_known_current_caps_and_carry_over_are_distinct_from_unknown_caps(self):
        self.assertEqual(s.resource_values({"resources": ("1", "180/90", "120/120")}), (1, 180, 120))
        for rice, torch in (("180/91", "120/120"), ("181/90", "0/60"), ("0/180", "121/120"), ("180/180", "61/60")):
            with self.subTest(rice=rice, torch=torch), self.assertRaisesRegex(ValueError, "capacity"):
                s.resource_values({"resources": ("1", rice, torch)})

    def test_one_dispatch_exact_deduction_and_unresolved_failure_never_retries(self):
        image = Image.new("RGB", (2304, 1296), "white")
        base = dict(item="hunting_ground", target="verified", count=30, cost=180, balance=180,
                    resource=1, maximum=30, status="ready", max_point=(1935, 214), point=(2117, 188))
        resources = {"resources": ("1,235,513", "180/180", "60/60")}
        for failure in (None, "reward", "deduction"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                before = image, resources, base, str(root / "source.png")
                initial = image, resources, {**base, "status": "unselected", "count": 0, "cost": None}, ""
                post_resources = ("1,235,513", "6/180" if failure == "deduction" else "0/180", "60/60")
                after = image, {"resources": post_resources}, {**base, "status": "exhausted", "count": 0}, "post.png"
                def wait(*args):
                    if failure == "reward" and args[2].endswith("-reward"):
                        raise RuntimeError("reward missing")
                    return image, {"kinds": 6}
                with patch.object(s, "STATE_ROOT", root), patch.object(s, "game_day_key", return_value="2026-12-04"), \
                        patch.object(s, "sample_hunt", side_effect=[initial, before, before, after, after]), \
                        patch.object(s, "_wait", side_effect=wait), patch.object(s, "_click") as click:
                    logger = s.RunLogger(root / "log")
                    if failure:
                        with self.assertRaises(RuntimeError):
                            s.run_hunt_item(1, logger, "hunting_ground", "2026-12-04")
                    else:
                        self.assertTrue(s.run_hunt_item(1, logger, "hunting_ground", "2026-12-04"))
                    record = json.loads((root / "2026-12-04/hunting_ground.json").read_text(encoding="utf-8"))
                    self.assertEqual(record["status"], "action_pending" if failure else "completed")
                    self.assertEqual([c.args[3] for c in click.call_args_list].count("single_free_hunt_hunting_ground"), 1)
                    if failure:
                        click.reset_mock()
                        with self.assertRaisesRegex(RuntimeError, "pending"):
                            s.run_hunt_item(1, logger, "hunting_ground", "2026-12-04")
                        click.assert_not_called()

    def test_exhausted_and_completed_do_not_send_quantity_or_consumption(self):
        image = Image.new("RGB", (2304, 1296))
        sample = image, {"resources": ("1", "0/180", "60/60")}, {"status": "exhausted"}, ""
        with tempfile.TemporaryDirectory() as temporary, patch.object(s, "STATE_ROOT", Path(temporary)), \
                patch.object(s, "sample_hunt", return_value=sample), patch.object(s, "_click") as click:
            self.assertFalse(s.run_hunt_item(1, s.RunLogger(Path(temporary)), "hunting_ground", "2026-12-04"))
            click.assert_not_called()

    def test_pending_reconciliation_is_readonly_and_wrong_delta_stays_pending(self):
        image = Image.new("RGB", (2304, 1296))
        for wrong in (False, True):
            with self.subTest(wrong=wrong), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary); evidence = root / "source.png"; image.save(evidence)
                path = root / "2026-12-04/crystal_cave.json"; path.parent.mkdir()
                record = dict(version=1, item="crystal_cave", game_day="2026-12-04", status="action_pending",
                              reserved_at="2026-12-04T10:03:54+08:00", before=str(evidence), reward=str(evidence),
                              expected_resources=[1235513, 0, 0])
                path.write_text(json.dumps(record), encoding="utf-8")
                before = dict(status="ready", count=10, maximum=10, cost=60, resource=2, target="wind")
                after = image, {"resources": ("1,235,513", "0/180", "6/60" if wrong else "0/60")}, \
                    dict(status="exhausted", target="wind"), str(evidence)
                with patch.object(s, "STATE_ROOT", root), patch.object(s, "game_day_key", return_value="2026-12-04"), \
                        patch.object(s, "recognize_settlement_page", return_value=("daily", {"resources": ("1,235,513", "0/180", "60/60")})), \
                        patch.object(s, "read_hunt", return_value=before), patch.object(s, "recognize_business_reward", return_value=(True, {})), \
                        patch.object(s, "sample_hunt", return_value=after), patch.object(s, "_click") as click:
                    if wrong:
                        with self.assertRaisesRegex(RuntimeError, "never replay"):
                            s.reconcile_pending_hunt(1, s.RunLogger(root / "log"), "crystal_cave", "2026-12-04")
                    else:
                        s.reconcile_pending_hunt(1, s.RunLogger(root / "log"), "crystal_cave", "2026-12-04")
                    self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["status"], "action_pending" if wrong else "completed")
                    click.assert_not_called()
        with tempfile.TemporaryDirectory() as temporary, patch.object(s, "_load_record", return_value={"status": "completed"}), \
                patch.object(s, "_click") as click:
            self.assertFalse(s.run_hunt_item(1, s.RunLogger(Path(temporary)), "hunting_ground", "2026-12-04"))
            click.assert_not_called()


if __name__ == "__main__":
    unittest.main()
