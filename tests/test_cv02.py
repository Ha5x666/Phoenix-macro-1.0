from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from capture import Frame
from config import Catalog, ConfigError, Profile
from config.models import TokenSetting, normalize_profile, validate_profile
from engine.live_vision import LiveVisionSession
from i18n import Translator
from tests.helpers import (
    ScriptedCapture,
    ScriptedDetector,
    make_frame,
    make_observation,
    paste_token,
    profile_for,
    textured_background,
    write_test_image,
)
from ui.notifications import DetectionNotifier
from ui.overlay import (
    OverlayItem,
    OverlayWindow,
    frame_rect_to_overlay,
    overlay_support,
    overlay_window_geometry,
)
from ui.preview import fit_rect, frame_rect_to_widget, widget_to_frame
from vision import (
    AnnotationSession,
    Observation,
    RawMatch,
    ReferenceTemplate,
    TemplateMatcher,
    TemplateTokenDetector,
    build_token_detector,
    load_reference_template,
)
from vision.evaluation import evaluate_detector


# --------------------------------------------------------------------- catalog / template loading / filters
def test_all_50_templates_load_with_unique_ids_and_localized_names(catalog: Catalog) -> None:
    assert len(catalog.token_order) == 50
    assert len(catalog.tokens) == 50
    ru, en = Translator("ru_RU"), Translator("en_US")
    ru_names = [ru.token_name(tid) for tid in catalog.token_order]
    en_names = [en.token_name(tid) for tid in catalog.token_order]
    assert len(set(ru_names)) == 50
    assert len(set(en_names)) == 50
    assert all(any("\u0400" <= ch <= "\u04ff" for ch in name) for name in ru_names)
    detector = TemplateTokenDetector.from_catalog(catalog, confidence_threshold=0.9, scales=(0.75, 1.0))
    assert len(detector.loaded_token_ids) == 50 and detector.template_count == 50
    assert detector.load_errors == []
    assert set(detector.loaded_token_ids) == set(catalog.token_order)


def test_corrupt_template_is_excluded_with_diagnostic_message(catalog: Catalog, tmp_path: Path) -> None:
    # Build a temporary catalog with a broken PNG next to valid templates.
    bad_path = tmp_path / "broken_token.png"
    bad_path.write_bytes(b"not a real png")
    good_path = tmp_path / "focus.png"
    good_path.write_bytes(catalog.token_path("focus").read_bytes())
    from config import Catalog as _Catalog
    from config.models import TokenDefinition

    broken_catalog = _Catalog(
        asset_dir=tmp_path,
        fields=dict(catalog.fields),
        tokens={
            "focus": TokenDefinition("focus", "Focus", "focus.png", "token"),
            "broken_token": TokenDefinition("broken_token", "Broken", "broken_token.png", "token"),
        },
        field_order=catalog.field_order,
        token_order=("focus", "broken_token"),
    )
    detector = TemplateTokenDetector.from_catalog(broken_catalog, confidence_threshold=0.9, scales=(1.0,))
    assert detector.loaded_token_ids == ("focus",)
    assert any("broken_token" in message for message in detector.load_errors)


