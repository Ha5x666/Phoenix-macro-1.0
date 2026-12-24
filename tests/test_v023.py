from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pytest

from capture import Frame
from capture.sources import SequenceFrameCapture
from config import Catalog, ConfigError, FieldDefinition, MovementSettings, Route, RouteStep
from config.models import TokenSetting, normalize_profile, validate_profile
from controller import (
    InstrumentedController,
    SimulatedController,
)
from engine import Engine, EventKind, LatestFramePipeline, SessionState
from engine.pipeline import PipelineSnapshot
from engine.runtime import RuntimeOptions
from gather import Candidate, TargetSelector
from navigation import (
    CharacterMover,
    MovementCalibrationError,
    MovementNoProgressError,
)
from telemetry import EventJournal
from tests.helpers import (
    LandmarkScript,
    MutableFocusMonitor,
    ScriptedCapture,
    ScriptedDetector,
    SimClock,
    catalog_with_fields,
    make_frame,
    make_observation,
    paste_token,
    profile_for,
    simple_field,
    textured_background,
)
from vision import Observation, TemplateTokenDetector
from vision.models import VisionError


# --------------------------------------------------------------------- models / profiles
def test_profile_movement_and_detection_settings_roundtrip_and_backward_compat(catalog: Catalog) -> None:
    profile = catalog.default_profile()
    assert profile.movement.calibrated is False and profile.movement.player_anchor is None
    assert profile.detection_roi == (0.0, 0.0, 1.0, 1.0)
    assert profile.tracking_enabled is True and profile.full_scan_interval == 10
    data = profile.to_dict()
    assert data["movement"]["calibrated"] is False
    assert data["detection"]["roi"] == [0.0, 0.0, 1.0, 1.0]
    assert data["verification"]["min_absence_frames"] == 1

    profile.movement = MovementSettings(
        calibrated=True,
        player_anchor=(0.5, 0.62),
        arrive_radius_px=55.0,
        arrive_confirm_frames=3,
        pulse_ms=150,
        stuck_after_pulses=4,
        min_progress_px=3.0,
        approach_timeout_ms=5000,
    )
    profile.detection_roi = (0.05, 0.12, 0.9, 0.78)
    profile.exclude_regions = [(0.0, 0.0, 1.0, 0.1)]
    profile.verify_min_absence_frames = 2
    profile.full_scan_interval = 15
    payload = profile.to_dict()
    restored = validate_profile(normalize_profile(__import__("config").Profile.from_dict(payload), catalog), catalog)
    assert restored.movement.calibrated is True
    assert restored.movement.player_anchor == pytest.approx((0.5, 0.62))
    assert restored.movement.pulse_ms == 150
    assert restored.detection_roi == pytest.approx((0.05, 0.12, 0.9, 0.78))
    assert restored.exclude_regions == [(0.0, 0.0, 1.0, 0.1)]
    assert restored.verify_min_absence_frames == 2
    assert restored.full_scan_interval == 15

    # Old profile JSON without new sections still loads with safe defaults.
    old_payload = json.loads(json.dumps(catalog.default_profile().to_dict()))
    del old_payload["movement"]
    old_payload["detection"].pop("roi", None)
    old_payload["detection"].pop("exclude_regions", None)
    old_payload["detection"].pop("tracking", None)
    old_payload["detection"].pop("full_scan_interval", None)
    old_payload["verification"].pop("min_absence_frames", None)
    old_profile = validate_profile(normalize_profile(__import__("config").Profile.from_dict(old_payload), catalog), catalog)
    assert old_profile.movement.calibrated is False
    assert old_profile.detection_roi == (0.0, 0.0, 1.0, 1.0)
    assert old_profile.tracking_enabled is True

    with pytest.raises(ConfigError):
        MovementSettings(calibrated=True, player_anchor=(1.2, 0.5))
    bad = profile.copy()
    object.__setattr__(bad, "movement", None)  # direct corruption is caught by validate_profile
    with pytest.raises(ConfigError):
        validate_profile(bad, catalog)
    bad_roi = profile.copy()
    bad_roi.detection_roi = (0.8, 0.8, 0.5, 0.5)
    with pytest.raises(ConfigError):
        validate_profile(bad_roi, catalog)
    with pytest.raises(ConfigError):
        MovementSettings(arrive_radius_px=1.0)
    with pytest.raises(ConfigError):
        MovementSettings(pulse_ms=5)
    with pytest.raises(ConfigError):
        MovementSettings(camera_heading="unknown")


