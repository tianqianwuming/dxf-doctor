"""High-level DXF diagnostic runner."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from ezdxf.document import Drawing

from dxf_doctor.dwg import load_cad_document
from dxf_doctor.i18n import localize_issues
from dxf_doctor.models import (
    CheckConfig,
    DiagnosticReport,
    DrawingSummary,
    Issue,
    Severity,
    sort_issues_by_priority,
)
from dxf_doctor.rules import ALL_RULE_CHECKS, build_scene_index, compute_health_score


def diagnose_document(
    doc: Drawing,
    file_path: str = "<memory>",
    config: CheckConfig | None = None,
) -> DiagnosticReport:
    """Run all enabled geometry and drafting rules on an already-loaded ezdxf Drawing."""
    cfg = config or CheckConfig()
    scene = build_scene_index(doc, cfg)

    issues: list[Issue] = []
    for rule_fn in ALL_RULE_CHECKS:
        issues.extend(rule_fn(scene, cfg))

    sort_issues_by_priority(issues)
    for idx, issue in enumerate(issues, start=1):
        issue.id = idx
    localize_issues(issues, cfg.lang)

    type_counts = Counter(ent.dxftype() for ent in scene.entities)
    layers = sorted({ent.dxf.get("layer", "0") for ent in scene.entities})
    summary = DrawingSummary(
        entity_count=len(scene.entities),
        entity_types=dict(sorted(type_counts.items())),
        layers=layers,
        dxf_version=doc.dxfversion,
        bbox=scene.full_bbox,
    )

    score = compute_health_score(issues)
    if cfg.strict:
        passed = not any(i.severity in (Severity.ERROR, Severity.WARNING) for i in issues)
    else:
        passed = not any(i.severity == Severity.ERROR for i in issues)

    return DiagnosticReport(
        file_path=str(file_path),
        summary=summary,
        scale=scene.scale,
        issues=issues,
        score=score,
        passed=passed,
    )


def diagnose(path: str | Path, config: CheckConfig | None = None) -> DiagnosticReport:
    """Load a DXF or DWG file from disk and run full diagnostics."""
    p = Path(path)
    doc = load_cad_document(p)
    return diagnose_document(doc, file_path=str(p), config=config)
