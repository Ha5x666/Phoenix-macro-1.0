from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pytest

from capture import Frame
from capture.focus import AlwaysFocusedMonitor
from config import Catalog, ConfigError, Profile
from config.models import COLLECTION_MECHANICS
from controller import (
    ControllerDiagnostics,
    ControllerError,
    DIRECTION_KEYS,
    FrameProgressFeedback,
    MovementSupervisor,
    SimulatedController,
)
from engine import Engine, EventKind, SessionState
from engine.preflight import check_real_mode_readiness
from engine.runtime import RuntimeOptions
from engine.probe import run_probe
from gather import (
    CollectActionResult,
    PointerClickMechanic,
    ProximityMechanic,
    mechanic_from_name,
)
from telemetry.export import export_diagnostics_bundle
from telemetry.journal import EventJournal
from tests.helpers import (
    MutableFocusMonitor,
    ScriptedCapture,
    ScriptedDetector,
    SimClock,
    catalog_with_fields,
    make_frame,
    make_observation,
    profile_for,
    simple_field,
    textured_background,
    paste_token,
    write_test_image,
)
from vision import DiagnosticRecorder, Observation, save_frame_snapshot
from vision.metrics import VisionMetricsTracker


# --------------------------------------------------------------------- preflight
def test_real_mode_preflight_reports_concrete_blocking_reasons(catalog: Catalog) -> None:
    small = catalog_with_fields(catalog, [simple_field()], token_ids=["focus"])
    profile = profile_for(small)
    readiness = check_real_mode_readiness(
        catalog=small,
        profile=profile,
        region=None,
        window_title="",
        allow_real_input=False,
        windows=[],
        packages={"mss": None, "pynput": None},
    )
    assert readiness.ready is False
    blocking = set(readiness.to_dict()["blocking"])
    assert {"consent", "window_title", "capture", "focus_monitor", "controller"} <= blocking
    assert readiness.check("consent").status == "blocked"
    assert readiness.check("window_visible").status == "warning"
    data = readiness.to_dict()
    assert data["ready"] is False and data["checks"]
    assert all({"code", "status", "detail", "params"} <= set(item) for item in data["checks"])


def test_real_mode_preflight_ready_with_confirmation_window_and_dependencies(catalog: Catalog) -> None:
    small = catalog_with_fields(catalog, [simple_field()], token_ids=["focus"])
    profile = profile_for(small)
    readiness = check_real_mode_readiness(
        catalog=small,
        profile=profile,
        region=(0, 0, 640, 360),
        window_title="Roblox",
        allow_real_input=True,
        windows=["Roblox Player", "Notepad"],
        packages={"mss": "10", "pynput": "1.8"},
    )
    assert readiness.ready is True
    assert readiness.blocking == []
    assert readiness.warnings == []
    assert readiness.check("window_visible").detail == "Roblox Player"
    assert readiness.check("route").status == "ok"


def test_real_mode_preflight_warns_when_window_not_visible_but_can_start(catalog: Catalog) -> None:
    small = catalog_with_fields(catalog, [simple_field()], token_ids=["focus"])
    profile = profile_for(small)
    readiness = check_real_mode_readiness(
        catalog=small,
        profile=profile,
        region=(0, 0, 640, 360),
        window_title="Roblox",
        allow_real_input=True,
        windows=["Notepad"],
        packages={"mss": "10", "pynput": "1.8"},
    )
    assert readiness.ready is True
    assert readiness.check("window_visible").status == "warning"
    assert [item.code for item in readiness.warnings] == ["window_visible"]


def test_real_mode_preflight_blocks_invalid_profile_route_region_and_missing_categories(catalog: Catalog) -> None:
    small = catalog_with_fields(catalog, [simple_field()], token_ids=["focus"])
    bad_profile = profile_for(small).copy()
    bad_profile.field_id = "unknown"
    readiness = check_real_mode_readiness(
        catalog=small,
        profile=bad_profile,
        region=(0, 0, 0, 0),
        window_title="Roblox",
        allow_real_input=True,
        windows=[],
        packages={"mss": "10", "pynput": "1.8"},
    )
    assert readiness.ready is False
    assert readiness.check("profile").status == "blocked"
    assert readiness.check("route").status == "blocked"
    assert readiness.check("capture").status == "blocked"


def test_real_mode_preflight_blocks_when_no_walking_route(catalog: Catalog) -> None:
    from config import Route, RouteStep, FieldDefinition

    field = FieldDefinition(
        "cannon_only",
        "Cannon only",
        routes=(Route("c", "cannon", steps=(RouteStep("tap", "1"),)),),
    )
    small = catalog_with_fields(catalog, [field], token_ids=["focus"])
    profile = profile_for(small, field_id="cannon_only", cannon=False)
    readiness = check_real_mode_readiness(
        catalog=small,
        profile=profile,
        region=None,
        window_title="Roblox",
        allow_real_input=True,
        windows=[],
        packages={"mss": "10", "pynput": "1.8"},
    )
    assert readiness.check("route").status == "blocked"
    assert "walking route" in readiness.check("route").detail


# --------------------------------------------------------------------- controller diagnostics/movement
def test_controller_diagnostics_direction_hold_releases_on_tick() -> None:
    clock = SimClock(0.0)
    controller = SimulatedController()
    diagnostics = ControllerDiagnostics(controller, clock=clock, hold_ms=250)
    result = diagnostics.perform("forward")
    assert result is not None
    assert result.action == "forward" and result.phase == "started"
    assert result.keys == ("w",) and result.sent is True
    assert result.movement_verified is False
    assert controller.held_keys == {"w"}
    assert diagnostics.active_key == "w" and diagnostics.is_active

    assert diagnostics.tick(0.1) == []
    assert controller.held_keys == {"w"}
    new_results = diagnostics.tick(0.25)
    assert [item.phase for item in new_results] == ["completed"]
    assert new_results[0].movement_verified is False
    assert controller.held_keys == set()
    assert not diagnostics.is_active
    assert [action.kind for action in controller.actions] == ["key_down", "key_up"]