# --------------------------------------------------------------------- controller command logging
def test_instrumented_controller_logs_key_holds_durations_and_errors() -> None:
    clock = SimClock(0.0)
    perfs = iter([0.0, 0.12, 0.2, 0.5, 0.6, 0.9, 1.0])
    commands = []
    inner = SimulatedController()
    controller = InstrumentedController(
        inner,
        on_command=commands.append,
        clock=clock,
        perf_clock=lambda: next(perfs, 2.0),
    )
    controller.key_down("w")
    controller.key_up("w")
    controller.view_actions = inner.actions  # type: ignore[attr-defined]
    assert [a.kind for a in inner.actions] == ["key_down", "key_up"]
    assert commands[0].action == "key_down" and commands[0].phase == "sent" and commands[0].key == "w"
    assert commands[1].action == "key_up" and commands[1].phase == "completed"
    assert commands[1].duration_ms is not None and commands[1].duration_ms > 0
    assert commands[1].held_keys == ()

    commands.clear()
    controller.key_down("a")
    controller.key_down("d")
    controller.release_all()
    assert inner.held_keys == set()
    release = commands[-1]
    assert release.action == "release_all" and release.phase == "release_all"
    assert set(release.held_keys) == {"a", "d"}
    assert "a=" in release.detail and "d=" in release.detail
    assert controller.held_keys == ()

    inner.fail_next("key_down")
    with pytest.raises(Exception):
        controller.key_down("s")
    assert commands[-1].action == "key_down" and commands[-1].phase == "error"
    assert commands[-1].key == "s" and "simulated" in commands[-1].detail
    payload = commands[-1].to_dict()
    assert payload["action"] == "key_down" and payload["phase"] == "error"


# --------------------------------------------------------------------- tracking / ROI / scale / pipeline
def test_template_detector_tracking_roi_exclusions_and_full_frame_coordinates(catalog: Catalog) -> None:
    image = textured_background(640, 360)
    bbox = paste_token(image, catalog.token_path("blue_bomb"), 120, 80, scale=0.75)
    assert bbox == (120, 80, 112, 112)

    detector = TemplateTokenDetector.from_catalog(
        catalog,
        confidence_threshold=0.93,
        scales=(0.75,),
        roi=(0.1, 0.15, 0.5, 0.5),  # crop origin is non-zero
        tracking=True,
        full_scan_interval=20,
    )
    first = detector.detect(Frame(image=image, timestamp=1.0))
    blue = [obs for obs in first if obs.token_type == "blue_bomb"]
    assert len(blue) == 1
    # Coordinates stay in full-frame pixels even when detection uses a ROI crop.
    assert blue[0].bbox == bbox
    assert blue[0].scale == pytest.approx(0.75)
    assert blue[0].track_id == 1 and detector.full_scans == 1
    second = detector.detect(Frame(image=image, timestamp=2.0))
    blue2 = [obs for obs in second if obs.token_type == "blue_bomb"]
    assert len(blue2) == 1 and blue2[0].track_id == 1
    assert blue2[0].bbox == bbox and detector.full_scans == 1
    assert detector.tracked_matches >= 1
    assert blue2[0].to_dict()["track_id"] == 1

    # ROI that does not cover the token excludes it.
    elsewhere = TemplateTokenDetector.from_catalog(
        catalog,
        confidence_threshold=0.93,
        scales=(0.75,),
        roi=(0.5, 0.5, 0.5, 0.5),
        tracking=True,
    )
    assert not [obs for obs in elsewhere.detect(Frame(image=image, timestamp=1.0)) if obs.token_type == "blue_bomb"]

    # Exclude region covering the token hides HUD/interior elements.
    excluded = TemplateTokenDetector.from_catalog(
        catalog,
        confidence_threshold=0.93,
        scales=(0.75,),
        tracking=True,
        exclude_regions=((0.15, 0.2, 0.25, 0.4),),
    )
    assert not [obs for obs in excluded.detect(Frame(image=image, timestamp=1.0)) if obs.token_type == "blue_bomb"]


