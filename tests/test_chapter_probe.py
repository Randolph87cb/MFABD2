from __future__ import annotations

import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageEnhance

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import chapter_probe as probe
import daily_automation as daily

FIXTURES = Path(__file__).parent / "fixtures/recognition"


def load(name):
    with Image.open(FIXTURES / (name + ".png")) as source:
        return source.convert("RGB")


class ProbeRecognitionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.map = load("chapter-probe-map-1")
        cls.talent = load("chapter-probe-talent-1")
        cls.entries = probe.chapter._entries(cls.talent)
        cls.map_entries = probe.chapter._entries(cls.map)

    def test_native_counter_cost_and_unchanged_result(self):
        for name in ("chapter-probe-map-1", "chapter-probe-map-2", "chapter-probe-map-after",
                     "chapter-map-cooldown-six-days", "chapter-map-cooldown-six-days-2"):
            found, details = probe.recognize_probe_map(load(name))
            self.assertTrue(found, details)
            self.assertEqual((details["collected"], details["limit"]), (0, 3))
        for name in ("chapter-probe-talent-1", "chapter-probe-talent-2"):
            found, details = probe.recognize_probe_talent(load(name))
            self.assertTrue(found, details)
            self.assertEqual((details["cost"], details["balance"]), (2, 1216363))
            self.assertNotIn("usable", details)
        self.assertTrue(probe.recognize_probe_return_field(load("chapter-probe-return-field"))[0])
        found, details = probe.recognize_probe_home(load("chapter-probe-home"))
        self.assertTrue(found, details)
        self.assertEqual(details["balance"], 1216363)

    def test_adjacent_obscured_resized_and_moved_card_are_rejected(self):
        for image in (self.map, load("chapter-map-submenu"), load("chapter-portal"),
                      self.talent.resize((1280, 720)), ImageEnhance.Brightness(self.talent).enhance(.4)):
            self.assertFalse(probe.recognize_probe_talent(image)[0])
        for region in ((1225, 980, 1315, 1050), (1220, 1095, 1320, 1132), (1250, 1131, 1292, 1166)):
            candidate = self.talent.copy()
            candidate.paste("black", region)
            self.assertFalse(probe.recognize_probe_talent(candidate)[0])
        self.assertFalse(probe.recognize_probe_map(self.talent)[0])
        self.assertFalse(probe.recognize_probe_map(load("chapter-map-submenu"))[0])
        self.assertFalse(probe.recognize_probe_return_field(self.talent)[0])
        self.assertFalse(probe.recognize_probe_home(self.talent)[0])

    def test_missing_duplicate_low_confidence_or_dangerous_text_is_rejected(self):
        target = next(e for e in self.entries if e[2] == "探查" and 1220 <= e[0] <= 1320)
        for replacement in ([], [(*target[:3], .94)], [(*target[:3], float("nan"))], [target, target]):
            values = [e for e in self.entries if e != target] + replacement
            with patch.object(probe.chapter, "_entries", return_value=values):
                self.assertFalse(probe.recognize_probe_talent(self.talent)[0])
        with patch.object(probe.chapter, "_entries", return_value=self.entries + [(1100, 600, "确认购买", .99)]):
            self.assertFalse(probe.recognize_probe_talent(self.talent)[0])
        with patch.object(probe.chapter, "_entries", side_effect=RuntimeError("OCR failed")):
            self.assertFalse(probe.recognize_probe_talent(self.talent)[0])
        with patch.object(probe.chapter, "_crop_text", return_value=None):
            self.assertFalse(probe.recognize_probe_talent(self.talent)[0])

    def test_probe_counter_needs_complete_unique_confident_value(self):
        target = next(e for e in self.map_entries if 385 <= e[0] <= 460 and 1185 <= e[1] <= 1230)
        for text, score in (("0", .99), ("0/4", .99), ("4/3", .99), ("0/3", .94), ("0/3", float("nan"))):
            entries = [e for e in self.map_entries if e != target] + [(target[0], target[1], text, score)]
            with patch.object(probe.chapter, "_entries", return_value=entries):
                self.assertFalse(probe.recognize_probe_map(self.map)[0])
        with patch.object(probe.chapter, "_entries", return_value=self.map_entries + [target]):
            self.assertFalse(probe.recognize_probe_map(self.map)[0])