def test_token_filter_all_enabled_single_and_empty(catalog: Catalog) -> None:
    profile = catalog.default_profile()
    profile.tokens = [TokenSetting(tid, tid in ("focus", "blue_bomb", "rag_unknown"), 50) if tid != "rag_unknown" else TokenSetting(tid, True, 50) for tid in catalog.token_order]
    # Disable most tokens.
    for setting in profile.tokens:
        setting.enabled = setting.token_type in ("focus", "blue_bomb")
    detector = build_token_detector(catalog, validate_profile(normalize_profile(profile, catalog), catalog))
    assert set(detector.loaded_token_ids) == {"focus", "blue_bomb"}
    assert detector.template_count == 2

    # Single-token diagnostic filter.
    profile.token_filter_mode = "single"
    profile.token_filter_id = "red_bomb"
    single = build_token_detector(catalog, validate_profile(normalize_profile(profile, catalog), catalog))
    assert single.loaded_token_ids == ("red_bomb",) and single.template_count == 1

    # No enabled tokens -> safe empty detector, no exception.
    for setting in profile.tokens:
        setting.enabled = False
    profile.token_filter_mode = "all"
    profile.token_filter_id = None
    empty = build_token_detector(catalog, validate_profile(normalize_profile(profile, catalog), catalog))
    assert empty.detect(Frame(image=textured_background())) == []
    assert empty.template_count == 0
    profile.token_filter_mode = "single"
    profile.token_filter_id = None
    with pytest.raises(ConfigError):
        validate_profile(profile, catalog)
    bad = catalog.default_profile()
    bad.token_filter_mode = "single"
    bad.token_filter_id = "no_such_token"
    with pytest.raises(ConfigError):
        validate_profile(bad, catalog)


def test_profile_token_filter_and_cv02_fields_roundtrip(catalog: Catalog) -> None:
    profile = catalog.default_profile()
    profile.token_filter_mode = "single"
    profile.token_filter_id = "pollen_haze"
    profile.ambiguity_margin = 0.05
    profile.confirm_frames = 3
    profile.label_switch_frames = 4
    profile.lost_ttl_frames = 5
    data = profile.to_dict()
    assert data["detection"]["token_filter"] == {"mode": "single", "token_id": "pollen_haze"}
    restored = validate_profile(normalize_profile(Profile.from_dict(data), catalog), catalog)
    assert restored.token_filter_mode == "single" and restored.token_filter_id == "pollen_haze"
    assert restored.ambiguity_margin == pytest.approx(0.05)
    assert restored.confirm_frames == 3 and restored.label_switch_frames == 4 and restored.lost_ttl_frames == 5


# --------------------------------------------------------------------- ambiguity / statuses / temporal stability
def test_ambiguous_competition_between_two_templates_is_reported_not_guessed(catalog: Catalog) -> None:
    template = load_reference_template(catalog.token_path("blue_bomb"), label="class_a")
    clone = load_reference_template(catalog.token_path("blue_bomb"), label="class_b")
    matcher = TemplateMatcher([template, clone], scales=(0.75,), threshold=0.90, ambiguity_margin=0.03)
    image = textured_background()
    paste_token(image, catalog.token_path("blue_bomb"), 120, 80, scale=0.75)
    matches = matcher.match(image)
    assert len(matches) == 1
    match = matches[0]
    assert match.ambiguous is True and match.status == "ambiguous"
    assert match.runner_up in ("class_a", "class_b")
    assert match.runner_up != match.label
    assert match.runner_up_confidence > 0.9
    assert match.margin is not None and abs(match.margin) <= 0.03 + 1e-9
    payload = match.to_dict()
    assert payload["status"] == "ambiguous" and payload["runner_up"] == match.runner_up

    detector = TemplateTokenDetector([template, clone], confidence_threshold=0.90, scales=(0.75,))
    observations = detector.detect(Frame(image=image, timestamp=1.0))
    assert len(observations) == 1
    obs = observations[0]
    assert obs.status == "ambiguous" and obs.runner_up is not None and obs.runner_up != obs.token_type
    assert obs.to_dict()["status"] == "ambiguous"


class _FakeMatcher:
    def __init__(self, script: list[list[RawMatch]]) -> None:
        self.script = script
        self.calls = 0
        self.threshold = 0.9

    @property
    def labels(self) -> tuple[str, ...]:
        return ("focus", "red_bomb")

    def match(self, image):
        index = min(self.calls, len(self.script) - 1)
        self.calls += 1
        return list(self.script[index])

    def match_tracked(self, image, *, label, scale, bbox, search_margin_px=48, threshold=None):
        index = min(self.calls, len(self.script) - 1)
        self.calls += 1
        return self.script[index][0] if self.script[index] else None


