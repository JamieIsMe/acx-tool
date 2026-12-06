"""Unit and synthetic acceptance tests for the application."""

import json
import queue
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

# Ensure repo root is importable
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _install_input_stubs():
    """Stub Windows-only input/screenshot modules before importing core/modes."""
    if "pydirectinput" not in sys.modules:
        pdi = types.ModuleType("pydirectinput")
        pdi.PAUSE = 0.02
        pdi.FAILSAFE = False
        for fn in ("moveTo", "moveRel", "mouseDown", "mouseUp", "keyDown", "keyUp", "press"):
            setattr(pdi, fn, mock.MagicMock())
        sys.modules["pydirectinput"] = pdi

    if "pyautogui" not in sys.modules:
        pag = types.ModuleType("pyautogui")
        pag.FAILSAFE = False
        pag.size = mock.MagicMock(return_value=(1920, 1080))
        pag.position = mock.MagicMock(return_value=(960, 540))
        pag.screenshot = mock.MagicMock(return_value=mock.MagicMock(size=(1920, 1080)))
        for fn in ("moveTo", "moveRel", "mouseDown", "mouseUp", "keyDown", "keyUp", "press",
                   "locateCenterOnScreen", "locateOnScreen"):
            setattr(pag, fn, mock.MagicMock())
        sys.modules["pyautogui"] = pag


_install_input_stubs()

import core  # noqa: E402
import main  # noqa: E402
from icon import IconMatcher  # noqa: E402
from onboarding import guide_steps, next_attack_icon_path  # noqa: E402
from modes.afk import AFKMode, click_interval_seconds, normalize_click_rate  # noqa: E402
from modes import mob_farm  # noqa: E402
from modes.raid import RaidMode, load_route, route_uses_home  # noqa: E402
from modes.record_route import RecordRouteMode  # noqa: E402
from modes import record_route  # noqa: E402
from monitor import RobloxMonitor, is_target_game, send_discord  # noqa: E402


class FakeCtx:
    """Minimal fake Context driving MobFarmMode playback without real sleeps or screenshots."""

    def __init__(self, config=None, option="test_farm", grab_fn=None, find_fn=None):
        self.config = config if config is not None else {}
        self.option = option
        self.action = "Play"
        self.stopped = False
        self.now = 1000.0
        self.logs = []
        self.nudges = []
        self.sleeps = []
        self._grab_fn = grab_fn or (lambda region: np.zeros((300, 300), dtype=np.uint8))
        self._find_fn = find_fn or (lambda image: None)

    def log(self, msg):
        self.logs.append(msg)

    def sleep(self, seconds, exact=False):
        if self.stopped:
            return False
        self.sleeps.append(float(seconds))
        self.now += max(0.0, float(seconds))
        return True

    def _nudge(self, dx, dy, pause=True):
        self.nudges.append((dx, dy))

    def grab(self, region, colour=False):
        return self._grab_fn(region)

    def find(self, image_name):
        return self._find_fn(image_name)

    def locate_box(self, image_name, region=None):
        point = self._find_fn(image_name)
        if point is None:
            return None
        return point[0], point[1], 1, 1


class TestAtomicFileWrites(unittest.TestCase):
    def test_related_files_are_restored_if_a_replacement_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "route.json"
            second = Path(directory) / "home.json"
            first.write_bytes(b"old route")
            second.write_bytes(b"old home")
            real_replace = core.os.replace
            calls = 0

            def replace_with_failure(source, target):
                nonlocal calls
                calls += 1
                if calls == 4:
                    raise OSError("simulated replace failure")
                return real_replace(source, target)

            with mock.patch("core.os.replace", side_effect=replace_with_failure):
                with self.assertRaisesRegex(OSError, "simulated replace failure"):
                    core.atomic_write_many({first: b"new route", second: b"new home"})

            self.assertEqual(first.read_bytes(), b"old route")
            self.assertEqual(second.read_bytes(), b"old home")
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])
            self.assertEqual(list(Path(directory).glob("*.bak")), [])


class TestHotkeyParsing(unittest.TestCase):
    def test_numeric_extra_key_is_preserved_as_a_key_name(self):
        self.assertEqual(main.App._parse_setting(None, "1"), "1")
        self.assertIsNone(main.App._parse_setting(None, ""))

    def test_single_character_hotkeys_are_not_wrapped_as_key_names(self):
        for key in ("q", "-", "1"):
            self.assertEqual(main._hotkey_spec(key), key)

    def test_special_keys_use_pynput_names_and_invalid_keys_are_rejected(self):
        self.assertEqual(main._hotkey_spec("prior"), "<page_up>")
        self.assertEqual(main._hotkey_spec("f8"), "<f8>")
        with self.assertRaises(ValueError):
            main._hotkey_spec("not_a_real_key")

    def test_hotkeys_are_reconfigured_and_invalid_start_key_falls_back_to_f8(self):
        app = main.App.__new__(main.App)
        app.hotkey_listener = None
        app.events = queue.Queue()
        app.log = mock.Mock()
        listeners = []

        class FakeListener:
            def __init__(self, hotkeys):
                self.hotkeys = hotkeys
                self.stop = mock.Mock()
                self.join = mock.Mock()
                listeners.append(self)

            def start(self):
                pass

        with mock.patch.object(main.keyboard, "GlobalHotKeys", FakeListener):
            app._sync_hotkeys({"stop_hotkey": "q", "raid_pause_hotkey": "1"})
            app._sync_hotkeys({"stop_hotkey": "not_a_real_key", "raid_pause_hotkey": ""})

        self.assertIn("q", listeners[0].hotkeys)
        self.assertIn("1", listeners[0].hotkeys)
        self.assertEqual(listeners[1].hotkeys.keys(), {"<f8>"})
        listeners[0].stop.assert_called_once_with()
        app.log.assert_any_call(
            "Invalid stop hotkey 'not_a_real_key'; using F8: unsupported key 'not_a_real_key'",
            tag="warn",
        )

    def test_closing_app_stops_worker_and_hotkey_listener(self):
        app = main.App.__new__(main.App)
        app.stop = mock.Mock()
        app.worker = mock.Mock()
        app.worker.is_alive.side_effect = [True, False]
        app.hotkey_listener = mock.Mock()
        app._stop_location_pick = mock.Mock()
        app._stop_monitor = mock.Mock()
        app.root = mock.Mock()
        app.root.state.return_value = "normal"
        app.root.geometry.return_value = "600x600"

        with mock.patch("main._current_window_bounds", return_value=None), \
                mock.patch("main.save_window_geometry"):
            app._on_close()

        app.stop.assert_called_once_with()
        app.worker.join.assert_called_once_with(timeout=2)
        app.hotkey_listener.stop.assert_called_once_with()
        app._stop_location_pick.assert_called_once_with()
        app._stop_monitor.assert_called_once_with()
        app.root.destroy.assert_called_once_with()


class TestPauseHotkey(unittest.TestCase):
    def test_hotkey_requests_pause_for_raid_clicker_and_farm_playback_only(self):
        app = main.App.__new__(main.App)
        app.ctx = mock.Mock(stopped=False)
        app.ctx.toggle_pause.return_value = "queued"
        app.worker = object()
        app.raid_mode = types.SimpleNamespace(name="Raid")
        app.record_route_mode = types.SimpleNamespace(name="Record Route")
        app.current = app.raid_mode
        app.raid_action = "play"
        app.events = queue.Queue()

        app._request_pause()

        app.ctx.toggle_pause.assert_called_once_with()
        event, event_ctx, result, mode_name = app.events.get_nowait()
        self.assertEqual(event, "pause")
        self.assertIs(event_ctx, app.ctx)
        self.assertEqual(result, "queued")
        self.assertEqual(mode_name, "Raid")

        app.events = queue.Queue()
        app.raid_action = "record"
        app._request_pause()
        app.ctx.toggle_pause.assert_called_once_with()
        self.assertTrue(app.events.empty())

        for mode_name, action in (("Auto-clicker", ""), ("Mob Farm", "Play")):
            app.current = types.SimpleNamespace(name=mode_name)
            app.ctx.action = action
            app._request_pause()
            event, event_ctx, result, queued_mode = app.events.get_nowait()
            self.assertEqual((event, event_ctx, result, queued_mode),
                             ("pause", app.ctx, "queued", mode_name))
            app.ctx.toggle_pause.reset_mock()

        app.current = types.SimpleNamespace(name="Mob Farm")
        app.ctx.action = "Record"
        app._request_pause()
        self.assertTrue(app.events.empty())

    def test_pause_is_queued_until_safe_point_then_resumed(self):
        ctx = core.Context({}, log_callback=mock.Mock())
        pause_logged = threading.Event()
        messages = []

        def capture_log(message):
            messages.append(message)
            if message.startswith("Raid paused"):
                pause_logged.set()

        ctx.log = capture_log
        self.assertEqual(ctx.toggle_pause(), "queued")
        result = []
        worker = threading.Thread(
            target=lambda: result.append(ctx.pause_at_safe_point("Next Stage")), daemon=True
        )
        worker.start()

        if not pause_logged.wait(2):
            ctx.stop()
            worker.join(1)
            self.fail("pause request did not reach the safe point")
        self.assertEqual(ctx.pause_state, "paused")
        self.assertEqual(ctx.toggle_pause(), "resume")
        worker.join(2)

        self.assertFalse(worker.is_alive())
        self.assertEqual(result, [True])
        self.assertEqual(ctx.pause_state, "idle")
        self.assertIn("Raid resumed before Next Stage.", messages)

    def test_pause_aware_sleep_waits_for_resume_and_preserves_remaining_delay(self):
        ctx = core.Context({}, log_callback=mock.Mock())
        pause_logged = threading.Event()
        worker_started = threading.Event()
        ctx.log = lambda message: pause_logged.set() if message.startswith(
            "Auto-clicker paused"
        ) else None
        result = []

        def wait_with_pause():
            worker_started.set()
            result.append(ctx.pause_aware_sleep(
                1.0, "next click", "Auto-clicker", exact=True
            ))

        worker = threading.Thread(
            target=wait_with_pause,
            daemon=True,
        )
        worker.start()
        self.assertTrue(worker_started.wait(2))
        self.assertEqual(ctx.toggle_pause(), "queued")

        if not pause_logged.wait(2):
            ctx.stop()
            worker.join(1)
            self.fail("pause request did not reach the auto-clicker safe point")
        threading.Event().wait(0.05)
        self.assertTrue(worker.is_alive())
        self.assertEqual(ctx.toggle_pause(), "resume")
        worker.join(2)

        self.assertFalse(worker.is_alive())
        self.assertEqual(result, [True])
        self.assertEqual(ctx.pause_state, "idle")

    def test_pending_pause_can_be_cancelled_before_safe_point(self):
        ctx = core.Context({}, log_callback=mock.Mock())
        ctx.log = mock.Mock()

        self.assertEqual(ctx.toggle_pause(), "queued")
        self.assertEqual(ctx.toggle_pause(), "cancelled")
        self.assertTrue(ctx.pause_at_safe_point("Retry"))
        self.assertEqual(ctx.pause_state, "idle")
        ctx.log.assert_not_called()

    def test_safe_points_prevent_next_stage_and_retry_clicks_after_stop(self):
        raid = RaidMode()
        ctx = types.SimpleNamespace(
            stopped=True,
            pause_at_safe_point=mock.Mock(return_value=False),
            click_until_gone=mock.Mock(return_value=True),
        )

        self.assertFalse(raid.press_next_stage(ctx, {"confirm_image": "confirm"}))
        self.assertFalse(raid._click_retry(ctx, (10, 10), mock.Mock(), "green Retry"))

        self.assertEqual(ctx.pause_at_safe_point.call_args_list, [
            mock.call("Next Stage"), mock.call("Retry"),
        ])
        ctx.click_until_gone.assert_not_called()


class TestRaidStopNotification(unittest.TestCase):
    def test_raid_marks_an_automatic_homing_failure(self):
        raid = RaidMode()
        ctx = types.SimpleNamespace(
            config={"raid": {"images": {}, "maps": {"Map": {"route": "Map"}}}},
            option="Map",
            action="play",
            stopped=False,
            log=mock.Mock(),
            sleep=mock.Mock(return_value=True),
        )
        hud = mock.Mock()
        hud.setup.return_value = False

        with mock.patch("modes.raid.HUD", return_value=hud), \
                mock.patch.object(raid, "raid_over", return_value=False), \
                mock.patch.object(raid, "pick_map", return_value="Map"), \
                mock.patch.object(raid, "wait_for_raid", return_value="RAID"), \
                mock.patch.object(raid, "play_raid", return_value="HOMING_ERROR"):
            raid.run(ctx)

        self.assertEqual(raid.stop_reason, "Homing did not complete safely.")

    def test_notification_only_qualifies_for_automatic_failures(self):
        ctx = types.SimpleNamespace(stopped=False)
        mode = types.SimpleNamespace(stop_reason="Homing failed.")
        self.assertTrue(main.App._should_notify_raid_stop(ctx, mode))

        ctx.stopped = True
        self.assertFalse(main.App._should_notify_raid_stop(ctx, mode))

        ctx.stopped = False
        mode.stop_reason = None
        self.assertFalse(main.App._should_notify_raid_stop(ctx, mode))

    def test_raid_stop_uses_configured_webhook_and_reports_counts(self):
        ctx = types.SimpleNamespace(
            config={
                "monitor": {
                    "discord_webhook": "https://discord.example/webhook",
                    "discord_user_id": "12345",
                }
            },
            log=mock.Mock(),
        )
        mode = types.SimpleNamespace(
            stop_reason="A fight could not be confirmed clear.",
            raids=12,
            failed_raids=6,
        )

        with mock.patch.object(main, "send_discord") as send:
            main.App._send_raid_stop_notification(ctx, mode)

        send.assert_called_once_with(
            "https://discord.example/webhook",
            "12345",
            "Raid mode stopped because A fight could not be confirmed clear.\n"
            "Raids completed: 12; raids failed: 6.",
            username="ACX-Tool",
        )
        ctx.log.assert_called_once_with("Raid stop notification sent to Discord.")

    def test_raid_stop_notification_skips_when_discord_is_not_configured(self):
        ctx = types.SimpleNamespace(config={"monitor": {}}, log=mock.Mock())

        with mock.patch.object(main, "send_discord") as send:
            main.App._send_raid_stop_notification(ctx, types.SimpleNamespace())

        send.assert_not_called()
        ctx.log.assert_called_once_with(
            "Raid stop notification skipped: configure Discord User ID and Webhook in Settings."
        )