def test_controller_diagnostics_direction_mapping_and_camera_actions() -> None:
    assert DIRECTION_KEYS == {"forward": "w", "back": "s", "left": "a", "right": "d"}
    clock = SimClock(0.0)
    controller = SimulatedController()
    diagnostics = ControllerDiagnostics(controller, clock=clock, hold_ms=1000)
    for action in ("back", "left", "right"):
        diagnostics.perform(action)
        assert controller.held_keys == {DIRECTION_KEYS[action]}
        diagnostics.stop()
        assert controller.held_keys == set()
    camera_left = diagnostics.perform("camera_left")
    camera_right = diagnostics.perform("camera_right")
    assert camera_left is not None and camera_left.keys == ("left",)
    assert camera_right is not None and camera_right.keys == ("right",)
    assert camera_left.movement_verified is False
    taps = [action for action in controller.actions if action.kind == "tap_key"]
    assert [action.key for action in taps] == ["left", "right"]


def test_controller_diagnostics_stop_and_sequence_release_everything() -> None:
    clock = SimClock(0.0)
    controller = SimulatedController()
    diagnostics = ControllerDiagnostics(controller, clock=clock, hold_ms=100)
    first = diagnostics.perform("sequence")
    assert first is not None and first.action == "forward"
    assert diagnostics.is_active
    collected = []
    for step in (0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.4):
        clock.set(step)
        collected.extend(diagnostics.tick(clock()))
    # forward, back, left, right each start and complete.
    assert [item.action for item in collected if item.phase == "completed"] == [
        "forward",
        "back",
        "left",
        "right",
    ]
    assert all(item.movement_verified is False for item in diagnostics.results)
    assert controller.held_keys == set()
    assert not diagnostics.is_active
    key_events = [(action.kind, action.key) for action in controller.actions if action.key]
    assert key_events == [
        ("key_down", "w"),
        ("key_up", "w"),
        ("key_down", "s"),
        ("key_up", "s"),
        ("key_down", "a"),
        ("key_up", "a"),
        ("key_down", "d"),
        ("key_up", "d"),
    ]

    # stop clears a queued sequence and releases the active key.
    diagnostics.perform("sequence", sequence=["forward", "back", "left"])
    assert controller.held_keys == {"w"}
    stopped = diagnostics.stop()
    assert stopped.phase == "stopped" and stopped.movement_verified is False
    assert controller.held_keys == set()
    assert not diagnostics.is_active
    assert diagnostics.tick(10.0) == []


def test_controller_diagnostics_input_failure_cleanup_and_validation() -> None:
    controller = SimulatedController()
    diagnostics = ControllerDiagnostics(controller, clock=SimClock(0.0), hold_ms=100)
    controller.fail_next("key_down")
    with pytest.raises(ControllerError, match="key_down"):
        diagnostics.perform("forward")
    assert controller.held_keys == set() and not diagnostics.is_active

    diagnostics.perform("forward")
    assert controller.held_keys == {"w"}
    controller.fail_next("key_up")
    with pytest.raises(ControllerError, match="key_up"):
        diagnostics.tick(10.0)
    assert controller.held_keys == set()
    diagnostics.close()

    with pytest.raises(ValueError, match="unknown diagnostic action"):
        diagnostics.perform("teleport")
    with pytest.raises(ValueError, match="unsupported sequence action"):
        diagnostics.perform("sequence", sequence=["forward", "teleport"])
    with pytest.raises(ValueError, match="hold_ms"):
        ControllerDiagnostics(SimulatedController(), hold_ms=-1)


def test_frame_progress_feedback_and_supervisor_detect_no_progress() -> None:
    before = np.full((40, 40, 3), 20, dtype=np.uint8)
    after_same = before.copy()
    after_changed = before.copy()
    after_changed[:10, :] = 220
    feedback = FrameProgressFeedback(min_change=0.005)

    missing = feedback.compare(None, before)
    assert missing.progress is None and missing.reason == "missing_frames"
    same = feedback.compare(before, after_same)
    assert same.progress is False and same.reason == "no_observable_change"
    changed = feedback.compare(before, after_changed)
    assert changed.progress is True and changed.reason == "scene_changed"
    assert changed.to_dict()["progress"] is True
    # Different-sized frames are resized for comparison.
    resized = feedback.compare(before, np.full((80, 80, 3), 20, dtype=np.uint8))
    assert resized.progress is False
    assert feedback.compare(before, np.zeros((0, 0, 3), dtype=np.uint8)).progress is None
    with pytest.raises(ValueError):
        FrameProgressFeedback(min_change=2.0)

    supervisor = MovementSupervisor(stuck_after=2)
    assert supervisor.observe(missing) is False  # unknown feedback does not count as failure
    assert supervisor.no_progress_steps == 0
    assert supervisor.observe(same) is False
    assert supervisor.no_progress_steps == 1 and not supervisor.stuck
    assert supervisor.observe(same) is True
    assert supervisor.no_progress_steps == 2 and supervisor.stuck
    assert supervisor.observe(changed) is False
    assert supervisor.no_progress_steps == 0 and not supervisor.stuck
    supervisor.reset()
    assert supervisor.total_steps == 0
    with pytest.raises(ValueError):
        MovementSupervisor(stuck_after=0)


