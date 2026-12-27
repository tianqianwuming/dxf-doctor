"""Non-destructive CAD markup exporter placing color-coded non-printing review layers into a copy."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dxf_doctor.checker import diagnose_document
from dxf_doctor.dwg import load_cad_document, save_cad_document
from dxf_doctor.geometry import bbox_diagonal
from dxf_doctor.models import (
    BBox,
    CheckConfig,
    DiagnosticReport,
    Issue,
    MultiSheetReport,
    RenderFilter,
    Severity,
    filter_issues,
)

_SEV_ACI: dict[Severity, int] = {
    Severity.ERROR: 1,    # AutoCAD Red
    Severity.WARNING: 2,  # AutoCAD Yellow
    Severity.INFO: 4,     # AutoCAD Cyan
}


@dataclass
class MarkupReport:
    """Summary of non-printing review markup entities added to a separate CAD copy."""

    input_path: str
    output_path: str
    markup_count: int
    total_issues: int
    layers_created: list[str]
    rule_counts: dict[str, int]
    non_spatial_notes: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_path": self.input_path,
            "output_path": self.output_path,
            "markup_count": self.markup_count,
            "total_issues": self.total_issues,
            "layers_created": list(self.layers_created),
            "rule_counts": dict(self.rule_counts),
            "non_spatial_notes": self.non_spatial_notes,
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)


def _ensure_nonplot_layer(doc: Any, name: str, aci_color: int) -> str:
    layer = doc.layers.get(name) if name in doc.layers else doc.layers.add(name)
    layer.dxf.color = aci_color
    # Non-printing layer flag requires DXF R2000 (AC1015) or newer
    if doc.dxfversion >= "AC1015":
        layer.dxf.plot = 0  # Strictly non-printing so markups never pollute final plots/PDFs
    return name


def _add_markup_label(msp: Any, doc: Any, text: str, x: float, y: float, height: float, layer: str, aci: int) -> None:
    if doc.dxfversion >= "AC1015":
        mt = msp.add_mtext(text, dxfattribs={"layer": layer, "color": aci, "char_height": height})
        mt.set_location((x, y), attachment_point=1)
    else:
        msp.add_text(
            text,
            dxfattribs={"layer": layer, "color": aci, "height": height, "insert": (x, y)},
        )


def _add_markup_box(msp: Any, doc: Any, pts: list[tuple[float, float]], layer: str, aci: int) -> None:
    if doc.dxfversion >= "AC1015":
        msp.add_lwpolyline(pts, close=True, dxfattribs={"layer": layer, "color": aci})
    else:
        for i in range(len(pts)):
            msp.add_line(pts[i], pts[(i + 1) % len(pts)], dxfattribs={"layer": layer, "color": aci})


def _truncate_cad(text: str, limit: int = 64) -> str:
    clean = text.replace("\n", " ").replace("\\P", " ").strip()
    return clean if len(clean) <= limit else clean[: limit - 1] + "..."


def _default_output_path(input_path: Path) -> Path:
    suffix = input_path.suffix.lower() if input_path.suffix else ".dxf"
    return input_path.with_name(f"{input_path.stem}_review{suffix}")


def export_marked_cad(
    input_path: str | Path,
    output_path: str | Path | None = None,
    *,
    report: DiagnosticReport | None = None,
    multi_report: MultiSheetReport | None = None,
    config: CheckConfig | None = None,
    render_filter: RenderFilter | None = None,
    layer_prefix: str = "_DXF_DOCTOR_",
    max_markups: int = 500,
) -> MarkupReport:
    """Write a separate CAD review copy with per-rule non-printing (plot=0) markup layers.

    Never overwrites the input drawing. Each rule gets its own `_DXF_DOCTOR_<RULE>` layer so
    drafters can isolate/freeze/thaw specific issue types right inside AutoCAD and delete them
    when cleanup is finished.
    """
    src = Path(input_path)
    dst = Path(output_path) if output_path else _default_output_path(src)
    if src.resolve() == dst.resolve():
        raise ValueError(
            "Refusing to overwrite the original CAD file with markup layers; "
            "specify a separate output path (e.g. *_review.dxf)."
        )

    cfg = config or CheckConfig()
    rf = render_filter or RenderFilter()
    doc = load_cad_document(src)
    msp = doc.modelspace()

    # Collect (issue, local_scale_diag, anchor_bbox) tuples
    scoped_items: list[tuple[Issue, float, BBox]] = []
    if multi_report is not None:
        all_raw_count = multi_report.total_issues
        default_bb = multi_report.summary.bbox or (0.0, 0.0, 100.0, 100.0)
        default_diag = max(bbox_diagonal(default_bb), 1e-3)
        for sh in multi_report.sheets:
            sh_diag = max(bbox_diagonal(sh.bbox), 1e-3)
            for iss in filter_issues(sh.issues, rf):
                scoped_items.append((iss, sh_diag, sh.bbox))
        for iss in filter_issues(multi_report.global_issues, rf):
            scoped_items.append((iss, default_diag, default_bb))
    else:
        rep = report or diagnose_document(doc, file_path=str(src), config=cfg)
        all_raw_count = len(rep.issues)
        bb = (rep.scale.bbox if rep.scale else rep.summary.bbox) or (0.0, 0.0, 100.0, 100.0)
        diag = max(bbox_diagonal(bb), 1e-3)
        for iss in filter_issues(rep.issues, rf):
            scoped_items.append((iss, diag, bb))

    if max_markups > 0 and len(scoped_items) > max_markups:
        scoped_items = scoped_items[:max_markups]

    layers_created: list[str] = []
    seen_layers: set[str] = set()
    rule_counts: Counter[str] = Counter()
    markup_count = 0
    non_spatial_notes = 0
    note_offset_idx = 0

    for iss, diag, anchor_bb in scoped_items:
        layer_name = f"{layer_prefix}{iss.rule.upper()}"
        aci = _SEV_ACI.get(iss.severity, 4)
        _ensure_nonplot_layer(doc, layer_name, aci)
        if layer_name not in seen_layers:
            seen_layers.add(layer_name)
            layers_created.append(layer_name)

        r = max(diag * 0.011, 1e-3)
        txt_h = max(r * 0.48, 5e-4)
        short_msg = _truncate_cad(iss.message, 58)
        sheet_prefix = f"{iss.sheet_id} " if iss.sheet_id else ""
        label = f"{sheet_prefix}#{iss.id} [{iss.rule}] {short_msg}"

        if iss.rule in ("DXF009", "DXF017"):
            nx = anchor_bb[0]
            ny = anchor_bb[3] + r * (2.5 + note_offset_idx * 2.2)
            _add_markup_label(msp, doc, label, nx, ny, txt_h, layer_name, aci)
            note_offset_idx += 1
            non_spatial_notes += 1
            markup_count += 1
            rule_counts[iss.rule] += 1
            continue

        lx, ly = iss.location
        msp.add_circle((lx, ly), radius=r, dxfattribs={"layer": layer_name, "color": aci})

        if iss.bbox is not None:
            bx0, by0, bx1, by1 = iss.bbox
            bw = bx1 - bx0
            bh = by1 - by0
            if 0 < max(bw, bh) < diag * 0.35:
                pad = r * 0.22
                pts = [
                    (bx0 - pad, by0 - pad),
                    (bx1 + pad, by0 - pad),
                    (bx1 + pad, by1 + pad),
                    (bx0 - pad, by1 + pad),
                ]
                _add_markup_box(msp, doc, pts, layer_name, aci)

        _add_markup_label(msp, doc, label, lx + r * 1.25, ly + r * 0.9, txt_h, layer_name, aci)
        markup_count += 1
        rule_counts[iss.rule] += 1

    saved = save_cad_document(doc, dst)
    return MarkupReport(
        input_path=str(src),
        output_path=str(saved),
        markup_count=markup_count,
        total_issues=all_raw_count,
        layers_created=sorted(layers_created),
        rule_counts=dict(sorted(rule_counts.items())),
        non_spatial_notes=non_spatial_notes,
    )