class TestRaidStageTransition(unittest.TestCase):
    def test_route_without_home_skips_camera_and_homing(self):
        raid = RaidMode()
        raid.ensure_auto_attack = mock.Mock(return_value=True)
        raid.raid_over = mock.Mock(return_value=False)
        raid.fight_until_results = mock.Mock(return_value="DONE")
        ctx = types.SimpleNamespace(stopped=False, log=mock.Mock())
        settings = {"reuse_first_stage": False, "stages_per_raid": 3, "cards": {}, "fight": {}}

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            route = root / "Marines.json"
            route.write_text(json.dumps({"map": "Marines", "use_home": False, "events": []}), encoding="utf-8")
            with mock.patch("modes.raid.load_route", return_value=[]), \
                    mock.patch("modes.raid.route_path", return_value=route), \
                    mock.patch("modes.raid.Homing") as homing_class:
                result = raid.play_raid(ctx, settings, {}, "Marines", {"route": "Marines"})

        self.assertEqual(result, "DONE")
        homing_class.return_value.prepare_view.assert_not_called()
        homing_class.return_value.load.assert_not_called()
        homing_class.return_value.go_home.assert_not_called()
        ctx.log.assert_any_call("Route has no home: starting recorded moves directly without camera setup.")

    def test_route_use_home_defaults_to_true_for_legacy_routes(self):
        with tempfile.TemporaryDirectory() as directory:
            route = Path(directory) / "Marines.json"
            route.write_text(json.dumps({"map": "Marines", "events": []}), encoding="utf-8")
            with mock.patch("modes.raid.route_path", return_value=route):
                self.assertTrue(route_uses_home("Marines"))

    def test_failed_homing_stops_route_before_playback(self):
        raid = RaidMode()
        raid.ensure_auto_attack = mock.Mock(return_value=True)
        raid.raid_over = mock.Mock(return_value=False)
        raid.fight_until_results = mock.Mock()
        ctx = types.SimpleNamespace(stopped=False, log=mock.Mock())

        with tempfile.TemporaryDirectory() as directory:
            route = Path(directory) / "Marines.json"
            route.write_text(json.dumps({"map": "Marines", "use_home": True, "events": []}), encoding="utf-8")
            with mock.patch("modes.raid.load_route", return_value=[]), \
                    mock.patch("modes.raid.route_path", return_value=route), \
                    mock.patch("modes.raid.Homing") as homing_class:
                homing_class.return_value.prepare_view.return_value = True
                homing_class.return_value.load.return_value = True
                homing_class.return_value.go_home.return_value = False
                result = raid.play_raid(
                    ctx, {"reuse_first_stage": False, "stages_per_raid": 3, "cards": {}},
                    {}, "Marines", {"route": "Marines"},
                )

        self.assertEqual(result, "HOMING_ERROR")
        raid.fight_until_results.assert_not_called()
        homing_class.return_value.go_home.assert_called_once_with()

    def test_recovery_stops_when_raid_stage_is_uncertain(self):
        raid = RaidMode()
        raid.raid_over = mock.Mock(return_value=False)
        raid.settings = mock.Mock(return_value={"cards": {
            "title_image": "title", "confirm_image": "next",
        }})
        raid.hud = mock.Mock()
        raid.hud.setup.return_value = True
        ctx = types.SimpleNamespace(
            locate_box=mock.Mock(return_value=None), find=mock.Mock(return_value=None),
            log=mock.Mock(), sleep=mock.Mock(),
        )

        self.assertEqual(raid.recover(ctx, {}), "STOP")
        ctx.log.assert_called_once()
        ctx.sleep.assert_not_called()

    def test_route_returns_stage_transition_timeout_without_continuing(self):
        raid = RaidMode()
        raid.ensure_auto_attack = mock.Mock(return_value=True)
        raid.raid_results_visible = mock.Mock(return_value=False)
        raid.wait_for_stage = mock.Mock(return_value="TIMEOUT")
        ctx = types.SimpleNamespace(stopped=False, log=mock.Mock())
        settings = {"reuse_first_stage": False, "stages_per_raid": 3, "cards": {}}
        route = Path("Marines.json")

        with mock.patch("modes.raid.load_route", return_value=[("stage", None)]), \
                mock.patch("modes.raid.route_path", return_value=route), \
                mock.patch("modes.raid.route_uses_home", return_value=False):
            result = raid.play_raid(ctx, settings, {}, "Marines", {"route": "Marines"})

        self.assertEqual(result, "TIMEOUT")
        raid.wait_for_stage.assert_called_once_with(ctx, settings, {})

    def test_boss_timeout_uses_the_original_raid_deadline(self):
        raid = RaidMode()
        raid.hud = types.SimpleNamespace(enemies_region=(0, 0, 10, 10))
        raid.raid_started_at = 100.0
        raid.fight = mock.Mock(return_value=None)
        ctx = types.SimpleNamespace(
            stopped=False, locate_box=mock.Mock(return_value=None), find=mock.Mock(return_value=None),
            log=mock.Mock(), sleep=mock.Mock(),
        )
        ctx.sleep.side_effect = lambda *_args, **_kwargs: setattr(ctx, "stopped", True)

        with mock.patch("modes.raid.time.monotonic", return_value=111.0):
            result = raid.fight_until_results(
                ctx, {"raid_timeout_sec": 10, "cards": {"title_image": "title", "confirm_image": "next"},
                      "fight": {}}, {},
            )

        self.assertEqual(result, "TIMEOUT")
        raid.fight.assert_not_called()

    def test_fight_hands_retry_to_end_sequence_on_first_check(self):
        raid = RaidMode()
        raid.hud = mock.Mock()
        raid.hud.enemies_img.return_value = np.zeros((2, 2), dtype=np.uint8)
        raid.ensure_auto_attack = mock.Mock()
        raid.settings = mock.Mock(return_value={
            "auto_attack": {"check_every_sec": 1000},
            "cards": {"title_image": "title", "confirm_image": "next"},
            "images": {"retry": "retry"},
        })
        raid.raid_failed = mock.Mock(return_value=True)
        raid._auto_checked = 0.0
        raid.in_boss_fight = False
        ctx = types.SimpleNamespace(stopped=False, log=mock.Mock())

        with mock.patch("modes.raid.time.time", return_value=100.0):
            result = raid.fight(ctx, {
                "min_seconds": 2, "max_seconds": 60, "stall_seconds": 6,
                "search_step_sec": 0.5, "search_pause_sec": 2, "max_search_steps": 10,
            })

        self.assertEqual(result, "END")
        raid.raid_failed.assert_called_once_with(ctx, {"retry": "retry"})
        ctx.log.assert_any_call("Retry screen detected during raid; handing off to Retry handling.")

    def test_fight_stays_at_stop_until_enemies_die_when_wandering_is_disabled(self):
        raid = RaidMode()
        raid.hud = mock.Mock()
        raid.hud.enemies_img.return_value = np.zeros((2, 2), dtype=np.uint8)
        raid.hud.enemies_zero.side_effect = [False, False, True]
        raid.hud.changed.return_value = False
        raid.ensure_auto_attack = mock.Mock()
        raid.settings = mock.Mock(return_value={
            "auto_attack": {"check_every_sec": 1000},
            "cards": {"title_image": "title", "confirm_image": "next"},
            "images": {},
        })
        raid._auto_checked = 100.0
        raid.in_boss_fight = False
        raid.move_mouse_to_side = mock.Mock()
        raid._search_move_with_retry_checks = mock.Mock()
        raid.walk_back = mock.Mock()
        clock = [0.0]
        sleep = mock.Mock(
            side_effect=lambda seconds, exact=False: clock.__setitem__(0, clock[0] + seconds) or True
        )
        ctx = types.SimpleNamespace(stopped=False, log=mock.Mock(), sleep=sleep)

        with mock.patch("modes.raid.time.time", side_effect=lambda: clock[0]):
            result = raid.fight(ctx, {
                "min_seconds": 0, "max_seconds": 0.2, "stall_seconds": 0.1,
                "search_step_sec": 0.1, "search_pause_sec": 0, "max_search_steps": 1,
                "wander_when_stalled": False,
            })

        self.assertIsNone(result)
        self.assertEqual(sleep.call_count, 2)
        raid._search_move_with_retry_checks.assert_not_called()
        raid.walk_back.assert_not_called()
        raid.move_mouse_to_side.assert_called_once_with(ctx)
        ctx.log.assert_any_call("Enemy counter stalled; staying at the fight stop without wandering.")

    def test_fight_checks_for_retry_during_long_search_movement(self):
        raid = RaidMode()
        raid.hud = mock.Mock()
        raid.hud.enemies_img.return_value = np.zeros((2, 2), dtype=np.uint8)
        raid.hud.enemies_zero.return_value = False
        raid.hud.changed.return_value = False
        raid.ensure_auto_attack = mock.Mock()
        raid.settings = mock.Mock(return_value={
            "auto_attack": {"check_every_sec": 1000},
            "cards": {"title_image": "title", "confirm_image": "next"},
            "images": {"retry": "retry"},
        })
        raid.raid_failed = mock.Mock(side_effect=[False, True])
        raid.raid_results_visible = mock.Mock(return_value=False)
        raid._auto_checked = 0.0
        raid.walk_back = mock.Mock()
        clock = [0.0]
        hold = mock.Mock(
            side_effect=lambda key, seconds: clock.__setitem__(0, clock[0] + seconds)
        )
        ctx = types.SimpleNamespace(
            stopped=False,
            sleep=lambda seconds, exact=False: clock.__setitem__(0, clock[0] + seconds) or True,
            hold=hold,
            log=mock.Mock(),
        )

        with mock.patch("modes.raid.time.time", side_effect=lambda: clock[0]):
            result = raid.fight(ctx, {
                "min_seconds": 0, "max_seconds": 60, "stall_seconds": 0,
                "search_step_sec": 12, "search_pause_sec": 0, "max_search_steps": 1,
            })

        self.assertEqual(result, "END")
        self.assertEqual(raid.raid_failed.call_count, 2)
        self.assertEqual(hold.call_count, 1)
        self.assertEqual(hold.call_args.args[0], "w")
        self.assertAlmostEqual(hold.call_args.args[1], 4.7)
        self.assertAlmostEqual(clock[0], 5.0)
        raid.walk_back.assert_not_called()

    def test_play_raid_resets_duration_timer_at_start(self):
        raid = RaidMode()
        raid.raid_started_at = 1.0
        raid.ensure_auto_attack = mock.Mock(return_value=True)
        raid.fight_until_results = mock.Mock(return_value="DONE")
        ctx = types.SimpleNamespace(stopped=False, log=mock.Mock())
        settings = {"reuse_first_stage": False, "stages_per_raid": 1, "cards": {}}

        with mock.patch("modes.raid.load_route", return_value=[]), \
                mock.patch("modes.raid.Homing") as homing_class, \
                mock.patch("modes.raid.time.monotonic", return_value=100.0):
            homing_class.return_value.prepare_view.return_value = True
            homing_class.return_value.load.return_value = False
            result = raid.play_raid(ctx, settings, {}, "Marines", {"route": "Marines"})

        self.assertEqual(result, "DONE")
        self.assertEqual(raid.raid_started_at, 100.0)

    def test_walk_replays_timed_key_events_without_screen_scans(self):
        raid = RaidMode()
        clock = [100.0]
        sleeps = []
        ctx = types.SimpleNamespace(
            config={"raid": {"dash_min_hold_sec": 0.08}},
            sleep=lambda seconds, exact=False: (
                sleeps.append((seconds, exact)),
                clock.__setitem__(0, clock[0] + seconds),
                True,
            )[-1],
            key_down=mock.Mock(),
            key_up=mock.Mock(),
        )

        with mock.patch("modes.raid.time.time", side_effect=lambda: clock[0]), \
                mock.patch("modes.raid.time.monotonic", side_effect=lambda: clock[0] - 100):
            raid.walk(
                ctx,
                [(0.0, "down", "w"), (0.05, "up", "w"),
                 (0.1, "down", "a"), (0.15, "up", "a")],
            )

        self.assertEqual(len(sleeps), 3)
        for seconds, exact in sleeps:
            self.assertAlmostEqual(seconds, 0.05)
            self.assertTrue(exact)
        self.assertEqual(ctx.key_down.call_args_list, [mock.call("w"), mock.call("a")])
        self.assertEqual(ctx.key_up.call_args_list, [mock.call("w"), mock.call("a")])

    def test_waits_for_retry_screen_after_fight_stalls(self):
        raid = RaidMode()
        ctx = types.SimpleNamespace(
            stopped=False,
            sleep=lambda seconds, exact=False: clock.__setitem__(0, clock[0] + seconds) or True,
            log=mock.Mock(),
        )
        clock = [0.0]
        raid.raid_over = mock.Mock(side_effect=[False, False, True])

        with mock.patch("modes.raid.time.monotonic", side_effect=lambda: clock[0]):
            found = raid.wait_for_raid_end(
                ctx, {"end": {"max_seconds": 5}}, {"retry": "retry"}
            )

        self.assertTrue(found)
        self.assertEqual(raid.raid_over.call_count, 3)

    def test_only_completed_raid_durations_contribute_to_average(self):
        raid = RaidMode()
        raid.raid_started_at = 10.0
        raid.completed_raid_seconds = 30.0
        raid.completed_raid_count = 1
        ctx = types.SimpleNamespace(log=mock.Mock())

        with mock.patch("modes.raid.time.monotonic", return_value=70.0):
            raid._finish_raid_timer(ctx, completed=True)

        self.assertEqual(raid.completed_raid_seconds, 90.0)
        self.assertEqual(raid.completed_raid_count, 2)
        ctx.log.assert_any_call("Raid completed in 1:00")
        ctx.log.assert_any_call("Average completed raid time: 0:45")

        raid.raid_started_at = 80.0
        with mock.patch("modes.raid.time.monotonic", return_value=200.0):
            raid._finish_raid_timer(ctx, completed=False)

        self.assertEqual(raid.completed_raid_seconds, 90.0)
        self.assertEqual(raid.completed_raid_count, 2)
        ctx.log.assert_any_call(
            "Raid attempt ended in 2:00; excluded from the completed average."
        )
        self.assertEqual(
            [call.args[0] for call in ctx.log.call_args_list
             if call.args[0].startswith("Average completed raid time:")],
            ["Average completed raid time: 0:45"],
        )

    def test_completed_raid_waits_until_shared_minimum_before_retry(self):
        raid = RaidMode()
        raid.raids = 0
        raid.failed_raids = 0
        raid.boss_dead = True
        raid.raid_started_at = 0.0
        raid.hud = mock.Mock()
        raid._green_retry = mock.Mock(side_effect=[None, (10, 10)])
        raid._yellow_retry = mock.Mock(return_value=(20, 20))
        raid._click_until = mock.Mock(return_value=True)
        ctx = types.SimpleNamespace(
            stopped=False, find=mock.Mock(return_value=None), log=mock.Mock(),
            sleep=mock.Mock(return_value=True),
        )

        with mock.patch("modes.raid.time.monotonic", return_value=190.0):
            result = raid.end_sequence(
                ctx, {"min_raid_duration_sec": 240, "end": {"max_seconds": 10}}, {}
            )

        self.assertEqual(result, "WAIT")
        ctx.sleep.assert_called_once_with(50.0, exact=True)
        self.assertEqual(raid.raids, 1)
        ctx.log.assert_any_call("Raid completed in 3:10")

    def test_completed_raid_at_or_over_minimum_does_not_wait(self):
        raid = RaidMode()
        raid.raids = 0
        raid.failed_raids = 0
        raid.boss_dead = True
        raid.raid_started_at = 0.0
        raid.hud = mock.Mock()
        raid._green_retry = mock.Mock(side_effect=[None, (10, 10)])
        raid._yellow_retry = mock.Mock(return_value=(20, 20))
        raid._click_until = mock.Mock(return_value=True)
        ctx = types.SimpleNamespace(
            stopped=False, find=mock.Mock(return_value=None), log=mock.Mock(),
            sleep=mock.Mock(return_value=True),
        )

        with mock.patch("modes.raid.time.monotonic", return_value=240.0):
            result = raid.end_sequence(
                ctx, {"min_raid_duration_sec": 240, "end": {"max_seconds": 10}}, {}
            )

        self.assertEqual(result, "WAIT")
        ctx.sleep.assert_not_called()
        self.assertEqual(raid.raids, 1)

    def test_failed_raid_does_not_wait_for_minimum_duration(self):
        raid = RaidMode()
        raid.raids = 0
        raid.failed_raids = 0
        raid.boss_dead = False
        raid.raid_started_at = 0.0
        raid.hud = mock.Mock()
        raid._green_retry = mock.Mock(side_effect=[None, (10, 10)])
        raid._yellow_retry = mock.Mock(return_value=(20, 20))
        raid._click_until = mock.Mock(return_value=True)
        ctx = types.SimpleNamespace(
            stopped=False, find=mock.Mock(return_value=None), log=mock.Mock(),
            sleep=mock.Mock(return_value=True),
        )

        with mock.patch("modes.raid.time.monotonic", return_value=190.0):
            result = raid.end_sequence(
                ctx, {"min_raid_duration_sec": 240, "end": {"max_seconds": 10}}, {}
            )

        self.assertEqual(result, "WAIT")
        ctx.sleep.assert_not_called()
        self.assertEqual(raid.failed_raids, 1)

    def test_stopping_during_minimum_wait_prevents_retry_click(self):
        raid = RaidMode()
        raid.raids = 0
        raid.failed_raids = 0
        raid.boss_dead = True
        raid.raid_started_at = 0.0
        raid.hud = mock.Mock()
        raid._green_retry = mock.Mock(return_value=None)
        raid._yellow_retry = mock.Mock(return_value=(20, 20))
        raid._click_until = mock.Mock(return_value=True)
        ctx = types.SimpleNamespace(
            stopped=False, find=mock.Mock(return_value=None), log=mock.Mock(),
        )

        def stop_during_wait(seconds, exact=False):
            ctx.stopped = True
            return False

        ctx.sleep = mock.Mock(side_effect=stop_during_wait)
        with mock.patch("modes.raid.time.monotonic", return_value=190.0):
            result = raid.end_sequence(
                ctx, {"min_raid_duration_sec": 240, "end": {"max_seconds": 10}}, {}
            )

        self.assertEqual(result, "RECOVER")
        ctx.sleep.assert_called_once_with(50.0, exact=True)
        raid._click_until.assert_not_called()
        self.assertEqual(raid.raids, 0)

    def test_room_counter_check_skips_floor_one_and_boss(self):
        raid = RaidMode()
        raid.ensure_auto_attack = mock.Mock(return_value=True)
        raid.raid_over = mock.Mock(return_value=False)
        raid.raid_failed = mock.Mock(return_value=False)
        raid.hud = mock.Mock()
        raid.hud.room_img.side_effect = [
            np.zeros((2, 2), dtype=np.uint8),
            np.ones((2, 2), dtype=np.uint8),
            np.zeros((2, 2), dtype=np.uint8),
            np.zeros((2, 2), dtype=np.uint8),
            np.zeros((2, 2), dtype=np.uint8),
            np.ones((2, 2), dtype=np.uint8),
        ]
        raid.wait_for_stage = mock.Mock(return_value="OK")
        raid.walk = mock.Mock()
        raid.fight = mock.Mock(return_value=None)
        raid.pick_card = mock.Mock(return_value=False)
        raid.fight_until_results = mock.Mock(return_value="DONE")
        ctx = types.SimpleNamespace(
            stopped=False, log=mock.Mock(), locate_box=mock.Mock(return_value=None),
            find=mock.Mock(return_value=None),
        )
        segments = [
            ("walk", [(0, "down", "w")]), ("fight", None),
            ("walk", [(0, "down", "w")]), ("fight", None),
            ("walk", [(0, "down", "w")]), ("fight", None),
            ("walk", [(0, "down", "w")]), ("fight", None),
            ("stage", None),
            ("walk", [(0, "down", "w")]), ("fight", None),
        ]
        settings = {
            "reuse_first_stage": False, "stages_per_raid": 1,
            "cards": {"title_image": "title", "confirm_image": "next"}, "fight": {},
        }

        with mock.patch("modes.raid.load_route", return_value=segments), \
                mock.patch("modes.raid.Homing") as homing_class:
            homing_class.return_value.prepare_view.return_value = True
            homing_class.return_value.load.return_value = True
            result = raid.play_raid(ctx, settings, {}, "Marines", {"route": "Marines"})

        self.assertEqual(result, "DONE")
        self.assertEqual(
            ctx.log.call_args_list.count(
                mock.call("Note: room counter image remained unchanged during this walk")
            ),
            1,
        )
        self.assertEqual(raid.hud.room_img.call_count, 6)
        raid.hud.changed.assert_not_called()

    def test_stage_final_floor_and_boss_fights_skip_return_walk(self):
        raid = RaidMode()
        raid.ensure_auto_attack = mock.Mock(return_value=True)
        raid.raid_over = mock.Mock(return_value=False)
        raid.wait_for_stage = mock.Mock(return_value="OK")
        raid.fight = mock.Mock(return_value=None)
        raid.pick_card = mock.Mock(return_value=False)
        raid.fight_until_results = mock.Mock(return_value="DONE")
        ctx = types.SimpleNamespace(stopped=False, log=mock.Mock())
        settings = {
            "reuse_first_stage": False, "stages_per_raid": 1,
            "cards": {}, "fight": {},
        }
        segments = [("fight", None), ("stage", None), ("fight", None)]

        with mock.patch("modes.raid.load_route", return_value=segments), \
                mock.patch("modes.raid.Homing") as homing_class:
            homing_class.return_value.prepare_view.return_value = True
            homing_class.return_value.load.return_value = True
            result = raid.play_raid(ctx, settings, {}, "Marines", {"route": "Marines"})

        self.assertEqual(result, "DONE")
        self.assertEqual(raid.fight.call_args_list, [
            mock.call(ctx, {}, return_home=False),
            mock.call(ctx, {}, return_home=False),
        ])

    def test_terminal_boss_route_fight_completes_the_raid(self):
        raid = RaidMode()
        raid.ensure_auto_attack = mock.Mock(return_value=True)
        raid.raid_over = mock.Mock(return_value=False)
        raid.wait_for_stage = mock.Mock(return_value="OK")
        raid.fight_until_results = mock.Mock(return_value="UNEXPECTED")
        raid.pick_card = mock.Mock(return_value=False)

        def defeat_boss(*args, **kwargs):
            self.assertTrue(raid.in_boss_fight)
            raid.boss_dead = True
            return "END"

        raid.fight = mock.Mock(side_effect=defeat_boss)
        ctx = types.SimpleNamespace(stopped=False, log=mock.Mock())
        settings = {
            "reuse_first_stage": False, "stages_per_raid": 1,
            "cards": {}, "fight": {},
        }

        with mock.patch("modes.raid.load_route", return_value=[
            ("stage", None), ("fight", None),
        ]), mock.patch("modes.raid.Homing") as homing_class:
            homing_class.return_value.prepare_view.return_value = True
            homing_class.return_value.load.return_value = True
            result = raid.play_raid(ctx, settings, {}, "Marines", {"route": "Marines"})

        self.assertEqual(result, "END")
        self.assertTrue(raid.route_completed)
        self.assertTrue(raid.boss_room_reached)
        raid.fight_until_results.assert_not_called()

    def test_recorded_stage_final_floor_skips_return_walk(self):
        raid = RaidMode()
        raid.raid_over = mock.Mock(return_value=False)
        raid.fight = mock.Mock(return_value=None)
        raid.wait_for_stage = mock.Mock(return_value="OK")
        ctx = types.SimpleNamespace(stopped=False)

        result = raid.play_recorded_stage(
            ctx, {"fight": {}, "cards": {}}, {}, [[0.0, "fight"]]
        )

        self.assertEqual(result, "OK")
        raid.fight.assert_called_once()
        self.assertFalse(raid.fight.call_args.kwargs["return_home"])

    def test_fight_periodically_hands_results_screen_to_end_sequence(self):
        raid = RaidMode()
        raid.hud = mock.Mock()
        raid.hud.enemies_img.return_value = np.zeros((2, 2), dtype=np.uint8)
        raid.hud.enemies_zero.return_value = False
        raid.hud.changed.return_value = False
        raid.ensure_auto_attack = mock.Mock()
        settings = {
            "auto_attack": {"check_every_sec": 1000},
            "cards": {"title_image": "title", "confirm_image": "confirm"},
            "images": {"retry": "retry"},
        }
        raid.settings = mock.Mock(return_value=settings)
        raid.raid_results_visible = mock.Mock(return_value=True)
        raid.raid_failed = mock.Mock(return_value=False)
        raid._auto_checked = 0.0
        raid.in_boss_stage = False
        clock = [0.0]
        ctx = types.SimpleNamespace(
            stopped=False,
            sleep=lambda seconds, exact=False: clock.__setitem__(0, clock[0] + seconds) or True,
            log=mock.Mock(),
        )

        with mock.patch("modes.raid.time.time", side_effect=lambda: clock[0]):
            result = raid.fight(ctx, {
                "min_seconds": 20, "max_seconds": 60, "stall_seconds": 100,
                "search_step_sec": 0.5, "search_pause_sec": 0, "max_search_steps": 1,
            })

        self.assertEqual(result, "END")
        raid.raid_results_visible.assert_called_once_with(ctx, settings["images"])
        ctx.log.assert_any_call(
            "Raid end screen detected during fight; handing off to Results/Retry handling."
        )

    def test_fight_hands_off_results_screen_found_after_search_exhaustion(self):
        raid = RaidMode()
        raid.hud = mock.Mock()
        raid.hud.enemies_img.return_value = np.zeros((2, 2), dtype=np.uint8)
        raid.hud.enemies_zero.return_value = False
        raid.hud.changed.return_value = False
        raid.ensure_auto_attack = mock.Mock()
        settings = {
            "auto_attack": {"check_every_sec": 1000},
            "cards": {"title_image": "title", "confirm_image": "confirm"},
            "images": {
                "results_button": "results", "items_obtained": "items",
                "retry": "retry", "retry_confirm": "retry_confirm", "retry_title": "retry_title",
            },
        }
        raid.settings = mock.Mock(return_value=settings)
        raid.raid_results_visible = mock.Mock(return_value=True)
        raid.raid_failed = mock.Mock(return_value=False)
        raid._auto_checked = 0.0
        clock = [0.0]
        ctx = types.SimpleNamespace(
            stopped=False,
            find=mock.Mock(return_value=None),
            sleep=lambda seconds, exact=False: clock.__setitem__(0, clock[0] + seconds) or True,
            hold=lambda key, seconds: clock.__setitem__(0, clock[0] + seconds),
            log=mock.Mock(),
        )

        with mock.patch("modes.raid.time.time", side_effect=lambda: clock[0]):
            result = raid.fight(ctx, {
                "max_seconds": 60, "min_seconds": 0, "stall_seconds": 0,
                "search_step_sec": 0.1, "search_pause_sec": 0, "max_search_steps": 1,
            })

        self.assertEqual(result, "END")
        raid.raid_results_visible.assert_called_once_with(ctx, settings["images"])
        ctx.log.assert_any_call(
            "Raid end screen detected during fight; handing off to Results/Retry handling."
        )

    def test_boss_results_screen_hands_off_without_assuming_boss_defeat(self):
        raid = RaidMode()
        raid.hud = mock.Mock()
        raid.hud.enemies_img.return_value = np.zeros((2, 2), dtype=np.uint8)
        raid.hud.enemies_zero.return_value = False
        raid.hud.changed.return_value = False
        raid.ensure_auto_attack = mock.Mock()
        settings = {
            "auto_attack": {"check_every_sec": 1000},
            "cards": {"title_image": "title", "confirm_image": "confirm"},
            "images": {
                "results_button": "results", "items_obtained": "items",
                "retry": "retry", "retry_confirm": "retry_confirm", "retry_title": "retry_title",
            },
        }
        raid.settings = mock.Mock(return_value=settings)
        raid.raid_results_visible = mock.Mock(return_value=True)
        raid.raid_failed = mock.Mock(return_value=False)
        raid._auto_checked = 0.0
        raid.in_boss_fight = True
        raid.boss_seen = False
        raid.boss_dead = False
        clock = [0.0]
        ctx = types.SimpleNamespace(
            stopped=False,
            find=mock.Mock(return_value=None),
            sleep=lambda seconds, exact=False: clock.__setitem__(0, clock[0] + seconds) or True,
            log=mock.Mock(),
        )

        with mock.patch("modes.raid.time.time", side_effect=lambda: clock[0]):
            result = raid.fight(ctx, {
                "min_seconds": 0.1, "max_seconds": 60, "stall_seconds": 100,
                "search_step_sec": 0.5, "search_pause_sec": 0, "max_search_steps": 1,
            }, return_home=False)

        self.assertEqual(result, "END")
        self.assertFalse(raid.boss_dead)
        raid.raid_results_visible.assert_called_once_with(ctx, settings["images"])

    def test_boss_results_screen_with_zero_counter_confirms_boss_defeat(self):
        raid = RaidMode()
        raid.hud = mock.Mock()
        raid.hud.enemies_img.return_value = np.zeros((2, 2), dtype=np.uint8)
        raid.hud.enemies_zero.side_effect = lambda _img: clock[0] >= 5.0
        raid.hud.changed.return_value = False
        raid.ensure_auto_attack = mock.Mock()
        settings = {
            "auto_attack": {"check_every_sec": 1000},
            "cards": {"title_image": "title", "confirm_image": "confirm"},
            "images": {
                "results_button": "results", "items_obtained": "items",
                "retry": "retry", "retry_confirm": "retry_confirm", "retry_title": "retry_title",
            },
        }
        raid.settings = mock.Mock(return_value=settings)
        raid.raid_results_visible = mock.Mock(side_effect=[False, True])
        raid.raid_failed = mock.Mock(return_value=False)
        raid._auto_checked = 0.0
        raid.in_boss_fight = True
        raid.boss_seen = False
        raid.boss_dead = False
        clock = [0.0]
        ctx = types.SimpleNamespace(
            stopped=False,
            find=mock.Mock(return_value=None),
            sleep=lambda seconds, exact=False: clock.__setitem__(0, clock[0] + seconds) or True,
            log=mock.Mock(),
        )

        with mock.patch("modes.raid.time.time", side_effect=lambda: clock[0]):
            result = raid.fight(ctx, {
                "min_seconds": 0.1, "max_seconds": 60, "stall_seconds": 100,
                "search_step_sec": 0.5, "search_pause_sec": 0, "max_search_steps": 1,
                "boss_spawn_wait_sec": 20,
            }, return_home=False)

        self.assertEqual(result, "END")
        self.assertTrue(raid.boss_dead)

    def test_retry_screen_detection_falls_back_to_grayscale_templates(self):
        raid = RaidMode()
        raid._yellow_retry = mock.Mock(return_value=None)
        raid._green_retry = mock.Mock(return_value=None)
        ctx = types.SimpleNamespace(
            locate_multiscale=mock.Mock(return_value=(0.9, (10, 10, 20, 10)))
        )
        images = {
            "retry": "retry.png",
            "retry_confirm": "retry_confirm.png",
            "retry_title": "retry_title.png",
        }

        self.assertTrue(raid.raid_failed(ctx, images))
        ctx.locate_multiscale.assert_called_once_with([
            "retry_title.png", "retry.png", "retry_confirm.png",
        ])

    def test_fight_does_not_walk_back_after_detecting_raid_end(self):
        raid = RaidMode()
        raid.hud = mock.Mock()
        raid.hud.enemies_img.return_value = np.zeros((2, 2), dtype=np.uint8)
        raid.hud.enemies_zero.return_value = False
        raid.hud.changed.return_value = False
        raid.ensure_auto_attack = mock.Mock()
        raid.settings = mock.Mock(return_value={
            "auto_attack": {"check_every_sec": 1000},
            "cards": {"title_image": "title", "confirm_image": "confirm"},
            "images": {"retry": "retry"},
        })
        raid.raid_results_visible = mock.Mock(return_value=True)
        raid.raid_failed = mock.Mock(return_value=False)
        raid._auto_checked = 0.0
        raid.in_boss_stage = False
        raid.walk_back = mock.Mock()
        clock = [0.0]
        ctx = types.SimpleNamespace(
            stopped=False,
            sleep=lambda seconds, exact=False: clock.__setitem__(0, clock[0] + seconds) or True,
            hold=lambda key, seconds: clock.__setitem__(0, clock[0] + seconds),
            log=mock.Mock(),
        )

        with mock.patch("modes.raid.time.time", side_effect=lambda: clock[0]):
            result = raid.fight(ctx, {
                "min_seconds": 100, "max_seconds": 60, "stall_seconds": 0.1,
                "search_step_sec": 5, "search_pause_sec": 0, "max_search_steps": 1,
            })

        self.assertEqual(result, "END")
        raid.walk_back.assert_not_called()

    def test_boss_counter_death_is_checked_before_results_screen(self):
        raid = RaidMode()
        active = np.ones((2, 2), dtype=np.uint8)
        zero = np.zeros((2, 2), dtype=np.uint8)
        raid.hud = mock.Mock()
        raid.hud.enemies_img.side_effect = [active, active, zero]
        raid.hud.enemies_zero.side_effect = [False, True]
        raid.hud.changed.return_value = False
        raid.ensure_auto_attack = mock.Mock()
        raid.settings = mock.Mock(return_value={
            "auto_attack": {"check_every_sec": 1000},
            "cards": {"title_image": "title", "confirm_image": "confirm"},
            "images": {"retry": "retry"},
        })
        raid.raid_over = mock.Mock(return_value=True)
        raid.raid_failed = mock.Mock(return_value=False)
        raid._auto_checked = 0.0
        raid.in_boss_fight = True
        raid.boss_seen = False
        raid.boss_dead = False
        clock = [0.0]
        ctx = types.SimpleNamespace(
            stopped=False,
            find=mock.Mock(return_value=None),
            sleep=lambda seconds, exact=False: clock.__setitem__(0, clock[0] + seconds) or True,
            log=mock.Mock(),
        )
        results_screen_visible = mock.Mock(return_value=True)

        with mock.patch("modes.raid.time.time", side_effect=lambda: clock[0]):
            result = raid.fight(ctx, {
                "min_seconds": 0.1, "max_seconds": 60, "stall_seconds": 100,
                "search_step_sec": 0.5, "search_pause_sec": 0, "max_search_steps": 1,
            }, return_home=False, end_check=results_screen_visible)

        self.assertEqual(result, "END")
        self.assertTrue(raid.boss_dead)
        results_screen_visible.assert_not_called()
        raid.raid_over.assert_not_called()

    def test_boss_results_screen_with_zero_counter_confirms_win_before_minimum_fight_time(self):
        raid = RaidMode()
        zero = np.zeros((2, 2), dtype=np.uint8)
        raid.hud = mock.Mock()
        raid.hud.enemies_img.return_value = zero
        raid.hud.enemies_zero.return_value = True
        raid.hud.changed.return_value = False
        raid.ensure_auto_attack = mock.Mock()
        raid.settings = mock.Mock(return_value={
            "auto_attack": {"check_every_sec": 1000},
            "cards": {"title_image": "title", "confirm_image": "confirm"},
            "images": {"results_button": "results"},
        })
        raid.raid_results_visible = mock.Mock(return_value=True)
        raid.raid_failed = mock.Mock(return_value=False)
        raid._auto_checked = 0.0
        raid.in_boss_fight = True
        raid.boss_seen = True
        raid.boss_dead = False
        clock = [0.0]
        ctx = types.SimpleNamespace(
            stopped=False,
            find=mock.Mock(return_value=None),
            sleep=lambda seconds, exact=False: clock.__setitem__(0, clock[0] + seconds) or True,
            log=mock.Mock(),
        )

        with mock.patch("modes.raid.time.time", side_effect=lambda: clock[0]):
            result = raid.fight(ctx, {
                "min_seconds": 30, "max_seconds": 60, "stall_seconds": 100,
                "search_step_sec": 0.5, "search_pause_sec": 0, "max_search_steps": 1,
            }, return_home=False)

        self.assertEqual(result, "END")
        self.assertTrue(raid.boss_dead)
        raid.raid_results_visible.assert_called_once()
        ctx.log.assert_any_call("Enemies counter is 0 with Raid end screen: boss defeated (0s)")

    def test_terminal_boss_fight_accepts_zero_counter_after_spawn_wait(self):
        raid = RaidMode()
        zero = np.zeros((2, 2), dtype=np.uint8)
        raid.hud = mock.Mock()
        raid.hud.enemies_img.return_value = zero
        raid.hud.enemies_zero.return_value = True
        raid.hud.changed.return_value = False
        raid.ensure_auto_attack = mock.Mock()
        raid.settings = mock.Mock(return_value={
            "auto_attack": {"check_every_sec": 1000},
            "cards": {"title_image": "title", "confirm_image": "confirm"},
            "images": {"retry": "retry"},
        })
        raid.raid_failed = mock.Mock(return_value=False)
        raid._auto_checked = 0.0
        raid.in_boss_fight = True
        raid.boss_seen = False
        raid.boss_dead = False
        clock = [0.0]
        ctx = types.SimpleNamespace(
            stopped=False,
            find=mock.Mock(return_value=None),
            sleep=lambda seconds, exact=False: clock.__setitem__(0, clock[0] + seconds) or True,
            log=mock.Mock(),
        )

        with mock.patch("modes.raid.time.time", side_effect=lambda: clock[0]):
            result = raid.fight(ctx, {
                "min_seconds": 0.1, "max_seconds": 60, "stall_seconds": 100,
                "search_step_sec": 0.5, "search_pause_sec": 0, "max_search_steps": 1,
                "boss_spawn_wait_sec": 0.1,
            }, return_home=False)

        self.assertEqual(result, "END")
        self.assertTrue(raid.boss_dead)
        ctx.log.assert_any_call("Boss counter stayed at 0 past spawn wait (0s)")

    def test_retry_screen_prevents_zero_counter_spawn_wait_fallback(self):
        raid = RaidMode()
        raid.hud = mock.Mock()
        raid.hud.enemies_img.return_value = np.zeros((2, 2), dtype=np.uint8)
        raid.hud.enemies_zero.return_value = True
        raid.hud.changed.return_value = False
        raid.ensure_auto_attack = mock.Mock()
        raid.settings = mock.Mock(return_value={
            "auto_attack": {"check_every_sec": 1000},
            "cards": {"title_image": "title", "confirm_image": "confirm"},
            "images": {"retry": "retry"},
        })
        raid.raid_failed = mock.Mock(return_value=True)
        raid._auto_checked = 0.0
        raid.in_boss_fight = True
        raid.boss_seen = False
        raid.boss_dead = False
        clock = [0.0]
        ctx = types.SimpleNamespace(
            stopped=False,
            find=mock.Mock(return_value=None),
            sleep=lambda seconds, exact=False: clock.__setitem__(0, clock[0] + seconds) or True,
            log=mock.Mock(),
        )

        with mock.patch("modes.raid.time.time", side_effect=lambda: clock[0]):
            result = raid.fight(ctx, {
                "min_seconds": 0.1, "max_seconds": 60, "stall_seconds": 100,
                "search_step_sec": 0.5, "search_pause_sec": 0, "max_search_steps": 1,
                "boss_spawn_wait_sec": 10,
            }, return_home=False)

        self.assertEqual(result, "END")
        self.assertFalse(raid.boss_dead)
        raid.raid_failed.assert_called_once()

    def test_retry_counts_as_failed_without_boss_confirmation_even_if_results_matches(self):
        raid = RaidMode()
        raid.raids = 0
        raid.failed_raids = 0
        raid.boss_room_reached = True
        raid.route_completed = False
        raid.boss_dead = False
        raid.hud = mock.Mock()
        raid._green_retry = mock.Mock(side_effect=[(10, 10), None])
        raid._yellow_retry = mock.Mock(return_value=None)
        raid._click_until = mock.Mock(return_value=True)
        ctx = types.SimpleNamespace(
            stopped=False,
            find=mock.Mock(return_value=(10, 10)),
            log=mock.Mock(),
        )

        result = raid.end_sequence(
            ctx, {"end": {"max_seconds": 10}},
            {"results_button": "results", "items_obtained": "rewards"},
        )

        self.assertEqual(result, "WAIT")
        self.assertEqual(raid.raids, 0)
        self.assertEqual(raid.failed_raids, 1)
        ctx.log.assert_any_call(
            "Confirmed Retry after failed raid. Raids completed: 0; raids failed: 1"
        )

    def test_end_sequence_clicks_grayscale_retry_confirmation(self):
        raid = RaidMode()
        raid.raids = 0
        raid.failed_raids = 0
        raid.boss_room_reached = True
        raid.route_completed = False
        raid.boss_dead = False
        raid.hud = mock.Mock()
        raid._green_retry = mock.Mock(return_value=None)
        raid._yellow_retry = mock.Mock(return_value=None)
        raid._click_until = mock.Mock(return_value=True)
        ctx = types.SimpleNamespace(
            stopped=False,
            locate_multiscale=mock.Mock(return_value=(0.9, (20, 30, 40, 20))),
            find=mock.Mock(return_value=None),
            log=mock.Mock(),
        )
        images = {
            "retry": "retry.png",
            "retry_confirm": "retry_confirm.png",
            "retry_title": "retry_title.png",
            "results_button": "results.png",
            "items_obtained": "rewards.png",
        }

        result = raid.end_sequence(ctx, {"end": {"max_seconds": 10}}, images)

        self.assertEqual(result, "WAIT")
        self.assertEqual(raid.failed_raids, 1)
        raid._click_until.assert_called_once_with(
            ctx, (40, 40), mock.ANY, "green Retry"
        )

    def test_end_sequence_falls_back_to_grayscale_for_yellow_retry(self):
        raid = RaidMode()
        raid.raids = 0
        raid.failed_raids = 0
        raid.boss_room_reached = True
        raid.route_completed = False
        raid.boss_dead = False
        raid.hud = mock.Mock()
        raid._green_retry = mock.Mock(return_value=None)
        raid._yellow_retry = mock.Mock(return_value=None)
        raid._click_until = mock.Mock(return_value=True)
        box = (20, 30, 40, 20)
        ctx = types.SimpleNamespace(
            stopped=False,
            locate_multiscale=mock.Mock(side_effect=[
                (0.0, None), (0.9, box), (0.9, box), (0.9, box),
            ]),
            find=mock.Mock(return_value=None),
            log=mock.Mock(),
        )
        images = {
            "retry": "retry.png",
            "retry_confirm": "retry_confirm.png",
            "retry_title": "retry_title.png",
            "results_button": "results.png",
            "items_obtained": "rewards.png",
        }

        result = raid.end_sequence(ctx, {"end": {"max_seconds": 10}}, images)

        self.assertEqual(result, "WAIT")
        self.assertEqual(raid.failed_raids, 1)
        self.assertEqual(
            [call.args[3] for call in raid._click_until.call_args_list],
            ["yellow Retry", "green Retry"],
        )

    def test_retry_counts_as_completed_after_route_and_boss_are_confirmed(self):
        raid = RaidMode()
        raid.raids = 0
        raid.failed_raids = 0
        raid.boss_room_reached = True
        raid.route_completed = True
        raid.boss_dead = True
        raid.hud = mock.Mock()
        raid._green_retry = mock.Mock(side_effect=[(10, 10), None])
        raid._yellow_retry = mock.Mock(return_value=None)
        raid._click_until = mock.Mock(return_value=True)
        ctx = types.SimpleNamespace(
            stopped=False,
            find=mock.Mock(side_effect=lambda image: (10, 10) if image == "results" else None),
            log=mock.Mock(),
        )

        result = raid.end_sequence(
            ctx, {"end": {"max_seconds": 10}},
            {"results_button": "results", "items_obtained": "rewards"},
        )

        self.assertEqual(result, "WAIT")
        self.assertEqual(raid.raids, 1)
        self.assertEqual(raid.failed_raids, 0)
        ctx.log.assert_any_call(
            "Confirmed Retry after completed raid. Raids completed: 1; raids failed: 0"
        )

    def test_confirmed_boss_death_counts_as_completed_without_route_flag(self):
        raid = RaidMode()
        raid.raids = 0
        raid.failed_raids = 0
        raid.boss_room_reached = True
        raid.route_completed = False
        raid.boss_dead = True
        raid.hud = mock.Mock()
        raid._green_retry = mock.Mock(side_effect=[(10, 10), None])
        raid._yellow_retry = mock.Mock(return_value=None)
        raid._click_until = mock.Mock(return_value=True)
        ctx = types.SimpleNamespace(stopped=False, find=mock.Mock(return_value=None), log=mock.Mock())

        result = raid.end_sequence(
            ctx, {"end": {"max_seconds": 10}},
            {"results_button": "results", "items_obtained": "rewards"},
        )

        self.assertEqual(result, "WAIT")
        self.assertEqual(raid.raids, 1)
        self.assertEqual(raid.failed_raids, 0)

    def test_stage_load_does_not_require_room_counter_change(self):
        mode = RaidMode.__new__(RaidMode)
        mode.card_picked = True
        mode.old_stage_room = np.zeros((2, 2), dtype=np.uint8)
        mode.hud = mock.Mock()
        mode.hud.setup.return_value = True
        mode.hud.room_img.return_value = mode.old_stage_room
        mode.hud.changed.return_value = False
        mode.raid_over = mock.Mock(return_value=False)
        mode.ensure_auto_attack = mock.Mock()
        ctx = types.SimpleNamespace(
            stopped=False,
            locate_box=mock.Mock(return_value=None),
            find=mock.Mock(return_value=None),
            sleep=mock.Mock(),
            log=mock.Mock(),
        )
        clock = [0.0]

        def now():
            value = clock[0]
            clock[0] += 0.1
            return value

        with mock.patch("modes.raid.time.time", side_effect=now):
            result = mode.wait_for_stage(
                ctx, {"cards": {"title_image": "card_title", "confirm_image": "confirm"},
                      "stage_timeout_sec": 0.5}, None
            )

        self.assertEqual(result, "OK")
        self.assertFalse(mode.card_picked)
        mode.hud.room_img.assert_not_called()
        mode.hud.changed.assert_not_called()
        mode.ensure_auto_attack.assert_not_called()

    def test_recorded_stage_replays_inputs_then_advances(self):
        raid = RaidMode()
        raid.raid_over = mock.Mock(return_value=False)
        raid.walk = mock.Mock()
        raid.raid_failed = mock.Mock(return_value=False)
        raid.fight = mock.Mock()
        raid.fight.return_value = None
        raid.pick_card = mock.Mock(return_value=False)
        raid.wait_for_stage = mock.Mock(return_value="OK")
        ctx = types.SimpleNamespace(
            stopped=False, locate_box=mock.Mock(return_value=None), find=mock.Mock(return_value=None),
            sleep=mock.Mock(), log=mock.Mock(),
        )
        settings = {"cards": {"title_image": "title", "confirm_image": "confirm"}, "fight": {}}
        events = [
            [0.0, "down", "w"], [0.3, "up", "w"], [0.4, "fight"],
            [1.0, "down", "a"], [1.2, "up", "a"],
        ]

        result = raid.play_recorded_stage(ctx, settings, {}, events)

        self.assertEqual(result, "OK")
        self.assertEqual(raid.walk.call_count, 2)
        raid.fight.assert_called_once()
        self.assertEqual(raid.fight.call_args[0][:2], (ctx, {}))
        self.assertTrue(callable(raid.fight.call_args[1]["end_check"]))
        raid.wait_for_stage.assert_called_once_with(ctx, settings, {})
        ctx.sleep.assert_not_called()

    def test_fight_stops_after_search_finds_no_counter_progress(self):
        raid = RaidMode()
        raid.hud = mock.Mock()
        raid.hud.enemies_img.return_value = np.zeros((2, 2), dtype=np.uint8)
        raid.hud.enemies_zero.return_value = False
        raid.hud.changed.return_value = False
        raid.ensure_auto_attack = mock.Mock()
        raid.settings = mock.Mock(return_value={
            "auto_attack": {"check_every_sec": 1000},
            "cards": {"title_image": "title", "confirm_image": "next"},
            "images": {"retry": "retry"},
        })
        raid.raid_failed = mock.Mock(return_value=False)
        raid._auto_checked = 0.0
        raid.in_boss_stage = False
        clock = [0.0]
        raid.walk_back = mock.Mock(side_effect=lambda ctx, moves: clock.__setitem__(0, clock[0] + 10))
        ctx = types.SimpleNamespace(
            stopped=False,
            sleep=lambda seconds, exact=False: clock.__setitem__(0, clock[0] + seconds) or True,
            hold=lambda key, seconds: clock.__setitem__(0, clock[0] + seconds),
            log=mock.Mock(),
        )

        with mock.patch("modes.raid.time.time", side_effect=lambda: clock[0]):
            result = raid.fight(ctx, {
                "max_seconds": 60, "min_seconds": 0, "stall_seconds": 0.1,
                "search_step_sec": 0.1, "search_pause_sec": 0, "max_search_steps": 1,
            })

        self.assertEqual(result, "NO_PROGRESS")
        raid.raid_failed.assert_called_once()
        raid.walk_back.assert_called_once()
        ctx.log.assert_any_call(
            "WARNING: enemies counter didn't change after a full search; stopping to avoid wandering."
        )

    def test_recorded_stage_fight_clear_is_not_mistaken_for_boss_clear(self):
        raid = RaidMode()
        raid.hud = mock.Mock()
        raid.hud.enemies_img.return_value = np.zeros((2, 2), dtype=np.uint8)
        raid.hud.enemies_zero.return_value = True
        raid.ensure_auto_attack = mock.Mock()
        raid.settings = mock.Mock(return_value={
            "auto_attack": {"check_every_sec": 1000},
            "cards": {"title_image": "title", "confirm_image": "next"},
        })
        raid._auto_checked = 0.0
        raid.in_boss_stage = True
        raid.in_boss_fight = False
        raid.boss_dead = False
        raid.move_mouse_to_side = mock.Mock()
        ctx = types.SimpleNamespace(
            stopped=False, find=mock.Mock(return_value=None), sleep=mock.Mock(), log=mock.Mock()
        )

        with mock.patch("modes.raid.time.time", side_effect=[0.0, 3.0]):
            result = raid.fight(
                ctx, {"min_seconds": 2, "max_seconds": 60, "stall_seconds": 6,
                      "search_step_sec": 0.5, "search_pause_sec": 2, "max_search_steps": 10},
                end_check=lambda: False,
            )

        self.assertIsNone(result)
        ctx.log.assert_any_call("Room clear: all enemies defeated (3s)")
        self.assertFalse(raid.boss_dead)
        raid.move_mouse_to_side.assert_called_once_with(ctx)

    def test_reuse_first_stage_preserves_empty_stage_groups(self):
        events = [
            [0.0, "down", "w"], [0.3, "up", "w"], [0.4, "fight"], [1.0, "stage"],
            [1.0, "stage"], [1.0, "stage"],
            [2.0, "down", "d"], [2.3, "up", "d"], [2.4, "fight"],
        ]
        with tempfile.TemporaryDirectory() as directory:
            route_file = Path(directory) / "route.json"
            route_file.write_text(json.dumps({"events": events}), encoding="utf-8")
            with mock.patch("modes.raid.route_path", return_value=route_file):
                segments = load_route("route", reuse_first_stage=True, stages=3)

        self.assertEqual(sum(kind == "stage" for kind, _ in segments), 3)
        forward_walks = [data for kind, data in segments if kind == "walk" and data]
        self.assertEqual(sum(any(event[2] == "w" for event in walk) for walk in forward_walks), 3)
        self.assertEqual(sum(any(event[2] == "d" for event in walk) for walk in forward_walks), 1)