def test_tracking_stops_reporting_stale_bbox_when_object_moves_away_or_disappears(catalog: Catalog) -> None:
    first_image = textured_background(640, 360)
    paste_token(first_image, catalog.token_path("blue_bomb"), 120, 80, scale=0.75)
    detector = TemplateTokenDetector.from_catalog(
        catalog,
        confidence_threshold=0.93,
        scales=(0.75,),
        tracking=True,
        full_scan_interval=50,
    )
    obs = [o for o in detector.detect(Frame(image=first_image, timestamp=1.0)) if o.token_type == "blue_bomb"]
    assert len(obs) == 1 and obs[0].track_id == 1

    empty_image = textured_background(640, 360)
    second = detector.detect(Frame(image=empty_image, timestamp=2.0))
    assert not [o for o in second if o.token_type == "blue_bomb"]
    # Tracking does not keep emitting stale coordinates forever; full scan prunes tracks.
    detector.detect(Frame(image=empty_image, timestamp=3.0))
    detector.detect(Frame(image=empty_image, timestamp=4.0))
    assert all(track.token_type != "blue_bomb" for track in detector.tracks) or not detector.tracks


def test_plate_pipeline_decouples_capture_and_vision_and_keeps_only_latest_frame() -> None:
    clock = SimClock(0.0)
    frames = [Frame(image=np.full((36, 64, 3), value, dtype=np.uint8), timestamp=clock()) for value in range(1, 12)]
    capture = SequenceFrameCapture(frames, loop=True, clock=lambda: time.monotonic())
    snapshots: list[PipelineSnapshot] = []

    class SlowDetector:
        calls = 0

        def detect(self, frame: Frame):
            SlowDetector.calls += 1
            time.sleep(0.03)
            return [make_observation("focus", 32, 16, width=8, height=8, confidence=0.95)]

    pipeline = LatestFramePipeline(
        capture,
        SlowDetector(),
        clock=lambda: time.monotonic(),
        capture_interval_s=0.002,
        threshold=0.9,
        template_count=3,
        on_snapshot=snapshots.append,
        stop_on_capture_error=True,
    )
    try:
        pipeline.start()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and len(snapshots) < 2:
            time.sleep(0.005)
        assert pipeline.is_running or len(snapshots) >= 2
        time.sleep(0.08)
        snapshot = pipeline.latest()
        assert snapshot is not None and snapshot.frame is not None
        assert snapshot.processed_frames >= 2
        assert snapshot.error_code is None
        # Capture runs independently and overwrites the pending slot instead of queueing.
        assert snapshot.captured_frames >= snapshot.processed_frames
        assert pipeline.skipped_frames >= 1
        assert snapshot.metrics is not None and snapshot.metrics.template_count == 3
        assert snapshot.metrics.process_ms >= 10.0
    finally:
        pipeline.stop()
    assert not pipeline.is_running
    # No callbacks after stop.
    time.sleep(0.06)
    count = len(snapshots)
    time.sleep(0.05)
    assert len(snapshots) == count


