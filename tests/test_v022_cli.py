from __future__ import annotations

import json
from pathlib import Path

import pytest

from config import Catalog
from config.profile_store import ProfileStore
from engine.cli import build_parser, main
from tests.helpers import paste_token, textured_background, write_test_image


def test_cli_controller_diagnostic_simulated_single_and_sequence(capsys) -> None:
    code = main(["controller-diagnostic", "--action", "forward", "--hold-ms", "10"])
    out = capsys.readouterr().out
    assert code == 0
    assert "forward: phase=started" in out
    assert "forward: phase=completed" in out
    assert "movement_verified=False" in out
    assert "simulated controller only" in out and "NOT verified" in out

    code = main(["controller-diagnostic", "--action", "sequence", "--sequence", "forward,back,left,right", "--hold-ms", "5"])
    out = capsys.readouterr().out
    assert code == 0
    for action in ("forward", "back", "left", "right"):
        assert f"{action}: phase=completed" in out
    assert "simulated controller only" in out

    code = main(["controller-diagnostic", "--action", "camera_left"])
    out = capsys.readouterr().out
    assert code == 0 and "camera_left: phase=completed" in out and "keys=left" in out

    code = main(["controller-diagnostic", "--action", "stop"])
    out = capsys.readouterr().out
    assert code == 0 and "stop: phase=stopped" in out


def test_cli_controller_diagnostic_rejects_real_without_explicit_safety(capsys) -> None:
    assert main(["controller-diagnostic", "--mode", "real", "--action", "forward"]) == 2
    err = capsys.readouterr().err
    assert "disabled by default" in err and "--allow-real-input" in err

    assert main(["controller-diagnostic", "--mode", "real", "--action", "forward", "--allow-real-input"]) == 2
    err = capsys.readouterr().err
    assert "window-title" in err

    with pytest.raises(SystemExit) as excinfo:
        main(["controller-diagnostic", "--action", "teleport"])
    assert excinfo.value.code == 2


def test_cli_controller_diagnostic_real_rejects_unfocused_window(capsys, monkeypatch) -> None:
    class _Focus:
        def has_focus(self):
            return False

    monkeypatch.setattr("engine.cli.create_focus_monitor", lambda title: _Focus())
    code = main(
        [
            "controller-diagnostic",
            "--mode",
            "real",
            "--allow-real-input",
            "--window-title",
            "Roblox",
            "--action",
            "forward",
        ]
    )
    err = capsys.readouterr().err
    assert code == 2 and "not focused" in err


def test_cli_calibrate_routes_reports_plan_and_writes_json(catalog: Catalog, tmp_path: Path, capsys) -> None:
    output = tmp_path / "calibration.json"
    code = main(["calibrate-routes", "--json", "--output", str(output)])
    out = capsys.readouterr().out
    assert code == 0
    payload = json.loads(out)
    assert payload["summary"]["routes"] == 3
    assert payload["summary"]["calibrated_routes"] == 0
    assert payload["summary"]["uncalibrated_routes"] == 3
    assert payload["required_materials"]
    assert json.loads(output.read_text(encoding="utf-8"))["schema_version"] == 1

    code = main(["calibrate-routes"])
    text = capsys.readouterr().out
    assert code == 0 and "uncalibrated=3" in text and "Required materials:" in text


def test_cli_evaluate_vision_on_labelled_dataset(catalog: Catalog, tmp_path: Path, capsys) -> None:
    image = textured_background()
    bbox = paste_token(image, catalog.token_path("blue_bomb"), 120, 80, scale=0.75)
    write_test_image(tmp_path / "frame_0001.png", image)
    dataset = {
        "images": [
            {
                "file": "frame_0001.png",
                "objects": [{"token_type": "blue_bomb", "bbox": list(bbox)}],
            }
        ]
    }
    dataset_path = tmp_path / "labels.json"
    dataset_path.write_text(json.dumps(dataset), encoding="utf-8")
    profile = catalog.default_profile()
    profile.confidence_threshold = 0.93
    profile.detection_scales = [0.75]
    profile_path = ProfileStore(tmp_path / "profiles", catalog).save(profile, "eval_profile.json")
    output = tmp_path / "report.json"
    code = main(
        [
            "evaluate-vision",
            "--dataset",
            str(dataset_path),
            "--profile",
            str(profile_path),
            "--output",
            str(output),
            "--iou",
            "0.5",
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "precision=1.0000 recall=1.0000 f1=1.0000" in out
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["tp"] == 1 and report["fp"] == 0 and report["fn"] == 0
    assert report["processing"]["frames"] == 1
    assert report["images"][0]["matched"][0]["iou"] >= 0.99


def test_cli_parser_exposes_v022_diagnostic_and_recording_options() -> None:
    parser = build_parser()
    probe = parser.parse_args(
        ["probe", "--record-dir", "logs/diag", "--save-frames", "--save-annotated", "--duration", "1"]
    )
    assert probe.record_dir == "logs/diag" and probe.save_frames and probe.save_annotated
    diag = parser.parse_args(["controller-diagnostic", "--action", "sequence", "--sequence", "forward,left"])
    assert diag.action == "sequence" and diag.sequence == "forward,left"
    cal = parser.parse_args(["calibrate-routes", "--json"])
    assert cal.json is True
    evaluation = parser.parse_args(["evaluate-vision", "--dataset", "labels.json", "--iou", "0.4"])
    assert evaluation.dataset == "labels.json" and evaluation.iou == 0.4