# --------------------------------------------------------------------- collection mechanic / priority bug
def test_collection_mechanic_models_and_profile_compatibility(catalog: Catalog) -> None:
    controller = SimulatedController()
    click_result = PointerClickMechanic().perform(controller, None)  # target unused
    assert click_result.action_sent is True and click_result.command == "click:left"
    assert click_result.mechanic == "pointer_click"
    assert [action.kind for action in controller.actions] == ["click"]

    controller2 = SimulatedController()
    prox_result = ProximityMechanic().perform(controller2, None)
    assert prox_result.action_sent is False and prox_result.command == "none"
    assert controller2.actions == []
    assert isinstance(prox_result, CollectActionResult)
    assert prox_result.to_dict()["mechanic"] == "proximity"
    assert mechanic_from_name("pointer_click").name == "pointer_click"
    with pytest.raises(ValueError):
        mechanic_from_name("teleport")

    profile = catalog.default_profile()
    assert profile.collection_mechanic == "pointer_click"
    data = profile.to_dict()
    assert data["collection"]["mechanic"] == "pointer_click"
    roundtrip = Profile.from_dict(data)
    assert roundtrip.collection_mechanic == "pointer_click"
    old_payload = json.loads(json.dumps(data))
    del old_payload["collection"]
    old_profile = Profile.from_dict(old_payload)
    assert old_profile.collection_mechanic == "pointer_click"
    bad = profile.copy()
    bad.collection_mechanic = "teleport"
    with pytest.raises(ConfigError, match="collection_mechanic"):
        from config.models import validate_profile

        validate_profile(bad, catalog)


def _mechanic_harness(catalog: Catalog, *, mechanic: str, disappear: bool = True, **overrides):
    from config.models import Route

    before = np.full((360, 640, 3), 30, dtype=np.uint8)
    after = before.copy()
    after[:100, :] = 220
    controller = SimulatedController(initial_cursor=(320.0, 180.0))
    phase = {"after": False}
    provider = lambda: Frame(after.copy() if phase["after"] else before.copy(), timestamp=0.0)
    obs = make_observation("focus", 320, 180, confidence=0.96)

    def detect(frame, index):
        if phase["after"] and disappear:
            return []
        return [obs]

    clock = SimClock(0.0)
    field = simple_field("test_field", routes=(Route("instant", "walk", steps=(), arrival_timeout_ms=5000),))
    small = catalog_with_fields(catalog, [field], token_ids=["focus", "red_bomb", "blue_bomb", "pollen_mark"])
    profile = profile_for(
        small,
        field_id="test_field",
        priorities={"focus": (True, 80), "red_bomb": (True, 50)},
        collection_mechanic=mechanic,
        collect_action_ms=100,
        verify_min_scene_change=0.01,
        **overrides,
    )
    journal = EventJournal(None)
    engine = Engine(
        catalog=small,
        capture=ScriptedCapture(provider, clock=clock),
        controller=controller,
        detector=ScriptedDetector(detect),
        focus_monitor=MutableFocusMonitor(True),
        journal=journal,
        clock=clock,
    )
    return engine, profile, controller, journal, clock, phase


def _tick(engine, clock: SimClock, phase: dict | None = None, *, after: bool | None = None, advance: float = 0.0) -> None:
    if after is not None and phase is not None:
        phase["after"] = after
    if advance:
        clock.advance(advance)
    engine.tick()


def test_engine_default_click_mechanic_preserves_selected_priority_in_confirmed_event(catalog: Catalog) -> None:
    engine, profile, controller, journal, clock, phase = _mechanic_harness(catalog, mechanic="pointer_click")
    assert engine.start(profile)
    _tick(engine, clock)  # NAVIGATING -> FARMING (instant route)
    _tick(engine, clock)  # FARMING -> TARGETING
    _tick(engine, clock)  # TARGETING -> COLLECTING + click
    assert engine.state == SessionState.COLLECTING
    _tick(engine, clock, phase, after=True)  # still COLLECTING at t=0 (delay not elapsed)
    assert engine.state == SessionState.COLLECTING
    _tick(engine, clock, advance=0.1)  # collect action delay elapsed -> VERIFYING
    assert engine.state == SessionState.VERIFYING
    _tick(engine, clock)  # verified
    assert engine.state == SessionState.FARMING
    assert engine.stats.snapshot()["confirmed_collections"] == 1
    assert len([action for action in controller.actions if action.kind == "click"]) == 1

    selected = [entry for entry in journal.entries if entry["kind"] == EventKind.TARGET_SELECTED]
    confirmed = [entry for entry in journal.entries if entry["kind"] == EventKind.COLLECT_CONFIRMED]
    assert selected and confirmed
    assert selected[0]["data"]["target"]["priority"] == 80
    # Regression: confirmed event used to lose priority and display 0.
    assert confirmed[0]["data"]["target"]["priority"] == 80
    assert confirmed[0]["data"]["target"]["token_type"] == "focus"
    assert confirmed[0]["data"]["mechanic"]["mechanic"] == "pointer_click"
    assert confirmed[0]["data"]["mechanic"]["command"] == "click:left"

    # Unconfirmed event keeps the same preserved priority as well.
    engine2, profile2, _controller2, journal2, clock2, phase2 = _mechanic_harness(
        catalog, mechanic="pointer_click", disappear=False
    )
    assert engine2.start(profile2)
    _tick(engine2, clock2)
    _tick(engine2, clock2)
    _tick(engine2, clock2)
    _tick(engine2, clock2, phase2, after=True)
    _tick(engine2, clock2, advance=0.1)
    _tick(engine2, clock2)
    unconfirmed = [entry for entry in journal2.entries if entry["kind"] == EventKind.COLLECT_UNCONFIRMED]
    assert unconfirmed
    assert unconfirmed[0]["data"]["target"]["priority"] == 80
    assert unconfirmed[0]["data"]["mechanic"]["mechanic"] == "pointer_click"
    stats = engine2.stats.snapshot()
    assert stats["failed_collect_attempts"] == 1 == stats["unconfirmed_results"]


