"""Unit and synthetic acceptance tests for IconMatcher and MobFarmMode."""

import json
import queue
import sys
import tempfile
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
from onboarding import guide_steps  # noqa: E402
from modes.afk import AFKMode, click_interval_seconds, normalize_click_rate  # noqa: E402
from modes import mob_farm  # noqa: E402
from modes.raid import RaidMode  # noqa: E402
from modes.record_route import RecordRouteMode  # noqa: E402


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


class TestRaidStageTransition(unittest.TestCase):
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
        mode.ensure_auto_attack.assert_called_once()


class TestContextClick(unittest.TestCase):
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


class TestAlwaysOnTopSettings(unittest.TestCase):
    def test_always_on_top_is_a_shared_default_and_common_setting(self):
        self.assertIs(core.shared_config()["always_on_top"], True)
        self.assertIn(("always_on_top",), main.COMMON_SETTINGS)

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

    def test_start_delay_is_a_shared_default_and_visible_setting(self):
        self.assertEqual(core.shared_config()["start_delay"], 5)
        self.assertIn(("start_delay",), main.COMMON_SETTINGS)

    def test_auto_clicker_controls_are_only_hidden_by_default(self):
        paths = {
            ("afk", "rate_unit"), ("afk", "rate_value"), ("afk", "location_mode"),
            ("afk", "location"), ("afk", "show_location"),
        }
        self.assertTrue(paths.isdisjoint(main.COMMON_SETTINGS))

        app = main.App.__new__(main.App)
        app.settings_fields = []
        parent = mock.Mock()
        values = {path[-1]: index for index, path in enumerate(sorted(paths))}
        visible = []
        with mock.patch.object(main.tk, "Label"), \
                mock.patch.object(main.App, "_settings_row",
                                  side_effect=lambda _, path, *_args: visible.append(tuple(path))):
            app.settings_show_all = False
            app._settings_section(parent, values, ("afk",), set())
            self.assertEqual(visible, [])
            app.settings_show_all = True
            app._settings_section(parent, values, ("afk",), set())

        self.assertEqual(set(visible), {("afk", key) for key in values})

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

    def test_play_raid_prepares_and_homes_each_stage_including_boss(self):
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
        raid.wait_for_stage.assert_has_calls([mock.call(ctx, settings, {}), mock.call(ctx, settings, {})])
        self.assertEqual(homing_class.return_value.method_calls, [
            mock.call.prepare_view(),
            mock.call.load("Marines"),
            mock.call.go_home(),
            mock.call.prepare_view(),
            mock.call.go_home(),
            mock.call.prepare_view(),
            mock.call.go_home(),
        ])

    def test_homing_view_scrolls_then_moves_down_under_right_click(self):
        ctx = types.SimpleNamespace(stopped=False, sleep=mock.Mock(return_value=True), _nudge=mock.Mock())
        mouse = mock.Mock()
        input_mock = mock.Mock()
        clock = iter((0.0, 0.1, 0.2, 1.0))
        homing = core.Homing.__new__(core.Homing)
        homing.ctx = ctx

        with mock.patch("pynput.mouse.Controller", return_value=mouse), \
                mock.patch("core.time.monotonic", side_effect=lambda: next(clock)), \
                mock.patch("core.inp", input_mock):
            input_mock.PAUSE = 0.02
            self.assertTrue(homing.prepare_view())

        self.assertEqual(mouse.scroll.call_args_list, [mock.call(0, -1), mock.call(0, -1)])
        input_mock.mouseDown.assert_called_once_with(button="right")
        self.assertEqual(ctx._nudge.call_args_list, [mock.call(0, 100)] * 20)
        self.assertEqual(sum(call.args[1] for call in ctx._nudge.call_args_list), 2000)
        input_mock.mouseUp.assert_called_once_with(button="right")
        self.assertEqual(input_mock.PAUSE, 0.02)

    def test_record_route_prepares_view_before_capturing_home(self):
        ctx = types.SimpleNamespace(option="Marines", config={"raid": {"cards": {}}}, log=mock.Mock())

        with mock.patch("modes.record_route.Homing") as homing_class, \
                mock.patch("modes.record_route.HUD"):
            homing_class.return_value.capture.return_value = False
            RecordRouteMode().run(ctx)

        self.assertEqual(homing_class.return_value.method_calls, [
            mock.call.prepare_view(),
            mock.call.capture("Marines"),
        ])