class TestHUD(unittest.TestCase):
    def test_enemies_zero_matches_small_ui_scale_changes(self):
        hud = core.HUD.__new__(core.HUD)
        hud.cfg = {"zero_confidence": 0.99}
        hud._zero = np.random.RandomState(3).randint(0, 256, (10, 10), dtype=np.uint8)
        scaled_zero = cv2.resize(hud._zero, (12, 12), interpolation=cv2.INTER_LINEAR)
        screenshot = np.zeros((20, 20), dtype=np.uint8)
        screenshot[4:16, 5:17] = scaled_zero

        self.assertTrue(hud.enemies_zero(screenshot))


class TestContextClick(unittest.TestCase):
    def test_nudge_uses_relative_windows_input_for_older_pydirectinput(self):
        ctx = core.Context.__new__(core.Context)
        input_mock = mock.Mock()
        input_mock.moveRel.side_effect = TypeError

        with mock.patch.object(core, "inp", input_mock), \
                mock.patch("core.platform.system", return_value="Windows"), \
                mock.patch("ctypes.windll", create=True) as windll:
            ctx._nudge(0, 100)

        input_mock.moveRel.assert_called_once_with(0, 100, relative=True)
        windll.user32.mouse_event.assert_called_once_with(0x0001, 0, 100, 0, 0)

    def test_click_uses_pre_optimization_timing(self):
        ctx = core.Context({})
        sleeps = []
        with mock.patch.object(core, "inp") as input_mock, \
                mock.patch.object(ctx, "_nudge"), \
                mock.patch.object(ctx, "sleep", side_effect=lambda seconds, exact=False: sleeps.append(seconds)):
            ctx.click(100, 200)

        self.assertEqual(sleeps, [0.1])
        self.assertEqual(input_mock.moveTo.call_args_list, [
            mock.call(76, 200),
            mock.call(100, 200),
        ])
        input_mock.mouseDown.assert_called_once_with()
        input_mock.mouseUp.assert_called_once_with()

    def test_click_accepts_short_hold_for_auto_clicker(self):
        ctx = core.Context({})
        with mock.patch.object(core, "inp"), \
                mock.patch.object(ctx, "_nudge"), \
                mock.patch.object(ctx, "sleep") as sleep:
            ctx.click(hold_sec=0.01)

        sleep.assert_called_once_with(0.01, exact=True)

    def test_normal_fixed_click_skips_roblox_movement(self):
        ctx = core.Context({})
        with mock.patch.object(core, "inp") as input_mock, \
                mock.patch.object(ctx, "_nudge") as nudge, \
                mock.patch.object(ctx, "sleep"):
            ctx.click(100, 200, roblox_movement=False)

        input_mock.moveTo.assert_called_once_with(100, 200)
        nudge.assert_not_called()

    def test_targeted_click_uses_pre_optimization_timing(self):
        ctx = FakeCtx()
        with mock.patch.object(mob_farm, "inp") as input_mock, \
                mock.patch.object(ctx, "_nudge") as nudge:
            mob_farm.MobFarmMode()._click(ctx, 100, 200, "right")

        self.assertEqual(ctx.now, 1000.06)
        input_mock.moveTo.assert_called_once_with(100, 200)
        input_mock.mouseDown.assert_called_once_with(button="right")
        input_mock.mouseUp.assert_called_once_with(button="right")
        nudge.assert_has_calls([
            mock.call(1, 0),
            mock.call(-1, 0),
        ])


class TestRaidStatusIndicator(unittest.TestCase):
    def test_completed_label_and_conditional_failure_count(self):
        app = main.App.__new__(main.App)
        app.text = mock.Mock()
        app.completed_lbl = mock.Mock()
        app.failed_lbl = mock.Mock()
        app.failed_lbl.winfo_manager.return_value = ""

        app._write(
            "12:00:00 Raid mode stopped. Raids completed: 2; raids failed: 0", None
        )

        app.completed_lbl.config.assert_called_with(text="✓ 2 completed")
        app.failed_lbl.config.assert_called_with(text="")
        app.failed_lbl.pack_forget.assert_called_once()

        app.completed_lbl.reset_mock()
        app.failed_lbl.reset_mock()
        app._write(
            "12:00:01 Raid mode stopped. Raids completed: 2; raids failed: 1", None
        )

        app.completed_lbl.config.assert_called_with(text="✓ 2 completed")
        app.failed_lbl.config.assert_called_with(text="✗ 1 failed")
        app.failed_lbl.pack.assert_called_once_with(side="left", padx=(8, 0))

    def test_average_duration_is_shown_in_status(self):
        app = main.App.__new__(main.App)
        app.text = mock.Mock()
        app.completed_lbl = mock.Mock()
        app.failed_lbl = mock.Mock()
        app.average_lbl = mock.Mock()
        app.average_lbl.winfo_manager.return_value = ""

        app._write("12:00:00 Average completed raid time: 1:23", None)

        app.average_lbl.config.assert_called_once_with(text="Avg 1:23")
        app.average_lbl.pack.assert_called_once_with(side="left", padx=(8, 0))


