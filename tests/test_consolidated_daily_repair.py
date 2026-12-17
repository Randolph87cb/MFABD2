import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import activity_rewards as activity
import daily_settlement as settlement
import daily_supervisor as supervisor
import season_quick as season
import settlement_arena as arena
import settlement_batch as batch


class ScopedReceiptTests(unittest.TestCase):
    def test_previous_zero_price_batch_remains_untouched_and_same_day_is_blocked(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "2026-12-11" / "batch.json"
            path.parent.mkdir()
            path.write_text(json.dumps(dict(version=1, game_day="2026-12-11", item="batch",
                                            status="action_pending", mode="zero_price_claims", fee=0)))
            before = path.read_bytes()
            with patch.object(settlement, "STATE_ROOT", root):
                with patch.object(settlement, "game_day_key", return_value="2026-12-17"):
                    for item in ("hunting_ground", "crystal_cave", "free_gacha", *settlement.ITEMS, "plaza_prayer"):
                        self.assertFalse(settlement.batch_covers(item))
                with patch.object(settlement, "game_day_key", return_value="2026-12-11"):
                    with self.assertRaises(settlement.ReceiptBlocked):
                        settlement.batch_covers("free_gacha")
            self.assertEqual(path.read_bytes(), before)

    def test_arena_prior_intent_requires_full_or_replenished_free_wine(self):
        for wine, open_prep in ((39, False), (40, True), (45, False), (46, True)):
            with self.subTest(wine=wine), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                old = root / "2026-12-05.json"
                old.write_text(json.dumps(dict(version=1, game_day="2026-12-05", status="action_pending",
                                               before={"wine": 45})))
                with (patch.object(arena, "STATE_ROOT", root),
                      patch.object(arena, "game_day_key", return_value="2026-12-17"),
                      patch.object(arena, "find_game_window", return_value=1),
                      patch.object(arena, "_enter"),
                      patch.object(arena, "safe_capture_client"),
                      patch.object(arena, "read_lobby", return_value={"wine": wine, "tokens": 100}),
                      patch.object(arena, "return_arena_home"),
                      patch("daily_arena.enter_battle_prep", return_value=(False, "test stops at preparation")) as prep):
                    ok, reason = arena.run_settlement_arena(dry_run=False, log_root=root / "log")
                self.assertFalse(ok)
                self.assertEqual(prep.called, open_prep, reason)
                self.assertFalse((root / "2026-12-17.json").exists())

    def test_missing_legacy_season_proof_does_not_authorize_partial_ap(self):
        for ap in (3, 5):
            with self.subTest(ap=ap), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                path = root / "2026-12-05.json"
                path.write_text(json.dumps(dict(version=1, game_day="2026-12-05", stage=5, status="completed")))
                with (patch.object(season, "STATE_ROOT", root),
                      patch.object(season, "game_day_key", return_value="2026-12-17"),
                      patch.object(season, "find_game_window", return_value=1),
                      patch.object(season, "prepare_actionable_home", return_value=(True, None, "")),
                      patch.object(season, "recognize_season_home", return_value=(True, {"season_countdown": "D-13"})),
                      patch.object(season, "return_from_season", return_value=(True, "home")),
                      patch.object(season, "_navigate_normal_five", return_value=(None, {"ap": ap, "state": "eligible"})),
                      patch.object(season, "_click", side_effect=RuntimeError("test stops at dialog")) as click):
                    ok, reason = season.run_season_quick(dry_run=False, log_root=root / "log")
                self.assertFalse(ok)
                self.assertEqual(click.called, ap == 5, reason)

    def test_stable_activity_confirmation_has_one_input_and_pending_prevents_replay(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            board = Image.new("RGB", (100, 60))
            moving, stable1, stable2, last = (board.copy() for _ in range(4))
            moving_dialog = (95, (.545, .597), (.456, .597))
            settled_dialog = (95, (.545, .565), (.456, .565))
            frames = iter((moving, stable1, stable2))
            def wait(_hwnd, *, label, predicate, **_kwargs):
                if label == "activity-token-dialog-stable":
                    for frame in frames:
                        if predicate(frame):
                            return True, frame
                    self.fail("confirmation never stabilized")
                return False, last
            with (patch.object(activity, "EXCHANGE_STATE_ROOT", root / "state"),
                  patch.object(activity, "_wait_for_image", side_effect=wait),
                  patch.object(activity, "_exchange_dialog", side_effect=lambda frame: moving_dialog if frame is moving else settled_dialog),
                  patch.object(activity, "_activity_token_balance", return_value=(595, {"parsed_values":[595]})),
                  patch.object(activity, "safe_capture_client", side_effect=[last, board]),
                  patch.object(activity, "recognize_reward_overlay_labels", return_value=(False, {})),
                  patch.object(activity, "click_ratio_logged") as confirm,
                  patch.object(activity, "recover_exchange_dialog", return_value=(True, "cancelled")) as cancel,
                  patch.object(activity, "_exchange_remaining", return_value=((100, 195), {}))):
                logger = activity.RunLogger(root / "log")
                path = root / "state" / "pending.json"
                record = {"status": "action_pending", "id": "test", "game_day": activity.game_day_key(),
                          "count": 95, "balance": 595,
                          "before": str(logger.save_image(board, "board.png").resolve())}
                activity._write_record(path, record, reserve=True)
                ok, after, _ = activity._confirm_token_exchange(1, path, record, logger)
                self.assertFalse(ok)
                self.assertIs(after, board)
                self.assertIs(confirm.call_args.args[1], stable2)
                cancel.assert_called_once()
                self.assertFalse(activity._handle_token_exchange(1, board, logger=logger, dry_run=False)[0])
                confirm.assert_called_once()
                record, = (root / "state").glob("*.json")
                self.assertEqual(json.loads(record.read_text(encoding="utf-8"))["status"], "action_pending")

    def test_pending_activity_with_reward_can_account_without_sending_input(self):
        image = Image.new("RGB", (100, 60))
        for second in (500, 501):
            with self.subTest(second=second), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                logger = activity.RunLogger(root / "log")
                path = root / "state" / "pending.json"
                raw = {"status": "action_pending", "id": "test", "count": 95, "balance": 595,
                       "before": str(logger.save_image(image, "board.png").resolve()),
                       "reward": str(logger.save_image(image, "reward.png").resolve())}
                activity._write_record(path, raw, reserve=True)
                with (patch.object(activity, "EXCHANGE_STATE_ROOT", root / "state"),
                      patch.object(activity, "safe_capture_client", return_value=image),
                      patch.object(activity, "recognize_reward_overlay_labels", return_value=(True, {})),
                      patch.object(activity, "recognize_activity_controls", return_value=({"page":["活动"], "token_exchange":["兑换1次"]}, {})),
                      patch.object(activity, "_activity_token_balance", side_effect=[(500, {"parsed_values":[500]}),
                                                                                      (second, {"parsed_values":[second]})]),
                      patch.object(activity, "click_ratio_logged") as click):
                    ok, _, reason = activity._handle_token_exchange(1, image, logger=logger, dry_run=False)
                self.assertEqual(ok, second == 500, reason)
                click.assert_not_called()
                ledger = root / "state" / "completed-test.json" if ok else path
                saved = json.loads(ledger.read_text(encoding="utf-8"))
                self.assertEqual(len(saved["post_observations"]), 2)
                self.assertEqual(saved["status"], "completed" if ok else "action_pending")


    def test_unmarked_activity_keeps_pending_after_safe_scan(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            image = Image.new("RGB", (100, 60))
            record = {"status": "action_pending", "id": "test", "count": 95}
            with (patch.object(activity, "EXCHANGE_STATE_ROOT", root / "state"),
                  patch.object(activity, "find_game_window", return_value=1),
                  patch.object(activity, "safe_capture_client", return_value=image),
                  patch.object(activity, "recognize_home_labels", return_value=(True, {})),
                  patch.object(activity, "prepare_actionable_home", return_value=(True, image, "")),
                  patch.object(activity, "detect_home_reward_notification", return_value=(False, {})),
                  patch.object(activity, "navigate_from_home", return_value=(True, image, {})) as enter,
                  patch.object(activity, "_is_activity_page", return_value=(True, {})),
                  patch.object(activity, "find_red_exclamation_badges", return_value=[]),
                  patch.object(activity, "_activity_list_at_end", return_value=(True, {})),
                  patch.object(activity, "recognize_activity_controls", return_value=({}, {})) as controls,
                  patch.object(activity, "return_to_home", return_value=(True, "home")),
                  patch.object(activity, "click_ratio_logged") as click):
                path = root / "state/pending.json"
                activity._write_record(path, record, reserve=True)
                ok, reason = activity._run_activity_rewards_impl(dry_run=False, log_root=root / "log")
                self.assertFalse(ok)
                self.assertTrue(reason.startswith(activity.ReceiptBlocked.prefix), reason)
                self.assertTrue(path.is_file())
                enter.assert_called_once()
                before = root / "before.png"
                image.save(before)
                record.update(before=str(before), reward="original-reward.png")
                activity._write_record(path, record)
                controls.return_value = ({"page": ["活动"], "token_exchange": ["兑换1次"]}, {})
                accounting_reason = "活动兑换同一活动和准确扣减未核实，保留未决"
                with patch.object(activity, "_account_exchange", return_value=(False, image, accounting_reason)) as account:
                    ok, reason = activity._run_activity_rewards_impl(dry_run=False, log_root=root / "log")
                self.assertFalse(ok)
                self.assertFalse(reason.startswith(activity.ReceiptBlocked.prefix), reason)
                self.assertIn(accounting_reason, reason)
                account.assert_called_once()
                click.assert_not_called()

    def test_exhausted_legacy_board_remains_no_input_and_does_not_seed_new_journal(self):
        image = Image.new("RGB", (100, 60))
        with (patch.object(activity, "_pending_exchange", return_value=(None, None)),
              patch.object(activity, "_exchange_remaining", return_value=((0, 195), {})),
              patch.object(activity, "_hold_legacy_exchange") as legacy,
              patch.object(activity, "click_ratio_logged") as click):
            ok, _, reason = activity._handle_token_exchange(1, image, logger=MagicMock(), dry_run=False)
        self.assertFalse(ok)
        self.assertTrue(reason.startswith("deferred:"), reason)
        legacy.assert_not_called()
        click.assert_not_called()

    def test_customer_absence_requires_complete_overlapping_list(self):
        titles = ("Lv.30餐馆营业额现状", "Lv.3渔笼收获情况", "任务奖励", *settlement.HUNT_HEADINGS,
                  "免费抽抽乐-服装", "免费抽抽乐-装备", "玩法奖励", "助手工作情况")
        def page(names, start=160):
            return {"resources": ("1,243,933", "0/90", "0/120"),
                    "texts": [(500, start + index * 144, name, .99) for index, name in enumerate(names)]}
        top = page(titles[:7])
        image = Image.new("RGB", (100, 60))
        for present in (True, False):
            with self.subTest(present=present), tempfile.TemporaryDirectory() as folder:
                tail = page(titles[4:], 221)
                if not present:
                    del tail["texts"][3]
                def wait(_hwnd, _logger, _label, predicate):
                    self.assertFalse(predicate(image)[0])
                    success, info = predicate(image)
                    self.assertTrue(success)
                    return image, info
                with (patch.object(settlement, "recognize_settlement_page", return_value=("daily", tail)),
                      patch.object(settlement, "_locked_list_end", return_value=True),
                      patch.object(settlement, "swipe_ratio_logged") as scroll,
                      patch.object(settlement, "_wait", side_effect=wait)):
                    logger = settlement.RunLogger(Path(folder))
                    if present:
                        _, proof = settlement._show_customers(1, image, top, logger)
                        self.assertEqual(len(proof["customer_scan_post"]), 2)
                        scroll.assert_called_once()
                    else:
                        with self.assertRaisesRegex(RuntimeError, "continuous settlement list unverified"):
                            settlement._show_customers(1, image, top, logger)
                        self.assertEqual(scroll.call_count, 3)

    def test_batch_rechecks_captures_previously_recorded_as_unknown(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            captures = [root / f"capture-{i}.png" for i in (1, 2)]
            for path in captures:
                Image.new("RGB", (100, 60)).save(path)
            resources = ("1,243,933", "0/90", "0/120")
            events = [{"action": "click", "key": key}
                      for key in ("daily_batch_once", "batch_dismiss_reward")]
            for label, state, path in zip(("batch-after", "batch-post-top-source"), ("daily", "unknown"), captures):
                events.append({"action": "wait_recognition", "label": label,
                               "details": {"state": state}, "screenshot": str(path)})
            events.append({"action": "wait_timeout", "screenshot": str(captures[-1])})
            (root / "events.jsonl").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
            record = {"reward": str(root / "reward.png"), "home_balances": [0, 0, 1243933]}
            with patch.object(batch, "recognize_settlement_page",
                              return_value=("daily", {"resources": resources})) as recognize:
                self.assertEqual(batch._original_fee_post(record), list(map(str, captures)))
                self.assertEqual(recognize.call_count, 2)

    def test_complete_current_day_starts_improvement_once(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            args = supervisor.build_parser().parse_args(["--project-root", folder, "--codex-path", "codex.cmd"])
            logger = MagicMock()
            logger.text_path = root / "supervisor.log"
            day = activity.game_day_key()
            with (patch.object(supervisor, "git_status", return_value=(True, "")),
                  patch.object(supervisor, "reference_is_ready", return_value=(True, "")),
                  patch.object(supervisor, "snapshot_run_helpers", return_value=set()),
                  patch.object(supervisor, "cleanup_after_attempt", return_value={"ok": True}),
                  patch.object(supervisor, "run_codex_turn",
                               return_value=supervisor.CodexTurn(True, "test-improvement", 0, "")) as codex):
                for complete in (False, True, True):
                    supervisor.improve_after_success(args=args, logger=logger, summary_path=None,
                                                     report={"game_day": day, "complete": complete},
                                                     project_was_clean=True)
                codex.assert_called_once()
                self.assertEqual(codex.call_args.kwargs["label"], "codex-improvement")
                state = supervisor.read_state_file(root / "state/daily_improvement.json")
                self.assertEqual(state["days"][day]["status"], "turn_completed")

    def test_supervisor_leaves_only_receipt_failures_unrepaired(self):
        for reached_end in (True, False):
            with self.subTest(reached_end=reached_end), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                summary = root / "summary.json"
                summary.write_text(json.dumps({"reached_end": reached_end}))
                args = supervisor.build_parser().parse_args(["--project-root", temporary, "--codex-path", "codex.cmd"])
                report = {"complete": False, "incomplete": ["arena"], "receipt_blocked": ["arena"]}
                with (patch.object(supervisor.time, "time", return_value=0),
                      patch.object(supervisor, "prune_old_logs", return_value=[]),
                      patch.object(supervisor, "git_status", return_value=(True, "")),
                      patch.object(supervisor, "reference_is_ready", return_value=(True, "")),
                      patch.object(supervisor, "run_automation_attempt", return_value=(supervisor.CommandResult(2, [], []), {"ok": True})),
                      patch.object(supervisor, "completion_report", return_value=report),
                      patch.object(supervisor, "latest_summary", return_value=summary),
                      patch.object(supervisor, "run_codex_turn", return_value=supervisor.CodexTurn(False, None, 1, "test")) as repair,
                      patch.object(supervisor, "improve_after_success") as improve,
                      patch("builtins.print")):
                    self.assertEqual(supervisor.supervise(args), 2)
                self.assertEqual(repair.called, not reached_end)
                improve.assert_not_called()
