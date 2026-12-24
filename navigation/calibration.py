"""Route calibration status and concrete material requirements.

Nothing in this module invents game keys, timings, coordinates or landmark
IDs.  It inspects ``config/data/fields.json`` and ``assets/landmarks/`` and
reports which routes are still illustrative placeholders, plus the exact
materials needed to calibrate them on a permitted test server.
"""

from __future__ import annotations

import time
from typing import Any

from config.catalog import Catalog
from config.models import FieldDefinition, Route


def landmark_template_dir(catalog: Catalog):
    return catalog.asset_dir / "landmarks"


def route_calibration_status(catalog: Catalog, route: Route) -> dict[str, Any]:
    landmarks_dir = landmark_template_dir(catalog)
    landmark = route.arrival_landmark
    template_path = None
    template_exists = False
    if landmark:
        candidate = landmarks_dir / f"{landmark}.png"
        template_path = str(candidate)
        template_exists = candidate.is_file()
    issues: list[str] = []
    if not route.steps:
        issues.append("route has no steps")
    if not landmark:
        issues.append("arrival_landmark is not configured")
    elif not template_exists:
        issues.append(f"arrival landmark template is missing: {landmarks_dir / (landmark + '.png')}")
    calibrated = not issues
    return {
        "route_id": route.id,
        "method": route.method,
        "steps": len(route.steps),
        "duration_ms_total": int(sum(step.duration_ms for step in route.steps)),
        "arrival_landmark": landmark,
        "landmark_template": template_path,
        "landmark_template_exists": template_exists,
        "calibrated": calibrated,
        "status": "calibrated" if calibrated else "needs_calibration",
        "issues": issues,
        "description": route.description,
    }


def field_calibration_status(catalog: Catalog, field: FieldDefinition) -> dict[str, Any]:
    routes = [route_calibration_status(catalog, route) for route in field.routes]
    return {
        "field_id": field.id,
        "name": field.name,
        "description": field.description,
        "routes": routes,
        "calibrated": bool(routes) and all(item["calibrated"] for item in routes),
    }


def required_calibration_materials(catalog: Catalog) -> list[str]:
    """Concrete list of screenshots/recordings/labels needed for calibration."""
    materials: list[str] = [
        "An explicitly permitted test server (or private test place) where automation rules allow testing.",
        "Per field: one landmark PNG screenshot of the arrival area, saved as assets/landmarks/<arrival_landmark>.png and referenced from config/data/fields.json.",
        "Per walking route: a raw screen recording (or ordered PNG frame sequence with timestamps) of walking from the spawn/base to the field, showing the actual keys held and their durations.",
        "Per cannon route: a raw recording of activating the cannon and the post-shot movement/arrival, including the exact key/click sequence and timings.",
        "For each route: the observed arrival landmark appearance at the final position and confirmation that the landmark is visible before the route fully ends.",
        "For collection calibration: raw frames before/during/after a real token collection and confirmation of the real mechanic (physical proximity, click, key press, or automatic pickup).",
        "For recognition accuracy: a labelled dataset JSON (vision.evaluation format) with real frames and token_type + bbox ground truth for all tokens that actually spawn.",
        "For verification calibration: post-collection frames that show what really changes when a token is collected (score/HUD, animation, token disappearance) versus camera movement or occlusion.",
    ]
    landmarks_dir = landmark_template_dir(catalog)
    for field_id in catalog.field_order:
        field = catalog.fields[field_id]
        for route in field.routes:
            landmark = route.arrival_landmark
            if not landmark:
                materials.append(
                    f"Field '{field.id}' ({route.method} route '{route.id}'): choose an arrival_landmark id and provide {landmarks_dir / '<id>.png'}."
                )
            elif not (landmarks_dir / f"{landmark}.png").is_file():
                materials.append(
                    f"Route '{route.id}' of field '{field.id}': missing landmark template {landmarks_dir / (landmark + '.png')}."
                )
    return materials


def build_calibration_report(catalog: Catalog) -> dict[str, Any]:
    fields = [field_calibration_status(catalog, catalog.fields[field_id]) for field_id in catalog.field_order]
    routes = [route for field in fields for route in field["routes"]]
    calibrated = [route for route in routes if route["calibrated"]]
    return {
        "schema_version": 1,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "summary": {
            "fields": len(fields),
            "routes": len(routes),
            "calibrated_routes": len(calibrated),
            "uncalibrated_routes": len(routes) - len(calibrated),
            "walk_routes": sum(1 for route in routes if route["method"] == "walk"),
            "cannon_routes": sum(1 for route in routes if route["method"] == "cannon"),
        },
        "fields": fields,
        "required_materials": required_calibration_materials(catalog),
        "note": (
            "All timings, keys and routes in config/data/fields.json are illustrative "
            "placeholders unless explicitly calibrated and confirmed in an allowed test environment."
        ),
    }


def format_calibration_report(report: dict[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "Navigation route calibration report",
        f"fields={summary['fields']} routes={summary['routes']} "
        f"calibrated={summary['calibrated_routes']} uncalibrated={summary['uncalibrated_routes']} "
        f"walk={summary['walk_routes']} cannon={summary['cannon_routes']}",
        "",
        "Routes:",
    ]
    for field in report["fields"]:
        lines.append(f"- {field['field_id']}: {field['name']}")
        for route in field["routes"]:
            lines.append(
                f"    {route['route_id']} [{route['method']}] status={route['status']} "
                f"steps={route['steps']} landmark={route['arrival_landmark'] or 'none'}"
            )
            for issue in route["issues"]:
                lines.append(f"      ! {issue}")
    lines.append("")
    lines.append("Required materials:")
    for index, item in enumerate(report["required_materials"], start=1):
        lines.append(f"{index}. {item}")
    return "\n".join(lines)


__all__ = [
    "build_calibration_report",
    "field_calibration_status",
    "format_calibration_report",
    "landmark_template_dir",
    "required_calibration_materials",
    "route_calibration_status",
]