class ForestPreviewRecognitionTests(unittest.TestCase):
    def test_two_native_frames_read_chest_progress(self):
        for name in ("chapter-lugo-forest-preview-1", "chapter-lugo-forest-preview-2"):
            found, details = probe.recognize_lugo_forest_preview(load(name))
            self.assertTrue(found, details)
            self.assertEqual(details, {"chests": 2, "limit": 3, "percent": 66})

    def test_adjacent_pages_and_obscured_controls_are_rejected(self):
        forest = load("chapter-lugo-forest-preview-2")
        for image in (load("chapter-probe-map-1"), load("chapter-map-submenu"),
                      ImageEnhance.Brightness(forest).enhance(.45), forest.resize((1152, 648))):
            self.assertFalse(probe.recognize_lugo_forest_preview(image)[0])
        for box in ((263, 616, 290, 653), (303, 1153, 348, 1192), (575, 475, 735, 602)):
            covered = forest.copy()
            covered.paste("black", box)
            self.assertFalse(probe.recognize_lugo_forest_preview(covered)[0])

    def test_conflicting_incomplete_or_unsafe_ocr_cannot_prove_preview(self):
        forest = load("chapter-lugo-forest-preview-2")
        entries = probe.chapter._entries(forest)
        count = next(entry for entry in entries if entry[2] == "2/3")
        for values in ([(*count[:2], "1/3", .99)], [(*count[:2], "2/3", .94)],
                       [(*count[:2], "2/3", float("nan"))], [count, count], []):
            with patch.object(probe.chapter, "_entries", return_value=[e for e in entries if e != count] + values):
                self.assertFalse(probe.recognize_lugo_forest_preview(forest)[0])
        with patch.object(probe.chapter, "_entries", return_value=entries + [(1130, 630, "自动移动", .99)]):
            self.assertFalse(probe.recognize_lugo_forest_preview(forest)[0])

    def test_live_poll_stops_at_dangerous_frame_even_if_next_frame_is_valid(self):
        forest = load("chapter-lugo-forest-preview-2")
        town = load("chapter-probe-map-after")
        entries = probe.chapter._entries(forest)
        clicks = []

        def click(image, point, key):
            clicks.append(key)

        with tempfile.TemporaryDirectory() as temporary, \
             patch("reward_flow.safe_capture_client", side_effect=[forest, forest]) as capture, \
             patch.object(probe.chapter, "_entries",
                          side_effect=[entries + [(1130, 630, "自动移动", .99)], entries]):
            root = Path(temporary)
            logger = probe.RunLogger(root)

            def two(recognize, label, fields):
                ok, image, details = probe.wait_for_recognition(
                    1, logger=logger, label=label, recognize=recognize, timeout=5)
                self.assertTrue(ok, details)
                return image, details

            with self.assertRaisesRegex(RuntimeError, "unsafe or obstructing page"):
                probe.run_lugo_forest_preview(town, {"collected": 0, "limit": 3},
                                              click=click, two=two, logger=logger)
            self.assertTrue((root / "lugo-forest-preview-blocked.png").is_file())
        self.assertEqual(capture.call_count, 1)
        self.assertEqual(clicks, ["lugo_forest_preview_next"])


class ForestDepthsPreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.town = load("chapter-probe-map-after")
        cls.forest = load("chapter-lugo-forest-preview-2")
        cls.depths = load("chapter-lugo-forest-depths-preview")

    def test_native_map_identity_and_visible_chest_panel(self):
        self.assertEqual(probe.recognize_lugo_forest_depths_preview(self.depths),
                         (True, {"chests": 2, "limit": 3, "percent": 66}))
        for image in (self.forest, self.town, load("chapter-map-submenu")):
            self.assertFalse(probe.recognize_lugo_forest_depths_preview(image)[0])
        for box in ((263, 616, 290, 653), (285, 35, 635, 90),
                    (285, 1194, 370, 1225), (570, 365, 785, 470)):
            covered = self.depths.copy()
            covered.paste("black", box)
            self.assertFalse(probe.recognize_lugo_forest_depths_preview(covered)[0])

    def run_preview(self, frames, *, forest=None):
        clicks = []
        with tempfile.TemporaryDirectory() as temporary, \
             patch("reward_flow.safe_capture_client", side_effect=frames) as capture:
            root = Path(temporary)
            logger = probe.RunLogger(root)

            def two(recognize, label, fields):
                readings = []
                for index in (1, 2):
                    found, image, reading = probe.wait_for_recognition(
                        1, logger=logger, label=f"{label}-{index}", recognize=recognize, timeout=30)
                    self.assertTrue(found, reading)
                    readings.append(tuple(reading[key] for key in fields))
                if readings[0] != readings[1]:
                    raise RuntimeError("different readings")
                return image, reading

            error = None
            try:
                probe.run_lugo_forest_depths_preview(
                    self.forest if forest is None else forest, {"chests": 2, "limit": 3, "percent": 66},
                    click=lambda image, point, key: clicks.append((key, point)), two=two, logger=logger)
            except RuntimeError as exc:
                error = str(exc)
            return clicks, error, capture.call_count, sorted(p.name for p in root.glob("*-blocked.png"))

    def test_verified_source_can_wait_once_without_another_click(self):
        clicks, error, captures, blocked = self.run_preview(
            [self.forest, self.depths, self.depths, self.depths, self.forest, self.forest])
        self.assertIsNone(error)
        self.assertEqual(captures, 6)
        self.assertEqual(blocked, [])
        self.assertEqual(clicks, [("lugo_forest_depths_next", (990, 634)),
                                  ("lugo_forest_depths_previous", (276, 634))])

    def test_header_change_during_page_turn_is_observation_only(self):
        turning = self.forest.copy()
        header = (270, 32, 880, 90)
        turning.paste(self.depths.crop(header), header)
        turning.paste("#00bef0", (1038, 620, 1043, 655))
        self.assertFalse(probe.recognize_lugo_forest_depths_preview(turning)[0])
        self.assertEqual(probe.recognize_chapter_navigation(turning)[0], "unknown")
        clicks, error, captures, blocked = self.run_preview(
            [turning, self.depths, self.depths, self.forest, self.forest])
        self.assertIsNone(error)
        self.assertEqual((len(clicks), captures, blocked), (2, 5, []))

        # A larger interruption crosses the rest of the map panel.
        turning.paste("#bfbfc7", (850, 416, 1500, 800))
        clicks, error, captures, blocked = self.run_preview([turning, self.depths])
        self.assertIn("停止输入", error)
        self.assertEqual((len(clicks), captures, len(blocked)), (1, 1, 1))

    def test_daily_recovery_unwinds_the_map_with_unreadable_chest_count(self):
        unreadable = self.depths.copy()
        unreadable.paste("black", (285, 1194, 370, 1225))
        self.assertFalse(probe.recognize_lugo_forest_depths_preview(unreadable)[0])
        frames = [self.forest, self.town, load("chapter-field-ready"), load("chapter-probe-home")]
        with tempfile.TemporaryDirectory() as temporary, \
             patch("open_game.find_game_window", return_value=1), \
             patch.object(daily, "safe_capture_client", return_value=unreadable), \
             patch("reward_flow.safe_capture_client", side_effect=frames), \
             patch.object(probe, "click_ratio_logged") as click:
            self.assertEqual(daily.ensure_home(timeout=120, log_root=Path(temporary)),
                             (True, "已从章节返回主页"))
        self.assertEqual([call.kwargs["key"] for call in click.call_args_list], [
            "chapter_recovery_depths_map", "chapter_recovery_forest_map",
            "chapter_recovery_town_map", "chapter_recovery_home",
        ])

    def test_occluded_map_and_unverified_destination_stop_recovery(self):
        for box in ((190, 33, 234, 88), (263, 616, 290, 653), (820, 415, 1500, 820), (420, 500, 975, 850)):
            covered = self.depths.copy()
            covered.paste("#34343c", box)
            self.assertEqual(probe.recognize_chapter_navigation(covered)[0], "unknown")
        field = load("chapter-field-ready")
        field.paste("#34343c", (900, 430, 1400, 820))
        self.assertEqual(probe.recognize_chapter_navigation(field)[0], "unknown")
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(probe, "wait_for_recognition", return_value=(False, self.depths, {})), \
             patch.object(probe, "click_ratio_logged") as click:
            ok, _ = probe.return_from_chapter(1, self.depths, "depths_map",
                                              logger=probe.RunLogger(Path(temporary)))
        self.assertFalse(ok)
        self.assertEqual([call.kwargs["key"] for call in click.call_args_list], ["chapter_recovery_depths_map"])

    def test_ad_over_destination_prevents_home_click(self):
        field = load("chapter-field-ready")
        overlay_box = (1382, 129, 1880, 388)
        field.paste(load("home-ad-visible-menu-20261126").crop(overlay_box), overlay_box)

        def inspect_destination(*args, recognize, **kwargs):
            found, details = recognize(field)
            self.assertFalse(found)
            self.assertEqual(details["state"], "blocking_ad_overlay")
            return found, field, details

        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(probe, "wait_for_recognition", side_effect=inspect_destination), \
             patch.object(probe, "click_ratio_logged") as click:
            ok, _ = probe.return_from_chapter(1, self.town, "town_map", logger=probe.RunLogger(Path(temporary)))
        self.assertFalse(ok)
        self.assertEqual([call.kwargs["key"] for call in click.call_args_list], ["chapter_recovery_town_map"])

    def test_unknown_or_obscured_page_stops_before_next_input(self):
        forest = self.forest.copy()
        forest.paste("black", (977, 616, 1004, 653))
        clicks, error, captures, blocked = self.run_preview([], forest=forest)
        self.assertEqual((clicks, captures), ([], 0))
        self.assertIn("停止输入", error)
        self.assertEqual(blocked, ["lugo-forest-depths-preview-blocked.png"])
        depths = self.depths.copy()
        depths.paste("black", (263, 616, 290, 653))
        covered = self.depths.copy()
        modal = ImageDraw.Draw(covered)
        modal.rounded_rectangle((850, 416, 1500, 800), radius=30, fill="#34343c")
        modal.rectangle((950, 585, 1060, 686), fill="#bfbfc7")
        for frame in (depths, covered, self.town):
            clicks, error, captures, blocked = self.run_preview([self.depths, frame, self.depths])
            self.assertIn("停止输入", error)
            self.assertEqual((len(clicks), captures), (1, 2))
            self.assertEqual(blocked, ["lugo-forest-depths-preview-blocked.png"])
        clicks, error, captures, blocked = self.run_preview(
            [self.depths, self.depths, self.forest, self.town, self.forest])
        self.assertIn("停止输入", error)
        self.assertEqual((len(clicks), captures), (2, 4))
        self.assertEqual(blocked, ["lugo-forest-depths-restored-forest-blocked.png"])

    def test_restored_town_must_still_be_in_cooldown(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            observe = probe._preview_transition(
                probe._recognize_preview_town, probe._recognize_preview_forest,
                {"chests": 2, "limit": 3, "percent": 66}, "town", probe.RunLogger(root),
                expected={"collected": 0, "limit": 3, "state": "map_cooldown"})
            self.assertTrue(observe(self.town)[0])
            with self.assertRaisesRegex(RuntimeError, "停止输入"):
                observe(load("chapter-map-ready"))
            self.assertTrue((root / "town-blocked.png").is_file())

    def test_field_tab_controls_and_home_button_are_required(self):
        tab_one_box = (1970, 1175, 2045, 1250)
        source = load("chapter-field-ready")
        restored = load("chapter-field-board")
        self.assertTrue(probe._recognize_depths_tab_source(source)[0])
        self.assertTrue(probe._recognize_depths_tab_restored(restored)[0])
        wrong_tab = restored.copy()
        wrong_tab.paste(source.crop(tab_one_box), tab_one_box)
        self.assertFalse(probe._recognize_depths_tab_restored(wrong_tab)[0])
        for recognize, frame, box in (
            (probe._recognize_depths_tab_source, source, tab_one_box),
            (probe._recognize_depths_tab_restored, restored, tab_one_box),
            (probe._recognize_depths_home_source, restored, (2133, 50, 2176, 94)),
        ):
            hidden = frame.copy()
            hidden.paste("black", box)
            self.assertFalse(recognize(hidden)[0])


class ForestPortalRecognitionTests(unittest.TestCase):
    def test_two_native_frames_read_numbered_and_grey_markers(self):
        for name in ("chapter-lugo-forest-portal-1", "chapter-lugo-forest-portal-2"):
            self.assertEqual(probe.recognize_lugo_portal_page(load(name)),
                             ("forest", {"numbered_waypoint": 1, "grey_waypoints": 1}))

    def test_adjacent_and_obstructed_pages_do_not_prove_portal_reading(self):
        forest = load("chapter-lugo-forest-portal-2")
        for frame in (load("chapter-lugo-forest-preview-2"), load("chapter-map-submenu"),
                      load("chapter-portal"), ImageEnhance.Brightness(forest).enhance(.45),
                      forest.resize((1152, 648))):
            self.assertNotEqual(probe.recognize_lugo_portal_page(frame)[0], "forest")
        for box in ((143, 34, 184, 87), (432, 587, 480, 660),
                    (932, 603, 1017, 731), (1215, 760, 1277, 825)):
            obscured = forest.copy()
            obscured.paste("black", box)
            self.assertEqual(probe.recognize_lugo_portal_page(obscured)[0], "unknown")

    def test_home_icon_survives_scene_changes_but_requires_complete_shape(self):
        box = (2133, 50, 2176, 94)
        with Image.open(probe.chapter.ASSETS / "chapter-portal-home.png") as source:
            control = source.convert("RGB")
        changed_background = Image.new("RGB", control.size)
        changed_background.putdata([pixel if min(pixel) >= 225 else (65, 110, 155)
                                    for pixel in control.getdata()])
        frame = Image.new("RGB", (2304, 1296))
        frame.paste(changed_background, box)
        self.assertTrue(probe._match_town_home_icon(frame))
        frame.paste("black", (2133, 50, 2157, 94))
        self.assertFalse(probe._match_town_home_icon(frame))
        frame.paste("white", box)
        self.assertFalse(probe._match_town_home_icon(frame))

    def test_live_poll_stops_at_a_dangerous_portal_frame(self):
        forest = load("chapter-lugo-forest-portal-2")
        entries = probe.chapter._entries(forest)
        reads = []
        with tempfile.TemporaryDirectory() as temporary, \
             patch("reward_flow.safe_capture_client", side_effect=[forest, forest]) as capture, \
             patch.object(probe.chapter, "_entries") as ocr, \
             patch.object(probe, "recognize_probe_map", return_value=(False, {
                 "state": "field", "scene": "circle", "ground_portal": True, "portal_point": (1010, 678)})):
            ocr.side_effect = [entries + [(1130, 630, "自动移动", .99)], entries]
            logger = probe.RunLogger(Path(temporary))

            def wait(recognize, label):
                if label == "lugo-portal-town":
                    return forest, {}
                return probe.wait_for_recognition(1, logger=logger, label=label, recognize=recognize)

            def two(recognize, label, fields):
                return wait(recognize, label)

            with self.assertRaisesRegex(RuntimeError, "unsafe or obstructing page"):
                probe.run_lugo_forest_portal_recheck(
                    forest, {"scene": "circle", "ground_portal": True, "portal_point": (1010, 678)},
                    {"collected": 0, "limit": 3},
                    click=lambda image, point, key: reads.append(key), wait=wait, two=two, logger=logger)
            self.assertTrue((Path(temporary) / "lugo-portal-forest-blocked.png").is_file())
        self.assertEqual(capture.call_count, 1)
        self.assertEqual(reads, ["lugo_portal_open", "lugo_portal_next"])


class ForestTransferTests(unittest.TestCase):
    def test_native_location_distinguishes_arrival_preview_and_active_waypoints(self):
        forest = load("chapter-transfer-forest-field")
        current_map = load("chapter-transfer-forest-map")
        forest_portal = load("chapter-transfer-forest-here")
        town_waypoint = load("chapter-transfer-town-waypoint")
        self.assertEqual(probe.recognize_lugo_forest_arrival(forest),
                         (True, {"balances": (199326, 132010071, 1254583)}))
        self.assertEqual(probe.recognize_lugo_forest_current_map(current_map),
                         (True, {"chests": 2, "limit": 3, "percent": 66}))
        self.assertEqual(probe.recognize_lugo_portal_page(forest_portal), ("forest_here", {}))
        self.assertEqual(probe.recognize_lugo_portal_page(town_waypoint),
                         ("town_waypoint", {"numbered_waypoint": 1}))
        preview = load("chapter-lugo-forest-preview-2")
        self.assertFalse(probe.recognize_lugo_forest_current_map(preview)[0])
        self.assertFalse(probe.recognize_lugo_forest_arrival(load("chapter-field-circle"))[0])
        forest.paste("black", (993, 680, 1075, 795))
        self.assertFalse(probe.recognize_lugo_forest_arrival(forest)[0])
        town_waypoint.paste("black", (1002, 634, 1026, 664))
        self.assertNotEqual(probe.recognize_lugo_portal_page(town_waypoint)[0], "town_waypoint")
        forest_waypoint = load("chapter-lugo-forest-portal-2")
        forest_waypoint.paste("black", (963, 703, 988, 731))
        self.assertNotEqual(probe.recognize_lugo_portal_page(forest_waypoint)[0], "forest")

    def test_transfer_stops_on_first_paid_or_unknown_frame(self):
        forest_portal = load("chapter-lugo-forest-portal-2")
        forest_field = load("chapter-transfer-forest-field")
        for unsafe in (True, False):
            with self.subTest(unsafe=unsafe), tempfile.TemporaryDirectory() as temporary:
                entries = [(1150, 630, "购买", .99)] if unsafe else []
                unknown = Image.new("RGB", forest_field.size, (100, 120, 140))
                logger = probe.RunLogger(Path(temporary))
                clicks = []

                def two(read, label, keys):
                    read(unknown)
                    self.fail("continued past the first unexpected frame")

                with patch.object(probe.chapter, "_entries", return_value=entries), \
                     patch.object(probe.chapter, "classify_state", return_value=("unknown", {})):
                    with self.assertRaises(RuntimeError):
                        probe.run_lugo_forest_transfer(
                            forest_portal, click=lambda image, point, key: clicks.append(key),
                            wait=None, two=two, progress={}, balances=(), logger=logger)
                self.assertEqual(clicks, ["lugo_transfer_to_forest"])
                self.assertTrue((Path(temporary) / "lugo-transfer-forest-blocked.png").is_file())

    def test_transfer_preparation_stops_when_portal_title_is_hidden(self):
        town_portal = load("chapter-portal")
        unknown = town_portal.copy()
        unknown.paste("black", (250, 28, 515, 95))
        with tempfile.TemporaryDirectory() as temporary, \
             patch("reward_flow.safe_capture_client", side_effect=[unknown, town_portal]) as capture:
            logger = probe.RunLogger(Path(temporary))
            clicks = []
            source = {"scene": "circle", "ground_portal": True, "portal_point": (1010, 678)}
            town_field = load("chapter-field-circle")
            read_town = probe._lugo_town_field

            def field(image):
                if image is town_field:
                    return True, source
                return read_town(image)

            def wait(read, label):
                return probe.wait_for_recognition(1, logger=logger, label=label, recognize=read)

            with patch.object(probe, "_lugo_town_field", side_effect=field):
                with self.assertRaisesRegex(RuntimeError, "lugo-portal-town"):
                    probe.run_lugo_forest_portal_recheck(
                        town_field, source, {}, click=lambda image, point, key: clicks.append(key),
                        wait=wait, two=None, logger=logger, transfer_progress={}, balances=())
            self.assertEqual(clicks, ["lugo_portal_open"])
            self.assertEqual(capture.call_count, 1)
            self.assertTrue((Path(temporary) / "lugo-portal-town-blocked.png").is_file())


class ProbeFlowTests(unittest.TestCase):
    def run_flow(self, *, fail=None, change=None, nonempty=False, dry_run=False, no_window=False,
                 collection_image=None, lost_map=None, forest_preview=False, preview_source=None,
                 forest_portal=False, ground_portal=True, obscured_control=None, forest_transfer=False):
        home = load("chapter-probe-home")
        calls = []
        captures = []
        balances = (195000, 120000000, 1216363)
        portal_controls = {
            "lugo-portal-return-field": ("minimap", (193, 160)),
            "lugo-portal-verify-map-2": ("map-back", (190, 33)),
            "lugo-portal-final-field": ("home", (2133, 50)),
        }

        def wait(hwnd, *, recognize, label, **kwargs):
            captures.append(label)
            if lost_map and label in {"probe-return-field", "probe-map-after-1"}:
                return label == "probe-return-field", lost_map[0], lost_map[1]
            if collection_image is not None and label in {"probe-collection", "probe-story-card"}:
                found, details = recognize(collection_image)
                return found, collection_image, details
            frame = home
            details = {"state": "field", "empty_slot": not nonempty}
            if label == "probe-collection":
                details = {"state": "collection"}
            elif label == "probe-story-card":
                details = {"state": "chapter_card", "chapter_one_point": (320, 670)}
            elif label.startswith("probe-map"):
                details = {"collected": 0, "limit": 3}
                if forest_preview and label == "probe-map-after-2":
                    frame = preview_source or load("chapter-probe-map-after")
            elif label.startswith("lugo-forest-preview-"):
                details = {"chests": 2, "limit": 3, "percent": 66}
            elif label.startswith("lugo-forest-restored-town-"):
                details = {"collected": 0, "limit": 3, "state": "map_cooldown"}
            elif label == "probe-tab-one" and forest_portal:
                details.update(scene="circle", ground_portal=ground_portal, portal_point=(1010, 678))
            elif label.startswith("lugo-portal-forest-"):
                details = {"numbered_waypoint": 1, "grey_waypoints": 1}
            elif label.startswith("lugo-portal-verify-map-"):
                details = {"collected": 0, "limit": 3}
            elif label == "lugo-portal-return-field":
                details = {"texts": [(248, 297, "M", .99)]}
            elif label.startswith("probe-talent-"):
                details = {"cost": 2, "balance": 1216363}
            elif label.startswith("probe-home"):
                details = {"balance": 1216363, "balances": balances}
            if label in portal_controls:
                name, position = portal_controls[label]
                frame = Image.new("RGB", home.size)
                if name != obscured_control:
                    with Image.open(probe.chapter.ASSETS / f"chapter-portal-{name}.png") as control:
                        frame.paste(control, position)
            if change and label == change[0]:
                details[change[1]] = change[2]
            return label != fail, frame, details

        def click(hwnd, image, point, *, key, **kwargs):
            calls.append((key, point))

        with tempfile.TemporaryDirectory() as temporary, ExitStack() as stack:
            stack.enter_context(patch.object(probe, "find_game_window", return_value=None if no_window else 123))
            stack.enter_context(patch.object(probe, "prepare_actionable_home", return_value=(True, home, "home")))
            stack.enter_context(patch.object(probe, "recognize_probe_home", return_value=(True, {"balance": 1216363})))
            stack.enter_context(patch.object(probe, "recognize_season_home", return_value=(True, {"balances": balances})))
            stack.enter_context(patch.object(probe, "wait_for_recognition", side_effect=wait))
            stack.enter_context(patch.object(probe, "click_ratio_logged", side_effect=click))
            stack.enter_context(patch.object(probe, "safe_capture_client", return_value=home))
            stack.enter_context(patch.object(probe.chapter, "safe_capture_client",
                                             return_value=lost_map[2] if lost_map else home))
            field_reading = {"state": "field", "scene": "circle",
                             "ground_portal": True, "portal_point": (1010, 678)}
            stack.enter_context(patch.object(probe, "recognize_probe_map",
                                             return_value=lost_map[3] if lost_map else (False, field_reading)))
            stack.enter_context(patch.object(probe.time, "sleep"))
            if forest_transfer:
                transfer = stack.enter_context(patch.object(probe, "run_lugo_forest_portal_recheck", return_value=(
                    home, {"numbered_waypoint": 1, "grey_waypoints": 1, "travelled": True})))
            result = probe.run_chapter_probe_recheck(dry_run=dry_run, log_root=Path(temporary),
                                                    forest_preview=forest_preview, forest_portal=forest_portal,
                                                    forest_transfer=forest_transfer)
            if forest_transfer:
                self.assertEqual(transfer.call_args.kwargs["transfer_progress"], {"chests": 2, "limit": 3, "percent": 66})
                self.assertEqual(transfer.call_args.kwargs["balances"], balances)
                foreground_click = probe.click_ratio_logged.call_args_list[-1]
                self.assertTrue(foreground_click.kwargs["foreground"])
            self.assertFalse(list(Path(temporary).rglob("*.json")), "read-only flow must not write collection state")
        return result, calls, captures

    def test_readonly_navigation_has_no_card_input_and_checks_return(self):
        result, calls, captures = self.run_flow()
        self.assertTrue(result[0], result)
        self.assertIn("未施放或拾取", result[1])
        self.assertEqual(calls[-1][0], "probe_return_home")
        self.assertEqual(captures[-1], "probe-home-2")
        # Card text/cost/upgrade is never an input target, even with ample potions.
        self.assertFalse(any(940 < point[1] * 1296 < 1240 and point[0] * 2304 < 1700 for _, point in calls))
        self.assertEqual(sum(key == "probe_talent_page" for key, _ in calls), 1)

    def test_map_entry_rechecks_fresh_source_and_still_needs_two_reads(self):
        field = load("chapter-probe-return-field")
        found, source = probe.recognize_probe_map(field)
        self.assertFalse(found)
        self.assertEqual(source["state"], "field")
        covered = field.copy()
        covered.paste("black", (190, 155, 300, 250))
        late = load("chapter-probe-map-after")
        for frame, reading, fail, success, retry in (
            (field, (False, source), None, True, True),
            (field, (False, source), "probe-map-after-retry-1", False, True),
            (field, (False, source), "probe-map-after-2", False, True),
            (late, (True, dict(collected=0, limit=3)), None, True, False),
            (late, (True, dict(collected=1, limit=3)), None, False, False),
            (covered, (False, source), None, False, False),
            (field, (False, dict(source, scene="board")), None, False, False),
            (field, (False, dict(source, texts=[])), None, False, False),
            (field, (False, dict(source, network_loading=True)), None, False, False),
            (field, (False, dict(state="unknown")), None, False, False),
        ):
            with self.subTest(fail=fail, state=reading[1].get("state"), retry=retry):
                result, calls, captures = self.run_flow(fail=fail, lost_map=(field, source, frame, reading))
                self.assertEqual(result[0], success, result)
                keys = [key for key, _ in calls]
                self.assertEqual(keys.count("probe_verify_map_recovery"), int(retry))
                self.assertEqual(keys.count("probe_talent_page"), 1)
                self.assertEqual("probe_verify_map_back" in keys, success)
                if success:
                    self.assertIn("probe-map-after-2", captures)
                    self.assertEqual(captures[-1], "probe-home-2")

    def test_reopened_scrolled_collection_uses_verified_chapter_point(self):
        result, calls, captures = self.run_flow(collection_image=load("chapter-collection-playing-scrolled"))
        self.assertTrue(result[0], result)
        self.assertIn(("probe_chapter_one", (320 / 2304, 552 / 1296)), calls)
        self.assertNotIn("probe_story_scroll", [key for key, _ in calls])
        self.assertNotIn("probe-story-card", captures)

    def test_each_failed_observation_stops_without_retrying_an_input(self):
        _, successful, labels = self.run_flow()
        for label in labels:
            result, calls, captures = self.run_flow(fail=label)
            self.assertFalse(result[0], label)
            self.assertEqual(captures[-1], label)
            self.assertLessEqual(len(calls), len(successful))
            self.assertEqual(len(calls), len(set(key for key, _ in calls)))

    def test_changed_frames_counter_or_potions_never_complete(self):
        for change in (("probe-map-2", "collected", 1), ("probe-talent-2", "cost", 3),
                       ("probe-talent-2", "balance", 1216361), ("probe-talent-1", "balance", 1),
                       ("probe-map-after-1", "collected", 1), ("probe-map-after-2", "collected", 1),
                       ("probe-home-before", "balance", 1216361),
                       ("probe-home-1", "balance", 1216361), ("probe-home-2", "balance", 1216361)):
            result, _, _ = self.run_flow(change=change)
            self.assertFalse(result[0], change)

    def test_configured_slot_dry_run_and_missing_window_send_no_skill_input(self):
        result, calls, _ = self.run_flow(nonempty=True)
        self.assertFalse(result[0])
        self.assertNotIn("probe_talent_page", [key for key, _ in calls])
        for options in ({"dry_run": True}, {"no_window": True}):
            result, calls, _ = self.run_flow(**options)
            self.assertEqual(result[0], options.get("dry_run", False))
            self.assertEqual(calls, [])

    def test_real_phase_preserves_skip_and_propagates_audit_failure(self):
        cooldown = "skipped:卢戈镇吸收处于已识别冷却，两帧复核并返回主页"
        for absorb_reason, probe_ok in ((cooldown, True), ("absorb completed", True),
                                        ("skipped:本游戏日单章采集已记录，不重复输入", True), (cooldown, False)):
            order = []
            with tempfile.TemporaryDirectory() as temporary, \
                 patch.object(daily, "ensure_home", return_value=(True, "home")), \
                 patch.object(daily, "run_chapter_absorb", side_effect=lambda **_: (order.append("absorb") or True, absorb_reason)), \
                 patch.object(daily, "run_chapter_probe_recheck",
                              side_effect=lambda **_: (order.append("probe") or probe_ok, "audit")) as audit:
                root = Path(temporary)
                if probe_ok:
                    self.assertEqual(daily._execute_daily_phase("chapter_collection", master=daily.MasterLogger(root), run_root=root), absorb_reason)
                else:
                    with self.assertRaises(daily.DailyRunError):
                        daily._execute_daily_phase("chapter_collection", master=daily.MasterLogger(root), run_root=root)
                self.assertEqual(order, ["absorb", "probe"])
                self.assertEqual(audit.call_args.kwargs["forest_preview"], True)
                self.assertEqual(audit.call_args.kwargs["forest_portal"], True)
                self.assertEqual(audit.call_args.kwargs["forest_transfer"], absorb_reason == cooldown)
                self.assertEqual(audit.call_args.kwargs["forest_depths_preview"], absorb_reason == cooldown)

    def test_portal_audit_verifies_original_map_and_does_not_select_a_destination(self):
        result, calls, _ = self.run_flow(forest_preview=True, forest_portal=True)
        self.assertTrue(result[0], result)
        self.assertIn("显示编号 1 与 1 个灰色点位", result[1])
        start = next(i for i, (key, _) in enumerate(calls) if key == "probe_restore_tab_one")
        self.assertEqual(calls[start + 1:], [
            (key, (x / 2304, y / 1296)) for key, (x, y) in (
                ("lugo_portal_open", (1010, 678)),
                ("lugo_portal_next", (1845, 625)),
                ("lugo_portal_previous", (455, 624)),
                ("lugo_portal_close", (161, 59)),
                ("lugo_portal_verify_map", (248, 198)),
                ("lugo_portal_verify_map_back", (207, 62)),
                ("probe_return_home", (2157, 68)),
            )
        ])
        result, calls, _ = self.run_flow(forest_portal=True, ground_portal=False)
        self.assertTrue(result[0], result)
        self.assertEqual(calls[-1][0], "probe_return_home")
        self.assertFalse(any(key.startswith("lugo_portal") for key, _ in calls))

    def test_transfer_requires_verified_home_before_reporting_success(self):
        for final_balance in (None, 1):
            with self.subTest(final_balance=final_balance):
                change = None if final_balance is None else ("probe-home-2", "balances", (0, 0, final_balance))
                result, calls, _ = self.run_flow(forest_preview=True, forest_portal=True,
                                                 forest_transfer=True, change=change)
                self.assertEqual(result[0], final_balance is None)
                self.assertEqual(calls[-1][0], "lugo_transfer_return_home")
                self.assertFalse(any(key == "probe_return_home" for key, _ in calls))

    def test_portal_failures_stop_before_the_next_input(self):
        for options, last_input in (
            ({"fail": "lugo-portal-town"}, "lugo_portal_open"),
            ({"change": ("lugo-portal-forest-2", "grey_waypoints", 0)}, "lugo_portal_next"),
            ({"fail": "lugo-portal-restored-town"}, "lugo_portal_previous"),
            ({"fail": "lugo-portal-return-field"}, "lugo_portal_close"),
            ({"change": ("lugo-portal-return-field", "texts", [])}, "lugo_portal_close"),
            ({"obscured_control": "minimap"}, "lugo_portal_close"),
            ({"fail": "lugo-portal-verify-map-2"}, "lugo_portal_verify_map"),
            ({"change": ("lugo-portal-verify-map-1", "collected", 1)}, "lugo_portal_verify_map"),
            ({"obscured_control": "map-back"}, "lugo_portal_verify_map"),
            ({"fail": "lugo-portal-final-field"}, "lugo_portal_verify_map_back"),
            ({"obscured_control": "home"}, "lugo_portal_verify_map_back"),
        ):
            with self.subTest(options=options):
                result, calls, _ = self.run_flow(forest_portal=True, **options)
                self.assertFalse(result[0], result)
                keys = [key for key, _ in calls]
                self.assertEqual(keys[-1], last_input)
                self.assertEqual(len(keys), len(set(keys)))

    def test_official_preview_turns_only_the_two_map_pages_and_returns_home(self):
        result, calls, _ = self.run_flow(forest_preview=True)
        self.assertTrue(result[0], result)
        self.assertIn("卢戈森林地图预览宝箱 2/3（66%）", result[1])
        by_key = [key for key, _ in calls]
        start = by_key.index("probe_verify_map")
        self.assertEqual(calls[start + 1:start + 3], [
            ("lugo_forest_preview_next", (990 / 2304, 634 / 1296)),
            ("lugo_forest_preview_previous", (276 / 2304, 634 / 1296)),
        ])
        self.assertEqual(by_key[start + 3:], ["probe_verify_map_back", "probe_restore_tab_one", "probe_return_home"])

    def test_preview_failures_do_not_retry_or_claim_success(self):
        obstructed = load("chapter-probe-map-after")
        obstructed.paste("black", (977, 616, 1004, 653))
        for options, last_input in (
            ({"preview_source": obstructed}, "probe_verify_map"),
            ({"fail": "lugo-forest-preview-1"}, "lugo_forest_preview_next"),
            ({"change": ("lugo-forest-preview-2", "chests", 1)}, "lugo_forest_preview_next"),
            ({"fail": "lugo-forest-restored-town-1"}, "lugo_forest_preview_previous"),
            ({"change": ("lugo-forest-restored-town-1", "collected", 1)}, "lugo_forest_preview_previous"),
            ({"change": ("probe-home-1", "balances", (195001, 120000000, 1216363))}, "probe_return_home"),
        ):
            with self.subTest(options=options):
                result, calls, _ = self.run_flow(forest_preview=True, **options)
                self.assertFalse(result[0], result)
                keys = [key for key, _ in calls]
                self.assertEqual(keys[-1], last_input)
                self.assertEqual(len(keys), len(set(keys)))
        result, calls, _ = self.run_flow(forest_preview=True, dry_run=True)
        self.assertTrue(result[0], result)
        self.assertEqual(calls, [])


class ProbeMapRecoveryTests(unittest.TestCase):
    def test_return_to_field_after_unknown_or_loading_does_not_prove_a_lost_tap(self):
        image = Image.new("RGB", (2304, 1296))
        source = dict(state="field", scene="circle", empty_slot=True, texts=[(247, 296, "M", .99)])
        for state, first, loading in (("unknown", {}, "unknown"), ("field", source, "loading"),
                                      ("field", source, "restaurant_loading"),
                                      ("field", dict(source, scene="board"), "unknown")):
            def wait(hwnd, *, recognize, **kwargs):
                recognize(image)
                ok, details = recognize(image)
                return ok, image, details

            with self.subTest(state=state, loading=loading), patch.object(probe.chapter, "safe_capture_client") as fresh, \
                    patch.object(probe, "click_ratio_logged") as click, \
                    patch.object(probe.chapter, "recognize_chapter_page", side_effect=[(state, first), ("field", source)]), \
                    patch.object(probe.chapter, "classify_state", side_effect=[(loading, {}), ("unknown", {})]):
                with self.assertRaisesRegex(RuntimeError, "probe-map-1"):
                    probe.chapter.open_lugo_map(
                        1, image, source, logger=None, key="probe_map", label="probe-map",
                        recognize=probe.recognize_probe_map, fields=("collected", "limit"), click=click, wait=wait)
                fresh.assert_not_called()
                click.assert_called_once()

    def test_lost_back_only_retries_once_on_fresh_same_map(self):
        image = Image.new("RGB", (2304, 1296))
        for source, success, expected_clicks in (((True, {"collected": 0, "limit": 3}), True, 2),
                                                  ((True, {"collected": 1, "limit": 3}), False, 1),
                                                  ((False, {}), False, 1),
                                                  ((True, {"collected": 0, "limit": 3}), False, 2)):
            with self.subTest(source=source, success=success), tempfile.TemporaryDirectory() as temporary, \
                    patch.object(probe, "click_ratio_logged") as click, \
                    patch.object(probe, "safe_capture_client", return_value=image), \
                    patch.object(probe, "recognize_probe_map", return_value=source), \
                    patch.object(probe, "wait_for_recognition", side_effect=[(False, image, {}), (success, image, {})]):
                logger = probe.RunLogger(Path(temporary))
                if success:
                    probe.return_probe_map(1, image, logger=logger, expected={"collected": 0, "limit": 3})
                else:
                    with self.assertRaises(RuntimeError):
                        probe.return_probe_map(1, image, logger=logger, expected={"collected": 0, "limit": 3})
                self.assertEqual(click.call_count, expected_clicks)


if __name__ == "__main__":
    unittest.main()