class TestAlwaysOnTopSettings(unittest.TestCase):
    def test_raid_pause_hotkey_is_a_shared_keybinding(self):
        self.assertEqual(core.shared_config()["raid_pause_hotkey"], "f9")
        self.assertIn(("raid_pause_hotkey",), main.COMMON_SETTINGS)
        self.assertIn(("raid_pause_hotkey",), main.KEYBIND_SETTINGS)

    def test_settings_search_matches_descriptions_and_keeps_parent_section(self):
        app = main.App.__new__(main.App)
        app.settings_search_var = mock.Mock(get=mock.Mock(return_value="MINIMUM"))
        app.setting_descriptions = {"raid": {"min_raid_duration_sec": "Minimum raid duration in seconds"}}
        app.settings_items = [
            (("raid",), mock.Mock(), True, {"fill": "x"}),
            (("raid", "min_raid_duration_sec"), mock.Mock(), False, {"fill": "x"}),
            (("start_delay",), mock.Mock(), True, {"fill": "x"}),
            (("start_delay",), mock.Mock(), False, {"fill": "x"}),
        ]

        app._filter_settings()

        self.assertEqual(app.settings_search_text, "MINIMUM")
        app.settings_items[0][1].pack.assert_called_once_with(fill="x")
        app.settings_items[1][1].pack.assert_called_once_with(fill="x")
        app.settings_items[2][1].pack.assert_not_called()
        app.settings_items[3][1].pack.assert_not_called()

    def test_combat_timeout_is_a_shared_default_and_visible_setting(self):
        self.assertEqual(core.shared_config()["mob_farm"]["combat_timeout_sec"], 30)
        self.assertIn(("mob_farm", "combat_timeout_sec"), main.COMMON_SETTINGS)

    def test_minimum_raid_duration_is_a_shared_default_and_visible_setting(self):
        self.assertEqual(core.shared_config()["raid"]["min_raid_duration_sec"], 240)
        self.assertIn(("raid", "min_raid_duration_sec"), main.COMMON_SETTINGS)

    def test_always_on_top_is_a_shared_default_and_common_setting(self):
        self.assertIs(core.shared_config()["always_on_top"], True)
        self.assertIn(("always_on_top",), main.COMMON_SETTINGS)

    def test_image_debugging_is_off_by_default_and_in_common_settings(self):
        self.assertIs(core.shared_config()["debug_images"], False)
        self.assertIn(("debug_images",), main.COMMON_SETTINGS)

    def test_pan_view_controls_are_in_common_settings(self):
        home = core.shared_config()["raid"]["home"]
        self.assertEqual(home["zoom_out_duration_sec"], 1.0)
        self.assertEqual(home["pan_view_distance_px"], 2000)
        self.assertEqual(home["pan_view_duration_sec"], 0.2)
        self.assertIn(("raid", "home", "zoom_out_duration_sec"), main.COMMON_SETTINGS)
        self.assertIn(("raid", "home", "pan_view_distance_px"), main.COMMON_SETTINGS)
        self.assertIn(("raid", "home", "pan_view_duration_sec"), main.COMMON_SETTINGS)

    def test_saving_always_on_top_updates_the_current_window(self):
        app = main.App.__new__(main.App)
        app.settings_fields = [
            (("always_on_top",), True, mock.Mock(get=mock.Mock(return_value=False)), object())
        ]
        app.root = mock.Mock()
        app.log = mock.Mock()
        app._build_settings = mock.Mock()

        with mock.patch.object(main, "load_config", return_value={"always_on_top": True}), \
                mock.patch.object(
                    main, "save_config", return_value=main.ROOT / "shared" / "config.json"
                ) as save:
            app._save_settings()

        self.assertFalse(save.call_args[0][0]["always_on_top"])
        app.root.attributes.assert_called_once_with("-topmost", False)

    def test_pin_button_toggles_and_saves_always_on_top_for_profile(self):
        app = main.App.__new__(main.App)
        app.root = mock.Mock()
        app.log = mock.Mock()
        app.pin_btn = mock.Mock()
        app.settings_open = False
        app.page = None
        profile_cfg = main.ROOT / "profiles" / "Peter-PC" / "config.json"

        with mock.patch.object(main, "load_config", return_value={"always_on_top": True}), \
                mock.patch.object(main, "save_config", return_value=profile_cfg) as save:
            app._toggle_always_on_top()

        self.assertFalse(save.call_args[0][0]["always_on_top"])
        app.root.attributes.assert_called_once_with("-topmost", False)
        app.pin_btn.set_colours.assert_called_once_with(
            main.C["field"], main.C["border"], main.C["muted"]
        )

    def test_refresh_view_syncs_always_on_top_for_selected_profile(self):
        app = main.App.__new__(main.App)
        app.root = mock.Mock()
        app.pin_btn = mock.Mock()
        app.settings_open = False
        app.current = object()
        app.select_mode = mock.Mock()

        with mock.patch.object(main, "load_config", return_value={"always_on_top": False}):
            app._refresh_view()

        app.root.attributes.assert_called_once_with("-topmost", False)
        app.pin_btn.set_colours.assert_called_once_with(
            main.C["field"], main.C["border"], main.C["muted"]
        )
        app.select_mode.assert_called_once_with(app.current)

    def test_start_delay_is_a_shared_default_and_visible_setting(self):
        self.assertEqual(core.shared_config()["start_delay"], 5)
        self.assertIn(("start_delay",), main.COMMON_SETTINGS)

    def test_every_shared_config_value_has_a_description(self):
        descriptions = json.loads(
            (main.ROOT / "shared" / "config_descriptions.json").read_text(encoding="utf-8")
        )
        app = main.App.__new__(main.App)
        app.setting_descriptions = descriptions

        def check_values(config, path=()):
            for key, value in config.items():
                setting_path = path + (key,)
                if isinstance(value, dict) and value:
                    check_values(value, setting_path)
                else:
                    self.assertTrue(app._setting_description(setting_path), ".".join(setting_path))

        check_values(core.shared_config())

    def test_description_hover_is_bound_only_to_setting_name(self):
        app = main.App.__new__(main.App)
        app.settings_fields = []
        app.root = mock.Mock()
        app.settings_label_font = mock.Mock()
        app.settings_label_font.measure.return_value = 40
        row, label, entry, variable = mock.Mock(), mock.Mock(), mock.Mock(), mock.Mock()
        with mock.patch.object(main.tk, "Frame", return_value=row), \
                mock.patch.object(main.tk, "Label", return_value=label), \
                mock.patch.object(main.tk, "StringVar", return_value=variable), \
                mock.patch.object(main.tk, "Entry", return_value=entry):
            app._settings_row(mock.Mock(), ("start_delay",), 5, False)

        label.bind.assert_any_call("<Enter>", mock.ANY)
        label.bind.assert_any_call("<Motion>", mock.ANY)
        label.bind.assert_any_call("<Leave>", app._hide_setting_description)
        entry.bind.assert_not_called()

    def test_description_only_shows_over_the_label_text(self):
        app = main.App.__new__(main.App)
        event = types.SimpleNamespace(x=50)
        app._show_setting_description = mock.Mock()
        app._hide_setting_description = mock.Mock()

        app._setting_label_motion(event, ("start_delay",), 40)
        app._hide_setting_description.assert_called_once()
        app._show_setting_description.assert_not_called()

        event.x = 20
        app._setting_label_motion(event, ("start_delay",), 40)
        app._show_setting_description.assert_called_once_with(event, ("start_delay",))

    def test_description_window_hides_when_hover_ends(self):
        app = main.App.__new__(main.App)
        app.root = mock.Mock()
        app.root.attributes.return_value = True
        app.setting_descriptions = {"start_delay": "Wait before starting."}
        window, label = mock.Mock(), mock.Mock()
        event = types.SimpleNamespace(x_root=100, y_root=200)
        with mock.patch.object(main.tk, "Toplevel", return_value=window), \
                mock.patch.object(main.tk, "Label", return_value=label):
            app._show_setting_description(event, ("start_delay",))
            app._hide_setting_description()

        window.geometry.assert_called_once_with("+112+218")
        window.deiconify.assert_called_once()
        self.assertEqual(window.withdraw.call_count, 2)
        window.transient.assert_called_once_with(app.root)
        window.attributes.assert_called_once_with("-topmost", True)

    def test_auto_clicker_controls_are_only_hidden_by_default(self):
        paths = {
            ("afk", "rate_unit"), ("afk", "rate_value"), ("afk", "location_mode"),
            ("afk", "location"), ("afk", "show_location"),
        }
        self.assertTrue(paths.isdisjoint(main.COMMON_SETTINGS))
        self.assertTrue(paths <= main.HIDDEN_SETTINGS)

        app = main.App.__new__(main.App)
        app.settings_fields = []
        parent = mock.Mock()
        values = {path[-1]: index for index, path in enumerate(sorted(paths))}
        visible = []
        with mock.patch.object(main.tk, "Label"), \
                mock.patch.object(main.App, "_settings_row",
                                  side_effect=lambda _, path, *_args: visible.append(tuple(path))):
            app.settings_show_all = False
            app._settings_section(parent, values, ("afk",), paths)
            self.assertEqual(visible, [])
            app.settings_show_all = True
            app._settings_section(parent, values, ("afk",), set())

        self.assertEqual(set(visible), {("afk", key) for key in values})

    def test_settings_sections_use_friendly_headings(self):
        app = main.App.__new__(main.App)
        app.settings_fields = []
        app.settings_show_all = True
        headings = []
        values = {
            "start_delay": 5,
            "afk": {"extra_key": None},
            "hud": {"enemies_icon": "hud.png"},
            "mob_farm": {"image": "combat.png"},
            "raid": {
                "stages_per_raid": 3,
                "maps": {"Marines": "Marines"},
                "images": {"open_raids": "open.png"},
                "fight": {"max_seconds": 120},
                "cards": {"title_image": "cards.png"},
                "end": {"max_seconds": 120},
                "home": {"max_moves": 30},
                "auto_attack": {"key": "t"},
            },
        }

        with mock.patch.object(
            main.tk, "Label", side_effect=lambda *args, **kwargs: (
                headings.append(kwargs["text"]) or mock.Mock()
            )
        ), mock.patch.object(main.App, "_settings_row"):
            app._settings_section(mock.Mock(), values, (), set())

        self.assertEqual(set(headings), {
            "General", "Auto-clicker", "HUD", "Mob Farm", "Raid", "Maps", "Images",
            "Fight", "Cards", "End", "Homing", "Auto Attack",
        })

    def test_start_delay_can_be_overridden_in_a_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shared_dir = root / "shared"
            shared_dir.mkdir()
            shared_path = shared_dir / "config.json"
            shared_path.write_text(json.dumps({"start_delay": 5}), encoding="utf-8")
            profile_root = root / "profiles" / "Jamie"

            with mock.patch.object(core, "SHARED_DIR", shared_dir), \
                    mock.patch.object(core, "CONFIG_PATH", shared_path), \
                    mock.patch.object(core, "profile_dir", return_value=profile_root):
                core.save_config({"start_delay": 8})
                saved = json.loads((profile_root / "config.json").read_text(encoding="utf-8"))

        self.assertEqual(saved, {"start_delay": 8})

    def test_selected_raid_route_persists_only_in_profile_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shared_dir = root / "shared"
            shared_dir.mkdir()
            config_path = shared_dir / "config.json"
            config_path.write_text(json.dumps({"start_delay": 5}), encoding="utf-8")
            profile_root = root / "profiles" / "Peter"

            with mock.patch.object(core, "SHARED_DIR", shared_dir), \
                    mock.patch.object(core, "CONFIG_PATH", config_path), \
                    mock.patch.object(core, "profile_dir", return_value=profile_root):
                config = core.load_config()
                config[main.SELECTED_RAID_ROUTE] = "Marines"
                core.save_config(config)
                loaded = core.load_config()
                shared = json.loads(config_path.read_text(encoding="utf-8"))
                profile = json.loads((profile_root / "config.json").read_text(encoding="utf-8"))

        self.assertEqual(loaded[main.SELECTED_RAID_ROUTE], "Marines")
        self.assertEqual(profile[main.SELECTED_RAID_ROUTE], "Marines")
        self.assertNotIn(main.SELECTED_RAID_ROUTE, shared)

    def test_saving_merged_config_keeps_monitor_settings_in_webhook_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shared_dir = root / "shared"
            profile_root = root / "profiles" / "active"
            shared_dir.mkdir()
            profile_root.mkdir(parents=True)
            config_path = shared_dir / "config.json"
            webhook_path = shared_dir / "webhook_config.json"
            config_path.write_text(json.dumps({"start_delay": 5}), encoding="utf-8")
            webhook_path.write_text(json.dumps({
                "enabled": False,
                "roblox_game_id": "111",
                "discord_user_id": "",
                "discord_webhook": "",
            }), encoding="utf-8")

            monitor = {
                "enabled": True,
                "roblox_game_id": "222",
                "discord_user_id": "123",
                "discord_webhook": "https://discord.example/profile",
            }
            (profile_root / "config.json").write_text(json.dumps({
                "start_delay": 7,
                "monitor": {"discord_webhook": "https://discord.example/legacy"},
            }), encoding="utf-8")
            (profile_root / "webhook_config.json").write_text(json.dumps(monitor), encoding="utf-8")
            with mock.patch.object(core, "SHARED_DIR", shared_dir), \
                    mock.patch.object(core, "CONFIG_PATH", config_path), \
                    mock.patch.object(core, "profile_dir", return_value=profile_root):
                core.save_config({"start_delay": 8, "monitor": monitor})
                saved_config = json.loads((profile_root / "config.json").read_text(encoding="utf-8"))
                saved_webhook = json.loads(
                    (profile_root / "webhook_config.json").read_text(encoding="utf-8")
                )
                loaded = core.load_config()

        self.assertNotIn("monitor", saved_config)
        self.assertEqual(saved_webhook["discord_webhook"], monitor["discord_webhook"])
        self.assertEqual(loaded["monitor"], monitor)

    def test_saving_migrates_legacy_profile_monitor_when_webhook_file_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shared_dir = root / "shared"
            profile_root = root / "profiles" / "active"
            shared_dir.mkdir()
            profile_root.mkdir(parents=True)
            (shared_dir / "config.json").write_text(json.dumps({"start_delay": 5}), encoding="utf-8")
            (shared_dir / "webhook_config.json").write_text(json.dumps({
                "enabled": False,
                "roblox_game_id": "111",
                "discord_user_id": "",
                "discord_webhook": "",
            }), encoding="utf-8")
            (profile_root / "config.json").write_text(json.dumps({
                "start_delay": 5,
                "monitor": {
                    "enabled": True,
                    "discord_user_id": "123",
                    "discord_webhook": "https://discord.example/legacy",
                },
            }), encoding="utf-8")

            with mock.patch.object(core, "SHARED_DIR", shared_dir), \
                    mock.patch.object(core, "CONFIG_PATH", shared_dir / "config.json"), \
                    mock.patch.object(core, "profile_dir", return_value=profile_root):
                core.save_config({"start_delay": 8})
                saved_config = json.loads((profile_root / "config.json").read_text(encoding="utf-8"))
                loaded_monitor = core.load_webhook_config()

        self.assertNotIn("monitor", saved_config)
        self.assertTrue(loaded_monitor["enabled"])
        self.assertEqual(loaded_monitor["discord_user_id"], "123")
        self.assertEqual(loaded_monitor["discord_webhook"], "https://discord.example/legacy")
        self.assertEqual(loaded_monitor["roblox_game_id"], "111")

    def test_settings_save_button_enables_only_after_a_change(self):
        app = main.App.__new__(main.App)
        variable = mock.Mock(get=mock.Mock(return_value="before"))
        app.settings_fields = [(("setting",), "before", variable, object())]
        app.settings_saved_state = ("before",)
        app.settings_save_btn = mock.Mock()

        app._update_settings_save_button()
        app.settings_save_btn.set_enabled.assert_called_with(False)
        variable.get.return_value = "after"
        app._update_settings_save_button()
        app.settings_save_btn.set_enabled.assert_called_with(True)


class TestGameMonitor(unittest.TestCase):
    def test_shared_monitor_defaults_are_disabled_and_configured(self):
        monitor = core.shared_webhook_config()
        self.assertFalse(monitor["enabled"])
        self.assertEqual(monitor["roblox_game_id"], "78266264678775")
        self.assertIn(("monitor", "roblox_game_id"), main.COMMON_SETTINGS)
        self.assertIn(("monitor", "discord_user_id"), main.COMMON_SETTINGS)
        self.assertIn(("monitor", "discord_webhook"), main.COMMON_SETTINGS)

    def test_target_game_match_requires_the_configured_place_id(self):
        self.assertTrue(is_target_game("PlaceId: 78266264678775 - joined", "78266264678775"))
        self.assertFalse(is_target_game("PlaceId: 123456", "78266264678775"))
        self.assertFalse(is_target_game("PlaceId: 78266264678775", ""))

    def test_profile_webhook_settings_override_shared_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shared_dir = root / "shared"
            profile_dir = root / "profiles" / "active"
            shared_dir.mkdir()
            profile_dir.mkdir(parents=True)
            (shared_dir / "config.json").write_text(json.dumps({}), encoding="utf-8")
            (shared_dir / "webhook_config.json").write_text(json.dumps({
                "enabled": False,
                "roblox_game_id": "111",
                "discord_user_id": "",
                "discord_webhook": "",
            }), encoding="utf-8")
            (profile_dir / "config.json").write_text(json.dumps({
                "start_delay": 8,
                "monitor": {"discord_webhook": "https://discord.example/stale"},
            }), encoding="utf-8")
            (profile_dir / "webhook_config.json").write_text(json.dumps({
                "enabled": True,
                "roblox_game_id": "222",
                "discord_user_id": "123",
                "discord_webhook": "https://discord.example/profile",
            }), encoding="utf-8")

            with mock.patch.object(core, "SHARED_DIR", shared_dir), \
                    mock.patch.object(core, "CONFIG_PATH", shared_dir / "config.json"), \
                    mock.patch.object(core, "profile_dir", return_value=profile_dir):
                loaded = core.load_config()["monitor"]
                core.save_webhook_config({
                    "enabled": False,
                    "roblox_game_id": "222",
                    "discord_user_id": "123",
                    "discord_webhook": "https://discord.example/profile",
                })
                own = json.loads((profile_dir / "webhook_config.json").read_text(encoding="utf-8"))
                normal_config = json.loads((profile_dir / "config.json").read_text(encoding="utf-8"))

        self.assertTrue(loaded["enabled"])
        self.assertEqual(loaded["roblox_game_id"], "222")
        self.assertNotIn("enabled", own)
        self.assertNotIn("monitor", normal_config)

    def test_loading_legacy_profile_monitor_migrates_it_to_webhook_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shared_dir = root / "shared"
            profile_dir = root / "profiles" / "active"
            shared_dir.mkdir()
            profile_dir.mkdir(parents=True)
            (shared_dir / "config.json").write_text(json.dumps({"start_delay": 5}), encoding="utf-8")
            (shared_dir / "webhook_config.json").write_text(json.dumps({
                "enabled": False,
                "roblox_game_id": "111",
                "discord_user_id": "",
                "discord_webhook": "",
            }), encoding="utf-8")
            (profile_dir / "config.json").write_text(json.dumps({
                "start_delay": 8,
                "monitor": {
                    "enabled": True,
                    "discord_user_id": "123",
                    "discord_webhook": "https://discord.example/legacy",
                },
            }), encoding="utf-8")

            with mock.patch.object(core, "SHARED_DIR", shared_dir), \
                    mock.patch.object(core, "CONFIG_PATH", shared_dir / "config.json"), \
                    mock.patch.object(core, "profile_dir", return_value=profile_dir):
                loaded = core.load_config()
                normal_config = json.loads((profile_dir / "config.json").read_text(encoding="utf-8"))
                webhook_override = json.loads(
                    (profile_dir / "webhook_config.json").read_text(encoding="utf-8")
                )

        self.assertNotIn("monitor", normal_config)
        self.assertEqual(loaded["monitor"]["discord_webhook"], "https://discord.example/legacy")
        self.assertEqual(loaded["monitor"]["roblox_game_id"], "111")
        self.assertEqual(webhook_override["discord_user_id"], "123")

    def test_discord_payload_mentions_the_configured_user(self):
        response = mock.Mock(status=204)
        response.__enter__ = mock.Mock(return_value=response)
        response.__exit__ = mock.Mock(return_value=False)
        with mock.patch("monitor.urllib.request.urlopen", return_value=response) as urlopen:
            status = send_discord("https://discord.example/webhook", "12345", "Session interrupted")

        self.assertEqual(status, 204)
        request = urlopen.call_args.args[0]
        payload = json.loads(request.data.decode("utf-8"))
        self.assertIn("<@12345>", payload["content"])
        self.assertEqual(payload["allowed_mentions"]["users"], ["12345"])
        self.assertEqual(payload["username"], "Roblox AFK Monitor")

    def test_discord_payload_supports_a_raid_sender_name(self):
        response = mock.Mock(status=204)
        response.__enter__ = mock.Mock(return_value=response)
        response.__exit__ = mock.Mock(return_value=False)
        with mock.patch("monitor.urllib.request.urlopen", return_value=response) as urlopen:
            send_discord(
                "https://discord.example/webhook",
                "12345",
                "Raid mode stopped.",
                username="ACX-Tool",
            )

        payload = json.loads(urlopen.call_args.args[0].data.decode("utf-8"))
        self.assertEqual(payload["username"], "ACX-Tool")

    def test_monitor_reports_target_game_exit_while_roblox_process_stays_open(self):
        clock = [0.0]

        class StopAfterChecks:
            def __init__(self):
                self.checks = 0
                self.stopped = False

            def is_set(self):
                return self.stopped

            def wait(self, seconds):
                clock[0] += seconds
                self.checks += 1
                if self.checks == 3:
                    self.stopped = True
                    return True
                return False

        with tempfile.TemporaryDirectory() as tmp:
            stop_event = StopAfterChecks()
            logger = mock.Mock()
            service = RobloxMonitor(
                {
                    "roblox_game_id": "78266264678775",
                    "discord_user_id": "12345",
                    "discord_webhook": "https://discord.example/webhook",
                },
                log_callback=logger,
                stop_event=stop_event,
            )
            with mock.patch("monitor.log_dir", return_value=Path(tmp)), \
                    mock.patch("monitor.get_latest_log", return_value=Path(tmp) / "player.log"), \
                    mock.patch("monitor.read_log", side_effect=[
                        ("[FLog::GameJoinLoadTime] PlaceId: 78266264678775", 48),
                        ("[FLog::UgcExperienceController] leaving experience", 52),
                        *[("", 52)] * 8,
                    ]), \
                    mock.patch("monitor.get_roblox_process", return_value=True), \
                    mock.patch("monitor.CHECK_INTERVAL", 5), \
                    mock.patch("monitor.CONFIRMATION_DELAY", 10), \
                    mock.patch("monitor.send_discord") as send, \
                    mock.patch("monitor.time.monotonic", side_effect=lambda: clock[0]):
                service.run()

        send.assert_called_once()
        logger.assert_any_call("Game monitor sent an interruption notification.", "good")

    def test_monitor_reports_target_game_disconnect_before_popup_is_dismissed(self):
        clock = [0.0]

        class StopAfterChecks:
            def __init__(self):
                self.checks = 0
                self.stopped = False

            def is_set(self):
                return self.stopped

            def wait(self, seconds):
                clock[0] += seconds
                self.checks += 1
                if self.checks == 3:
                    self.stopped = True
                    return True
                return False

        with tempfile.TemporaryDirectory() as tmp:
            stop_event = StopAfterChecks()
            logger = mock.Mock()
            service = RobloxMonitor(
                {
                    "roblox_game_id": "78266264678775",
                    "discord_user_id": "12345",
                    "discord_webhook": "https://discord.example/webhook",
                },
                log_callback=logger,
                stop_event=stop_event,
            )
            with mock.patch("monitor.log_dir", return_value=Path(tmp)), \
                    mock.patch("monitor.get_latest_log", return_value=Path(tmp) / "player.log"), \
                    mock.patch("monitor.read_log", side_effect=[
                        ("[FLog::GameJoinLoadTime] PlaceId: 78266264678775", 48),
                        (
                            "[DFLog::NetworkClient] Client:Disconnect setting replicator disconnect reason to 278",
                            121,
                        ),
                        *[("", 121)] * 8,
                    ]), \
                    mock.patch("monitor.get_roblox_process", return_value=True), \
                    mock.patch("monitor.CHECK_INTERVAL", 5), \
                    mock.patch("monitor.CONFIRMATION_DELAY", 10), \
                    mock.patch("monitor.send_discord") as send, \
                    mock.patch("monitor.time.monotonic", side_effect=lambda: clock[0]):
                service.run()

        send.assert_called_once()
        logger.assert_any_call("Game monitor sent an interruption notification.", "good")

    def test_monitor_ignores_old_target_session_already_left_at_startup(self):
        clock = [0.0]

        class StopAfterChecks:
            def __init__(self):
                self.checks = 0
                self.stopped = False

            def is_set(self):
                return self.stopped

            def wait(self, seconds):
                clock[0] += seconds
                self.checks += 1
                if self.checks == 8:
                    self.stopped = True
                    return True
                return False

        with tempfile.TemporaryDirectory() as tmp:
            stop_event = StopAfterChecks()
            logger = mock.Mock()
            service = RobloxMonitor(
                {
                    "roblox_game_id": "78266264678775",
                    "discord_user_id": "12345",
                    "discord_webhook": "https://discord.example/webhook",
                },
                log_callback=logger,
                stop_event=stop_event,
            )
            old_session = (
                "[FLog::GameJoinLoadTime] PlaceId: 78266264678775\n"
                "[FLog::UgcExperienceController] leaving experience"
            )
            with mock.patch("monitor.log_dir", return_value=Path(tmp)), \
                    mock.patch("monitor.get_latest_log", return_value=Path(tmp) / "player.log"), \
                    mock.patch("monitor.read_log", side_effect=[
                        (old_session, len(old_session)), *[("", len(old_session))] * 8,
                    ]), \
                    mock.patch("monitor.get_roblox_process", return_value=True), \
                    mock.patch("monitor.CHECK_INTERVAL", 5), \
                    mock.patch("monitor.CONFIRMATION_DELAY", 10), \
                    mock.patch("monitor.send_discord") as send, \
                    mock.patch("monitor.time.monotonic", side_effect=lambda: clock[0]):
                service.run()

        send.assert_not_called()
        self.assertNotIn(
            mock.call("Game monitor detected Anime Champions X.", "good"),
            logger.call_args_list,
        )

    def test_monitor_does_not_report_a_server_teleport_to_another_place(self):
        clock = [0.0]

        class StopAfterChecks:
            def __init__(self):
                self.checks = 0
                self.stopped = False

            def is_set(self):
                return self.stopped

            def wait(self, seconds):
                clock[0] += seconds
                self.checks += 1
                if self.checks == 8:
                    self.stopped = True
                    return True
                return False

        with tempfile.TemporaryDirectory() as tmp:
            stop_event = StopAfterChecks()
            service = RobloxMonitor(
                {
                    "roblox_game_id": "78266264678775",
                    "discord_user_id": "12345",
                    "discord_webhook": "https://discord.example/webhook",
                },
                log_callback=mock.Mock(),
                stop_event=stop_event,
            )
            with mock.patch("monitor.log_dir", return_value=Path(tmp)), \
                    mock.patch("monitor.get_latest_log", return_value=Path(tmp) / "player.log"), \
                    mock.patch("monitor.read_log", side_effect=[
                        ("[FLog::GameJoinLoadTime] PlaceId: 78266264678775", 48),
                        (
                            "[FLog::UgcExperienceController] teleporting\n"
                            "[DFLog::NetworkClient] Client:Disconnect setting replicator disconnect reason to 278\n"
                            "[FLog::GameJoinLoadTime] PlaceId: 99999999999999 UniverseId: 88888888888888",
                            132,
                        ),
                        *[("", 132)] * 8,
                    ]), \
                    mock.patch("monitor.get_roblox_process", return_value=True), \
                    mock.patch("monitor.CHECK_INTERVAL", 5), \
                    mock.patch("monitor.CONFIRMATION_DELAY", 10), \
                    mock.patch("monitor.send_discord") as send, \
                    mock.patch("monitor.time.monotonic", side_effect=lambda: clock[0]):
                service.run()

        send.assert_not_called()

    def test_monitor_toggle_saves_enabled_and_updates_button(self):
        app = main.App.__new__(main.App)
        app.root = mock.Mock()
        app.monitor_btn = mock.Mock()
        app.settings_open = False
        app.page = None
        app.monitor_thread = None
        app.monitor_stop_event = None
        app.log = mock.Mock()
        app._build_settings = mock.Mock()

        with mock.patch.object(main, "load_config", return_value={
            "monitor": {
                "enabled": False,
                "roblox_game_id": "78266264678775",
                "discord_user_id": "12345",
                "discord_webhook": "https://discord.example/webhook",
            }
        }), mock.patch.object(
            main, "save_webhook_config", return_value=main.ROOT / "shared" / "webhook_config.json"
        ) as save, mock.patch.object(app, "_sync_monitor") as sync:
            app._toggle_monitor()

        self.assertTrue(save.call_args[0][0]["enabled"])
        sync.assert_called_once()

    def test_monitor_button_uses_green_hover_only_when_enabled(self):
        app = main.App.__new__(main.App)
        app.monitor_btn = mock.Mock()

        app._sync_monitor_button({"monitor": {"enabled": True}})
        app._sync_monitor_button({"monitor": {"enabled": False}})

        self.assertEqual(app.monitor_btn.set_colours.call_args_list, [
            mock.call(main.C["green"], main.C["green_hi"], "#101219"),
            mock.call(main.C["field"], main.C["border"], main.C["muted"]),
        ])


class TestMobFarmDefaults(unittest.TestCase):
    def test_post_click_wait_defaults_to_three_seconds(self):
        self.assertEqual(mob_farm.DEFAULTS["post_click_wait_sec"], 3)

    def test_hover_settle_delay_defaults_to_point_one_seconds(self):
        self.assertEqual(mob_farm.DEFAULTS["hover_settle_sec"], 0.1)

    def test_attack_icon_respawn_timeout_defaults_to_one_second(self):
        self.assertEqual(mob_farm.DEFAULTS["respawn_wait_sec"], 1)