class TestHoming(unittest.TestCase):
    def test_scenery_mask_excludes_ui_and_character_but_keeps_world(self):
        mask = core._scenery_mask((1000, 1600))

        self.assertEqual(mask[100, 800], 0)
        self.assertEqual(mask[900, 800], 0)
        self.assertEqual(mask[500, 100], 0)
        self.assertEqual(mask[500, 800], 0)
        self.assertEqual(mask[500, 1400], 255)

    def test_close_corrections_use_shift_without_jumping(self):
        homing = core.Homing.__new__(core.Homing)
        homing.cfg = {**core.HOME_DEFAULTS, "max_moves": 3}
        homing.cal = {"x_per_sec_D": 0.1, "y_per_sec_W": 0.1}
        homing.ctx = types.SimpleNamespace(stopped=False, sleep=mock.Mock(return_value=True),
                                           log=mock.Mock())
        homing.look = mock.Mock(return_value={
            "x": 0.018, "y": 0.0, "s": 0.0, "n": 20, "spread_x": 0.2, "spread_y": 0.2,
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
        homing.ctx = types.SimpleNamespace(stopped=False, sleep=mock.Mock(return_value=True),
                                           log=mock.Mock())
        close = {
            "x": 0.0, "y": 0.0, "s": 0.0, "n": 20, "spread_x": 0.2, "spread_y": 0.2,
        }
        homing.look = mock.Mock(side_effect=[close, close])
        screenshot = mock.Mock()

        with mock.patch.object(core.pyautogui, "screenshot", return_value=screenshot):
            self.assertTrue(homing.go_home())

        self.assertEqual(homing.look.call_count, 2)
        screenshot.save.assert_called_once_with(core.ROOT / "tests" / "debug_home.png")

    def test_legacy_home_calibration_probes_forward_translation(self):
        homing = core.Homing.__new__(core.Homing)
        homing.cfg = {**core.HOME_DEFAULTS, "max_moves": 2}
        homing.cal = {"x_per_sec_D": 0.1, "s_per_sec_W": 0.1}
        homing.ctx = types.SimpleNamespace(stopped=False, sleep=mock.Mock(return_value=True),
                                           log=mock.Mock())
        reading = {"x": 0.0, "y": -0.2, "s": -0.01, "n": 20,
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

    def test_starting_out_of_view_still_jumps_to_find_scenery(self):
        homing = core.Homing.__new__(core.Homing)
        homing.cfg = {**core.HOME_DEFAULTS, "max_moves": 3}
        homing.cal = {"x_per_sec_D": 0.1, "y_per_sec_W": 0.1}
        homing.ctx = types.SimpleNamespace(stopped=False, sleep=mock.Mock(return_value=True),
                                           log=mock.Mock())
        homing.look = mock.Mock(side_effect=[
            {"n": 0},
            {"x": 0.0, "y": 0.0, "s": 0.0, "n": 20, "spread_x": 0.2, "spread_y": 0.2},
            {"x": 0.0, "y": 0.0, "s": 0.0, "n": 20, "spread_x": 0.2, "spread_y": 0.2},
        ])
        homing._hold = mock.Mock()

        with mock.patch.object(core.pyautogui, "screenshot", return_value=mock.Mock()):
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
            self.assertLess(float(np.mean(elapsed_ms)), 100.0)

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
            profile_root = root / "profiles" / "active"
            profile_route = profile_root / "routes" / "Marines" / "Marines.json"
            shared_route.parent.mkdir(parents=True)
            profile_route.parent.mkdir(parents=True)
            shared_route.write_text("[]", encoding="utf-8")
            profile_route.write_text("[]", encoding="utf-8")

            with mock.patch.object(core, "SHARED_DIR", root / "shared"), \
                    mock.patch.object(core, "profile_dir", return_value=profile_root):
                self.assertEqual(core.route_path("Marines"), profile_route)
                self.assertEqual(core.route_path("Marines.json"), profile_route)
                self.assertEqual(core.route_names(), ["Marines"])
                self.assertEqual(core.home_paths("Marines"), (
                    profile_route.parent / "Marines_home.png",
                    profile_route.parent / "Marines_home.json",
                ))
                with mock.patch.object(core, "profile_dir", return_value=None):
                    self.assertEqual(core.route_path("Marines"), shared_route)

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

        self.patchers = [
            mock.patch.object(mob_farm, "profile_dir", return_value=self.profile_root),
            mock.patch.object(mob_farm, "save_dir", side_effect=lambda kind: self.profile_root / kind),
            mock.patch.object(mob_farm, "data_path",
                              side_effect=lambda kind, name: self.tmp_path / kind / name),
            mock.patch.object(mob_farm, "inp", mock.MagicMock()),
            mock.patch.object(mob_farm.pyautogui, "size", return_value=(1920, 1080)),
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

    def test_attack_icon_threshold_cannot_be_lowered_below_point_seven(self):
        ctx = FakeCtx(config={"mob_farm": {"enemy_min_score": 0.5}})
        with mock.patch.object(mob_farm, "attack_icon_paths", return_value=[self.images_dir / "attack.png"]):
            matcher = mob_farm.MobFarmMode._load_enemy_matcher(
                ctx, {"enemy_check": True, "enemy_image": "attack_icons/attack.png", "enemy_min_score": 0.5}
            )
        self.assertEqual(matcher.min_score, 0.7)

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
                ctx.stopped = True

            def stop(self):
                pass

        ctx = FakeCtx(option="same_name")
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


if __name__ == "__main__":
    unittest.main()