def test_pipeline_reports_capture_and_vision_errors_without_blocking() -> None:
    class BrokenCapture:
        def is_available(self):
            return True

        def grab(self):
            raise RuntimeError("grab exploded")

        def close(self):
            pass

    errors: list[tuple[str, str]] = []
    snapshots: list[PipelineSnapshot] = []
    pipeline = LatestFramePipeline(
        BrokenCapture(),
        ScriptedDetector([[]]),
        capture_interval_s=0.001,
        on_error=lambda code, detail: errors.append((code, detail)),
        on_snapshot=snapshots.append,
        stop_on_capture_error=True,
    )
    try:
        pipeline.start()
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and not errors:
            time.sleep(0.01)
        assert errors and errors[0][0] == "capture_error"
        assert "grab exploded" in errors[0][1]
        assert snapshots and snapshots[-1].error_code == "capture_error"
        snapshot = pipeline.latest()
        assert snapshot is not None and snapshot.error_code == "capture_error"
    finally:
        pipeline.stop()


# --------------------------------------------------------------------- AI Gather stabilisation
def test_target_selector_track_id_hysteresis_and_processing_latency_stale_budget() -> None:
    settings = [TokenSetting("focus", True, 50), TokenSetting("red_bomb", True, 50)]
    selector = TargetSelector(settings, confidence_threshold=0.9, stale_after_ms=1000, match_radius_px=40)
    current = Candidate(
        Observation("focus", (100, 100, 20, 20), 0.95, 10.0, 0.75, track_id=7),
        priority=50,
        cost=10.0,
    )
    # Same track moved far beyond the old pixel radius -> still the same target.
    moved = Candidate(
        Observation("focus", (300, 250, 20, 20), 0.94, 11.3, 0.75, track_id=7),
        priority=50,
        cost=150.0,
    )
    other_track = Candidate(
        Observation("focus", (110, 105, 20, 20), 0.99, 11.3, 0.75, track_id=8),
        priority=50,
        cost=5.0,
    )
    selection = selector.select(
        [moved.observation, other_track.observation], 11.3, lambda obs: 10.0, current=current
    )
    assert selection.target is not None and selection.target.track_id == 7
    assert selection.switched is False

    # Processing latency > stale_after_ms: fresh frame accepted, old observation still excluded.
    selector.set_processing_latency_ms(1336.6)
    fresh = Observation("focus", (300, 250, 20, 20), 0.94, 11.3, 0.75, track_id=7)
    assert selector.eligible([fresh], 11.3 + 1.2, lambda obs: 1.0)
    old = Observation("focus", (300, 250, 20, 20), 0.94, 9.0, 0.75, track_id=7)
    assert selector.eligible([old], 11.3, lambda obs: 1.0) == []
    assert selector.stale_after_s >= 1.586


# --------------------------------------------------------------------- movement / strict verification engine
class _VisionWorld:
    def __init__(self, clock: SimClock, *, center=(420.0, 120.0), visible: bool = True) -> None:
        self.clock = clock
        self.center = center
        self.visible = visible
        self.scene_bright = False
        self.width = 640
        self.height = 360

    def frame(self) -> Frame:
        image = np.full((self.height, self.width, 3), 20, dtype=np.uint8)
        if self.scene_bright:
            image[:90, :] = 220
        return Frame(image=image, timestamp=self.clock())

    def detect(self, frame: Frame, index: int) -> list[Observation]:
        if not self.visible:
            return []
        base = make_observation("focus", self.center[0], self.center[1], confidence=0.96)
        return [
            Observation(
                "focus",
                base.bbox,
                base.confidence,
                float(frame.timestamp or 0.0),
                scale=1.0,
                track_id=1,
            )
        ]