class TestAutoClicker(unittest.TestCase):
    def test_shared_default_is_one_click_per_second(self):
        settings = core.shared_config()["afk"]
        self.assertEqual(settings["rate_unit"], "cps")
        self.assertEqual(settings["rate_value"], 1)
        self.assertIn("Auto-clicker", main.MODES)

    def test_rate_units_convert_to_intervals_and_enforce_minimum(self):
        self.assertEqual(click_interval_seconds({"rate_unit": "cps", "rate_value": 1}), 1)
        self.assertEqual(click_interval_seconds({"rate_unit": "ms", "rate_value": 50}), 0.05)
        self.assertEqual(click_interval_seconds({"rate_unit": "ms", "rate_value": 49}), 0.05)
        self.assertEqual(click_interval_seconds({"rate_unit": "cps", "rate_value": 21}), 0.05)
        self.assertEqual(normalize_click_rate(49, "ms"), 50)
        self.assertEqual(normalize_click_rate(21, "cps"), 20)

    def test_auto_clicker_checks_pause_before_clicking(self):
        ctx = types.SimpleNamespace(
            config={"afk": {"rate_unit": "ms", "rate_value": 50}},
            stopped=False,
            pause_at_safe_point=mock.Mock(return_value=False),
            log=mock.Mock(),
            click=mock.Mock(),
        )

        AFKMode().run(ctx)

        ctx.pause_at_safe_point.assert_called_once_with("next click", "Auto-clicker")
        ctx.click.assert_not_called()

    def test_status_message_is_packed_only_when_first_shown(self):
        app = main.App.__new__(main.App)
        app.autoclicker_message = mock.Mock()
        app.autoclicker_message_visible = False

        app._show_autoclicker_message("Saved settings.", main.C["green"])
        app._show_autoclicker_message("Saved again.", main.C["green"])

        self.assertEqual(app.autoclicker_message.pack.call_count, 1)

    def test_changing_rate_units_preserves_click_interval(self):
        app = main.App.__new__(main.App)
        app.autoclicker_rate_var = mock.Mock(get=mock.Mock(return_value="2"))
        app.autoclicker_unit_var = mock.Mock(get=mock.Mock(return_value="Interval (ms)"))
        app._last_autoclicker_rate_unit = "cps"
        app.autoclicker_message = None

        app._convert_autoclicker_rate()

        app.autoclicker_rate_var.set.assert_called_once_with("500")
        self.assertEqual(app._last_autoclicker_rate_unit, "ms")

    def test_saving_auto_clicker_controls_persists_config_values(self):
        app = main.App.__new__(main.App)
        app.worker = None
        app.autoclicker_rate_var = mock.Mock(get=mock.Mock(return_value="2"))
        app.autoclicker_unit_var = mock.Mock(get=mock.Mock(return_value="Clicks per second"))
        app.autoclicker_target_var = mock.Mock(get=mock.Mock(return_value="fixed"))
        app.autoclicker_position = (100, 200)
        app.autoclicker_show_var = mock.Mock(get=mock.Mock(return_value=True))
        app.autoclicker_message = mock.Mock()
        app.autoclicker_location_label = mock.Mock()
        app.autoclicker_pick_btn = None
        app.autoclicker_show_widget = mock.Mock()
        app.autoclicker_info_label = None
        app.overlay = mock.Mock()
        app.log = mock.Mock()
        app.autoclicker_save_btn = mock.Mock()
        app.autoclicker_saved_state = ("1", "Clicks per second", "cursor", None, False)

        with mock.patch.object(main, "load_config", return_value={"afk": {}}), \
                mock.patch.object(
                    main, "save_config", return_value=main.ROOT / "shared" / "config.json"
                ) as save:
            self.assertTrue(app._save_autoclicker_settings())

        saved = save.call_args[0][0]["afk"]
        self.assertEqual(saved["rate_unit"], "cps")
        self.assertEqual(saved["rate_value"], 2)
        self.assertEqual(saved["location_mode"], "fixed")
        self.assertEqual(saved["location"], [100, 200])
        self.assertTrue(saved["show_location"])
        app.autoclicker_save_btn.set_enabled.assert_called_with(False)

    def test_auto_clicker_save_button_tracks_form_changes(self):
        app = main.App.__new__(main.App)
        app.autoclicker_rate_var = mock.Mock(get=mock.Mock(return_value="1"))
        app.autoclicker_unit_var = mock.Mock(get=mock.Mock(return_value="Clicks per second"))
        app.autoclicker_target_var = mock.Mock(get=mock.Mock(return_value="cursor"))
        app.autoclicker_position = None
        app.autoclicker_show_var = mock.Mock(get=mock.Mock(return_value=False))
        app.autoclicker_saved_state = ("1", "Clicks per second", "cursor", None, False)
        app.autoclicker_save_btn = mock.Mock()

        app._update_autoclicker_save_button()
        app.autoclicker_save_btn.set_enabled.assert_called_with(False)
        app.autoclicker_rate_var.get.return_value = "2"
        app._update_autoclicker_save_button()
        app.autoclicker_save_btn.set_enabled.assert_called_with(True)

    def test_fixed_location_is_clicked_at_the_saved_coordinates(self):
        class StoppingContext:
            config = {"afk": {"rate_unit": "ms", "rate_value": 50, "location_mode": "fixed",
                              "location": [120, 240]}}
            stopped = False

            def __init__(self):
                self.clicks = []
                self.logs = []

            def log(self, message):
                self.logs.append(message)

            def click(self, *args, **kwargs):
                self.clicks.append((args, kwargs))

            def sleep(self, seconds, exact=False):
                self.wait = seconds
                return False

        ctx = StoppingContext()
        AFKMode().run(ctx)

        self.assertEqual(
            ctx.clicks, [((120, 240), {"hold_sec": 0.01, "roblox_movement": True})]
        )
        self.assertGreaterEqual(ctx.wait, 0)

    def test_fixed_location_uses_roblox_movement_for_only_first_two_clicks(self):
        class RepeatingContext:
            config = {"afk": {"rate_unit": "cps", "rate_value": 20, "location_mode": "fixed",
                              "location": [120, 240]}}
            stopped = False

            def __init__(self):
                self.clicks = []

            def log(self, message):
                pass

            def click(self, *args, **kwargs):
                self.clicks.append((args, kwargs))

        ctx = RepeatingContext()
        with mock.patch("modes.afk._sleep_interval", side_effect=[True, True, False]):
            AFKMode().run(ctx)

        self.assertEqual(
            [kwargs["roblox_movement"] for _, kwargs in ctx.clicks],
            [True, True, False]
        )

    def test_location_picker_queues_the_next_left_click(self):
        app = main.App.__new__(main.App)
        app.worker = None
        app.location_listener = None
        app.autoclicker_message = mock.Mock()
        app.autoclicker_pick_btn = mock.Mock()
        app.events = queue.Queue()
        listener = mock.Mock()

        with mock.patch.object(main.mouse, "Listener", return_value=listener) as make_listener:
            app._toggle_location_pick()
            callback = make_listener.call_args[1]["on_click"]
            result = callback(120, 240, main.mouse.Button.left, True)

        self.assertFalse(result)
        self.assertEqual(app.events.get_nowait(), ("autoclicker_location", (120, 240)))


class TestMobFarmClickOverlay(unittest.TestCase):
    def test_show_clicks_uses_selected_recording_mode(self):
        app = main.App.__new__(main.App)
        app.current = types.SimpleNamespace(name="Mob Farm")
        app.farm_type = mob_farm.TIMED
        app.option_var = mock.Mock()
        app.option_var.get.return_value = "timed_rec"
        app.clicks_btn = mock.Mock()
        app.overlay = mock.Mock()
        app.log = mock.Mock()
        points = [(100, 200, "1")]

        with mock.patch.object(main, "click_points", return_value=points) as get_points:
            main.App._show_clicks(app)

        get_points.assert_called_once_with("timed_rec", mob_farm.TIMED)
        app.overlay.show.assert_called_once_with(points)

    def test_click_button_stays_visible_for_timed_replay(self):
        app = main.App.__new__(main.App)
        app.worker = None
        app.farm_type = mob_farm.TARGETED
        app.farm_type_var = mock.Mock()
        app.farm_type_btns = {mob_farm.TIMED: mock.Mock(), mob_farm.TARGETED: mock.Mock()}
        app.clicks_btn = mock.Mock()
        app.clicks_btn.winfo_manager.return_value = "pack"
        app._hide_clicks = mock.Mock()
        app._load_options = mock.Mock()

        main.App._set_farm_type(app, mob_farm.TIMED)

        app.clicks_btn.pack_forget.assert_not_called()
        app._hide_clicks.assert_called_once_with()


class TestRaidTabSelection(unittest.TestCase):
    def test_task_switch_uses_separate_route_and_map_name_values(self):
        app = main.App.__new__(main.App)
        app.raid_mode = main.MODES["Raid"]
        app.record_route_mode = main.MODES["Record Route"]
        app.current = app.raid_mode
        app.raid_action = "play"
        app.worker = None
        app.option_values = {}
        app.option_var = mock.Mock()
        app.option_var.get.return_value = "Marines"
        app._hide_clicks = mock.Mock()
        app._build_card = mock.Mock()

        main.App._set_raid_action(app, "record")
        self.assertIs(app._active_mode(), app.record_route_mode)
        self.assertEqual(app.option_values["Raid"], "Marines")

        app.option_var.get.return_value = "New Map"
        main.App._set_raid_action(app, "play")
        self.assertIs(app._active_mode(), app.raid_mode)
        self.assertEqual(app.option_values["Record Route"], "New Map")

        main.App._set_raid_action(app, "home")
        self.assertIs(app._active_mode(), app.raid_mode)
        main.App._set_raid_action(app, "reset_home")
        self.assertIs(app._active_mode(), app.raid_mode)

    def test_saved_raid_route_takes_precedence_over_cached_value(self):
        app = main.App.__new__(main.App)
        app.raid_mode = main.MODES["Raid"]
        app.option_values = {"Raid": "stale"}

        with mock.patch("main.active_profile", return_value="Peter"), \
                mock.patch("main.load_config", return_value={main.SELECTED_RAID_ROUTE: "Saved"}):
            self.assertEqual(main.App._initial_option_value(app, app.raid_mode), "Saved")

    def test_profile_change_clears_cached_raid_route(self):
        app = main.App.__new__(main.App)
        app.raid_mode = main.MODES["Raid"]
        app.current = app.raid_mode
        app.raid_action = "play"
        app.option_values = {"Raid": "previous profile route"}
        app.option_var = mock.Mock()

        main.App._reset_raid_route_for_profile(app)

        self.assertNotIn("Raid", app.option_values)
        app.option_var.set.assert_called_once_with("")

    def test_selected_raid_route_is_saved_without_webhook_config(self):
        app = main.App.__new__(main.App)
        app.raid_mode = main.MODES["Raid"]
        app.current = app.raid_mode
        app.raid_action = "play"
        app.option_var = mock.Mock()
        app.option_var.get.return_value = "Marines"
        config = {"monitor": {"discord_webhook": "preserve elsewhere"}}

        with mock.patch("main.active_profile", return_value="Peter"), \
                mock.patch("main.load_config", return_value=config), \
                mock.patch("main.save_config") as save:
            main.App._save_selected_raid_route(app)

        saved = save.call_args.args[0]
        self.assertEqual(saved[main.SELECTED_RAID_ROUTE], "Marines")
        self.assertNotIn("monitor", saved)

    def test_selected_raid_route_is_not_saved_without_profile(self):
        app = main.App.__new__(main.App)
        app.raid_mode = main.MODES["Raid"]
        app.current = app.raid_mode
        app.raid_action = "play"
        app.option_var = mock.Mock()
        app.option_var.get.return_value = "Marines"

        with mock.patch("main.active_profile", return_value=""), \
                mock.patch("main.save_config") as save:
            main.App._save_selected_raid_route(app)

        save.assert_not_called()

    def test_missing_or_invalid_selected_route_falls_back_to_first_available_route(self):
        class FakeCombobox:
            def __setitem__(self, key, value):
                self.values = value

        with mock.patch.object(main.ttk, "Combobox", FakeCombobox), \
                mock.patch("main.route_names", return_value=["Marines"]):
            for selected in ("", "Removed"):
                app = main.App.__new__(main.App)
                app.raid_mode = main.MODES["Raid"]
                app.current = app.raid_mode
                app.raid_action = "play"
                app.option_widget = FakeCombobox()
                app.option_var = mock.Mock()
                app.option_var.get.return_value = selected
                app.action_var = mock.Mock()
                app.log = mock.Mock()

                main.App._load_options(app)

                app.option_var.set.assert_called_once_with("Marines")

    def test_raid_wandering_toggle_saves_without_webhook_config(self):
        app = main.App.__new__(main.App)
        app.raid_wandering_var = mock.Mock()
        app.raid_wandering_var.get.return_value = False
        app.raid_wandering_enabled = True
        config = {
            "raid": {"fight": {"wander_when_stalled": True}},
            "monitor": {"discord_webhook": "preserve elsewhere"},
        }

        with mock.patch("main.load_config", return_value=config), \
                mock.patch("main.save_config") as save:
            main.App._save_raid_wandering_setting(app)

        saved = save.call_args.args[0]
        self.assertFalse(saved["raid"]["fight"]["wander_when_stalled"])
        self.assertNotIn("monitor", saved)
        self.assertFalse(app.raid_wandering_enabled)


class TestRaidHomeActions(unittest.TestCase):
    def test_try_homing_loads_and_uses_the_selected_raid_home(self):
        settings = {"maps": {"Marines": {"route": "Marines"}}, "home": {"settle_sec": 0.1}}
        ctx = types.SimpleNamespace(action="home", option="Marines", config={"raid": settings},
                                    log=mock.Mock())

        with mock.patch("modes.raid.Homing") as homing_class:
            homing_class.return_value.load.return_value = True
            RaidMode().run(ctx)

        homing_class.assert_called_once_with(ctx, settings["home"])
        homing_class.return_value.prepare_view.assert_called_once_with()
        homing_class.return_value.load.assert_called_once_with("Marines")
        homing_class.return_value.go_home.assert_called_once_with()
        homing_class.return_value.capture.assert_not_called()

    def test_reset_home_captures_current_spot_and_returns_to_it(self):
        settings = {"maps": {"Marines": {"route": "Marines"}}}
        ctx = types.SimpleNamespace(action="reset_home", option="Marines", config={"raid": settings},
                                    log=mock.Mock())

        with mock.patch("modes.raid.Homing") as homing_class:
            homing_class.return_value.capture.return_value = True
            RaidMode().run(ctx)

        homing_class.return_value.prepare_view.assert_called_once_with()
        homing_class.return_value.capture.assert_called_once_with("Marines")
        homing_class.return_value.go_home.assert_called_once_with()

    def test_play_raid_skips_camera_setup_and_homing_for_boss_stage(self):
        raid = RaidMode()
        raid.ensure_auto_attack = mock.Mock()
        raid.raid_over = mock.Mock(return_value=False)
        raid.wait_for_stage = mock.Mock(return_value="OK")
        raid.fight_until_results = mock.Mock(return_value="DONE")
        ctx = types.SimpleNamespace(stopped=False, log=mock.Mock())
        settings = {"reuse_first_stage": False, "stages_per_raid": 2, "cards": {}, "fight": {}}
        segments = [("stage", None), ("stage", None)]

        with mock.patch("modes.raid.load_route", return_value=segments), \
                mock.patch("modes.raid.Homing") as homing_class:
            homing_class.return_value.prepare_view.return_value = True
            homing_class.return_value.load.return_value = True
            result = raid.play_raid(ctx, settings, {}, "Marines", {"route": "Marines"})

        self.assertEqual(result, "DONE")
        self.assertTrue(raid.in_boss_stage)
        raid.ensure_auto_attack.assert_has_calls([
            mock.call(ctx, settings, enabled=False),
            mock.call(ctx, settings),
            mock.call(ctx, settings, enabled=False),
            mock.call(ctx, settings),
        ])
        raid.wait_for_stage.assert_has_calls([mock.call(ctx, settings, {}), mock.call(ctx, settings, {})])
        self.assertEqual(homing_class.return_value.method_calls, [
            mock.call.prepare_view(),
            mock.call.load("Marines"),
            mock.call.go_home(),
            mock.call.prepare_view(),
            mock.call.go_home(),
        ])

    def test_homing_view_scrolls_then_moves_down_under_right_click(self):
        ctx = types.SimpleNamespace(stopped=False, sleep=mock.Mock(return_value=True), _nudge=mock.Mock())
        movement_order = []
        timeline = []
        ctx.sleep.side_effect = lambda seconds, exact=False: timeline.append(("sleep", seconds)) or True
        ctx._nudge.side_effect = lambda *delta: (
            movement_order.append(("nudge", delta)), timeline.append(("nudge", delta))
        )

        class FakeMouse:
            def __init__(self):
                self._position = (320, 240)
                self.position_writes = []
                self.scroll = mock.Mock()

            @property
            def position(self):
                return self._position

            @position.setter
            def position(self, value):
                self.position_writes.append(value)
                timeline.append(("position", value))
                self._position = value

        mouse = FakeMouse()
        input_mock = mock.Mock()
        clock = iter((0.0, 0.1, 0.2, 1.0))
        homing = core.Homing.__new__(core.Homing)
        homing.ctx = ctx
        homing.cfg = dict(core.HOME_DEFAULTS)

        with mock.patch("pynput.mouse.Controller", return_value=mouse), \
                mock.patch("core.time.monotonic", side_effect=lambda: next(clock)), \
                mock.patch("core.pyautogui.size", return_value=(800, 600)), \
                mock.patch("core.inp", input_mock):
            input_mock.PAUSE = 0.02
            input_mock.mouseDown.side_effect = lambda **kwargs: (
                movement_order.append(("mouseDown", kwargs)), timeline.append(("mouseDown", kwargs))
            )
            self.assertTrue(homing.prepare_view())

        self.assertEqual(mouse.scroll.call_args_list, [mock.call(0, -1), mock.call(0, -1)])
        input_mock.mouseDown.assert_called_once_with(button="right")
        self.assertEqual(ctx._nudge.call_args_list, [mock.call(0, 100)] * 20)
        self.assertEqual(movement_order[0], ("mouseDown", {"button": "right"}))
        self.assertEqual(movement_order[1], ("nudge", (0, 100)))
        center = timeline.index(("position", (400, 210)))
        delay = timeline.index(("sleep", 0.5))
        pan = timeline.index(("mouseDown", {"button": "right"}))
        self.assertLess(center, delay)
        self.assertLess(delay, pan)
        self.assertEqual(sum(call.args[1] for call in ctx._nudge.call_args_list), 2000)
        input_mock.mouseUp.assert_called_once_with(button="right")
        self.assertEqual(input_mock.PAUSE, 0.02)
        self.assertEqual(mouse.position_writes, [(400, 210), (320, 240)])

    def test_homing_view_uses_configured_zoom_out_duration(self):
        ctx = types.SimpleNamespace(stopped=False, sleep=mock.Mock(return_value=True), _nudge=mock.Mock())
        homing = core.Homing.__new__(core.Homing)
        homing.ctx = ctx
        homing.cfg = {
            **core.HOME_DEFAULTS,
            "zoom_out_duration_sec": 0.2,
        }
        mouse = mock.Mock(position=(320, 240))
        input_mock = mock.Mock(PAUSE=0.02)
        clock = iter((0.0, 0.1, 0.2))

        with mock.patch("pynput.mouse.Controller", return_value=mouse), \
                mock.patch("core.time.monotonic", side_effect=lambda: next(clock)), \
                mock.patch("core.inp", input_mock):
            self.assertTrue(homing.prepare_view())

        self.assertEqual(mouse.scroll.call_args_list, [mock.call(0, -1)])
        self.assertEqual(ctx.sleep.call_args_list[0], mock.call(0.1, exact=True))

    def test_homing_view_ceil_divides_distance_into_fixed_100_pixel_moves(self):
        ctx = types.SimpleNamespace(stopped=False, sleep=mock.Mock(return_value=True), _nudge=mock.Mock())
        homing = core.Homing.__new__(core.Homing)
        homing.ctx = ctx
        homing.cfg = {
            **core.HOME_DEFAULTS,
            "pan_view_distance_px": 201,
            "pan_view_duration_sec": 0.3,
        }
        mouse = mock.Mock(position=(320, 240))
        input_mock = mock.Mock(PAUSE=0.02)
        clock = iter((0.0, 0.1, 0.2, 1.0))

        with mock.patch("pynput.mouse.Controller", return_value=mouse), \
                mock.patch("core.time.monotonic", side_effect=lambda: next(clock)), \
                mock.patch("core.pyautogui.size", return_value=(3840, 2160)), \
                mock.patch("core.inp", input_mock):
            self.assertTrue(homing.prepare_view())

        self.assertEqual(ctx._nudge.call_args_list, [mock.call(0, 100)] * 3)
        pan_sleeps = [call.args[0] for call in ctx.sleep.call_args_list[-3:]]
        self.assertEqual(len(pan_sleeps), 3)
        for duration in pan_sleeps:
            self.assertAlmostEqual(duration, 0.1)

    def test_record_route_prepares_view_before_capturing_home(self):
        ctx = types.SimpleNamespace(option="Marines", config={"raid": {"cards": {}}},
                                    log=mock.Mock(), stopped=False)

        with mock.patch("modes.record_route.Homing") as homing_class, \
                mock.patch("modes.record_route.HUD"), \
                mock.patch.object(record_route.RaidMode, "ensure_auto_attack", return_value=True):
            homing_class.return_value.capture.return_value = False
            RecordRouteMode().run(ctx)

        self.assertEqual(homing_class.return_value.method_calls, [
            mock.call.prepare_view(),
            mock.call.capture("Marines", defer_save=True),
        ])

    def test_record_route_without_home_skips_camera_and_capture(self):
        class FakeListener:
            def __init__(self, on_press, on_release):
                self.on_press = on_press
                self.on_release = on_release

            def start(self):
                movement = types.SimpleNamespace(char="w")
                self.on_press(movement)
                self.on_release(movement)
                for _ in range(3):
                    self.on_press(record_route.keyboard.Key.f7)
                    self.on_press(record_route.keyboard.Key.f6)
                self.on_press(record_route.keyboard.Key.f6)

            def stop(self):
                pass

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ctx = types.SimpleNamespace(
                option="Marines",
                record_use_home=False,
                config={"raid": {
                    "cards": {"confirm_image": None, "title_image": None},
                    "images": {}, "home": {}, "stages_per_raid": 3, "reuse_first_stage": True,
                }},
                stopped=False, log=mock.Mock(), sleep=mock.Mock(return_value=True),
            )
            with mock.patch("modes.record_route.Homing") as homing_class, \
                    mock.patch("modes.record_route.HUD") as hud_class, \
                    mock.patch("modes.record_route.keyboard.Listener", FakeListener), \
                    mock.patch("modes.record_route.save_dir", return_value=root), \
                    mock.patch.object(record_route.RaidMode, "ensure_auto_attack", return_value=True):
                hud_class.return_value.setup.return_value = True
                RecordRouteMode().run(ctx)

            route = json.loads((root / "Marines" / "Marines.json").read_text(encoding="utf-8"))

        self.assertFalse(route["use_home"])
        homing_class.return_value.prepare_view.assert_not_called()
        homing_class.return_value.capture.assert_not_called()
        homing_class.return_value.go_home.assert_not_called()

    def test_boss_stage_f6_saves_recorded_route_without_homing(self):
        class FakeListener:
            def __init__(self, on_press, on_release):
                self.on_press = on_press
                self.on_release = on_release
                self.stopped = False

            def start(self):
                def tap(key):
                    self.on_press(key)
                    self.on_release(key)

                movement = lambda key: types.SimpleNamespace(char=key)
                for key in ("w", "a", "d"):
                    tap(movement(key))
                    self.on_press(record_route.keyboard.Key.f7)
                tap(movement("w"))
                self.on_press(record_route.keyboard.Key.f6)

            def stop(self):
                self.stopped = True

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ctx = types.SimpleNamespace(
                option="Marines",
                config={"raid": {
                    "cards": {"confirm_image": "next"}, "images": {}, "home": {},
                    "stages_per_raid": 3, "reuse_first_stage": True,
                }},
                stopped=False, log=mock.Mock(), sleep=mock.Mock(return_value=True),
            )
            home_png, home_json = root / "Marines_home.png", root / "Marines_home.json"

            with mock.patch("modes.record_route.Homing") as homing_class, \
                    mock.patch("modes.record_route.HUD") as hud_class, \
                    mock.patch("modes.record_route.keyboard.Listener", FakeListener), \
                    mock.patch("modes.record_route.home_paths", return_value=(home_png, home_json)), \
                    mock.patch("modes.record_route.save_dir", return_value=root), \
                    mock.patch.object(record_route.RaidMode, "ensure_auto_attack") as ensure_auto_attack:
                homing_class.return_value.prepare_view.return_value = True
                homing_class.return_value.capture.return_value = True
                homing_class.return_value.go_home.return_value = True
                homing_class.return_value.save_capture.side_effect = lambda _name, files: (
                    [Path(path).write_bytes(data) for path, data in files.items()] and True
                )
                hud_class.return_value.setup.return_value = True

                RecordRouteMode().run(ctx)

            homing_class.return_value.capture.assert_called_once_with("Marines", defer_save=True)
            homing_class.return_value.save_capture.assert_called_once_with("Marines", mock.ANY)
            self.assertEqual([call[0] for call in homing_class.return_value.method_calls], [
                "prepare_view", "capture", "go_home", "save_capture",
            ])
            route = json.loads((root / "Marines" / "Marines.json").read_text(encoding="utf-8"))
            self.assertEqual(sum(event[1] == "stage" for event in route["events"]), 3)
            self.assertEqual(sum(event[1] == "fight" for event in route["events"]), 1)
            self.assertEqual(
                [(call.args, call.kwargs) for call in ensure_auto_attack.call_args_list
                 if call.args],
                [
                    ((ctx, ctx.config["raid"]), {"enabled": False}),
                    ((ctx, ctx.config["raid"]), {}),
                ],
            )
            ctx.log.assert_any_call("Boss route recorded; saving the route.")

    def test_cancelled_route_recording_preserves_existing_route_and_home(self):
        class FakeListener:
            def __init__(self, on_press, on_release):
                self.on_press = on_press
                self.on_release = on_release

            def start(self):
                movement = types.SimpleNamespace(char="w")
                self.on_press(movement)
                self.on_release(movement)

            def stop(self):
                pass

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            route_dir = root / "Marines"
            route_dir.mkdir()
            route, home_png, home_json = (
                route_dir / "Marines.json", route_dir / "Marines_home.png", route_dir / "Marines_home.json"
            )
            originals = (b"old route", b"old image", b"old calibration")
            for path, data in zip((route, home_png, home_json), originals):
                path.write_bytes(data)
            ctx = types.SimpleNamespace(
                option="Marines", record_use_home=True,
                config={"raid": {
                    "cards": {"confirm_image": "next"}, "images": {}, "home": {},
                    "stages_per_raid": 3, "reuse_first_stage": True,
                }},
                stopped=False, log=mock.Mock(), find=mock.Mock(return_value=None),
                locate_box=mock.Mock(return_value=None),
            )

            def stop_after_first_tick(*_args, **_kwargs):
                ctx.stopped = True
                return False

            ctx.sleep = mock.Mock(side_effect=stop_after_first_tick)
            with mock.patch("modes.record_route.Homing") as homing_class, \
                    mock.patch("modes.record_route.HUD") as hud_class, \
                    mock.patch("modes.record_route.keyboard.Listener", FakeListener), \
                    mock.patch("modes.record_route.save_dir", return_value=root), \
                    mock.patch.object(record_route.RaidMode, "ensure_auto_attack", return_value=True):
                homing_class.return_value.prepare_view.return_value = True
                homing_class.return_value.capture.return_value = True
                homing_class.return_value.go_home.return_value = True
                homing_class.return_value.save_capture.side_effect = lambda _name, files: (
                    [Path(path).write_bytes(data) for path, data in files.items()] and True
                )
                hud_class.return_value.setup.return_value = True
                RecordRouteMode().run(ctx)

            self.assertEqual(tuple(path.read_bytes() for path in (route, home_png, home_json)), originals)
            homing_class.return_value.capture.assert_called_once_with("Marines", defer_save=True)
            homing_class.return_value.save_capture.assert_not_called()
            ctx.log.assert_any_call(
                "Recording cancelled before the boss checkpoint; existing route and home were left unchanged."
            )

    def test_recorded_f7_pause_keeps_event_times_ordered_and_closes_held_keys(self):
        clock = [100.0]

        class FakeListener:
            def __init__(self, on_press, on_release):
                self.on_press = on_press
                self.on_release = on_release

            def start(self):
                w, a = types.SimpleNamespace(char="w"), types.SimpleNamespace(char="a")
                self.on_press(w)
                clock[0] = 101.0
                self.on_press(record_route.keyboard.Key.f7)
                clock[0] = 110.0
                self.on_release(w)
                clock[0] = 111.0
                self.on_press(a)
                clock[0] = 112.0
                self.on_release(a)
                clock[0] = 113.0
                self.on_press(record_route.keyboard.Key.f6)

            def stop(self):
                pass

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ctx = types.SimpleNamespace(
                option="Marines",
                config={"raid": {
                    "cards": {"confirm_image": None, "title_image": None},
                    "images": {}, "home": {}, "stages_per_raid": 1, "reuse_first_stage": False,
                }},
                stopped=False, log=mock.Mock(), sleep=mock.Mock(return_value=True),
            )
            with mock.patch("modes.record_route.Homing") as homing_class, \
                    mock.patch("modes.record_route.HUD") as hud_class, \
                    mock.patch("modes.record_route.keyboard.Listener", FakeListener), \
                    mock.patch("modes.record_route.home_paths", return_value=(root / "home.png", root / "home.json")), \
                    mock.patch("modes.record_route.save_dir", return_value=root), \
                    mock.patch("modes.record_route.time.time", side_effect=lambda: clock[0]), \
                    mock.patch.object(record_route.RaidMode, "ensure_auto_attack", return_value=True):
                homing_class.return_value.prepare_view.return_value = True
                homing_class.return_value.capture.return_value = True
                homing_class.return_value.go_home.return_value = True
                homing_class.return_value.save_capture.side_effect = lambda _name, files: (
                    [Path(path).write_bytes(data) for path, data in files.items()] and True
                )
                hud_class.return_value.setup.return_value = True

                RecordRouteMode().run(ctx)

            events = json.loads(
                (root / "Marines" / "Marines.json").read_text(encoding="utf-8")
            )["events"]

        self.assertEqual([event[1:] for event in events], [
            ["down", "w"], ["up", "w"], ["stage"],
            ["down", "a"], ["up", "a"], ["fight"],
        ])
        times = [event[0] for event in events]
        self.assertEqual(times, sorted(times))
        self.assertEqual(times, [0.0, 1.0, 1.0, 1.0, 2.0, 3.0])

    def test_card_title_triggers_automatic_stage_one_card_handling(self):
        class FakeListener:
            def __init__(self, on_press, on_release):
                self.on_press = on_press
                self.on_release = on_release

            def start(self):
                movement = types.SimpleNamespace(char="w")
                self.on_press(movement)
                self.on_release(movement)

            def stop(self):
                pass

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ctx = types.SimpleNamespace(
                option="Marines",
                config={"raid": {
                    "cards": {"title_image": "card_title", "confirm_image": "next"},
                    "images": {}, "home": {}, "stages_per_raid": 3, "reuse_first_stage": True,
                }},
                stopped=False, log=mock.Mock(), find=mock.Mock(return_value=None),
                locate_box=mock.Mock(side_effect=[(10, 10, 20, 10), None]),
            )
            sleep_count = [0]

            def sleep(*args, **kwargs):
                sleep_count[0] += 1
                if sleep_count[0] >= 2:
                    ctx.stopped = True
                return True

            ctx.sleep = mock.Mock(side_effect=sleep)
            with mock.patch("modes.record_route.Homing") as homing_class, \
                    mock.patch("modes.record_route.HUD") as hud_class, \
                    mock.patch("modes.record_route.keyboard.Listener", FakeListener), \
                    mock.patch("modes.record_route.home_paths", return_value=(root / "home.png", root / "home.json")), \
                    mock.patch("modes.record_route.save_dir", return_value=root), \
                    mock.patch.object(record_route.RaidMode, "wait_for_stage", return_value="OK") as wait_for_stage, \
                    mock.patch.object(record_route.RaidMode, "play_recorded_stage", return_value="OK") as play_stage, \
                    mock.patch.object(record_route.RaidMode, "ensure_auto_attack"):
                homing_class.return_value.prepare_view.return_value = True
                homing_class.return_value.capture.return_value = True
                homing_class.return_value.go_home.return_value = True
                hud_class.return_value.setup.return_value = True
                hud_class.return_value.room_img.return_value = np.zeros((2, 2), dtype=np.uint8)

                RecordRouteMode().run(ctx)

            wait_for_stage.assert_called_once()
            self.assertEqual(play_stage.call_count, 2)
            self.assertEqual(homing_class.return_value.prepare_view.call_count, 3)
            ctx.log.assert_any_call("Card menu detected; taking over card selection and advancing to Stage 2.")
            ctx.log.assert_any_call(
                "Boss stage confirmed. Record your movement; press F6 once at the end to save the route."
            )

    def test_recording_logs_when_counter_returns_to_zero_after_fight_stop(self):
        class FakeListener:
            def __init__(self, on_press, on_release):
                self.on_press = on_press
                self.on_release = on_release

            def start(self):
                movement = types.SimpleNamespace(char="w")
                self.on_press(movement)
                self.on_release(movement)
                self.on_press(record_route.keyboard.Key.f6)
                self.on_release(record_route.keyboard.Key.f6)

            def stop(self):
                pass

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ctx = types.SimpleNamespace(
                option="Marines",
                config={"raid": {
                    "cards": {"confirm_image": None}, "images": {}, "home": {},
                    "stages_per_raid": 3, "reuse_first_stage": True,
                }},
                stopped=False, log=mock.Mock(), _nudge=mock.Mock(),
            )
            sleep_count = [0]

            def sleep(*args, **kwargs):
                sleep_count[0] += 1
                if sleep_count[0] >= 3:
                    ctx.stopped = True
                return True

            ctx.sleep = mock.Mock(side_effect=sleep)
            hud_frames = [np.zeros((1, 1), dtype=np.uint8)] * 2
            with mock.patch("modes.record_route.Homing") as homing_class, \
                    mock.patch("modes.record_route.HUD") as hud_class, \
                    mock.patch("modes.record_route.keyboard.Listener", FakeListener), \
                    mock.patch("modes.record_route.home_paths", return_value=(root / "home.png", root / "home.json")), \
                    mock.patch("modes.record_route.save_dir", return_value=root), \
                    mock.patch("modes.record_route.time.time", side_effect=[i * 0.6 for i in range(1, 200)]), \
                    mock.patch.object(record_route.RaidMode, "ensure_auto_attack"):
                homing_class.return_value.prepare_view.return_value = True
                homing_class.return_value.capture.return_value = True
                homing_class.return_value.go_home.return_value = True
                hud_class.return_value.setup.return_value = True
                hud_class.return_value.enemies_img.side_effect = hud_frames
                hud_class.return_value.enemies_zero.side_effect = [False, True]

                RecordRouteMode().run(ctx)

            self.assertIn(
                mock.call("Room clear: all enemies defeated after fight stop #1."),
                ctx.log.call_args_list,
            )