def _raw(label: str, x: int = 100, *, confidence: float = 0.95, ambiguous: bool = False, runner_up: str | None = None, margin: float | None = None) -> RawMatch:
    return RawMatch(
        label=label,
        bbox=(x, 100, 40, 40),
        confidence=confidence,
        scale=1.0,
        runner_up=runner_up if not ambiguous else (runner_up or ("red_bomb" if label == "focus" else "focus")),
        runner_up_confidence=confidence - 0.01 if ambiguous else 0.0,
        margin=margin if margin is not None else (-0.01 if ambiguous else 0.2),
        ambiguous=ambiguous,
        status="ambiguous" if ambiguous else "candidate",
    )


def _tracking_detector(script: list[list[RawMatch]], **kwargs) -> TemplateTokenDetector:
    templates = [
        load_reference_template(Catalog.load().token_path("focus"), label="focus"),
        load_reference_template(Catalog.load().token_path("red_bomb"), label="red_bomb"),
    ]
    detector = TemplateTokenDetector(templates, confidence_threshold=0.9, scales=(1.0,), tracking=True, full_scan_interval=1, **kwargs)
    detector._matcher = _FakeMatcher(script)  # type: ignore[assignment]
    return detector


def test_tracking_temporal_states_candidate_confirmed_ambiguous_switch_and_lost(catalog: Catalog) -> None:
    detector = _tracking_detector(
        [
            [_raw("focus")],  # frame 1: new candidate
            [_raw("focus")],  # frame 2: confirmed
            [_raw("focus", ambiguous=True)],  # frame 3: ambiguous
            [_raw("red_bomb")],  # frame 4: class flip pending -> ambiguous, label kept
            [_raw("red_bomb")],  # frame 5: second flip -> label switches, candidate
            [],  # frame 6: missed -> lost observation
        ],
        confirm_frames=2,
        label_switch_frames=2,
        lost_ttl_frames=2,
    )
    frame = Frame(image=textured_background(), timestamp=1.0)
    first = detector.detect(frame)
    assert len(first) == 1 and first[0].token_type == "focus" and first[0].status == "candidate"
    assert first[0].track_id == 1

    second = detector.detect(frame)
    assert second[0].track_id == 1 and second[0].status == "confirmed"

    third = detector.detect(frame)
    assert third[0].track_id == 1 and third[0].status == "ambiguous"
    assert third[0].runner_up == "red_bomb"

    fourth = detector.detect(frame)
    assert fourth[0].track_id == 1 and fourth[0].token_type == "focus"  # not switched immediately
    assert fourth[0].status == "ambiguous"

    fifth = detector.detect(frame)
    assert fifth[0].track_id == 1 and fifth[0].token_type == "red_bomb"
    assert fifth[0].status == "candidate"
    assert detector._tracks[0].track_id == 1

    sixth = detector.detect(frame)
    assert sixth == []
    lost = detector.lost_observations
    assert any(item.track_id == 1 and item.status == "lost" and item.token_type == "red_bomb" for item in lost)
    # Lost TTL expires and lost diagnostics disappear.
    detector.detect(frame)
    detector.detect(frame)
    detector.detect(frame)
    assert detector.lost_observations == []