def _vision_harness(
    catalog: Catalog,
    *,
    calibrated: bool = True,
    mechanic: str = "proximity",
    single_target: bool = False,
    world: _VisionWorld | None = None,
):
    clock = SimClock(0.0)
    world = world or _VisionWorld(clock)
    field = FieldDefinition("field", "Field")
    small = catalog_with_fields(catalog, [field], token_ids=["focus", "red_bomb", "blue_bomb", "pollen_mark"])
    movement = MovementSettings(
        calibrated=calibrated,
        player_anchor=(0.5, 0.7) if calibrated else None,
        arrive_radius_px=30.0,
        arrive_confirm_frames=2,
        pulse_ms=100,
        max_pulses=8,
        stuck_after_pulses=2,
        min_progress_px=5.0,
        approach_timeout_ms=3000,
    )
    profile = profile_for(
        small,
        field_id="field",
        movement=movement,
        collection_mechanic=mechanic,
        collect_action_ms=100,
        verify_min_scene_change=0.01,
        verify_min_absence_frames=2,
    )
    controller = SimulatedController(initial_cursor=(100.0, 100.0))
    journal = EventJournal(None)
    engine = Engine(
        catalog=small,
        capture=ScriptedCapture(lambda: world.frame(), clock=clock),
        controller=controller,
        detector=ScriptedDetector(lambda frame, index: world.detect(frame, index)),
        focus_monitor=MutableFocusMonitor(True),
        journal=journal,
        clock=clock,
        default_profile=profile,
        vision_movement=True,
        single_target=single_target,
    )
    return engine, profile, controller, journal, clock, world, small


def _tick(engine: Engine, clock: SimClock, advance: float = 0.0) -> None:
    if advance:
        clock.advance(advance)
    engine.tick()


def test_vision_guided_movement_reaches_target_requires_two_absence_frames_and_confirms(catalog: Catalog) -> None:
    engine, profile, controller, journal, clock, world, _small = _vision_harness(catalog)
    assert engine.start(profile, start_at_field=True)
    assert engine.state == SessionState.FARMING
    field_events = [e for e in journal.entries if e["kind"] == EventKind.FIELD_SESSION_STARTED]
    assert len(field_events) == 1 and field_events[0]["data"]["navigation_skipped"] is True
    # No navigation keys are sent in start-at-field test mode.
    assert controller.actions == []

    _tick(engine, clock)  # FARMING selects target -> TARGETING
    assert engine.state == SessionState.TARGETING
    _tick(engine, clock)  # sends first movement pulse (W+D toward upper-right target)
    assert engine.state == SessionState.TARGETING
    assert controller.held_keys == {"w", "d"}
    commands = [e for e in journal.entries if e["kind"] == EventKind.MOVEMENT_COMMAND]
    assert commands and commands[0]["data"]["movement_verified"] is False
    assert commands[0]["data"]["command_sent"] is True
    assert set(commands[0]["data"]["keys"]) == {"w", "d"}
    assert engine.stats.snapshot()["movement_pulses"] == 1
    assert engine.stats.snapshot()["confirmed_collections"] == 0

    # Next fresh frame: target is closer -> progress verified and next pulse sent.
    world.center = (360.0, 190.0)
    _tick(engine, clock, 0.15)
    assert controller.held_keys == {"w", "d"}
    progress_events = [e for e in journal.entries if e["kind"] == EventKind.MOVEMENT_PROGRESS]
    assert progress_events and progress_events[0]["data"]["movement"]["progress"] is True
    assert engine.stats.snapshot()["targets_reached"] == 0

    # Next two fresh frames within arrive radius -> arrival requires confirmation frames.
    world.center = (330.0, 248.0)
    _tick(engine, clock, 0.15)
    assert controller.held_keys == set()
    assert engine.state == SessionState.TARGETING
    assert engine.stats.snapshot()["targets_reached"] == 0
    _tick(engine, clock, 0.15)
    assert engine.state == SessionState.COLLECTING
    assert engine.stats.snapshot()["targets_reached"] == 1
    reached = [e for e in journal.entries if e["kind"] == EventKind.TARGET_REACHED]
    assert len(reached) == 1 and reached[0]["data"]["approach_confirmed"] is True
    assert reached[0]["data"]["movement"]["arrived"] is True
    # Proximity mechanic sends no click; arrival was reached by keys, not a pointer teleport.
    assert not [a for a in controller.actions if a.kind == "click"]
    assert controller.cursor_position() == (100.0, 100.0)

    # Controller commands were journaled with key hold duration.
    controller_events = [e for e in journal.entries if e["kind"] == EventKind.CONTROLLER_COMMAND]
    assert any(e["data"]["action"] == "key_down" and e["data"]["key"] == "w" for e in controller_events)
    ups = [e for e in controller_events if e["data"]["action"] == "key_up" and e["data"].get("duration_ms") is not None]
    assert ups and ups[0]["data"]["duration_ms"] > 0

    # Collection action delay, then two fresh absent frames with observable scene change.
    world.visible = False
    world.scene_bright = True
    _tick(engine, clock, 0.1)  # COLLECTING -> VERIFYING
    assert engine.state == SessionState.VERIFYING
    _tick(engine, clock)  # absent frame 1/2 -> pending, not confirmed
    assert engine.state == SessionState.VERIFYING
    assert engine.stats.snapshot()["confirmed_collections"] == 0
    pending = [e for e in journal.entries if e["kind"] == EventKind.VERIFY_PENDING]
    assert pending and pending[0]["data"]["absent_frames"] == 1 and pending[0]["data"]["required_frames"] == 2
    _tick(engine, clock)  # absent frame 2/2 -> confirmed
    assert engine.state == SessionState.FARMING
    confirmed = [e for e in journal.entries if e["kind"] == EventKind.COLLECT_CONFIRMED]
    assert len(confirmed) == 1
    assert confirmed[0]["data"]["approach_confirmed"] is True
    assert confirmed[0]["data"]["absence_frames"] == 2
    assert confirmed[0]["data"]["target"]["priority"] == 50
    assert controller.held_keys == set()
    assert engine.stats.snapshot()["confirmed_collections"] == 1
    assert engine.stats.snapshot()["collect_attempts"] == 1