class TestRaidAutoAttack(unittest.TestCase):
    def test_move_mouse_to_side_uses_stepped_relative_movement(self):
        ctx = types.SimpleNamespace(_nudge=mock.Mock())

        with mock.patch("modes.raid.pyautogui.position", return_value=(320, 240)), \
                mock.patch("modes.raid.pyautogui.size", return_value=(800, 600)), \
                mock.patch("modes.raid.pyautogui.moveTo") as move_to:
            RaidMode.move_mouse_to_side(ctx)

        movements = [call.args for call in ctx._nudge.call_args_list]
        self.assertEqual(sum(dx for dx, _ in movements), 475)
        self.assertEqual(sum(dy for _, dy in movements), -90)
        self.assertTrue(all(max(abs(dx), abs(dy)) <= 100 for dx, dy in movements))
        move_to.assert_not_called()

    def test_card_selection_moves_mouse_away_before_clicking(self):
        raid = RaidMode()
        events = []
        ctx = types.SimpleNamespace(
            locate_box=mock.Mock(side_effect=lambda image: events.append("title") or (10, 10, 20, 10)),
            find=mock.Mock(side_effect=lambda image: events.append("confirm") or (1, 1, 10, 10)),
            sleep=mock.Mock(),
            click=mock.Mock(side_effect=lambda *args, **kwargs: events.append("card click")),
            log=mock.Mock(),
        )
        raid.move_mouse_to_side = mock.Mock(side_effect=lambda _ctx: events.append("mouse away"))
        raid.press_next_stage = mock.Mock(return_value=True)

        with mock.patch("modes.raid.random.randint", return_value=0):
            picked = raid.pick_card(ctx, {
                "cards": {"title_image": "title", "confirm_image": "confirm",
                          "slot_dx": [0.5, 1.5], "slot_dy": 2},
            })

        self.assertTrue(picked)
        self.assertLess(events.index("mouse away"), events.index("card click"))

    def test_auto_attack_can_be_set_to_the_requested_state(self):
        raid = RaidMode()
        raid._auto_last = "unchecked"
        raid.auto_attack_state = mock.Mock(side_effect=[
            ("on", (1, 2, 3, 4), "on"),
            ("off", (1, 2, 3, 4), "off"),
        ])
        ctx = types.SimpleNamespace(press=mock.Mock(), click=mock.Mock(), sleep=mock.Mock(),
                                    log=mock.Mock())

        self.assertTrue(raid.ensure_auto_attack(ctx, {"auto_attack": {"key": "t"}}, enabled=False))

        ctx.press.assert_called_once_with("t")
        ctx.click.assert_not_called()
        raid.auto_attack_state.assert_has_calls([mock.call(ctx, {"key": "t"})] * 2)

    def test_auto_attack_state_must_be_confirmed(self):
        raid = RaidMode()
        raid._auto_last = "unchecked"
        raid.auto_attack_state = mock.Mock(return_value=(None, None, "button hidden"))
        ctx = types.SimpleNamespace(press=mock.Mock(), click=mock.Mock(), sleep=mock.Mock(),
                                    log=mock.Mock())

        self.assertFalse(raid.ensure_auto_attack(ctx, {"auto_attack": {"key": "t"}}, enabled=False))
        ctx.press.assert_not_called()

    def test_play_raid_confirms_off_before_homing_and_on_after(self):
        raid = RaidMode()
        events = []
        raid.ensure_auto_attack = mock.Mock(
            side_effect=lambda *args, **kwargs: events.append(
                "off" if kwargs.get("enabled") is False else "on"
            ) or True
        )
        raid.raid_over = mock.Mock(return_value=False)
        raid.fight_until_results = mock.Mock(return_value="DONE")
        ctx = types.SimpleNamespace(stopped=False, log=mock.Mock())
        settings = {"reuse_first_stage": False, "stages_per_raid": 3, "cards": {}}
        homing = mock.Mock()
        homing.prepare_view.side_effect = lambda: events.append("prepare view") or True
        homing.load.side_effect = lambda *args, **kwargs: events.append("load home") or True
        homing.go_home.side_effect = lambda: events.append("home") or True

        with mock.patch("modes.raid.load_route", return_value=[]), \
                mock.patch("modes.raid.Homing", return_value=homing):
            result = raid.play_raid(ctx, settings, {}, "Marines", {"route": "Marines"})

        self.assertEqual(result, "DONE")
        self.assertEqual(events, ["off", "prepare view", "load home", "home", "on"])

    def test_play_raid_does_not_home_when_auto_attack_off_is_unconfirmed(self):
        raid = RaidMode()
        raid.ensure_auto_attack = mock.Mock(return_value=False)
        ctx = types.SimpleNamespace(stopped=False, log=mock.Mock())
        settings = {"reuse_first_stage": False, "stages_per_raid": 3, "cards": {}}

        with mock.patch("modes.raid.load_route", return_value=[]), \
                mock.patch("modes.raid.Homing") as homing_class:
            result = raid.play_raid(ctx, settings, {}, "Marines", {"route": "Marines"})

        self.assertEqual(result, "AUTO_ATTACK_ERROR")
        homing_class.return_value.prepare_view.assert_not_called()

    def test_remembered_button_resolves_image_paths(self):
        raid = RaidMode()
        raid._auto_box = (10, 10, 20, 20)
        ctx = types.SimpleNamespace(
            grab=mock.Mock(side_effect=[
                np.zeros((20, 20), dtype=np.uint8),
                np.zeros((40, 40, 3), dtype=np.uint8),
            ]),
            config={"debug_images": True},
            log=mock.Mock(),
        )
        images = {"off_image": "off.png", "on_image": "on.png"}

        debug_image = mock.Mock()
        with mock.patch("modes.raid.data_path", return_value=Path("template.png")) as data_path, \
                mock.patch("cv2.imread", return_value=np.zeros((20, 20), dtype=np.uint8)), \
                mock.patch("cv2.resize", side_effect=lambda image, size: image), \
                mock.patch("cv2.matchTemplate", return_value=np.array([[0.95]])), \
                mock.patch("cv2.cvtColor", return_value=np.zeros((40, 40, 3), dtype=np.uint8)), \
                mock.patch("PIL.Image.fromarray", return_value=debug_image) as fromarray:
            raid.auto_attack_state(ctx, images)

        data_path.assert_has_calls([
            mock.call("images", "off.png"),
            mock.call("images", "on.png"),
        ])
        fromarray.assert_called_once()
        debug_image.save.assert_called_once_with(core.ROOT / "tests" / "debug_auto.png")