# --------------------------------------------------------------------- annotation dataset / confusion matrix
def test_annotation_session_export_import_and_confusion_matrix(catalog: Catalog, tmp_path: Path) -> None:
    image = textured_background()
    bbox1 = paste_token(image, catalog.token_path("focus"), 100, 80, scale=0.75)
    observations = [
        Observation("focus", bbox1, 0.96, 1.0, 0.75, 1, "confirmed"),
        Observation("red_bomb", (300, 120, 60, 60), 0.91, 1.0, 0.75, 2, "candidate"),
    ]
    session = AnnotationSession(tmp_path / "dataset")
    frame = session.add_frame(image, observations, name="frame_a")
    assert frame.file == "images/frame_a.png" and frame.annotated_file == "annotated/frame_a_annotated.png"
    assert (tmp_path / "dataset" / frame.file).is_file()
    assert (tmp_path / "dataset" / frame.annotated_file).is_file()
    assert len(frame.predictions) == 2 and frame.objects == []
    # accept prediction 0 (focus), reject 1 (false positive), add a manual missed red_bomb.
    session.accept_detection(0, frame=frame)
    session.reject_detection(1, frame=frame)
    session.add_manual_object("red_bomb", (300, 120, 60, 60), frame=frame)
    session.relabel_detection(0, "focus", frame=frame)  # idempotent relabel
    path = session.save()
    payload = json.loads(path.read_text(encoding="utf-8"))
    entry = payload["images"][0]
    assert len(entry["objects"]) == 3  # accepted + manual + duplicate relabel accepted
    # remove duplicate entries to keep one manual ground-truth object
    session.remove_object(2, frame=frame)
    session.remove_object(0, frame=frame)
    session.save()
    entry = json.loads(path.read_text(encoding="utf-8"))["images"][0]
    assert len(entry["objects"]) == 1 and entry["objects"][0]["source"] == "manual"
    assert entry["predictions"][1].get("token_type") == "red_bomb"

    reloaded = AnnotationSession(tmp_path / "dataset")
    assert len(reloaded.frames) == 1 and len(reloaded.frames[0].objects) == 1
    exported = reloaded.export_evaluation_dataset(tmp_path / "labels.json")
    labels = json.loads(exported.read_text(encoding="utf-8"))
    assert labels["images"][0]["objects"][0]["token_type"] == "red_bomb"

    # Reload a useful dataset: GT focus at bbox1; detector predicts wrong class at same box + extra.
    session2 = AnnotationSession(tmp_path / "dataset2")
    frame2 = session2.add_frame(image, [Observation("focus", bbox1, 0.95, 1.0, 0.75, 1)], name="frame_b")
    session2.accept_detection(0, frame=frame2)
    session2.save()

    class WrongDetector:
        def detect(self, frame):
            return [
                Observation("red_bomb", bbox1, 0.93, 1.0, 0.75, 5, "confirmed"),
                Observation("blue_bomb", (500, 300, 50, 50), 0.91, 1.0, 0.75, 6, "confirmed"),
            ]

    from vision.evaluation import evaluate_annotation_file

    report = evaluate_annotation_file(WrongDetector(), tmp_path / "dataset2" / "annotations.json")
    payload = report.to_dict()
    assert payload["tp"] == 0 and payload["fp"] == 2 and payload["fn"] == 1
    assert payload["precision"] == 0.0 and payload["recall"] == 0.0 and payload["f1"] == 0.0
    confusion = payload["confusion_matrix"]
    assert confusion["focus"]["red_bomb"] == 1
    assert confusion["<false_positive>"]["blue_bomb"] == 1
    with pytest.raises(ValueError):
        session.add_manual_object("focus", (10, 10, 0, 5), frame=frame)
    with pytest.raises(ValueError):
        session.accept_detection(99, frame=frame)


# --------------------------------------------------------------------- preview mapping / overlay geometry / notifications
def test_preview_coordinate_mapping_with_letterbox_and_aspect_ratio() -> None:
    fit = fit_rect(1920, 1080, 800, 600)
    assert fit.width == pytest.approx(800)
    assert fit.height == pytest.approx(450)
    assert fit.x == pytest.approx(0)
    assert fit.y == pytest.approx(75)
    assert widget_to_frame(400, 300, fit, 1920, 1080) == pytest.approx((960, 540))
    assert widget_to_frame(0, 0, fit, 1920, 1080) is None  # black bar outside image
    assert widget_to_frame(0, 75, fit, 1920, 1080) == pytest.approx((0, 0))
    assert widget_to_frame(800, 525, fit, 1920, 1080) == pytest.approx((1920, 1080))
    rect = frame_rect_to_widget((960, 540, 192, 108), fit, 1920, 1080)
    assert rect.x == pytest.approx(400)
    assert rect.y == pytest.approx(300)
    assert rect.width == pytest.approx(80)
    assert rect.height == pytest.approx(45)
    portrait = fit_rect(720, 1280, 800, 600)
    assert portrait.x == pytest.approx(231.25)
    assert portrait.y == pytest.approx(0)
    assert portrait.height == pytest.approx(600)