def test_uncalibrated_movement_refuses_keys_and_never_confirms_collection(catalog: Catalog) -> None:
    engine, profile, controller, journal, clock, _world, _small = _vision_harness(catalog, calibrated=False)
    assert engine.start(profile, start_at_field=True)
    _tick(engine, clock)  # FARMING -> TARGETING
    assert engine.state == SessionState.TARGETING
    _tick(engine, clock)  # targeting tick raises MovementCalibrationError
    assert engine.state == SessionState.STOPPED
    faults = [e for e in journal.entries if e["kind"] == EventKind.FAULT]
    assert faults and faults[-1]["data"]["fault"] == "movement_uncalibrated"
    assert not [a for a in controller.actions if a.kind in ("key_down", "key_up", "click")]
    assert controller.held_keys == set()
    assert engine.stats.snapshot()["confirmed_collections"] == 0


def test_stationary_character_sends_commands_but_is_detected_as_no_progress_and_not_confirmed(catalog: Catalog) -> None:
    engine, profile, controller, journal, clock, world, _small = _vision_harness(catalog)
    assert engine.start(profile, start_at_field=True)
    _tick(engine, clock)  # select target
    assert engine.state == SessionState.TARGETING
    _tick(engine, clock)  # first pulse sent
    assert controller.held_keys  # movement keys are sent
    # Character does not actually move: target center stays identical.
    _tick(engine, clock, 0.15)  # evaluate pulse -> no progress (1)
    assert engine.state == SessionState.TARGETING
    assert engine.stats.snapshot()["movement_no_progress"] == 1
    # Keep target where it is: second no-progress pulse hits stuck threshold.
    _tick(engine, clock, 0.15)
    assert engine.state == SessionState.STOPPED
    assert controller.held_keys == set()
    faults = [e for e in journal.entries if e["kind"] == EventKind.FAULT]
    assert faults and faults[-1]["data"]["fault"] == "movement_stuck"
    assert not [e for e in journal.entries if e["kind"] == EventKind.COLLECT_CONFIRMED]
    assert not [e for e in journal.entries if e["kind"] == EventKind.COLLECT_ATTEMPT]
    assert engine.stats.snapshot()["confirmed_collections"] == 0
    assert not [a for a in controller.actions if a.kind == "click"]


