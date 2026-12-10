"""Grey/reordered claims use semantic titles and isolated fields, never replay."""
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import daily_settlement as settlement
import settlement_batch as batch
import test_daily_repair_dec09 as accounting

FIXTURES = Path(__file__).parent / "fixtures/recognition"


class GreyClaimRecognitionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with Image.open(FIXTURES / "settlement-claims-grey-dec10.png") as source:
            cls.image = source.convert("RGB")
        state, cls.details = settlement.recognize_settlement_page(cls.image)
        assert state == "daily", cls.details

    def test_retained_failure_accepts_grey_title_with_complete_postconditions(self):
        rows = batch.read_claims(self.image, self.details)
        self.assertEqual([rows[key]["action"] for key in ("costume", "gear", "content")], ["完成"] * 3)
        self.assertEqual(rows["counts"], [0, 0, 0, 0])
        self.assertFalse(rows["tasks"]["ready"])
        self.assertLess(rows["tasks"]["y"], rows["costume"]["y"])

    def test_missing_merged_and_low_confidence_titles_reread_current_column(self):
        original = batch.read_claims(self.image, self.details)
        for mode in ("missing", "merged", "uncertain"):
            entries = []
            for x, y, text, score in self.details["texts"]:
                if any(re.fullmatch(pattern, text) for pattern in batch.CLAIM_TITLES.values()):
                    if mode == "missing":
                        continue
                    text, score = ("奖励文字合并" + text, .999) if mode == "merged" else (text, .81)
                entries.append((x, y, text, score))
            with self.subTest(mode=mode):
                rows = batch.read_claims(self.image, {**self.details, "texts": entries})
                self.assertTrue(batch.same_claim_source(original, rows))

    def test_grey_action_is_reread_but_a_physically_hidden_action_stays_unknown(self):
        entries = [(x, y, "奖励合并完成", .999) if 2070 < x < 2165 and 800 < y < 860
                   else (x, y, text, score) for x, y, text, score in self.details["texts"]]
        details = {**self.details, "texts": entries}
        self.assertEqual(batch.read_claims(self.image, details)["gear"]["action"], "完成")
        covered = self.image.copy()
        covered.paste("black", (2070, 820, 2165, 862))
        with self.assertRaisesRegex(ValueError, "claim action missing: gear"):
            batch.read_claims(covered, details)

    def test_title_ambiguity_low_confidence_partial_and_wrong_region_do_not_grant_a_row(self):
        entries = list(self.details["texts"])
        title = next(row for row in entries if row[2].endswith("装备") and row[0] < 720)
        with self.assertRaisesRegex(ValueError, "ambiguous claim row: gear"):
            batch._claim_headings(self.image, entries + [(title[0], title[1] - 100, title[2], .99)])
        missing = [row for row in entries if row != title]
        for bad in ((480, 796, title[2], .89), (480, 796, title[2] + "奖励", .999),
                    (1100, 796, title[2], .999), (480, 1100, title[2], .999)):
            with self.subTest(bad=bad), patch.object(batch, "_entries", return_value=[]):
                with self.assertRaisesRegex(ValueError, "complete claim row missing: gear"):
                    batch._claim_headings(self.image, missing + [bad])

    def test_real_hidden_title_cannot_be_restored_from_a_previous_row_position(self):
        covered = self.image.copy()
        covered.paste("black", (350, 770, 710, 822))
        entries = [row for row in self.details["texts"] if not (350 < row[0] < 720 and 770 < row[1] < 822)]
        with self.assertRaisesRegex(ValueError, "complete claim row missing: gear"):
            batch.read_claims(covered, {**self.details, "texts": entries})

    def test_separator_ocr_variants_keep_semantic_stability_but_motion_does_not(self):
        observed = []
        def wait(hwnd, logger, label, recognize):
            for separator, offset in (("一", 0), ("－", 0), ("—", 20), ("-", 20)):
                entries = [(480, 650 + offset, "免费抽抽乐" + separator + "服装", .94),
                           (480, 795 + offset, "免费抽抽乐" + separator + "装备", .94)]
                with patch.object(batch, "recognize_settlement_page", return_value=("daily", {"texts": entries})):
                    ok, details = recognize(self.image)
                observed.append(ok)
            return self.image, details
        with patch.object(batch, "_wait", side_effect=wait):
            batch._settled_list(1, MagicMock(), "post-list")
        self.assertEqual(observed, [False, True, False, True])

    def test_failed_sample_retains_image_label_and_specific_field(self):
        with tempfile.TemporaryDirectory() as temporary:
            logger = batch.RunLogger(Path(temporary))
            with patch.object(batch, "safe_capture_client", return_value=self.image), \
                    patch.object(batch, "recognize_settlement_page", return_value=("daily", self.details)), \
                    patch.object(batch, "read_claims", side_effect=ValueError("claim action missing: gear")):
                with self.assertRaises(ValueError):
                    batch._sample(1, logger, "batch-post-1")
            events = [json.loads(line) for line in (Path(temporary) / "events.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(events[-1]["label"], "batch-post-1")
            self.assertIn("gear", events[-1]["reason"])
            self.assertTrue(Path(events[-1]["screenshot"]).is_file())


class GreyClaimAccountingTests(unittest.TestCase):
    def test_delayed_accounting_uses_real_reordered_post_rows_without_claim_input(self):
        with Image.open(FIXTURES / "settlement-claims-grey-dec10.png") as image:
            rows = batch.read_claims(image, settlement.recognize_settlement_page(image)[1])
        # Exercise the existing whole accounting flow in a temporary journal.
        # Read only post-list rows from the retained image; live input is mocked.
        harness = accounting.PendingAccountingTests()
        # The harness supplies business and home evidence; replace only its
        # post-list sample values after its patch is installed.
        original_account = batch._account_batch
        def account(*args, **kwargs):
            sample = batch._sample
            def retained_sample(hwnd, logger, label, **options):
                result = sample(hwnd, logger, label, **options)
                return result if options.get("top") else (result[0], result[1], rows, result[3])
            with patch.object(batch, "_sample", side_effect=retained_sample):
                return original_account(*args, **kwargs)
        with tempfile.TemporaryDirectory() as temporary, patch.object(batch, "_account_batch", side_effect=account):
            ok, reason = harness.run_resume(Path(temporary), growth=870, timer=1500)
        self.assertTrue(ok, reason)


if __name__ == "__main__":
    unittest.main()