def test_overlay_geometry_dpi_multimonitor_and_clickthrough_flags(qapp) -> None:
    geom = overlay_window_geometry((1920, 100), (1920, 1080), dpr=1.5)
    assert (geom.x, geom.y, geom.width, geom.height) == (1280, 67, 1280, 720)
    neg = overlay_window_geometry((-1920, 0), (1920, 1080), dpr=1.0)
    assert neg.x == -1920 and neg.y == 0
    assert frame_rect_to_overlay((300, 150, 120, 60), (1920, 100), dpr=1.5) == pytest.approx((200, 100, 80, 40))
    with pytest.raises(ValueError):
        overlay_window_geometry((0, 0), (0, 10))
    with pytest.raises(ValueError):
        frame_rect_to_overlay((0, 0, 1, 1), dpr=0)
    support = overlay_support()
    assert "supported" in support and "capture_exclusion" in support
    if support["supported"]:
        overlay = OverlayWindow()
        try:
            from PySide6.QtCore import Qt

            flags = overlay.windowFlags()
            assert flags & Qt.WindowType.WindowTransparentForInput
            assert flags & Qt.WindowType.WindowStaysOnTopHint
            assert flags & Qt.WindowType.WindowDoesNotAcceptFocus
            assert overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            assert overlay.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            assert overlay.focusPolicy() == Qt.FocusPolicy.NoFocus
            overlay.set_items([OverlayItem((10, 20, 30, 40), "Focus", 0.96, 3, "confirmed")])
            assert overlay.items[0].track_id == 3
        finally:
            overlay.close()


def test_notifications_are_rate_limited_deduplicated_and_filtered() -> None:
    clock = [0.0]
    notifier = DetectionNotifier(enabled=True, min_interval_s=2.0, clock=lambda: clock[0])
    confirmed = Observation("focus", (0, 0, 20, 20), 0.963, 0.0, 1.0, 7, "confirmed")
    assert notifier.maybe_notify(confirmed, "Концентрация") == "Концентрация — 96%"
    # Same track ID is never repeated.
    assert notifier.maybe_notify(confirmed, "Концентрация") is None
    # New track within the minimum interval is rate limited.
    clock[0] = 1.0
    second = Observation("red_bomb", (10, 10, 20, 20), 0.95, 0.0, 1.0, 8, "confirmed")
    assert notifier.maybe_notify(second, "Красная бомба") is None
    clock[0] = 1.5
    assert notifier.maybe_notify(second, "Красная бомба") is None
    clock[0] = 2.0
    assert notifier.maybe_notify(second, "Красная бомба") == "Красная бомба — 95%"
    # Candidates, ambiguous and lost are not notified.
    clock[0] = 20.0
    assert notifier.maybe_notify(Observation("focus", (0, 0, 20, 20), 0.99, 0.0, 1.0, 9, "candidate"), "X") is None
    assert notifier.maybe_notify(Observation("focus", (0, 0, 20, 20), 0.99, 0.0, 1.0, 10, "ambiguous"), "X") is None
    # Allowed type filter works.
    filtered = DetectionNotifier(enabled=True, allowed_token_ids={"focus"}, min_interval_s=0.0, clock=lambda: clock[0])
    clock[0] = 30.0
    red = Observation("red_bomb", (10, 10, 20, 20), 0.95, 0.0, 1.0, 11, "confirmed")
    focus = Observation("focus", (10, 10, 20, 20), 0.97, 0.0, 1.0, 12, "confirmed")
    assert filtered.maybe_notify(red, "Красная бомба") is None
    assert filtered.maybe_notify(focus, "Концентрация") == "Концентрация — 97%"
    # Disabled notifier emits nothing.
    disabled = DetectionNotifier(enabled=False, min_interval_s=0.0)
    assert disabled.maybe_notify(focus, "Концентрация") is None
    assert len(notifier.history) == 2