def test_target_lost_stops_movement_and_does_not_confirm_collection(catalog: Catalog) -> None:
    engine, profile, controller, journal, clock, world, _small = _vision_harness(catalog)
    assert engine.start(profile, start_at_field=True)
    _tick(engine, clock)  # select target
    _tick(engine, clock)  # pulse active
    assert controller.held_keys
    world.visible = False
    _tick(engine, clock, 0.15)
    assert engine.state == SessionState.FARMING
    assert controller.held_keys == set()
    assert any(e["kind"] == EventKind.TARGET_LOST for e in journal.entries)
    assert engine.stats.snapshot()["targets_reached"] == 0
    assert engine.stats.snapshot()["confirmed_collections"] == 0
    assert not [a for a in controller.actions if a.kind == "click"]


def test_natural_disappearance_without_approach_or_with_scene_change_only_does_not_confirm(catalog: Catalog) -> None:
    # Case 1: target never reached, disappears naturally while approaching.
    engine, profile, controller, journal, clock, world, _small = _vision_harness(catalog)
    assert engine.start(profile, start_at_field=True)
    _tick(engine, clock)
    _tick(engine, clock)
    world.visible = False  # natural disappearance, no collection action
    _tick(engine, clock, 0.15)
    assert engine.state == SessionState.FARMING
    assert not [e for e in journal.entries if e["kind"] in (EventKind.COLLECT_ATTEMPT, EventKind.COLLECT_CONFIRMED)]

    # Case 2: even after a confirmed arrival, one absent frame with scene change is only pending;
    # if the target reappears/verification ends, it must not be confirmed.
    engine2, profile2, controller2, journal2, clock2, world2, _small2 = _vision_harness(catalog)
    world2.center = (325.0, 248.0)
    assert engine2.start(profile2, start_at_field=True)
    _tick(engine2, clock2)  # FARMING -> TARGETING
    _tick(engine2, clock2)  # arrival confirmation 1/2
    _tick(engine2, clock2, 0.15)  # arrival confirmation 2/2 -> COLLECTING
    assert engine2.state == SessionState.COLLECTING
    world2.visible = False
    world2.scene_bright = True
    _tick(engine2, clock2, 0.1)
    assert engine2.state == SessionState.VERIFYING
    _tick(engine2, clock2)  # pending 1/2
    assert engine2.state == SessionState.VERIFYING
    assert engine2.stats.snapshot()["confirmed_collections"] == 0
    # Target appears again on the next fresh frame -> collection is not confirmed.
    world2.visible = True
    world2.center = (325.0, 248.0)
    _tick(engine2, clock2)
    assert engine2.state == SessionState.FARMING
    assert engine2.stats.snapshot()["confirmed_collections"] == 0
    unconfirmed = [e for e in journal2.entries if e["kind"] == EventKind.COLLECT_UNCONFIRMED]
    assert unconfirmed and unconfirmed[-1]["data"]["verification"]["reason"] == "target_still_visible"


def test_single_target_test_stops_after_first_confirmed_collection(catalog: Catalog) -> None:
    engine, profile, controller, journal, clock, world, _small = _vision_harness(catalog, single_target=True)
    world.center = (325.0, 248.0)
    assert engine.start(profile, start_at_field=True)
    _tick(engine, clock)  # FARMING -> TARGETING
    _tick(engine, clock)  # arrival confirmation 1/2
    _tick(engine, clock, 0.15)  # arrival confirmation 2/2 -> COLLECTING
    assert engine.state == SessionState.COLLECTING
    world.visible = False
    world.scene_bright = True
    _tick(engine, clock, 0.1)
    assert engine.state == SessionState.VERIFYING
    _tick(engine, clock)
    _tick(engine, clock)
    assert engine.state == SessionState.STOPPED
    stopped = [e for e in journal.entries if e["kind"] == EventKind.STOPPED]
    assert stopped and stopped[-1]["data"]["single_target"] is True
    assert stopped[-1]["data"]["outcome"] == "confirmed"
    assert engine.stats.snapshot()["confirmed_collections"] == 1
    assert controller.held_keys == set()