def test_engine_proximity_mechanic_sends_no_click_and_still_requires_scene_change(catalog: Catalog) -> None:
    engine, profile, controller, journal, clock, phase = _mechanic_harness(catalog, mechanic="proximity")
    assert engine.start(profile)
    _tick(engine, clock)
    _tick(engine, clock)
    _tick(engine, clock)  # COLLECTING without click
    assert engine.state == SessionState.COLLECTING
    assert not [action for action in controller.actions if action.kind == "click"]
    _tick(engine, clock, phase, after=True)
    _tick(engine, clock, advance=0.1)
    _tick(engine, clock)
    assert engine.stats.snapshot()["confirmed_collections"] == 1
    confirmed = [entry for entry in journal.entries if entry["kind"] == EventKind.COLLECT_CONFIRMED]
    assert confirmed[0]["data"]["mechanic"]["mechanic"] == "proximity"
    assert confirmed[0]["data"]["mechanic"]["action_sent"] is False

    # Disappearance from camera movement/occlusion without scene change is unconfirmed for proximity too.
    engine2, profile2, controller2, journal2, clock2, phase2 = _mechanic_harness(
        catalog, mechanic="proximity", disappear=False
    )
    assert engine2.start(profile2)
    _tick(engine2, clock2)
    _tick(engine2, clock2)
    _tick(engine2, clock2)
    assert not [action for action in controller2.actions if action.kind == "click"]
    _tick(engine2, clock2, phase2, after=True)
    _tick(engine2, clock2, advance=0.1)
    _tick(engine2, clock2)
    unconfirmed = [entry for entry in journal2.entries if entry["kind"] == EventKind.COLLECT_UNCONFIRMED]
    assert unconfirmed and unconfirmed[0]["data"]["verification"]["confirmed"] is False
    assert engine2.stats.snapshot()["confirmed_collections"] == 0


# --------------------------------------------------------------------- metrics / recorder / export
def test_vision_metrics_tracker_fps_ms_missed_frames_and_serialization() -> None:
    clock = SimClock(0.0)
    tracker = VisionMetricsTracker(threshold=0.9, template_count=50, clock=clock)
    first = tracker.record(capture_s=0.01, process_s=0.02, resolution=(640, 360), detected_count=2, now=0.0, interval_s=0.1)
    assert first.frames == 1 and first.capture_fps > 0
    assert first.process_ms == pytest.approx(20.0)
    assert first.process_fps == pytest.approx(50.0)
    assert first.resolution == (640, 360) and first.template_count == 50
    assert first.threshold == 0.9 and first.detected_count == 2 and first.missed_frames == 0

    second = tracker.record(capture_s=0.02, process_s=0.03, resolution=(800, 600), detected_count=0, now=0.1, interval_s=0.1)
    assert second.frames == 2
    assert second.capture_fps == pytest.approx(10.0)
    assert second.process_ms == pytest.approx(25.0)
    # elapsed 0.1 == interval -> no missed iterations yet
    assert second.missed_frames == 0

    third = tracker.record(capture_s=0.01, process_s=0.01, resolution=(800, 600), detected_count=1, now=0.35, interval_s=0.1)
    assert third.capture_fps == pytest.approx(2 / 0.35, rel=1e-3)
    assert third.missed_frames >= 1  # 0.25 s gap over 0.1 s interval
    data = tracker.snapshot().to_dict()
    assert data["frames"] == 3 and data["resolution"] == [800, 600] and data["missed_frames"] == third.missed_frames
    tracker.configure(threshold=0.8, template_count=3)
    assert tracker.snapshot().threshold == 0.8 and tracker.snapshot().template_count == 3
    tracker.reset()
    assert tracker.snapshot().frames == 0
    with pytest.raises(ValueError):
        VisionMetricsTracker(window=0)


def test_observation_records_template_scale_and_detector_exposes_counts(catalog: Catalog) -> None:
    image = textured_background()
    bbox = paste_token(image, catalog.token_path("blue_bomb"), 120, 80, scale=0.75)
    from vision import TemplateTokenDetector

    detector = TemplateTokenDetector.from_catalog(catalog, confidence_threshold=0.93, scales=(0.75, 1.0))
    assert detector.template_count == len(catalog.token_order)
    assert detector.threshold == pytest.approx(0.93)
    observations = detector.detect(Frame(image=image, timestamp=1.0))
    blue = [obs for obs in observations if obs.token_type == "blue_bomb"]
    assert len(blue) == 1
    assert blue[0].bbox == bbox
    assert blue[0].scale == pytest.approx(0.75)
    data = blue[0].to_dict()
    assert data["scale"] == pytest.approx(0.75)
    with pytest.raises(ValueError):
        Observation("focus", (0, 0, 10, 10), 0.9, 1.0, scale=0)
    with pytest.raises(ValueError):
        Observation("focus", (0, 0, 10, 10), 0.9, 1.0, scale=float("nan"))


