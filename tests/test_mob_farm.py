"""Unit and synthetic acceptance tests for IconMatcher and MobFarmMode."""

import json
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
from icon import IconMatcher  # noqa: E402
from onboarding import guide_steps  # noqa: E402
from modes import mob_farm  # noqa: E402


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
        self._grab_fn = grab_fn or (lambda region: np.zeros((300, 300), dtype=np.uint8))
        self._find_fn = find_fn or (lambda image: None)

    def log(self, msg):
        self.logs.append(msg)

    def sleep(self, seconds, exact=False):
        if self.stopped:
            return False
        self.now += max(0.0, float(seconds))
        return True

    def _nudge(self, dx, dy):
        self.nudges.append((dx, dy))

    def grab(self, region, colour=False):
        return self._grab_fn(region)

    def find(self, image_name):
        return self._find_fn(image_name)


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
            config={"mob_farm": {"post_click_wait_sec": 0.1, "clear_wait_sec": 5, "combat_timeout_sec": 10}},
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
        # Ensure it didn't prematurely count the initial visible banner as a kill
        self.assertEqual(sum("Mob 1 down" in l for l in ctx.logs), 1)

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
            config={"mob_farm": {"post_click_wait_sec": 0, "respawn_wait_sec": 10}},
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
            config={"mob_farm": {"post_click_wait_sec": 0, "respawn_wait_sec": 2}},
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
            config={"mob_farm": {"post_click_wait_sec": 0}},
            option="farm1",
            find_fn=lambda _img: next(find_seq, (10, 10)),
        )
        orig_log = ctx.log
        ctx.log = lambda msg: (orig_log(msg), setattr(ctx, "stopped", True) if "Loop 1 done" in msg else None)

        with mock.patch("modes.mob_farm.time.time", side_effect=lambda: ctx.now):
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