class TestHoming(unittest.TestCase):
    def test_scenery_mask_excludes_ui_and_character_but_keeps_world(self):
        mask = core._scenery_mask((1000, 1600))

        self.assertEqual(mask[100, 800], 0)
        self.assertEqual(mask[900, 800], 0)
        self.assertEqual(mask[500, 100], 0)
        self.assertEqual(mask[500, 800], 0)
        self.assertEqual(mask[500, 1400], 255)

    def test_scenery_mask_expands_ui_exclusions_for_larger_hud(self):
        mask = core._scenery_mask((1000, 1600), ui_unit=30)

        self.assertEqual(mask[200, 800], 0)
        self.assertEqual(mask[500, 1400], 0)
        self.assertEqual(mask[900, 800], 0)
        self.assertEqual(mask[500, 1100], 255)

    def test_hud_templates_estimate_ui_scale(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = {
                name: Path(directory) / name
                for name in ("skull.png", "pin.png")
            }
            template = np.random.default_rng(42).integers(20, 236, (16, 16), dtype=np.uint8)
            for path in paths.values():
                cv2.imwrite(str(path), template)
            scaled = cv2.resize(template, (24, 24), interpolation=cv2.INTER_CUBIC)
            screen = np.full((120, 200), 100, dtype=np.uint8)
            screen[10:34, 12:36] = scaled

            with mock.patch("core.data_path", side_effect=lambda _, name: paths[name]):
                unit = core._hud_ui_unit(
                    screen, {"enemies_icon": "skull.png", "room_icon": "pin.png"}
                )

        self.assertEqual(unit, 24)

    def test_close_corrections_use_shift_without_jumping(self):
        homing = core.Homing.__new__(core.Homing)
        homing.cfg = {**core.HOME_DEFAULTS, "max_moves": 3}
        homing.cal = {"x_per_sec_D": 0.1, "y_per_sec_W": 0.1}
        homing.ctx = types.SimpleNamespace(stopped=False, sleep=mock.Mock(return_value=True),
                                           log=mock.Mock())
        homing.look = mock.Mock(return_value={
            "x": 0.018, "y": 0.0, "s": 0.0, "n": 40, "spread_x": 0.2, "spread_y": 0.2,
        })
        homing._hold = mock.Mock()

        self.assertFalse(homing.go_home())

        for call in homing._hold.call_args_list:
            plan = call.args[0]
            self.assertIn("shift", plan)
            self.assertNotIn("space", plan)

    def test_home_requires_two_close_readings_and_saves_debug_screenshot(self):
        homing = core.Homing.__new__(core.Homing)
        homing.cfg = dict(core.HOME_DEFAULTS)
        homing.cal = {"x_per_sec_D": 0.1, "y_per_sec_W": 0.1}
        homing.ctx = types.SimpleNamespace(stopped=False, config={"debug_images": True},
                                           sleep=mock.Mock(return_value=True),
                                           log=mock.Mock())
        close = {
            "x": 0.0, "y": 0.0, "s": 0.0, "n": 40, "spread_x": 0.2, "spread_y": 0.2,
        }
        homing.look = mock.Mock(side_effect=[close, close])
        screenshot = mock.Mock()

        with mock.patch.object(core.pyautogui, "screenshot", return_value=screenshot):
            self.assertTrue(homing.go_home())

        self.assertEqual(homing.look.call_count, 2)
        screenshot.save.assert_called_once_with(core.ROOT / "tests" / "debug_home.png")

    def test_home_does_not_save_debug_screenshot_when_disabled(self):
        homing = core.Homing.__new__(core.Homing)
        homing.cfg = dict(core.HOME_DEFAULTS)
        homing.cal = {"x_per_sec_D": 0.1, "y_per_sec_W": 0.1}
        homing.ctx = types.SimpleNamespace(stopped=False, config={"debug_images": False},
                                           sleep=mock.Mock(return_value=True),
                                           log=mock.Mock())
        close = {
            "x": 0.0, "y": 0.0, "s": 0.0, "n": 40, "spread_x": 0.2, "spread_y": 0.2,
        }
        homing.look = mock.Mock(side_effect=[close, close])
        screenshot = mock.Mock()

        with mock.patch.object(core.pyautogui, "screenshot", return_value=screenshot):
            self.assertTrue(homing.go_home())

        screenshot.save.assert_not_called()

    def test_forward_deadband_stops_fine_w_s_oscillation(self):
        homing = core.Homing.__new__(core.Homing)
        homing.cfg = dict(core.HOME_DEFAULTS)
        homing.cal = {"x_per_sec_D": 0.1, "y_per_sec_W": 0.1}
        homing.ctx = types.SimpleNamespace(stopped=False, sleep=mock.Mock(return_value=True),
                                           log=mock.Mock())
        reading = {"x": -0.004, "s": 0.0, "n": 40, "spread_x": 0.2, "spread_y": 0.2}
        homing.look = mock.Mock(side_effect=[
            {**reading, "y": -0.0065},
            {**reading, "y": 0.0114},
        ])
        homing._hold = mock.Mock()

        with mock.patch.object(core.pyautogui, "screenshot", return_value=mock.Mock()):
            self.assertTrue(homing.go_home())

        homing._hold.assert_not_called()

    def test_legacy_home_calibration_probes_forward_translation(self):
        homing = core.Homing.__new__(core.Homing)
        homing.cfg = {**core.HOME_DEFAULTS, "max_moves": 2}
        homing.cal = {"x_per_sec_D": 0.1, "s_per_sec_W": 0.1}
        homing.ctx = types.SimpleNamespace(stopped=False, sleep=mock.Mock(return_value=True),
                                           log=mock.Mock())
        reading = {"x": 0.0, "y": -0.2, "s": -0.01, "n": 40,
                   "spread_x": 0.2, "spread_y": 0.2}
        forward = {**reading, "y": -0.1}
        homing.look = mock.Mock(side_effect=[reading, forward, reading])
        homing._hold = mock.Mock()
        step = core.HOME_DEFAULTS["calibration_step_sec"]

        self.assertFalse(homing.go_home())

        self.assertAlmostEqual(homing.cal["y_per_sec_W"], 0.1 / step)
        self.assertEqual(homing._hold.call_args_list[:2], [mock.call({"w": step}), mock.call({"s": step})])
        self.assertIn("w", homing._hold.call_args_list[2].args[0])

    def test_clustered_hud_matches_are_not_reliable_scenery(self):
        homing = core.Homing.__new__(core.Homing)
        homing.cfg = core.HOME_DEFAULTS

        self.assertFalse(homing._reliable_measurement({
            "n": 41, "spread_x": 0.4, "spread_y": 0.02,
        }))

    def test_low_confidence_match_is_not_reliable_scenery(self):
        homing = core.Homing.__new__(core.Homing)
        homing.cfg = core.HOME_DEFAULTS

        self.assertFalse(homing._reliable_measurement({
            "n": 22, "matches": 54, "spread_x": 0.50, "spread_y": 0.58,
        }))
        self.assertTrue(homing._reliable_measurement({
            "n": 71, "matches": 109, "spread_x": 0.45, "spread_y": 0.23,
        }))

    def test_weak_near_home_match_does_not_trigger_blind_movement(self):
        homing = core.Homing.__new__(core.Homing)
        homing.cfg = {**core.HOME_DEFAULTS, "max_moves": 5}
        homing.cal = {"x_per_sec_D": 0.1, "y_per_sec_W": 0.1}
        homing.ctx = types.SimpleNamespace(stopped=False, sleep=mock.Mock(return_value=True),
                                           log=mock.Mock())
        weak_near = {
            "x": -0.0016, "y": -0.0057, "s": 0.0112, "n": 22, "matches": 54,
            "spread_x": 0.50, "spread_y": 0.58,
        }
        far = {"x": 0.0, "y": -0.2, "s": 0.0, "n": 40, "spread_x": 0.2, "spread_y": 0.2}
        close = {"x": 0.0, "y": 0.0, "s": 0.0, "n": 40, "spread_x": 0.2, "spread_y": 0.2}
        homing.look = mock.Mock(side_effect=[weak_near, far, close, close])
        homing._hold = mock.Mock()

        with mock.patch.object(core.pyautogui, "screenshot", return_value=mock.Mock()):
            self.assertTrue(homing.go_home())

        self.assertEqual(homing.look.call_count, 4)
        self.assertNotIn(mock.call({"w": 0.3, "space": 0.3}), homing._hold.call_args_list)

    def test_starting_out_of_view_retries_without_moving_blindly(self):
        homing = core.Homing.__new__(core.Homing)
        homing.cfg = {**core.HOME_DEFAULTS, "max_moves": 3}
        homing.cal = {"x_per_sec_D": 0.1, "y_per_sec_W": 0.1}
        homing.ctx = types.SimpleNamespace(stopped=False, sleep=mock.Mock(return_value=True),
                                           log=mock.Mock())
        homing.look = mock.Mock(side_effect=[
            {"n": 0},
            {"x": 0.0, "y": 0.0, "s": 0.0, "n": 40, "spread_x": 0.2, "spread_y": 0.2},
            {"x": 0.0, "y": 0.0, "s": 0.0, "n": 40, "spread_x": 0.2, "spread_y": 0.2},
        ])
        homing._hold = mock.Mock()

        with mock.patch.object(core.pyautogui, "screenshot", return_value=mock.Mock()):
            self.assertTrue(homing.go_home())

        homing._hold.assert_not_called()

    def test_unreliable_scenery_retries_five_jump_forwards_before_stopping(self):
        homing = core.Homing.__new__(core.Homing)
        homing.cfg = {**core.HOME_DEFAULTS, "max_moves": 18}
        homing.cal = {"x_per_sec_D": 0.1, "y_per_sec_W": 0.1}
        homing.ctx = types.SimpleNamespace(stopped=False, sleep=mock.Mock(return_value=True),
                                           log=mock.Mock())
        homing.look = mock.Mock(return_value={"n": 0})
        homing._hold = mock.Mock()

        self.assertFalse(homing.go_home())

        self.assertEqual(homing.look.call_count, 18)
        self.assertEqual(
            homing._hold.call_args_list,
            [mock.call({"w": 0.3, "space": 0.3})] * 5,
        )
        homing.ctx.log.assert_any_call(
            "Homing: trying short jump-forward recovery 5/5 to recover scenery tracking."
        )
        homing.ctx.log.assert_any_call(
            "WARNING: homing stopped because scenery could not be tracked safely."
        )

    def test_homing_continues_after_jump_forward_restores_scenery_tracking(self):
        homing = core.Homing.__new__(core.Homing)
        homing.cfg = {**core.HOME_DEFAULTS, "max_moves": 5}
        homing.cal = {"x_per_sec_D": 0.1, "y_per_sec_W": 0.1}
        homing.ctx = types.SimpleNamespace(stopped=False, sleep=mock.Mock(return_value=True),
                                           log=mock.Mock())
        close = {
            "x": 0.0, "y": 0.0, "s": 0.0, "n": 40,
            "spread_x": 0.2, "spread_y": 0.2,
        }
        homing.look = mock.Mock(side_effect=[{"n": 0}] * 3 + [close, close])
        homing._hold = mock.Mock()

        self.assertTrue(homing.go_home())

        homing._hold.assert_called_once_with({"w": 0.3, "space": 0.3})


class TestLeavingCombatSearch(unittest.TestCase):
    def test_search_narrows_and_tracks_after_first_full_screen_match(self):
        ctx = mock.Mock()
        ctx.locate_box.side_effect = [(500, 300, 100, 40), (510, 305, 100, 40)]
        search = mob_farm._LeavingCombatSearch(ctx)

        with mock.patch.object(mob_farm.pyautogui, "size", return_value=(1920, 1080)):
            self.assertEqual(search.find("leaving_combat.png"), (550, 320))
            self.assertEqual(search.find("leaving_combat.png"), (560, 325))

        self.assertEqual(ctx.locate_box.call_args_list, [
            mock.call("leaving_combat.png", region=None),
            mock.call("leaving_combat.png", region=(400, 200, 300, 240)),
        ])

    def test_regional_image_search_scales_coordinates(self):
        with tempfile.TemporaryDirectory() as tmp:
            image_path = Path(tmp) / "leaving_combat.png"
            image_path.write_bytes(b"test")
            ctx = core.Context({"match_confidence": 0.85})
            box = types.SimpleNamespace(left=600, top=300, width=80, height=40)

            with mock.patch.object(core, "data_path", return_value=image_path), \
                    mock.patch.object(core, "SCALE", 2), \
                    mock.patch.object(core.pyautogui, "locateOnScreen", return_value=box) as locate:
                found = ctx.locate_box("leaving_combat.png", region=(10, 20, 100, 80))

            self.assertEqual(found, (300, 150, 40, 20))
            locate.assert_called_once_with(
                str(image_path), confidence=0.85, grayscale=True, region=(20, 40, 200, 160)
            )


class TestWindowGeometry(unittest.TestCase):
    class FakeWindow:
        def __init__(self):
            self.states = []
            self.geometries = []

        def state(self, value):
            self.states.append(value)

        def geometry(self, value):
            self.geometries.append(value)

    def test_saving_geometry_preserves_other_local_preferences(self):
        with tempfile.TemporaryDirectory() as tmp:
            local_path = Path(tmp) / "local.json"
            local_path.write_text('{"profile": "Peter-PC"}', encoding="utf-8")
            with mock.patch.object(core, "LOCAL_PATH", local_path):
                core.save_window_geometry("700x600+30+40", "zoomed")
                self.assertEqual(core.window_geometry(), "700x600+30+40")
                self.assertEqual(core.window_state(), "zoomed")

            self.assertEqual(json.loads(local_path.read_text(encoding="utf-8")), {
                "profile": "Peter-PC",
                "window_geometry": "700x600+30+40",
                "window_state": "zoomed",
            })

    def test_saving_normal_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            local_path = Path(tmp) / "local.json"
            with mock.patch.object(core, "LOCAL_PATH", local_path):
                core.save_window_geometry("700x600+30+40")
                self.assertEqual(core.window_state(), "normal")

    def test_saving_absolute_bounds_for_docked_window(self):
        bounds = (-960, 60, 960, 1020)
        with tempfile.TemporaryDirectory() as tmp:
            local_path = Path(tmp) / "local.json"
            with mock.patch.object(core, "LOCAL_PATH", local_path):
                core.save_window_geometry("600x550+0+0", "normal", bounds)
                self.assertEqual(core.window_bounds(), bounds)

    def test_invalid_local_json_is_not_overwritten_when_saving_geometry(self):
        with tempfile.TemporaryDirectory() as tmp:
            local_path = Path(tmp) / "local.json"
            local_path.write_text("{invalid", encoding="utf-8")
            with mock.patch.object(core, "LOCAL_PATH", local_path):
                with self.assertRaises(json.JSONDecodeError):
                    core.save_window_geometry("700x600+30+40")

            self.assertEqual(local_path.read_text(encoding="utf-8"), "{invalid")

    def test_saved_geometry_must_fit_the_current_virtual_screen(self):
        bounds = (-1920, 0, 3840, 1080)
        self.assertTrue(core.window_geometry_fits_screen("800x600-1500+100", bounds))
        self.assertTrue(core.window_geometry_fits_screen("600x550+-1559+83", bounds))
        self.assertEqual(
            core.window_geometry_for_restore("600x550+-1344+119", bounds),
            "600x550-2664+119",
        )
        self.assertFalse(core.window_geometry_fits_screen("800x600+2000+100", bounds))
        self.assertFalse(core.window_geometry_fits_screen("400x300+100+100", bounds))
        self.assertTrue(core.window_bounds_fits_screen((-960, 60, 960, 1020), bounds))
        self.assertFalse(core.window_bounds_fits_screen((1920, 60, 960, 1020), bounds))
        self.assertTrue(core.window_bounds_fits_screen((-8, -8, 1936, 1096), (0, 0, 1920, 1080)))

    def test_window_restore_fallback_can_preserve_only_fitting_size(self):
        screen_size = (1920, 1080)
        self.assertEqual(core.window_geometry_size("900x700+-1344+119"), (900, 700))
        self.assertTrue(core.window_size_fits_screen((900, 700), screen_size))
        self.assertFalse(core.window_size_fits_screen((2200, 700), screen_size))
        self.assertFalse(core.window_size_fits_screen((500, 300), screen_size))

    def test_invalid_saved_position_keeps_fitting_size_at_default_position(self):
        root = self.FakeWindow()
        with mock.patch.object(main, "_virtual_screen_bounds", return_value=(0, 0, 1920, 1080)), \
                mock.patch.object(main, "_default_screen_size", return_value=(1920, 1080)), \
                mock.patch.object(main, "window_bounds", return_value=(2500, 100, 900, 700)), \
                mock.patch.object(main, "window_geometry", return_value=None):
            main._restore_saved_window(root)

        self.assertEqual(root.states, ["normal"])
        self.assertEqual(root.geometries, ["900x700"])

    def test_invalid_saved_position_resets_size_when_it_cannot_fit(self):
        root = self.FakeWindow()
        with mock.patch.object(main, "_virtual_screen_bounds", return_value=(0, 0, 1920, 1080)), \
                mock.patch.object(main, "_default_screen_size", return_value=(1920, 1080)), \
                mock.patch.object(main, "window_bounds", return_value=(2500, 100, 2200, 700)), \
                mock.patch.object(main, "window_geometry", return_value=None):
            main._restore_saved_window(root)

        self.assertEqual(root.states, ["normal"])
        self.assertEqual(root.geometries, ["600x600"])


def _make_synthetic_icon():
    icon = np.zeros((44, 44, 4), dtype=np.uint8)
    cv2.circle(icon, (22, 22), 18, (255, 255, 255, 255), 3)
    cv2.line(icon, (10, 34), (34, 10), (220, 60, 60, 255), 4)
    cv2.line(icon, (12, 12), (22, 22), (80, 200, 255, 255), 3)
    cv2.rectangle(icon, (16, 16), (28, 28), (255, 220, 100, 255), 2)
    return icon


def _make_cluttered_bg(rng, size=300):
    bg = np.full((size, size), 100, dtype=np.uint8)
    for _ in range(35):
        p1 = tuple(rng.integers(0, size, 2).tolist())
        p2 = tuple(rng.integers(0, size, 2).tolist())
        cv2.line(bg, p1, p2, int(rng.integers(0, 255)), int(rng.integers(1, 4)))
        cv2.rectangle(bg, p1, p2, int(rng.integers(0, 255)), -1)
    return bg


class TestIconMatcher(unittest.TestCase):
    def test_synthetic_cluttered_scale_noise_occlusion(self):
        icon = _make_synthetic_icon()
        with tempfile.TemporaryDirectory() as tmp:
            icon_path = Path(tmp) / "icon.png"
            cv2.imwrite(str(icon_path), icon)
            matcher = IconMatcher(icon_path, min_score=0.5, tolerance=2)

            rng = np.random.default_rng(7)
            pos_scores = []
            neg_scores = []
            elapsed_ms = []

            import time
            for _ in range(80):
                bg = _make_cluttered_bg(rng, 300)
                bg_noisy = np.clip(bg.astype(np.float32) + rng.normal(0, 8, bg.shape), 0, 255).astype(np.uint8)
                t0 = time.perf_counter()
                neg_score, neg_box = matcher.find(bg_noisy)
                elapsed_ms.append((time.perf_counter() - t0) * 1000.0)
                neg_scores.append(neg_score)
                self.assertIsNone(neg_box)

                scale = float(rng.uniform(0.75, 1.5))
                resized = cv2.resize(icon, None, fx=scale, fy=scale)
                ih, iw = resized.shape[:2]
                px = int(rng.integers(10, 290 - iw))
                py = int(rng.integers(10, 290 - ih))
                fg = bg.copy()
                mask = resized[:, :, 3] > 128
                fg[py:py + ih, px:px + iw][mask] = cv2.cvtColor(resized[:, :, :3], cv2.COLOR_BGR2GRAY)[mask]
                # Partial occlusion
                fg[py:py + ih // 4, px:px + iw // 4] = 128
                fg_noisy = np.clip(fg.astype(np.float32) + rng.normal(0, 8, fg.shape), 0, 255).astype(np.uint8)

                pos_score, pos_box = matcher.find(fg_noisy)
                pos_scores.append(pos_score)

            hits = sum(s >= 0.5 for s in pos_scores)
            self.assertGreaterEqual(hits / len(pos_scores), 0.98)
            self.assertGreaterEqual(float(np.percentile(pos_scores, 2)), 0.57)
            self.assertLess(max(neg_scores), 0.45)
            self.assertLess(float(np.mean(elapsed_ms)), 200.0)

    def test_multiple_icon_templates_are_searched(self):
        first = _make_synthetic_icon()
        second = cv2.rotate(first, cv2.ROTATE_90_CLOCKWISE)
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / "first.png", Path(tmp) / "second.png"]
            cv2.imwrite(str(paths[0]), first)
            cv2.imwrite(str(paths[1]), second)
            matcher = IconMatcher(paths, scales=(1.0,), min_score=0.7)

            scene = np.full((120, 120), 100, dtype=np.uint8)
            mask = second[:, :, 3] > 128
            icon_gray = cv2.cvtColor(second[:, :, :3], cv2.COLOR_BGR2GRAY)
            scene[30:74, 40:84][mask] = icon_gray[mask]

            score, box = matcher.find(scene)
            self.assertGreaterEqual(score, 0.7)
            self.assertIsNotNone(box)

    def test_icon_templates_use_file_order_as_priority(self):
        first = _make_synthetic_icon()
        second = np.zeros((44, 44, 4), dtype=np.uint8)
        cv2.rectangle(second, (5, 5), (38, 38), (255, 255, 255, 255), 3)
        cv2.line(second, (8, 8), (35, 35), (255, 255, 255, 255), 3)
        cv2.line(second, (35, 8), (8, 35), (255, 255, 255, 255), 3)
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / "01_primary.png", Path(tmp) / "02_alternate.png"]
            cv2.imwrite(str(paths[0]), first)
            cv2.imwrite(str(paths[1]), second)
            matcher = IconMatcher(paths, scales=(1.0,), min_score=0.7)

            scene = np.full((130, 130), 100, dtype=np.uint8)
            for icon, x, y in ((first, 10, 15), (second, 75, 65)):
                mask = icon[:, :, 3] > 128
                icon_gray = cv2.cvtColor(icon[:, :, :3], cv2.COLOR_BGR2GRAY)
                scene[y:y + 44, x:x + 44][mask] = icon_gray[mask]
            scene[15:26, 10:21] = 100

            score, box = matcher.find(scene)
            self.assertGreaterEqual(score, 0.7)
            self.assertIsNotNone(box)
            self.assertLess(box[0], 60)