# --------------------------------------------------------------------- GUI tabs / filter / preview / annotation
def test_gui_tabs_filter_preview_click_and_annotation(qapp, catalog, tmp_path: Path, monkeypatch) -> None:
    from PySide6.QtWidgets import QMessageBox

    from tests.test_gui import make_factory, pump_until
    from ui.main_window import MainWindow

    monkeypatch.setenv("PHOENIX_DATA_DIR", str(tmp_path / "data"))
    logs_dir = tmp_path / "logs"
    monkeypatch.setenv("PHOENIX_LOGS_DIR", str(logs_dir))
    warnings: list[tuple] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args, **kwargs: warnings.append(args) or QMessageBox.StandardButton.Ok)
    small, profile, factory, state = make_factory(catalog, tmp_path)
    window = MainWindow(small, tmp_path / "profiles", factory, initial_profile=profile, initial_mode="simulate")
    try:
        assert window.tabs.count() == 5
        tab_texts = [window.tabs.tabText(i) for i in range(5)]
        assert tab_texts == ["Обзор", "Компьютерное зрение", "Управление", "Автофарм", "Диагностика"]
        assert window.token_filter_combo.itemData(0) == "all"
        assert window.token_filter_combo.findData("focus") >= 0
        assert window.notify_filter_combo.itemData(0) == "all"
        assert window.manual_token_combo.findData("focus") >= 0
        # Select single-token diagnostic filter and save profile.
        window.token_filter_combo.setCurrentIndex(window.token_filter_combo.findData("red_bomb"))
        qapp.processEvents()
        saved = tmp_path / "profiles" / "cv_filter.json"
        assert window._save_profile_to(saved) is True
        raw = json.loads(saved.read_text(encoding="utf-8"))
        assert raw["detection"]["token_filter"] == {"mode": "single", "token_id": "red_bomb"}
        loaded = window._load_profile_from(saved)
        assert loaded is True
        assert window.token_filter_combo.currentData() == "red_bomb"
        # Preview mapping and selection: feed a fake frame with two observations.
        frame = make_frame(width=640, height=360)
        obs1 = Observation("focus", (100, 80, 40, 40), 0.95, 1.0, 0.75, 1, "confirmed")
        obs2 = Observation("red_bomb", (300, 150, 60, 60), 0.91, 1.0, 0.75, 2, "candidate", runner_up="focus", runner_up_confidence=0.90, margin=0.01)
        window._update_preview(frame, [obs1, obs2], None, [])
        window._set_objects([obs1, obs2], None, [])
        qapp.processEvents()
        assert window.objects_list.count() == 2
        row0 = window.objects_list.item(0).text()
        assert "Концентрация" in row0 and "ID=1" in row0 and "подтверждено" in row0
        row1 = window.objects_list.item(1).text()
        assert "Красная бомба" in row1 and "предварительно" in row1
        # Selecting list item highlights and updates detail.
        window.objects_list.setCurrentRow(1)
        qapp.processEvents()
        detail = window.object_detail_label.text()
        assert "Красная бомба" in detail and "Track ID: 2" in detail and "конкурент: Концентрация" in detail
        assert window._selected_bbox() == (300, 150, 60, 60)
        # Clicking at frame coordinates selects the object under the cursor.
        window._on_preview_frame_clicked(110.0, 90.0)
        qapp.processEvents()
        assert window.objects_list.currentRow() == 0
        assert "Концентрация" in window.object_detail_label.text()
        # Annotate current frame: save, accept, reject false, add manual.
        window._annotation_save_frame_clicked()
        assert window._annotation_frame is not None
        session_dir = logs_dir / "diagnostics" / "dataset"
        assert (session_dir / "images").is_dir() and (session_dir / "annotated").is_dir()
        assert len(window._annotation_frame.predictions) == 2
        window.objects_list.setCurrentRow(0)
        window._annotation_correct_clicked()
        window.objects_list.setCurrentRow(1)
        window._annotation_false_clicked()
        window._pending_manual_token = "pollen_haze"
        window._on_manual_region_selected(400, 200, 50, 50)
        annotation_json = json.loads((session_dir / "annotations.json").read_text(encoding="utf-8"))
        objects = annotation_json["images"][0]["objects"]
        assert len(objects) == 2
        assert {obj["token_type"] for obj in objects} == {"focus", "pollen_haze"}
        assert any(obj["source"] == "manual" for obj in objects)
        # Notifications: processing detections emits only once per track id.
        window.notifications_check.setChecked(True)
        window.notify_filter_combo.setCurrentIndex(window.notify_filter_combo.findData("all"))
        window._process_detection_events([obs1])
        window._process_detection_events([obs1])
        qapp.processEvents()
        history = [window.detection_history_list.item(i).text() for i in range(window.detection_history_list.count())]
        assert sum("Концентрация — 95%" in line for line in history) == 1
        window.notifications_label.setVisible(False)
        # English tab/localization.
        window.language_combo.setCurrentIndex(window.language_combo.findData("en_US"))
        qapp.processEvents()
        assert [window.tabs.tabText(i) for i in range(5)] == ["Overview", "Computer Vision", "Control", "AutoFarm", "Diagnostics"]
        assert window.token_filter_combo.itemText(0) == "All tokens (enabled)"
    finally:
        window.close()