def test_live_vision_snapshot_reports_metrics_and_optional_recorder(catalog: Catalog, tmp_path: Path) -> None:
    from engine.live_vision import LiveVisionSession

    small = catalog_with_fields(catalog, [simple_field("test_field", routes=())], token_ids=["focus", "red_bomb", "blue_bomb"])
    profile = profile_for(small, field_id="test_field")
    frame = make_frame(fill=25, timestamp=0.0)
    obs = make_observation("red_bomb", 320, 180, confidence=0.95)
    session = LiveVisionSession(
        catalog=small,
        profile=profile,
        capture=ScriptedCapture([frame]),
        detector=ScriptedDetector([[obs]]),
        frame_interval_s=0.1,
    )
    recorder = DiagnosticRecorder(tmp_path / "diag", save_source_frames=True, save_annotated_frames=True).open()
    session.add_recorder(recorder)
    first = session.process_once(now=0.0)
    assert first.capture_ok and first.capture_fps > 0 and first.process_fps > 0
    assert first.process_ms >= 0 and first.resolution == (640, 360)
    assert first.template_count == 3 and first.threshold == pytest.approx(0.90)
    assert first.missed_frames == 0
    second = session.process_once(now=0.25)
    assert second.capture_fps == pytest.approx(4.0, rel=1e-3)
    assert second.missed_frames >= 1
    assert session.last_metrics.frames == 2
    session.remove_recorder(recorder)
    recorder.close(journal_entries=[{"kind": "test"}])
    manifest = json.loads((tmp_path / "diag" / "session.json").read_text(encoding="utf-8"))
    assert manifest["summary"]["frames_recorded"] == 2
    assert manifest["summary"]["class_counts"] == {"red_bomb": 2}
    detections = [json.loads(line) for line in (tmp_path / "diag" / "detections.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(detections) == 2 and detections[0]["metrics"]["resolution"] == [640, 360]
    assert (tmp_path / "diag" / "replay_frames" / "frame_000001.png").is_file()
    assert (tmp_path / "diag" / "annotated_frames" / "frame_000001.png").is_file()


def test_diagnostic_recorder_jsonl_optional_frames_max_and_snapshot(tmp_path: Path) -> None:
    frame = Frame(image=textured_background(), timestamp=1.5)
    obs = make_observation("blue_bomb", 200, 150, confidence=0.97)
    recorder = DiagnosticRecorder(tmp_path / "jsonl_only", max_frames=2).open(metadata={"source": "test"}, locale="ru_RU")
    recorder.record_frame(frame_index=1, frame=frame, observations=[obs], timestamp=1.5)
    recorder.record_frame(frame_index=2, frame=frame, observations=[], timestamp=1.6)
    assert recorder.record_frame(frame_index=3, frame=frame, observations=[], timestamp=1.7) is None
    recorder.record_event({"kind": "state_changed", "data": {"to": "FARMING"}})
    session_path = recorder.close(stats={"confirmed_collections": 1}, extra={"note": "ok"})
    manifest = json.loads(session_path.read_text(encoding="utf-8"))
    assert manifest["summary"]["frames_recorded"] == 2
    assert manifest["summary"]["frames_with_detections"] == 1
    assert manifest["summary"]["total_detections"] == 1
    assert manifest["summary"]["class_counts"] == {"blue_bomb": 1}
    assert manifest["stats"]["confirmed_collections"] == 1
    assert manifest["extra"]["note"] == "ok"
    assert manifest["locale"] == "ru_RU"
    assert not (tmp_path / "jsonl_only" / "replay_frames").exists()
    assert not (tmp_path / "jsonl_only" / "annotated_frames").exists()
    entries = [json.loads(line) for line in (tmp_path / "jsonl_only" / "detections.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(entries) == 2 and entries[0]["objects"][0]["token_type"] == "blue_bomb"
    events = [json.loads(line) for line in (tmp_path / "jsonl_only" / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert events[0]["kind"] == "state_changed"

    source, annotated = save_frame_snapshot(tmp_path / "snap" / "frame_1", frame, [obs])
    assert source is not None and source.is_file() and source.name == "frame_1_source.png"
    assert annotated is not None and annotated.is_file() and annotated.name == "frame_1_annotated.png"
    assert save_frame_snapshot(tmp_path / "snap" / "missing", None) == (None, None)


def test_probe_optional_diagnostic_session_saves_replayable_frames(catalog: Catalog, tmp_path: Path) -> None:
    clock = SimClock(0.0)
    frames = [make_frame(fill=10), make_frame(fill=20)]
    capture = ScriptedCapture(frames, clock=clock)
    detector = ScriptedDetector([[make_observation("focus", 200, 120, confidence=0.95)], []])
    session_dir = tmp_path / "probe_session"
    result = run_probe(
        catalog=catalog,
        profile=catalog.default_profile(),
        capture=capture,
        detector=detector,
        focus_monitor=MutableFocusMonitor(True),
        duration_s=0.04,
        frame_interval_s=0.02,
        record_dir=session_dir,
        save_source_frames=True,
        clock=clock,
        sleep_fn=clock.advance,
        output=lambda _text: None,
    )
    assert result.frames == 2 and result.diagnostics_dir == str(session_dir)
    manifest = json.loads((session_dir / "session.json").read_text(encoding="utf-8"))
    assert manifest["settings"]["source"] == "probe"
    assert manifest["summary"]["frames_recorded"] == 2
    assert (session_dir / "replay_frames" / "frame_000001.png").is_file()
    assert (session_dir / "detections.jsonl").is_file()

    # The saved replay_frames folder is directly usable by Replay.
    from capture.sources import RecordedFramesCapture

    replay = RecordedFramesCapture(session_dir / "replay_frames")
    assert replay.is_available()
    assert replay.grab().width == 640


def test_export_diagnostics_bundle_contains_environment_stats_vision_and_journal(
    catalog: Catalog, tmp_path: Path, monkeypatch
) -> None:
    from config.diagnostics import build_environment_report

    monkeypatch.setenv("PHOENIX_DATA_DIR", str(tmp_path / "data"))
    report = build_environment_report(catalog)
    metrics = VisionMetricsTracker(threshold=0.9, template_count=50)
    metrics.record(capture_s=0.01, process_s=0.02, resolution=(640, 360), detected_count=2, now=0.0, interval_s=0.1)
    entries = [{"kind": "state_changed", "timestamp": float(i), "message": f"event {i}"} for i in range(5)]
    target = export_diagnostics_bundle(
        tmp_path / "exports" / "diag",
        locale="ru_RU",
        environment=report,
        stats={"confirmed_collections": 3, "errors": 0},
        vision={"metrics": metrics.snapshot().to_dict()},
        journal_entries=entries,
        journal_limit=3,
        profile=catalog.default_profile(),
        extra={"mode": "live_vision"},
    )
    assert target.suffix == ".json" and target.is_file()
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1 and payload["kind"] == "phoenix_diagnostics_export"
    assert payload["locale"] == "ru_RU"
    assert payload["environment"]["template_count"] == 50
    assert payload["stats"]["confirmed_collections"] == 3
    assert payload["vision"]["metrics"]["resolution"] == [640, 360]
    assert len(payload["journal_entries"]) == 3 and payload["journal_entries"][-1]["message"] == "event 4"
    assert payload["profile"]["collection"]["mechanic"] == "pointer_click"
    assert payload["extra"]["mode"] == "live_vision"
    assert any("не подтверждены" in item for item in payload["limitations"])
    english = export_diagnostics_bundle(tmp_path / "exports" / "diag_en.json", locale="en_US", environment=report, journal_entries=[])
    en_payload = json.loads(english.read_text(encoding="utf-8"))
    assert any("not confirmed" in item for item in en_payload["limitations"])


# --------------------------------------------------------------------- calibration / evaluation
def test_route_calibration_report_lists_uncalibrated_routes_and_materials(catalog: Catalog) -> None:
    from navigation.calibration import build_calibration_report, format_calibration_report, route_calibration_status

    report = build_calibration_report(catalog)
    assert report["summary"]["fields"] == 2
    assert report["summary"]["routes"] == 3
    assert report["summary"]["walk_routes"] == 2 and report["summary"]["cannon_routes"] == 1
    assert report["summary"]["calibrated_routes"] == 0
    assert report["summary"]["uncalibrated_routes"] == 3
    for field in report["fields"]:
        for route in field["routes"]:
            assert route["calibrated"] is False
            assert route["status"] == "needs_calibration"
            assert any("arrival_landmark" in issue for issue in route["issues"])
    materials = "\n".join(report["required_materials"])
    assert "landmark PNG" in materials and "screen recording" in materials
    assert "config/data/fields.json" in materials
    text = format_calibration_report(report)
    assert "pine_field_walk" in text and "uncalibrated=3" in text and "Required materials:" in text

    # A configured landmark template + steps is reported as calibrated; no invented coordinates.
    from config import Route, RouteStep

    route = Route("custom", "walk", steps=(RouteStep("hold", "w", 100),), arrival_landmark="gate_a")
    landmarks_dir = catalog.asset_dir / "landmarks"
    assert not (landmarks_dir / "gate_a.png").exists()
    status = route_calibration_status(catalog, route)
    assert status["calibrated"] is False
    assert status["landmark_template_exists"] is False
    assert "missing" in " ".join(status["issues"])
    empty = route_calibration_status(catalog, Route("empty", "walk", steps=(), arrival_landmark=None))
    assert "route has no steps" in empty["issues"]


def test_evaluation_load_and_metrics_on_labelled_frames(catalog: Catalog, tmp_path: Path) -> None:
    from vision.evaluation import (
        EvaluationImage,
        GroundTruthObject,
        evaluate_annotation_file,
        evaluate_detector,
        load_annotation_file,
    )

    image = textured_background()
    f1 = tmp_path / "frame1.png"
    f2 = tmp_path / "frame2.png"
    assert write_test_image(f1, image)
    assert write_test_image(f2, image)
    labels = {
        "images": [
            {
                "file": "frame1.png",
                "objects": [
                    {"token_type": "focus", "bbox": [10, 10, 20, 20]},
                    {"token_type": "red_bomb", "bbox": [100, 100, 20, 20]},
                ],
            },
            {"file": "frame2.png", "objects": []},
        ]
    }
    annotation = tmp_path / "labels.json"
    annotation.write_text(json.dumps(labels), encoding="utf-8")
    images = load_annotation_file(annotation)
    assert len(images) == 2 and images[0].objects[0].token_type == "focus"
    assert images[0].objects[0].bbox == (10, 10, 20, 20)

    class StaticDetector:
        def __init__(self):
            self.calls = 0

        def detect(self, frame: Frame):
            self.calls += 1
            if self.calls == 1:
                return [
                    Observation("focus", (10, 10, 20, 20), 0.95, 0.0),
                    Observation("blue_bomb", (300, 200, 20, 20), 0.90, 0.0),
                ]
            return []

    report = evaluate_detector(StaticDetector(), images, base_dir=tmp_path)
    assert report.tp == 1 and report.fp == 1 and report.fn == 1
    assert report.precision == pytest.approx(0.5)
    assert report.recall == pytest.approx(0.5)
    assert report.f1 == pytest.approx(0.5)
    assert report.false_positives == 1 and report.missed == 1
    assert report.ground_truth_total == 2 and report.prediction_total == 2
    payload = report.to_dict()
    assert payload["f1_score"] == pytest.approx(0.5)
    assert payload["per_class"]["focus"]["tp"] == 1 and payload["per_class"]["focus"]["recall"] == 1.0
    assert payload["per_class"]["red_bomb"]["fn"] == 1 and payload["per_class"]["red_bomb"]["recall"] == 0.0
    assert payload["per_class"]["blue_bomb"]["fp"] == 1 and payload["per_class"]["blue_bomb"]["precision"] == 0.0
    assert payload["processing"]["frames"] == 2 and payload["processing"]["mean_ms"] >= 0

    # One-to-one matching: a single prediction cannot match two ground-truth boxes.
    two_gt = EvaluationImage("frame1.png", (GroundTruthObject("focus", (10, 10, 20, 20)), GroundTruthObject("focus", (10, 10, 20, 20))))
    class OnePrediction:
        def detect(self, frame):
            return [Observation("focus", (10, 10, 20, 20), 0.99, 0.0)]

    one = evaluate_detector(OnePrediction(), [two_gt], base_dir=tmp_path, iou_threshold=0.5)
    assert one.tp == 1 and one.fn == 1 and one.fp == 0

    # Wrong token type at the same location is a false positive plus a miss.
    class WrongType:
        def detect(self, frame):
            return [Observation("red_bomb", (10, 10, 20, 20), 0.99, 0.0)]

    wrong = evaluate_detector(WrongType(), [EvaluationImage("frame1.png", (GroundTruthObject("focus", (10, 10, 20, 20)),))], base_dir=tmp_path)
    assert wrong.tp == 0 and wrong.fp == 1 and wrong.fn == 1

    # Missing images and detector errors are collected without crashing.
    class Broken:
        def detect(self, frame):
            raise RuntimeError("vision broke")

    class NeverCalled:
        def detect(self, frame):
            return []

    errors = evaluate_detector(NeverCalled(), [EvaluationImage("missing.png", ())], base_dir=tmp_path)
    assert errors.errors and errors.to_dict()["images_processed"] == 0
    broken = evaluate_detector(Broken(), [EvaluationImage("frame1.png", ())], base_dir=tmp_path)
    assert broken.errors and "vision broke" in broken.errors[0]
    with pytest.raises(ValueError):
        evaluate_detector(NeverCalled(), [], iou_threshold=0.0)

    with pytest.raises(ValueError):
        load_annotation_file(tmp_path / "missing.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        load_annotation_file(bad)
    bad.write_text(json.dumps({"images": [{"file": "a.png", "objects": [{"token_type": "focus", "bbox": [1, 2, 3]}]}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="bbox"):
        load_annotation_file(bad)


def test_evaluation_with_real_template_detector_reaches_perfect_score_on_synthetic_frames(catalog: Catalog, tmp_path: Path) -> None:
    from vision.detectors import TemplateTokenDetector
    from vision.evaluation import evaluate_annotation_file

    image = textured_background()
    bbox = paste_token(image, catalog.token_path("blue_bomb"), 120, 80, scale=0.75)
    write_test_image(tmp_path / "frame.png", image)
    dataset = {
        "images": [
            {
                "file": "frame.png",
                "objects": [{"token_type": "blue_bomb", "bbox": list(bbox)}],
            }
        ]
    }
    annotation = tmp_path / "labels.json"
    annotation.write_text(json.dumps(dataset), encoding="utf-8")
    detector = TemplateTokenDetector.from_catalog(catalog, confidence_threshold=0.93, scales=(0.75,))
    report = evaluate_annotation_file(detector, annotation)
    assert report.tp == 1 and report.fp == 0 and report.fn == 0
    assert report.precision == 1.0 and report.recall == 1.0 and report.f1 == 1.0
    assert report.processing["frames"] == 1 and report.processing["mean_ms"] >= 0


# --------------------------------------------------------------------- real runtime safety (mocked adapters)
class _FakeCapture:
    def __init__(self, *args, **kwargs) -> None:
        self.closed = False
        self.grabs = 0

    def is_available(self) -> bool:
        return True

    def grab(self) -> Frame:
        self.grabs += 1
        return make_frame(width=320, height=180, fill=20, timestamp=time.monotonic())

    def close(self) -> None:
        self.closed = True


def test_real_runtime_initializes_controller_and_releases_key_on_focus_loss(catalog: Catalog, monkeypatch) -> None:
    from config import Route, RouteStep
    from engine import runtime as runtime_module

    field = simple_field(
        "real_field",
        routes=(Route("real_hold", "walk", steps=(RouteStep("hold", "w", 2000),), arrival_timeout_ms=5000, arrival_landmark="gate"),),
    )
    small = catalog_with_fields(catalog, [field], token_ids=["focus"])
    profile = profile_for(small, field_id="real_field")
    capture = _FakeCapture()
    focus = MutableFocusMonitor(True)
    controller = SimulatedController()
    called = {"capture": 0, "focus": [], "controller": 0}

    def make_capture(*args, **kwargs):
        called["capture"] += 1
        return capture

    def make_focus(title):
        called["focus"].append(title)
        return focus

    def make_controller():
        called["controller"] += 1
        return controller

    monkeypatch.setattr(runtime_module, "MSSScreenCapture", make_capture)
    monkeypatch.setattr(runtime_module, "create_focus_monitor", make_focus)
    monkeypatch.setattr(runtime_module, "_build_real_controller", make_controller)
    bundle = runtime_module.build_runtime(
        small,
        RuntimeOptions(
            mode="real",
            window_title="Roblox",
            allow_real_input=True,
            tick_interval_s=0.005,
            journal_path=None,
            region=(10, 20, 320, 180),
        ),
        default_profile=profile,
    )
    try:
        assert called == {"capture": 1, "focus": ["Roblox"], "controller": 1}
        bundle.runner.start(profile)
        assert _wait_until(lambda: bundle.engine.state == SessionState.NAVIGATING and controller.held_keys == {"w"}, timeout=2.0)
        focus.focused = False
        assert _wait_until(lambda: bundle.engine.state == SessionState.STOPPED, timeout=2.0)
        assert controller.held_keys == set()
        assert controller.release_all_calls >= 1
        faults = [entry for entry in bundle.journal.entries if entry["kind"] == EventKind.FAULT]
        assert faults and faults[-1]["data"]["fault"] == "focus_lost"
        assert not capture.closed
    finally:
        bundle.close()
    assert capture.closed is True
    assert not bundle.runner.is_worker_alive


def test_real_runtime_closes_capture_when_controller_initialization_fails(catalog: Catalog, monkeypatch) -> None:
    from engine import runtime as runtime_module

    small = catalog_with_fields(catalog, [simple_field()], token_ids=["focus"])
    capture = _FakeCapture()
    monkeypatch.setattr(runtime_module, "MSSScreenCapture", lambda *a, **k: capture)
    monkeypatch.setattr(runtime_module, "create_focus_monitor", lambda title: MutableFocusMonitor(True))

    def broken_controller():
        raise ConfigError("pynput is not available: simulated failure")

    monkeypatch.setattr(runtime_module, "_build_real_controller", broken_controller)
    with pytest.raises(ConfigError, match="pynput"):
        runtime_module.build_runtime(
            small,
            RuntimeOptions(mode="real", window_title="Roblox", allow_real_input=True, journal_path=None),
        )
    assert capture.closed is True


def test_real_runtime_requires_consent_and_title_before_touching_adapters(catalog: Catalog, monkeypatch) -> None:
    from engine import runtime as runtime_module

    small = catalog_with_fields(catalog, [simple_field()], token_ids=["focus"])
    called = []
    monkeypatch.setattr(runtime_module, "MSSScreenCapture", lambda *a, **k: called.append("capture"))
    monkeypatch.setattr(runtime_module, "create_focus_monitor", lambda title: called.append("focus"))
    monkeypatch.setattr(runtime_module, "_build_real_controller", lambda: called.append("controller"))
    with pytest.raises(ConfigError, match="real input mode is disabled"):
        runtime_module.build_runtime(small, RuntimeOptions(mode="real", allow_real_input=False, journal_path=None))
    with pytest.raises(ConfigError, match="window-title"):
        runtime_module.build_runtime(small, RuntimeOptions(mode="real", allow_real_input=True, journal_path=None))
    assert called == []


def _wait_until(predicate, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return bool(predicate())


def test_translator_human_readable_journal_time_and_severity_levels() -> None:
    from engine.events import EngineEvent
    from i18n import Translator

    ru = Translator("ru_RU")
    en = Translator("en_US")
    wall = 1_760_000_000.0
    clock_text = time.strftime("%H:%M:%S", time.localtime(wall))
    info = EngineEvent(EventKind.TARGET_SELECTED, "", {"target": {"token_type": "focus", "priority": 80, "confidence": 0.96}}, 1.25, "TARGETING", wall)
    ru_line = ru.format_event(info)
    assert ru_line.startswith(f"[{clock_text}] [\u0418\u041d\u0424\u041e] ")
    assert "\u0412\u044b\u0431\u0440\u0430\u043d\u0430 \u0446\u0435\u043b\u044c: \u041a\u043e\u043d\u0446\u0435\u043d\u0442\u0440\u0430\u0446\u0438\u044f (\u043f\u0440\u0438\u043e\u0440\u0438\u0442\u0435\u0442 80, \u0443\u0432\u0435\u0440\u0435\u043d\u043d\u043e\u0441\u0442\u044c 0.96)" in ru_line
    en_line = en.format_event(info)
    assert en_line.startswith(f"[{clock_text}] [INFO] ")
    warning = EngineEvent(EventKind.COLLECT_UNCONFIRMED, "", {"target": {"token_type": "focus", "priority": 80, "confidence": 0.9}, "attempt": 1, "verification": {"reason": "target_still_visible"}}, 2.0, "VERIFYING", wall)
    assert "[\u0412\u041d\u0418\u041c\u0410\u041d\u0418\u0415]" in ru.format_event(warning)
    assert "[WARNING]" in en.format_event(warning)
    error = EngineEvent(EventKind.FAULT, "x", {"fault": "focus_lost"}, 3.0, "RECOVERING", wall)
    assert "[\u041e\u0428\u0418\u0411\u041a\u0410]" in ru.format_event(error) and "[ERROR]" in en.format_event(error)
    assert ru.event_level("fault", {}) == "error" and ru.event_level("state_changed", {}) == "info"
    assert ru.journal_level_label("warning") == "\u0412\u041d\u0418\u041c\u0410\u041d\u0418\u0415"

    catalog = Catalog.load()
    readiness = check_real_mode_readiness(
        catalog=catalog,
        profile=catalog.default_profile(),
        region=None,
        window_title="",
        allow_real_input=False,
        windows=[],
        packages={"mss": "10", "pynput": "1.8"},
    )
    consent = readiness.check("consent")
    assert "\u0420\u0435\u0430\u043b\u044c\u043d\u043e\u0435 \u0443\u043f\u0440\u0430\u0432\u043b\u0435\u043d\u0438\u0435 \u0432\u044b\u043a\u043b\u044e\u0447\u0435\u043d\u043e \u043f\u043e \u0443\u043c\u043e\u043b\u0447\u0430\u043d\u0438\u044e" in ru.preflight_text(consent)
    assert "Real control is disabled by default" in en.preflight_text(consent)
    from controller.diagnostics import DiagnosticResult

    diag = DiagnosticResult("forward", "started", ("w",), True, False, "note")
    ru_diag = ru.diagnostic_result_text(diag, mode="simulate")
    en_diag = en.diagnostic_result_text(diag, mode="real")
    assert "\u0432\u043f\u0435\u0440\u0451\u0434" in ru_diag and "\u041d\u0415 \u043f\u043e\u0434\u0442\u0432\u0435\u0440\u0436\u0434\u0435\u043d\u043e" in ru_diag
    assert "movement NOT verified" in en_diag and "real input" in en_diag
    assert ru.mechanic_name("proximity") == "\u043f\u0440\u0438\u0431\u043b\u0438\u0436\u0435\u043d\u0438\u0435 (\u0431\u0435\u0437 \u043a\u043b\u0438\u043a\u0430)"
    metrics = {"frames": 2, "capture_fps": 10.0, "process_fps": 20.0, "process_ms": 12.5, "resolution": [640, 360], "template_count": 50, "threshold": 0.9, "detected_count": 3, "missed_frames": 1}
    text = ru.vision_metrics_text(metrics)
    assert "FPS" in text and "640\u00d7360" in text and "50" in text
    assert ru.vision_metrics_text(None) == "\u0414\u0438\u0430\u0433\u043d\u043e\u0441\u0442\u0438\u043a\u0430 \u0437\u0440\u0435\u043d\u0438\u044f: \u043d\u0435\u0442 \u0434\u0430\u043d\u043d\u044b\u0445 \u2014 \u0437\u0430\u043f\u0443\u0441\u0442\u0438\u0442\u0435 Live Vision \u0438\u043b\u0438 \u0441\u0435\u0441\u0441\u0438\u044e."
