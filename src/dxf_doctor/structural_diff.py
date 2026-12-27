"""Dual-drawing structural integrity comparator (Original Structure vs Modified/Renovation Plan)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ezdxf.document import Drawing

from dxf_doctor.dwg import load_cad_document
from dxf_doctor.geometry import (
    bbox_center,
    bbox_expand,
    bbox_from_points,
    bbox_intersects,
    point_to_segment_projection,
    seg_length,
)
from dxf_doctor.i18n import localize_issues
from dxf_doctor.models import CheckConfig, Issue, Point2D, Severity
from dxf_doctor.rules import LineRecord, build_scene_index, compute_health_score
from dxf_doctor.spatial import SpatialGrid, choose_cell_size


@dataclass
class StructuralDiffReport:
    """Report comparing protected structural elements between original and modified CAD drawings."""

    original_path: str
    modified_path: str
    checked_segments: int
    intact_segments: int
    compromised_segments: int
    issues: list[Issue]
    score: int
    passed: bool

    @property
    def error_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == Severity.ERROR)

    @property
    def warning_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == Severity.WARNING)

    def to_dict(self) -> dict[str, Any]:
        return {
            "original_path": self.original_path,
            "modified_path": self.modified_path,
            "passed": self.passed,
            "score": self.score,
            "checked_segments": self.checked_segments,
            "intact_segments": self.intact_segments,
            "compromised_segments": self.compromised_segments,
            "counts": {
                "total": len(self.issues),
                "errors": self.error_count,
                "warnings": self.warning_count,
            },
            "issues": [i.to_dict() for i in self.issues],
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)


def _polygon_edges(loop: list[Point2D]) -> list[tuple[Point2D, Point2D]]:
    if len(loop) < 2:
        return []
    out = [(loop[i], loop[i + 1]) for i in range(len(loop) - 1)]
    if len(loop) >= 3 and seg_length(loop[-1], loop[0]) > 1e-6:
        out.append((loop[-1], loop[0]))
    return out


def compare_structural_documents(
    original_doc: Drawing,
    modified_doc: Drawing,
    *,
    original_path: str = "<original>",
    modified_path: str = "<modified>",
    config: CheckConfig | None = None,
    check_all_walls: bool = False,
) -> StructuralDiffReport:
    """Verify that protected structural elements in original_doc were not deleted or cut in modified_doc."""
    cfg = config or CheckConfig()
    orig_scene = build_scene_index(original_doc, cfg, viewport_layout_scope=None)
    mod_scene = build_scene_index(modified_doc, cfg, viewport_layout_scope=None)

    if orig_scene.scale is None or orig_scene.core_bbox is None:
        return StructuralDiffReport(
            original_path=str(original_path),
            modified_path=str(modified_path),
            checked_segments=0,
            intact_segments=0,
            compromised_segments=0,
            issues=[],
            score=100,
            passed=True,
        )

    scale = orig_scene.scale
    issues: list[Issue] = []

    # Guard against comparing two drawings with completely misaligned coordinate origins
    if mod_scene.core_bbox is not None:
        pad = scale.diagonal * 0.25
        if not bbox_intersects(bbox_expand(orig_scene.core_bbox, pad), mod_scene.core_bbox):
            issues.append(
                Issue(
                    id=1,
                    rule="DXF018",
                    slug="structural-diff-origin-mismatch",
                    severity=Severity.WARNING,
                    message="Original and modified drawings do not overlap in coordinates; align origins before structural diff",
                    location=bbox_center(orig_scene.core_bbox),
                    bbox=orig_scene.core_bbox,
                    handles=[],
                    layer="0",
                    autofixable=False,
                    details={"kind": "origin_mismatch"},
                )
            )
            localize_issues(issues, cfg.lang)
            return StructuralDiffReport(
                original_path=str(original_path),
                modified_path=str(modified_path),
                checked_segments=0,
                intact_segments=0,
                compromised_segments=0,
                issues=issues,
                score=compute_health_score(issues),
                passed=not cfg.strict,
            )

    def _is_target_layer(layer: str) -> bool:
        if cfg.is_demolition_layer(layer):
            return False
        if cfg.is_protected_structural_layer(layer):
            return True
        return check_all_walls and cfg.is_wall_layer(layer)

    orig_struct_segs: list[LineRecord] = [
        seg for seg in (*orig_scene.all_segments, *orig_scene.block_segments) if _is_target_layer(seg.layer)
    ]
    for h_idx, (h_layer, loop) in enumerate(orig_scene.hatch_loops):
        if _is_target_layer(h_layer):
            for e_idx, (a, b) in enumerate(_polygon_edges(loop)):
                ln = seg_length(a, b)
                if ln > scale.snap_tol * 4.0:
                    eb = bbox_from_points((a, b))
                    assert eb is not None
                    orig_struct_segs.append(
                        LineRecord(f"HATCH#{h_idx}_{e_idx}", h_layer, a, b, ln, eb, "HATCH_EDGE", f"HATCH#{h_idx}")
                    )

    min_check_len = max(scale.snap_tol * 6.0, scale.diagonal * 0.004)
    orig_struct_segs = [s for s in orig_struct_segs if s.length >= min_check_len]

    if not orig_struct_segs:
        issues.append(
            Issue(
                id=1,
                rule="DXF018",
                slug="structural-diff-no-layers",
                severity=Severity.INFO,
                message="No protected structural layers (load-bearing/shear wall, column, flue) found in original drawing; pass --all-walls to compare all wall layers",
                location=bbox_center(orig_scene.core_bbox),
                bbox=orig_scene.core_bbox,
                handles=[],
                layer="0",
                autofixable=False,
                details={"kind": "no_structural_layers"},
            )
        )
        localize_issues(issues, cfg.lang)
        return StructuralDiffReport(
            original_path=str(original_path),
            modified_path=str(modified_path),
            checked_segments=0,
            intact_segments=0,
            compromised_segments=0,
            issues=issues,
            score=100,
            passed=True,
        )

    # Build spatial index of all surviving non-demolition structural/continuous segments in modified_doc
    mod_segs: list[LineRecord] = [
        seg
        for seg in (*mod_scene.all_segments, *mod_scene.block_segments)
        if not cfg.is_demolition_layer(seg.layer)
        and not cfg.is_annotation_layer(seg.layer)
        and not cfg.is_background_layer(seg.layer)
        and not cfg.is_furniture_layer(seg.layer)
        and not cfg.is_door_layer(seg.layer)
    ]
    for h_idx, (h_layer, loop) in enumerate(mod_scene.hatch_loops):
        if cfg.is_protected_structural_layer(h_layer) or cfg.is_wall_layer(h_layer):
            for e_idx, (a, b) in enumerate(_polygon_edges(loop)):
                ln = seg_length(a, b)
                if ln > scale.zero_tol:
                    eb = bbox_from_points((a, b))
                    assert eb is not None
                    mod_segs.append(
                        LineRecord(f"MHATCH#{h_idx}_{e_idx}", h_layer, a, b, ln, eb, "HATCH_EDGE", f"MHATCH#{h_idx}")
                    )

    mod_grid: SpatialGrid[LineRecord] = SpatialGrid(
        choose_cell_size([s.bbox for s in mod_segs] or [s.bbox for s in orig_struct_segs], scale.diagonal)
    )
    for seg in mod_segs:
        mod_grid.insert(seg.bbox, seg)

    match_tol = max(scale.snap_tol * 4.0, scale.diagonal * 0.0012)
    min_missing_len = max(scale.gap_tol * 1.2, scale.snap_tol * 8.0)

    intact = 0
    compromised = 0
    # Group missing spans by parent_handle so a deleted closed column/flue polyline produces 1 clean alert
    compromised_by_parent: dict[str, tuple[str, float, float, list[Point2D]]] = {}

    for s in orig_struct_segs:
        n_samples = max(7, min(25, int(s.length / max(match_tol * 2.5, 1e-6))))
        missing_pts: list[Point2D] = []
        nearby = mod_grid.query_bbox(s.bbox, margin=match_tol)

        for k in range(n_samples):
            t = 0.06 + 0.88 * (k / max(n_samples - 1, 1))
            pt = (s.start[0] + t * (s.end[0] - s.start[0]), s.start[1] + t * (s.end[1] - s.start[1]))
            covered = False
            for ms in nearby:
                _, d, _, _ = point_to_segment_projection(pt, ms.start, ms.end)
                if d <= match_tol:
                    covered = True
                    break
            if not covered:
                missing_pts.append(pt)

        missing_ratio = len(missing_pts) / n_samples
        missing_len = s.length * missing_ratio
        if missing_ratio >= 0.20 and missing_len >= min_missing_len:
            compromised += 1
            if s.parent_handle in compromised_by_parent:
                p_ly, prev_ml, prev_ol, prev_pts = compromised_by_parent[s.parent_handle]
                compromised_by_parent[s.parent_handle] = (
                    p_ly,
                    prev_ml + missing_len,
                    prev_ol + s.length,
                    [*prev_pts, *missing_pts],
                )
            else:
                compromised_by_parent[s.parent_handle] = (s.layer, missing_len, s.length, missing_pts)
        else:
            intact += 1

    for parent_h, (s_layer, missing_len, orig_len, all_mpts) in compromised_by_parent.items():
        mbox = bbox_from_points(all_mpts) or orig_scene.core_bbox
        assert mbox is not None
        mloc = bbox_center(mbox)
        missing_ratio = missing_len / max(orig_len, 1e-6)
        issues.append(
            Issue(
                id=len(issues) + 1,
                rule="DXF018",
                slug="structural-segment-removed",
                severity=Severity.ERROR,
                message=(
                    f"Protected structural element on '{s_layer}' was removed or hollowed out "
                    f"({missing_len:.1f} / {orig_len:.1f} units missing)"
                ),
                location=mloc,
                bbox=bbox_expand(mbox, scale.gap_tol * 0.5),
                handles=[parent_h],
                layer=s_layer,
                autofixable=False,
                details={
                    "kind": "structural_segment_removed",
                    "structural_layer": s_layer,
                    "missing_length": round(missing_len, 2),
                    "original_length": round(orig_len, 2),
                    "missing_ratio": round(missing_ratio, 3),
                },
            )
        )

    localize_issues(issues, cfg.lang)
    score = compute_health_score(issues)
    passed = not any(i.severity == Severity.ERROR for i in issues) if not cfg.strict else not issues

    return StructuralDiffReport(
        original_path=str(original_path),
        modified_path=str(modified_path),
        checked_segments=len(orig_struct_segs),
        intact_segments=intact,
        compromised_segments=compromised,
        issues=issues,
        score=score,
        passed=passed,
    )


def compare_structural_files(
    original_path: str | Path,
    modified_path: str | Path,
    *,
    config: CheckConfig | None = None,
    check_all_walls: bool = False,
) -> StructuralDiffReport:
    """Load two DXF/DWG drawings and check whether original structural elements remain intact."""
    p_orig = Path(original_path)
    p_mod = Path(modified_path)
    doc_orig = load_cad_document(p_orig)
    doc_mod = load_cad_document(p_mod)
    return compare_structural_documents(
        doc_orig,
        doc_mod,
        original_path=str(p_orig),
        modified_path=str(p_mod),
        config=config,
        check_all_walls=check_all_walls,
    )