def test_live_vision_with_tracking_exposes_lost_and_never_sends_input(catalog: Catalog) -> None:
    from capture import Frame
    from config.catalog import Catalog as CatalogModel
    from config.models import Profile, TokenSetting

    token = catalog.tokens["focus"]
    field_id = catalog.field_order[0]
    small = CatalogModel(
        asset_dir=catalog.asset_dir,
        fields={field_id: catalog.fields[field_id]},
        tokens={"focus": token},
        field_order=(field_id,),
        token_order=("focus",),
    )
    profile = Profile(name="tiny", field_id=field_id, tokens=[TokenSetting("focus", True, 50)])
    profile = validate_profile(normalize_profile(profile, small), small)
    with_token = textured_background()
    paste_token(with_token, catalog.token_path("focus"), 120, 80, scale=0.75)
    empty = textured_background()
    detector = TemplateTokenDetector.from_catalog(
        small,
        confidence_threshold=0.90,
        scales=(0.75,),
        tracking=True,
        full_scan_interval=10,
        confirm_frames=1,
        lost_ttl_frames=2,
    )
    capture = ScriptedCapture(
        [
            Frame(image=with_token, timestamp=0.0),
            Frame(image=empty, timestamp=0.1),
            Frame(image=empty, timestamp=0.2),
            Frame(image=empty, timestamp=0.3),
        ]
    )
    session = LiveVisionSession(catalog=small, profile=profile, capture=capture, detector=detector, frame_interval_s=0.01)
    first = session.process_once(now=0.0)
    assert first.capture_ok and len(first.observations) == 1
    assert first.observations[0].token_type == "focus"
    assert first.observations[0].track_id == 1
    assert first.observations[0].status == "confirmed"
    assert not hasattr(session, "controller")
    second = session.process_once(now=0.1)
    assert second.observations == []
    third = session.process_once(now=0.2)
    assert third.observations == []
    lost = list(third.lost_observations)
    assert any(item.track_id == 1 and item.status == "lost" and item.token_type == "focus" for item in lost)
    assert session.last_metrics is not None
    from engine.live_vision import live_vision_sends_input

    assert live_vision_sends_input() is False