def test_route_requires_visual_landmark_in_strict_mode_and_start_at_field_skips_navigation(catalog: Catalog) -> None:
    field = simple_field("strict_field", routes=(Route("unverified", "walk", steps=(RouteStep("hold", "w", 500),)),))
    small = catalog_with_fields(catalog, [field], token_ids=["focus"])
    profile = profile_for(small, field_id="strict_field")
    controller = SimulatedController()
    journal = EventJournal(None)
    clock = SimClock(0.0)
    engine = Engine(
        catalog=small,
        capture=ScriptedCapture(lambda: make_frame(timestamp=clock()), clock=clock),
        controller=controller,
        detector=ScriptedDetector([[]]),
        focus_monitor=MutableFocusMonitor(True),
        journal=journal,
        clock=clock,
        require_visual_arrival=True,
    )
    assert engine.start(profile) is False
    assert engine.state == SessionState.STOPPED
    faults = [e for e in journal.entries if e["kind"] == EventKind.FAULT]
    assert faults and faults[-1]["data"]["fault"] == "route_unverified"
    assert not [
        action for action in controller.actions
        if action.kind in ("key_down", "key_up", "tap_key", "click", "move_mouse_to")
    ]  # no navigation keys before calibration check
    assert engine.stats.snapshot()["route_unverified"] == 1

    # Test mode on current field bypasses the unverified route and sends no navigation keys.
    engine2 = Engine(
        catalog=small,
        capture=ScriptedCapture(lambda: make_frame(timestamp=clock()), clock=clock),
        controller=controller,
        detector=ScriptedDetector([[]]),
        focus_monitor=MutableFocusMonitor(True),
        journal=journal,
        clock=clock,
        require_visual_arrival=True,
    )
    assert engine2.start(profile, start_at_field=True) is True
    assert engine2.state == SessionState.FARMING
    assert not [
        action for action in controller.actions
        if action.kind in ("key_down", "key_up", "tap_key", "click", "move_mouse_to")
    ]
    assert engine2.route is None
    assert any(e["kind"] == EventKind.FIELD_SESSION_STARTED for e in journal.entries)


def test_strict_landmark_route_does_not_report_arrival_on_key_sequence_completion(catalog: Catalog) -> None:
    field = simple_field(
        "landmark_field",
        routes=(
            Route(
                "landmark_route",
                "walk",
                steps=(RouteStep("hold", "w", 100),),
                arrival_landmark="field_gate",
                arrival_timeout_ms=500,
            ),
        ),
    )
    small = catalog_with_fields(catalog, [field], token_ids=["focus"])
    profile = profile_for(small, field_id="landmark_field")
    controller = SimulatedController()
    clock = SimClock(0.0)
    journal = EventJournal(None)
    engine = Engine(
        catalog=small,
        capture=ScriptedCapture(lambda: make_frame(timestamp=clock()), clock=clock),
        controller=controller,
        detector=ScriptedDetector([[]]),
        landmark_detector=LandmarkScript([]),
        focus_monitor=MutableFocusMonitor(True),
        journal=journal,
        clock=clock,
        require_visual_arrival=True,
    )
    assert engine.start(profile) is True
    _tick(engine, clock)
    assert controller.held_keys == {"w"}
    _tick(engine, clock, 0.15)  # keys complete, but no landmark has been seen
    assert engine.state == SessionState.NAVIGATING
    assert not [e for e in journal.entries if e["kind"] == EventKind.NAVIGATION_ARRIVED]
    _tick(engine, clock, 0.6)  # timeout -> orientation lost -> safe stop
    assert engine.state == SessionState.STOPPED
    faults = [e for e in journal.entries if e["kind"] == EventKind.FAULT]
    assert faults and faults[-1]["data"]["fault"] == "orientation_lost"
    assert controller.held_keys == set()