class TestProfilePaths(unittest.TestCase):
    def test_attack_search_region_is_400_by_400_around_cursor(self):
        radius = mob_farm.DEFAULTS["enemy_search_radius"]
        with mock.patch.object(mob_farm.pyautogui, "size", return_value=(1920, 1080)):
            self.assertEqual(mob_farm.search_region(960, 540, radius), (760, 340, 400, 400))
            self.assertEqual(mob_farm.search_region(10, 10, radius), (0, 0, 210, 210))

    def test_routes_resolve_from_route_folders_with_profile_precedence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shared_route = root / "shared" / "routes" / "Marines" / "Marines.json"
            shared_only_route = root / "shared" / "routes" / "SharedOnly" / "SharedOnly.json"
            profile_root = root / "profiles" / "active"
            profile_route = profile_root / "routes" / "Marines" / "Marines.json"
            shared_route.parent.mkdir(parents=True)
            shared_only_route.parent.mkdir(parents=True)
            profile_route.parent.mkdir(parents=True)
            shared_route.write_text("[]", encoding="utf-8")
            shared_only_route.write_text("[]", encoding="utf-8")
            profile_route.write_text("[]", encoding="utf-8")

            with mock.patch.object(core, "SHARED_DIR", root / "shared"), \
                    mock.patch.object(core, "profile_dir", return_value=profile_root):
                self.assertEqual(core.route_path("Marines"), profile_route)
                self.assertEqual(core.route_path("Marines.json"), profile_route)
                self.assertEqual(core.route_names(), ["Marines", "SharedOnly"])
                self.assertEqual(core.profile_route_names(), ["Marines"])
                self.assertEqual(core.home_paths("Marines"), (
                    profile_route.parent / "Marines_home.png",
                    profile_route.parent / "Marines_home.json",
                ))
                with mock.patch.object(core, "profile_dir", return_value=None):
                    self.assertEqual(core.route_path("Marines"), shared_route)
                    self.assertEqual(core.profile_route_names(), [])

    def test_profile_home_can_override_home_for_a_shared_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shared_route = root / "shared" / "routes" / "Marines" / "Marines.json"
            profile_root = root / "profiles" / "active"
            profile_home = profile_root / "routes" / "Marines"
            shared_route.parent.mkdir(parents=True)
            shared_route.write_text("[]", encoding="utf-8")
            profile_home.mkdir(parents=True)
            home_png, home_json = profile_home / "Marines_home.png", profile_home / "Marines_home.json"
            home_png.write_bytes(b"home image")
            home_json.write_text("{}", encoding="utf-8")

            with mock.patch.object(core, "SHARED_DIR", root / "shared"), \
                    mock.patch.object(core, "profile_dir", return_value=profile_root):
                self.assertEqual(core.route_path("Marines"), shared_route)
                self.assertEqual(core.home_paths("Marines"), (home_png, home_json))
                self.assertEqual(core.home_paths("Marines", saving=True), (home_png, home_json))

    def test_identical_copied_profile_config_is_not_marked_as_overridden(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile_root = root / "profiles" / "Jamie"
            profile_root.mkdir(parents=True)
            config = {"afk": {"interval_min_sec": 60}, "match_confidence": 0.8}
            (root / "shared").mkdir()
            (root / "shared" / "config.json").write_text(json.dumps(config), encoding="utf-8")
            (profile_root / "config.json").write_text(json.dumps(config), encoding="utf-8")

            with mock.patch.object(core, "SHARED_DIR", root / "shared"), \
                    mock.patch.object(core, "CONFIG_PATH", root / "shared" / "config.json"), \
                    mock.patch.object(core, "profile_dir", return_value=profile_root):
                self.assertEqual(core.load_config(), config)
                self.assertEqual(core.overridden_paths(), set())

    def test_recording_directory_requires_a_profile(self):
        with mock.patch.object(core, "profile_dir", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "Select a profile"):
                core.save_dir("farms")


class TestMobFarmMode(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.profile_root = self.tmp_path / "profiles" / "active"
        self.farms_dir = self.profile_root / "farms"
        self.images_dir = self.tmp_path / "images"
        self.farms_dir.mkdir(parents=True)
        self.images_dir.mkdir()
        cv2.imwrite(str(self.images_dir / "leaving_combat.png"), np.full((20, 40, 3), 200, dtype=np.uint8))

        self.icon = _make_synthetic_icon()
        cv2.imwrite(str(self.images_dir / "attack.png"), self.icon)

        self.auto_attack_check = mock.Mock(return_value=True)
        self.patchers = [
            mock.patch.object(mob_farm, "profile_dir", return_value=self.profile_root),
            mock.patch.object(mob_farm, "save_dir", side_effect=lambda kind: self.profile_root / kind),
            mock.patch.object(mob_farm, "data_path",
                              side_effect=lambda kind, name: self.tmp_path / kind / name),
            mock.patch.object(mob_farm, "inp", mock.MagicMock()),
            mock.patch.object(mob_farm.pyautogui, "size", return_value=(1920, 1080)),
            mock.patch.object(mob_farm.RaidMode, "ensure_auto_attack", self.auto_attack_check),
        ]
        for p in self.patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self.tmp.cleanup()

    def _write_farm(self, name, data):
        (self.farms_dir / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")

    def _scene_with_icon(self):
        bg = _make_cluttered_bg(np.random.default_rng(12), 300)
        ih, iw = self.icon.shape[:2]
        mask = self.icon[:, :, 3] > 128
        bg[120:120 + ih, 120:120 + iw][mask] = cv2.cvtColor(self.icon[:, :, :3], cv2.COLOR_BGR2GRAY)[mask]
        return bg

    def _scene_without_icon(self):
        return _make_cluttered_bg(np.random.default_rng(99), 300)

    def test_timed_playback_checks_pause_during_loop_wait(self):
        ctx = FakeCtx()
        ctx.pause_seconds = 0.0
        ctx.pause_points = []
        ctx.pause_at_safe_point = lambda point, mode: ctx.pause_points.append((point, mode)) or True
        ctx.pause_aware_sleep = lambda seconds, point, mode, exact=False: ctx.sleep(
            seconds, exact=exact
        )

        with mock.patch("modes.mob_farm.time.time", side_effect=lambda: ctx.now):
            mob_farm.MobFarmMode().play_once(ctx, [], 0.2)

        self.assertIn(("next recorded loop", "Mob Farm"), ctx.pause_points)

    def test_play_checks_auto_attack_once_at_start_for_each_farm_type(self):
        raid_settings = {"auto_attack": {"key": "t"}}
        timed_dir = self.farms_dir / mob_farm.TIMED
        timed_dir.mkdir()
        (timed_dir / "timed_rec.json").write_text(json.dumps({
            "name": "timed_rec", "length": 1.0, "events": [],
        }), encoding="utf-8")
        ctx = FakeCtx(config={"raid": raid_settings}, option="timed_rec")
        mode = mob_farm.MobFarmMode()
        with mock.patch.object(mode, "play_timed") as play_timed:
            mode.play(ctx, mob_farm.TIMED)
        self.auto_attack_check.assert_called_once_with(ctx, raid_settings)
        play_timed.assert_called_once()

        self.auto_attack_check.reset_mock()
        self._write_farm("enemy_rec", {"name": "enemy_rec", "clicks": [[500, 500, "left"]]})
        ctx = FakeCtx(config={"raid": raid_settings}, option="enemy_rec")
        ctx.stopped = True
        with mock.patch.object(mode, "_load_enemy_matcher", return_value=None):
            mode.play(ctx, mob_farm.TARGETED)
        self.auto_attack_check.assert_called_once_with(ctx, raid_settings)

    def test_click_points_old_and_new(self):
        self._write_farm("new_rec", {
            "name": "new_rec",
            "recorded": "2026-11-30 12:00",
            "clicks": [[100, 200, "left"], [300, 400, "right"]],
        })
        self._write_farm("old_rec", {
            "name": "old_rec",
            "recorded": "2026-11-28 12:00",
            "length": 2.0,
            "events": [
                [0.1, "mouse_down", "left", 150, 250],
                [0.2, "mouse_up", "left", 150, 250],
                [0.5, "key_down", "q"],
                [0.6, "key_up", "q"],
                [1.0, "mouse_down", "right", 350, 450],
                [1.1, "mouse_up", "right", 350, 450],
            ],
        })
        self.assertEqual(mob_farm.click_points("new_rec"), [(100, 200, "1"), (300, 400, "2 R")])
        self.assertEqual(mob_farm.click_points("old_rec"), [(150, 250, "1"), (350, 450, "2 R")])
        self.assertEqual(mob_farm.click_points("missing"), [])

    def test_timed_replay_click_points_are_available_for_overlay(self):
        timed_dir = self.farms_dir / mob_farm.TIMED
        timed_dir.mkdir()
        (timed_dir / "timed_rec.json").write_text(json.dumps({
            "name": "timed_rec",
            "length": 1.0,
            "events": [
                [0.1, "mouse_down", "left", 100, 200],
                [0.2, "mouse_up", "left", 100, 200],
                [0.5, "mouse_down", "right", 300, 400],
                [0.6, "mouse_up", "right", 300, 400],
            ],
        }), encoding="utf-8")

        self.assertEqual(
            mob_farm.click_points("timed_rec", mob_farm.TIMED),
            [(100, 200, "1"), (300, 400, "2 R")],
        )

    def test_recordings_are_listed_by_mode_without_moving_legacy_files(self):
        self._write_farm("legacy_enemy", {"name": "legacy_enemy", "clicks": [[1, 2, "left"]]})
        self._write_farm("legacy_timed", {"name": "legacy_timed", "events": [], "length": 1})
        (self.farms_dir / "timed").mkdir()
        (self.farms_dir / "timed" / "new_timed.json").write_text(
            json.dumps({"name": "new_timed", "events": [], "length": 1}), encoding="utf-8"
        )
        (self.farms_dir / "targeted").mkdir()
        (self.farms_dir / "targeted" / "new_timed.json").write_text(
            json.dumps({"name": "new_timed", "clicks": [[3, 4, "left"]]}), encoding="utf-8"
        )
        legacy_targeted = self.farms_dir / "enemy" / "old_targeted.json"
        legacy_targeted.parent.mkdir()
        legacy_targeted.write_text(
            json.dumps({"name": "old_targeted", "clicks": [[5, 6, "left"]]}), encoding="utf-8"
        )

        self.assertEqual(mob_farm.farm_names(mob_farm.TARGETED),
                         ["legacy_enemy", "new_timed", "old_targeted"])
        self.assertEqual(mob_farm.farm_names(mob_farm.TIMED), ["legacy_timed", "new_timed"])
        self.assertTrue((self.farms_dir / "legacy_enemy.json").exists())
        self.assertEqual(mob_farm.recording_path("new_timed", mob_farm.TIMED),
                         self.farms_dir / "timed" / "new_timed.json")
        self.assertEqual(mob_farm.recording_path("new_timed", mob_farm.TARGETED),
                         self.farms_dir / "targeted" / "new_timed.json")
        self.assertEqual(mob_farm.recording_path("old_targeted", mob_farm.TARGETED), legacy_targeted)

    def test_farms_are_profile_only(self):
        profile_recording = self.farms_dir / "targeted" / "profile_farm.json"
        profile_recording.parent.mkdir()
        profile_recording.write_text(
            json.dumps({"name": "profile_farm", "clicks": [[3, 4, "right"]]}), encoding="utf-8"
        )
        shared_recording = self.tmp_path / "farms" / "targeted" / "shared_farm.json"
        shared_recording.parent.mkdir(parents=True)
        shared_recording.write_text(
            json.dumps({"name": "shared_farm", "clicks": [[1, 2, "left"]]}), encoding="utf-8"
        )

        self.assertEqual(mob_farm.recording_path("profile_farm", mob_farm.TARGETED), profile_recording)
        self.assertEqual(mob_farm.click_points("profile_farm"), [(3, 4, "1 R")])
        self.assertEqual(mob_farm.farm_names(mob_farm.TARGETED), ["profile_farm"])
        with mock.patch.object(mob_farm, "profile_dir", return_value=None):
            self.assertEqual(mob_farm.farm_names(mob_farm.TARGETED), [])
            self.assertIsNone(mob_farm.recording_path("shared_farm", mob_farm.TARGETED))
            self.assertEqual(mob_farm.click_points("shared_farm"), [])

    def test_image_guide_includes_profile_captures_for_mob_farm(self):
        steps = guide_steps({
            "mob_farm": {"image": "leaving_combat.png", "enemy_image": "attack_icons/attack.png"}
        })
        self.assertIn("leaving_combat.png", [step["file"] for step in steps])
        self.assertIn("attack_icons/attack.png", [step["file"] for step in steps])
        target_step = next(step for step in steps if step["title"] == "Mob target icon")
        self.assertEqual(target_step["kind"], "attack_icons")

    def test_adding_attack_icon_uses_next_free_profile_variant_path(self):
        icon_dir = self.profile_root / "images" / "attack_icons"
        icon_dir.mkdir(parents=True)
        (icon_dir / "attack.png").touch()
        (icon_dir / "attack_2.png").touch()

        with mock.patch("onboarding.profile_dir", return_value=self.profile_root):
            path = next_attack_icon_path("attack_icons/attack.png")
            legacy_path = next_attack_icon_path("attack.png")

        self.assertEqual(path, icon_dir / "attack_3.png")
        self.assertEqual(legacy_path, icon_dir / "attack_3.png")

    def test_attack_icon_paths_include_profile_shared_and_legacy_images(self):
        profile_icons = self.profile_root / "images" / "attack_icons"
        shared_root = self.tmp_path / "shared"
        shared_icons = shared_root / "images" / "attack_icons"
        profile_icons.mkdir(parents=True)
        shared_icons.mkdir(parents=True)
        profile_image = profile_icons / "profile.png"
        profile_earlier = profile_icons / "a_profile.png"
        shared_image = shared_icons / "shared.png"
        cv2.imwrite(str(profile_image), self.icon)
        cv2.imwrite(str(profile_earlier), self.icon)
        cv2.imwrite(str(shared_image), self.icon)

        with mock.patch.object(mob_farm, "SHARED_DIR", shared_root):
            paths = mob_farm.attack_icon_paths("attack_icons/attack.png")

        self.assertEqual(paths, [profile_earlier, profile_image, shared_image, self.images_dir / "attack.png"])

    def test_attack_icon_threshold_uses_the_configured_value(self):
        ctx = FakeCtx(config={"mob_farm": {"enemy_min_score": 0.5}})
        with mock.patch.object(mob_farm, "attack_icon_paths", return_value=[self.images_dir / "attack.png"]):
            matcher = mob_farm.MobFarmMode._load_enemy_matcher(
                ctx, {"enemy_check": True, "enemy_image": "attack_icons/attack.png", "enemy_min_score": 0.5}
            )
        self.assertEqual(matcher.min_score, 0.5)

    def test_record_saves_to_active_profile_farm_folder(self):
        profile_farms = self.tmp_path / "profiles" / "active" / "farms"
        ctx = FakeCtx(option="profile_farm")

        class FakeListener:
            def __init__(self, on_click):
                self.on_click = on_click

            def start(self):
                self.on_click(100, 200, mob_farm.mouse.Button.left, True)
                ctx.stopped = True

            def stop(self):
                pass

        with mock.patch.object(mob_farm, "save_dir", return_value=profile_farms), \
                mock.patch.object(mob_farm.mouse, "Listener", FakeListener):
            mob_farm.MobFarmMode().record(ctx, mob_farm.TARGETED)

        self.assertTrue((profile_farms / "targeted" / "profile_farm.json").is_file())

    def test_mob_already_there_and_banner_still_visible(self):
        self._write_farm("farm1", {"name": "farm1", "clicks": [[500, 500, "left"]]})
        # Banner is visible right after click for 2 polls, then disappears, then reappears on kill
        find_seq = iter([(10, 10), (10, 10), None, None, (10, 10)])

        def fake_find(_img):
            try:
                return next(find_seq)
            except StopIteration:
                ctx.stopped = True
                return (10, 10)

        mob_scene = self._scene_with_icon()
        ctx = FakeCtx(
            config={"mob_farm": {"clear_wait_sec": 5, "combat_timeout_sec": 10}},
            option="farm1",
            grab_fn=lambda _r: mob_scene,
            find_fn=fake_find,
        )

        orig_sleep = ctx.sleep

        def sleep_and_stop_after_loop(sec, exact=False):
            ok = orig_sleep(sec, exact=exact)
            if any("Loop 1 done" in l for l in ctx.logs):
                ctx.stopped = True
                return False
            return ok

        ctx.sleep = sleep_and_stop_after_loop
        with mock.patch("modes.mob_farm.time.time", side_effect=lambda: ctx.now):
            mob_farm.MobFarmMode().play(ctx)

        self.assertIn("Mob 1/1: clicking x=500, y=500", ctx.logs)
        self.assertIn("Mob 1 down", ctx.logs)
        self.assertIn("Loop 1 done", ctx.logs)
        self.assertLess(ctx.now, 1005.0)
        # Ensure it didn't prematurely count the initial visible banner as a kill
        self.assertEqual(sum("Mob 1 down" in l for l in ctx.logs), 1)

    def test_post_click_wait_finishes_before_leaving_combat_search(self):
        self._write_farm("farm1", {"name": "farm1", "clicks": [[500, 500, "left"]]})
        search_times = []
        click_times = []
        ctx = FakeCtx(
            config={"mob_farm": {"enemy_check": False, "post_click_wait_sec": 3}},
            option="farm1",
            find_fn=lambda _image: search_times.append(ctx.now) or (
                None if len(search_times) == 1 else (10, 10)
            ),
        )
        original_log = ctx.log

        def log_and_stop(msg):
            original_log(msg)
            if msg.startswith("Mob 1/1: clicking"):
                click_times.append(ctx.now)
            elif msg == "Loop 1 done":
                ctx.stopped = True

        ctx.log = log_and_stop
        with mock.patch("modes.mob_farm.time.time", side_effect=lambda: ctx.now):
            mob_farm.MobFarmMode().play(ctx)

        self.assertEqual(len(search_times), 2)
        self.assertGreaterEqual(search_times[0] - click_times[0], 3)

    def test_mob_respawns_after_a_few_checks(self):
        self._write_farm("farm1", {"name": "farm1", "clicks": [[500, 500, "left"]]})
        empty_scene = self._scene_without_icon()
        mob_scene = self._scene_with_icon()
        grabs = iter([empty_scene, empty_scene, mob_scene])
        find_calls = 0

        def fake_find(_img):
            nonlocal find_calls
            find_calls += 1
            return None if find_calls == 1 else (10, 10)

        ctx = FakeCtx(
            config={"mob_farm": {"respawn_wait_sec": 10}},
            option="farm1",
            grab_fn=lambda _r: next(grabs, mob_scene),
            find_fn=fake_find,
        )

        def check_loop():
            if any("Loop 1 done" in l for l in ctx.logs):
                ctx.stopped = True

        orig_log = ctx.log

        def log_and_stop(msg):
            orig_log(msg)
            check_loop()

        ctx.log = log_and_stop
        with mock.patch("modes.mob_farm.time.time", side_effect=lambda: ctx.now):
            mob_farm.MobFarmMode().play(ctx)

        wait_logs = [l for l in ctx.logs if "waiting for respawn" in l]
        self.assertEqual(len(wait_logs), 1)  # logged once
        self.assertIn("Mob 1/1: clicking x=500, y=500", ctx.logs)
        self.assertIn("Loop 1 done", ctx.logs)

    def test_respawn_checks_have_no_one_second_wait_and_log_once(self):
        ctx = FakeCtx()
        matcher = mock.Mock()
        matcher.find.side_effect = [(0.4, None), (0.8, (10, 10))]
        mode = mob_farm.MobFarmMode()
        settings = {
            "respawn_wait_sec": 5,
            "hover_settle_sec": 0.1,
            "enemy_search_radius": 200,
        }

        with mock.patch.object(mode, "_move"), \
                mock.patch("modes.mob_farm.time.time", side_effect=lambda: ctx.now):
            found = mode._wait_for_mob(ctx, matcher, 500, 500, settings, 1, 1)

        self.assertTrue(found)
        self.assertEqual(ctx.sleeps, [0.1, 0.1])
        self.assertEqual(sum("waiting for respawn" in log for log in ctx.logs), 1)

    def test_respawn_search_does_not_start_checks_after_timeout(self):
        ctx = FakeCtx()
        matcher = mock.Mock()
        matcher.find.return_value = (0.4, None)
        mode = mob_farm.MobFarmMode()
        settings = {
            "respawn_wait_sec": 1,
            "hover_settle_sec": 0.1,
            "enemy_search_radius": 200,
        }

        def move_then_advance_time(*_args):
            ctx.now += 0.6

        with mock.patch.object(mode, "_move", side_effect=move_then_advance_time), \
                mock.patch("modes.mob_farm.time.time", side_effect=lambda: ctx.now):
            found = mode._wait_for_mob(ctx, matcher, 500, 500, settings, 1, 1)

        self.assertFalse(found)
        matcher.find.assert_called_once()

    def test_leaving_combat_search_polls_after_a_tenth_second(self):
        ctx = FakeCtx(find_fn=lambda _image: None if len(ctx.sleeps) == 0 else (10, 10))

        with mock.patch("modes.mob_farm.time.time", side_effect=lambda: ctx.now):
            found = mob_farm.MobFarmMode._wait_for(ctx, "leaving_combat.png", True, 1)

        self.assertTrue(found)
        self.assertEqual(ctx.sleeps, [0.1])

    def test_mob_never_respawns_is_skipped(self):
        self._write_farm("farm2", {"name": "farm2", "clicks": [[400, 400, "left"], [800, 600, "left"]]})
        empty_scene = self._scene_without_icon()
        mob_scene = self._scene_with_icon()

        def grab_by_region(region):
            # Mob 1 around x=400 is empty; Mob 2 around x=800 has the icon
            return empty_scene if region[0] < 500 else mob_scene

        find_calls = 0

        def fake_find(_img):
            nonlocal find_calls
            find_calls += 1
            return None if find_calls == 1 else (10, 10)

        ctx = FakeCtx(
            config={"mob_farm": {"respawn_wait_sec": 2}},
            option="farm2",
            grab_fn=grab_by_region,
            find_fn=fake_find,
        )

        orig_log = ctx.log

        def log_and_stop(msg):
            orig_log(msg)
            if "Loop 1 done" in msg:
                ctx.stopped = True

        ctx.log = log_and_stop
        with mock.patch("modes.mob_farm.time.time", side_effect=lambda: ctx.now):
            mob_farm.MobFarmMode().play(ctx)

        self.assertFalse(any("clicking x=400, y=400" in l for l in ctx.logs))
        self.assertTrue(any("skipping" in l for l in ctx.logs))
        self.assertIn("Mob 2/2: clicking x=800, y=600", ctx.logs)
        self.assertIn("Loop 1 done", ctx.logs)

    def test_missing_enemy_image_disables_check_and_continues(self):
        (self.images_dir / "attack.png").unlink()
        self._write_farm("farm1", {"name": "farm1", "clicks": [[500, 500, "left"]]})
        find_seq = iter([None, (10, 10)])
        ctx = FakeCtx(
            config={},
            option="farm1",
            find_fn=lambda _img: next(find_seq, (10, 10)),
        )
        orig_log = ctx.log
        ctx.log = lambda msg: (orig_log(msg), setattr(ctx, "stopped", True) if "Loop 1 done" in msg else None)

        with mock.patch.object(mob_farm, "attack_icon_paths", return_value=[]), \
                mock.patch("modes.mob_farm.time.time", side_effect=lambda: ctx.now):
            mob_farm.MobFarmMode().play(ctx)

        self.assertTrue(any("Enemy check off" in l for l in ctx.logs))
        self.assertIn("Mob 1/1: clicking x=500, y=500", ctx.logs)
        self.assertIn("Loop 1 done", ctx.logs)

    def test_missing_leaving_combat_image_stops(self):
        (self.images_dir / "leaving_combat.png").unlink()
        self._write_farm("farm1", {"name": "farm1", "clicks": [[500, 500, "left"]]})
        ctx = FakeCtx(option="farm1")
        mob_farm.MobFarmMode().play(ctx)
        self.assertTrue(any("Error: images/leaving_combat.png is missing" in l for l in ctx.logs))
        self.assertFalse(any("clicking" in l for l in ctx.logs))

    def test_old_timed_recording_plays_old_way(self):
        self._write_farm("legacy", {
            "name": "legacy",
            "length": 0.1,
            "events": [[0.01, "mouse_down", "left", 100, 100], [0.05, "mouse_up", "left", 100, 100]],
        })
        ctx = FakeCtx(option="legacy")
        ctx.farm_type = mob_farm.TIMED
        orig_log = ctx.log
        ctx.log = lambda msg: (orig_log(msg), setattr(ctx, "stopped", True) if "Loop 1 done" in msg else None)
        with mock.patch("modes.mob_farm.time.time", side_effect=lambda: ctx.now):
            mob_farm.MobFarmMode().play(ctx, ctx.farm_type)
        self.assertTrue(any("Playing timed recording" in l for l in ctx.logs))
        self.assertIn("Loop 1 done", ctx.logs)

    def test_record_saves_clicks_only_and_skips_empty(self):
        captured = {}

        class FakeListener:
            def __init__(self, on_click):
                captured["on_click"] = on_click

            def start(self):
                captured["on_click"](1650, 272, mob_farm.mouse.Button.left, True)
                captured["on_click"](1650, 272, mob_farm.mouse.Button.left, False)
                captured["on_click"](800, 400, mob_farm.mouse.Button.right, True)
                ctx.stopped = True

            def stop(self):
                pass

        ctx = FakeCtx(option="my_spot")
        with mock.patch.object(mob_farm.mouse, "Listener", FakeListener):
            mob_farm.MobFarmMode().record(ctx)

        saved = json.loads((self.farms_dir / "targeted" / "my_spot.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["name"], "my_spot")
        self.assertEqual(saved["clicks"], [[1650, 272, "left"], [800, 400, "right"]])
        self.assertNotIn("events", saved)
        self.assertTrue(any("Click #1 detected at x=1650, y=272" in l for l in ctx.logs))
        self.assertTrue(any("Click #2 detected (right) at x=800, y=400" in l for l in ctx.logs))

        class EmptyListener:
            def __init__(self, on_click):
                pass

            def start(self):
                ctx_empty.stopped = True

            def stop(self):
                pass

        ctx_empty = FakeCtx(option="empty_spot")
        with mock.patch.object(mob_farm.mouse, "Listener", EmptyListener):
            mob_farm.MobFarmMode().record(ctx_empty)
        self.assertFalse((self.farms_dir / "targeted" / "empty_spot.json").exists())

    def test_targeted_recording_ignores_clicks_inside_the_app_window(self):
        class FakeListener:
            def __init__(self, on_click):
                self.on_click = on_click

            def start(self):
                self.on_click(200, 150, mob_farm.mouse.Button.left, True)
                self.on_click(500, 150, mob_farm.mouse.Button.left, True)
                ctx.stopped = True

            def stop(self):
                pass

        ctx = FakeCtx(option="outside_only")
        ctx.excluded_click_region = (100, 100, 300, 200)
        with mock.patch.object(mob_farm.mouse, "Listener", FakeListener):
            mob_farm.MobFarmMode().record(ctx)

        saved = json.loads((self.farms_dir / "targeted" / "outside_only.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["clicks"], [[500, 150, "left"]])
        self.assertFalse(any("x=200, y=150" in line for line in ctx.logs))

    def test_timed_recording_uses_separate_directory_and_saves_timing_events(self):
        class FakeKeyboardListener:
            def __init__(self, on_press, on_release):
                self.on_press = on_press
                self.on_release = on_release

            def start(self):
                self.on_press(types.SimpleNamespace(vk=ord("W")))
                self.on_release(types.SimpleNamespace(vk=ord("W")))

            def stop(self):
                pass

        class FakeMouseListener:
            def __init__(self, on_click):
                self.on_click = on_click

            def start(self):
                self.on_click(1650, 272, mob_farm.mouse.Button.left, True)
                self.on_click(1650, 272, mob_farm.mouse.Button.left, False)
                self.on_click(800, 400, mob_farm.mouse.Button.left, True)
                self.on_click(800, 400, mob_farm.mouse.Button.left, False)
                ctx.stopped = True

            def stop(self):
                pass

        ctx = FakeCtx(option="same_name")
        ctx.excluded_click_region = (1500, 200, 300, 150)
        ctx.farm_type = mob_farm.TIMED
        with mock.patch.object(mob_farm.keyboard, "Listener", FakeKeyboardListener), \
                mock.patch.object(mob_farm.mouse, "Listener", FakeMouseListener):
            mob_farm.MobFarmMode().record(ctx, ctx.farm_type)

        timed_path = self.farms_dir / "timed" / "same_name.json"
        saved = json.loads(timed_path.read_text(encoding="utf-8"))
        self.assertIn("length", saved)
        self.assertEqual([event[1] for event in saved["events"]],
                         ["key_down", "key_up", "mouse_down", "mouse_up"])
        self.assertFalse((self.farms_dir / "targeted" / "same_name.json").exists())

    def test_missing_mob_farm_config_uses_defaults(self):
        self._write_farm("farm1", {"name": "farm1", "clicks": [[500, 500, "left"]]})
        mob_scene = self._scene_with_icon()
        find_seq = iter([None, (10, 10)])
        ctx = FakeCtx(
            config={},
            option="farm1",
            grab_fn=lambda _r: mob_scene,
            find_fn=lambda _img: next(find_seq, (10, 10)),
        )
        orig_log = ctx.log
        ctx.log = lambda msg: (orig_log(msg), setattr(ctx, "stopped", True) if "Loop 1 done" in msg else None)
        with mock.patch("modes.mob_farm.time.time", side_effect=lambda: ctx.now):
            mob_farm.MobFarmMode().play(ctx)
        self.assertIn("Mob 1 down", ctx.logs)
        self.assertIn("Loop 1 done", ctx.logs)


class TestCardPriority(unittest.TestCase):
    @staticmethod
    def card_picture(name, scale):
        """A fake card name: pale text with a dark outline on a blue card, shown at `scale`."""
        rgb = np.zeros((120, 520, 3), np.uint8)
        rgb[:] = (20, 60, 140)
        cv2.putText(rgb, name, (20, 80), cv2.FONT_HERSHEY_DUPLEX, 1.6, (10, 10, 30), 9)
        cv2.putText(rgb, name, (20, 80), cv2.FONT_HERSHEY_DUPLEX, 1.6, (215, 220, 255), 3)
        if scale == 1.0:
            return rgb
        return cv2.resize(rgb, None, fx=scale, fy=scale,
                          interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)

    def test_names_match_at_other_screen_sizes(self):
        import cards
        names = ["Double Dose", "Giant Slayer", "Mend", "No Respite"]
        library = [(n, cards.normalise(self.card_picture(n, 1.0))) for n in names]
        for scale in (0.5, 0.75, 1.5):
            for n in names:
                found, score, _ = cards.identify(cards.normalise(self.card_picture(n, scale)), library, 0.85)
                self.assertEqual(found, n, f"{n} at {scale}: {score:.2f}")

    def test_choose_follows_priority(self):
        import cards
        seen = [{"name": "Mend"}, {"name": "Double Dose"}]
        self.assertEqual(cards.choose(seen, ["Double Dose", "Mend"]), 1)
        self.assertEqual(cards.choose(seen, ["mend"]), 0)
        self.assertIsNone(cards.choose(seen, ["Showdown"]))
        self.assertIsNone(cards.choose([{"name": None}, {"name": None}], ["Mend"]))

    def test_pick_card_clicks_the_ranked_card(self):
        raid = RaidMode()
        ctx = types.SimpleNamespace(
            locate_box=mock.Mock(return_value=(100, 100, 100, 20)),
            find=mock.Mock(return_value=(1, 1)), sleep=mock.Mock(), click=mock.Mock(), log=mock.Mock(),
        )
        raid.move_mouse_to_side = mock.Mock()
        raid.press_next_stage = mock.Mock(return_value=True)
        seen = [{"name": "Mend", "score": 0.97, "guess": "Mend", "norm": None},
                {"name": "Double Dose", "score": 0.95, "guess": "Double Dose", "norm": None}]
        with mock.patch("modes.raid.cards.read_cards", return_value=seen):
            self.assertTrue(raid.pick_card(ctx, {"cards": {
                "title_image": "t", "confirm_image": "c", "slot_dx": [-1, 1], "slot_dy": 1,
                "priority": ["Double Dose"], "collect": False}}))
        x, y = ctx.click.call_args[0][:2]
        self.assertEqual((x, y), (250, 210))

    def test_delete_card_removes_name_variants_and_full_picture(self):
        import cards
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shared_cards = root / "shared" / "cards"
            profile_cards = root / "profiles" / "P" / "cards"
            for directory in (shared_cards, profile_cards):
                (directory / "full").mkdir(parents=True)
                (directory / "Second Wind.png").write_bytes(b"name")
                (directory / "Second Wind (2).png").write_bytes(b"variant")
                (directory / "full" / "Second Wind.png").write_bytes(b"full")

            with mock.patch.object(cards, "LIBRARY_DIR", shared_cards), \
                    mock.patch.object(cards, "profile_dir", return_value=root / "profiles" / "P"):
                removed = cards.delete_card("Second Wind")
                self.assertEqual(removed, 6)
                self.assertEqual(cards.known_names(), [])

    def test_rename_card_renames_all_name_variants_and_full_pictures(self):
        import cards
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shared_cards = root / "shared" / "cards"
            profile_cards = root / "profiles" / "P" / "cards"
            for directory in (shared_cards, profile_cards):
                (directory / "full").mkdir(parents=True)
                (directory / "full" / "Second Wind.png").write_bytes(b"full")
            for directory, filename, content in (
                (shared_cards, "Second Wind.png", b"name"),
                (shared_cards, "Second Wind (2).png", b"variant"),
                (profile_cards, "Second Wind (3).png", b"profile variant"),
            ):
                (directory / filename).write_bytes(content)

            with mock.patch.object(cards, "LIBRARY_DIR", shared_cards), \
                    mock.patch.object(cards, "profile_dir", return_value=root / "profiles" / "P"):
                self.assertEqual(cards.rename_card("Second Wind", "Quickstep"), "Quickstep")
                self.assertEqual(cards.known_names(), ["Quickstep"])
                self.assertEqual((shared_cards / "Quickstep.png").read_bytes(), b"name")
                self.assertEqual((shared_cards / "Quickstep (2).png").read_bytes(), b"variant")
                self.assertEqual((profile_cards / "Quickstep (3).png").read_bytes(), b"profile variant")
                self.assertEqual((shared_cards / "full" / "Quickstep.png").read_bytes(), b"full")
                self.assertEqual((profile_cards / "full" / "Quickstep.png").read_bytes(), b"full")

    def test_rename_card_rejects_an_existing_name_without_changing_files(self):
        import cards
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / "shared" / "cards"
            library.mkdir(parents=True)
            (library / "Second Wind.png").write_bytes(b"old")
            (library / "Quickstep.png").write_bytes(b"existing")

            with mock.patch.object(cards, "LIBRARY_DIR", library), \
                    mock.patch.object(cards, "profile_dir", return_value=None):
                with self.assertRaisesRegex(ValueError, "already exists"):
                    cards.rename_card("Second Wind", "Quickstep")

            self.assertEqual((library / "Second Wind.png").read_bytes(), b"old")
            self.assertEqual((library / "Quickstep.png").read_bytes(), b"existing")

    def test_cards_tab_rename_updates_ranked_order_but_not_unranked_priority(self):
        import cards_tab
        for priority, expected, should_save in (
            (["First", "Second Wind", "Third"], ["First", "Quickstep", "Third"], True),
            (["First", "Third"], ["First", "Third"], False),
        ):
            with self.subTest(ranked=should_save):
                tab = cards_tab.CardsTab.__new__(cards_tab.CardsTab)
                tab.root = mock.sentinel.root
                tab.C = {"green": "green"}
                tab.app = types.SimpleNamespace(log=mock.Mock())
                tab.render = mock.Mock()
                config = {"raid": {"cards": {"priority": list(priority)}}}
                with mock.patch.object(cards_tab.simpledialog, "askstring", return_value="Quickstep"), \
                        mock.patch.object(cards_tab.cards, "rename_card", return_value="Quickstep") as rename, \
                        mock.patch.object(cards_tab, "load_config", return_value=config), \
                        mock.patch.object(cards_tab, "save_config", return_value=Path("P/config.json")) as save:
                    tab.rename_card("Second Wind")

                rename.assert_called_once_with("Second Wind", "Quickstep")
                self.assertEqual(config["raid"]["cards"]["priority"], expected)
                self.assertEqual(save.called, should_save)
                tab.app.log.assert_called_once()
                tab.render.assert_called_once()

    def test_unknown_cards_are_saved_once_and_can_be_named(self):
        import cards
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(cards, "LIBRARY_DIR", root / "shared" / "cards"), \
                    mock.patch.object(cards, "profile_dir", return_value=root / "profiles" / "P"):
                rgb = self.card_picture("Second Wind", 1.0)
                card = {"norm": cards.normalise(rgb), "full": rgb}
                first = cards.save_capture(card, 0.85)
                self.assertIsNotNone(first)
                self.assertIsNone(cards.save_capture(card, 0.85))  # same card already waiting
                self.assertTrue(cards.full_picture(first).is_file())
                self.assertEqual(cards.list_captures(), [first])
                name, out = cards.add_to_library(first, "second wind")
                self.assertEqual(name, "second wind")
                self.assertEqual(cards.list_captures(), [])
                self.assertEqual(cards.known_names(), ["second wind"])
                self.assertIsNotNone(cards.card_picture("Second Wind"))  # whole card kept for the Cards tab
                again = cards.save_capture({"norm": cards.normalise(self.card_picture("Second Wind", 0.6)),
                                            "full": rgb}, 0.85)
                self.assertEqual(cards.add_to_library(again, "Second Wind")[1].name, "second wind (2).png")
                self.assertEqual(cards.load_library()[0][0], "second wind")


if __name__ == "__main__":
    unittest.main()
