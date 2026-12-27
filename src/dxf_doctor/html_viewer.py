"""Standalone zero-dependency offline interactive HTML5 Canvas CAD diagnostic studio."""

from __future__ import annotations

import html as html_lib
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from dxf_doctor.checker import diagnose_document
from dxf_doctor.dwg import load_cad_document
from dxf_doctor.geometry import bbox_union
from dxf_doctor.i18n import resolve_lang
from dxf_doctor.models import (
    RULE_PRIORITY,
    BBox,
    CheckConfig,
    DiagnosticReport,
    FixAction,
    FixReport,
    Issue,
    MultiSheetFixReport,
    MultiSheetReport,
    RenderFilter,
)
from dxf_doctor.rules import SceneIndex, build_scene_index


def _style_index(layer: str, is_dashed: bool = False) -> int:
    """Map layer name to compact Canvas style bucket: 0=default, 1=door, 2=hole, 3=furn, 4=center, 5=dashed."""
    upper = layer.upper()
    if any(k in upper for k in ("DOOR", "WIN", "OPEN", "门", "窗")):
        return 1
    if any(k in upper for k in ("HOLE", "BORE", "DRILL")):
        return 2
    if any(k in upper for k in ("CENTER", "GRID", "AXIS", "DIM", "HATCH", "轴", "中心", "填充", "标注")):
        return 4
    if any(k in upper for k in ("FURN", "EQUIP", "SANITARY", "CABINET", "PLANT", "家具", "洁具", "厨卫", "软装", "植物", "柜")):
        return 3
    return 5 if is_dashed else 0


def _r(val: float, decimals: int = 2) -> float:
    return round(float(val), decimals)


def _coord_decimals(bbox: BBox | None) -> int:
    """Keep millimeter JSON compact (2 dp) while preserving sub-mm precision for meters/inches (3-4 dp)."""
    if bbox is None:
        return 2
    span = max(bbox[2] - bbox[0], bbox[3] - bbox[1])
    if span >= 500.0:
        return 2
    if span >= 20.0:
        return 3
    return 4


def _serialize_scene(
    scene: SceneIndex,
    *,
    decimals: int = 2,
    max_segments: int = 80000,
    max_texts: int = 4500,
) -> dict[str, Any]:
    """Pack CAD vector geometry grouped by real CAD layer for 60 FPS Canvas & instant layer toggling."""
    layer_ids: dict[str, int] = {}
    layer_counts: list[int] = []
    layer_styles: list[int] = []
    layer_names: list[str] = []

    def _lid(layer_name: str) -> int:
        name = layer_name or "0"
        idx = layer_ids.get(name)
        if idx is None:
            idx = len(layer_names)
            layer_ids[name] = idx
            layer_names.append(name)
            layer_counts.append(0)
            layer_styles.append(_style_index(name, False))
        layer_counts[idx] += 1
        return idx

    grouped_segs: dict[tuple[int, int], list[float]] = defaultdict(list)
    seg_count = 0

    for seg in (*scene.all_segments, *scene.block_segments):
        if seg_count >= max_segments:
            break
        lid = _lid(seg.layer)
        sidx = _style_index(seg.layer, seg.is_dashed)
        grouped_segs[(lid, sidx)].extend(
            (_r(seg.start[0], decimals), _r(seg.start[1], decimals), _r(seg.end[0], decimals), _r(seg.end[1], decimals))
        )
        seg_count += 1

    for layer, s, e in scene.leader_segments:
        if seg_count >= max_segments:
            break
        lid = _lid(layer)
        grouped_segs[(lid, 4)].extend((_r(s[0], decimals), _r(s[1], decimals), _r(e[0], decimals), _r(e[1], decimals)))
        seg_count += 1

    for arc in (*scene.arcs, *scene.block_arcs):
        lid = _lid(arc.layer)
        sidx = _style_index(arc.layer)
        for s, e in arc.segments:
            if seg_count >= max_segments:
                break
            grouped_segs[(lid, sidx)].extend((_r(s[0], decimals), _r(s[1], decimals), _r(e[0], decimals), _r(e[1], decimals)))
            seg_count += 1

    circles: list[float] = []
    for circ in (*scene.circles, *scene.block_circles):
        lid = _lid(circ.layer)
        circles.extend(
            (
                _r(circ.center[0], decimals),
                _r(circ.center[1], decimals),
                _r(circ.radius, decimals),
                _style_index(circ.layer),
                lid,
            )
        )

    hatches: list[list[float]] = []
    for layer, loop in scene.hatch_loops[:800]:
        if len(loop) < 3:
            continue
        lid = _lid(layer)
        flat: list[float] = [lid]
        for pt in loop[:200]:
            flat.extend((_r(pt[0], decimals), _r(pt[1], decimals)))
        hatches.append(flat)

    texts: list[list[Any]] = []
    for tg in (*scene.texts, *scene.block_texts)[:max_texts]:
        lid = _lid(tg.layer)
        cx = (tg.bbox[0] + tg.bbox[2]) * 0.5
        cy = (tg.bbox[1] + tg.bbox[3]) * 0.5
        texts.append(
            [_r(cx, decimals), _r(cy, decimals), _r(tg.height, decimals), _r(tg.rotation_deg, 2), tg.content[:80], lid]
        )

    layers_meta = [
        {"id": i, "name": layer_names[i], "style": layer_styles[i], "count": layer_counts[i]}
        for i in range(len(layer_names))
    ]
    seg_groups = [
        {"ly": lid, "st": sidx, "pts": pts}
        for (lid, sidx), pts in sorted(grouped_segs.items(), key=lambda kv: (kv[0][1], kv[0][0]))
    ]

    return {
        "layers": layers_meta,
        "segGroups": seg_groups,
        "circles": circles,
        "hatches": hatches,
        "texts": texts,
    }


def _serialize_issue(iss: Issue, uid: int, sheet_id: str | None = None, decimals: int = 2) -> dict[str, Any]:
    sh = sheet_id or iss.sheet_id or "MODEL"
    rx = _r(iss.location[0], decimals)
    ry = _r(iss.location[1], decimals)
    first_h = iss.handles[0] if iss.handles else str(iss.id)
    return {
        "uid": uid,
        "id": iss.id,
        "key": f"{sh}:{iss.rule}:{iss.layer}:{rx}:{ry}:{first_h}",
        "rule": iss.rule,
        "severity": iss.severity.value,
        "layer": iss.layer,
        "message": iss.message,
        "x": rx,
        "y": ry,
        "bbox": [_r(v, decimals) for v in iss.bbox] if iss.bbox else None,
        "autofixable": bool(iss.autofixable),
        "handles": list(iss.handles[:6]),
        "sheet": sh,
        "spatial": iss.rule not in ("DXF009", "DXF017"),
        "priority": RULE_PRIORITY.get(iss.rule.upper(), 50),
    }


def _serialize_action(act: FixAction, uid: int, decimals: int = 2) -> dict[str, Any]:
    return {
        "uid": uid,
        "rule": act.rule,
        "action": act.action,
        "description": act.description,
        "layer": act.layer,
        "x": _r(act.location[0], decimals),
        "y": _r(act.location[1], decimals),
        "handles": list(act.handles[:6]),
        "sheet": act.sheet_id or "MODEL",
    }


def _sort_serialized_issues(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sev_order = {"error": 0, "warning": 1, "info": 2}
    items.sort(
        key=lambda x: (
            sev_order.get(x["severity"], 2),
            1 if x["autofixable"] else 0,
            x["priority"],
            x["sheet"],
            x["id"],
        )
    )
    return items


def _safe_json_for_script(payload: dict[str, Any]) -> str:
    """Serialize JSON safely for inline <script> embedding (prevents </script> breakouts)."""
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return (
        raw.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _pack_multi_issues(
    mrep: MultiSheetReport,
    start_uid: int = 1,
    decimals: int = 2,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], BBox | None]:
    sheets_meta: list[dict[str, Any]] = []
    issues_payload: list[dict[str, Any]] = []
    uid = start_uid
    ms_union: BBox | None = None
    for sh in mrep.sheets:
        if sh.detection_mode != "layout":
            ms_union = bbox_union(ms_union, sh.bbox)
        sheets_meta.append(
            {
                "id": sh.sheet_id,
                "title": sh.title,
                "bbox": [_r(v, decimals) for v in sh.bbox],
                "score": sh.score,
                "passed": sh.passed,
                "errors": sh.error_count,
                "warnings": sh.warning_count,
                "total": len(sh.issues),
                "mode": sh.detection_mode,
            }
        )
        for iss in sh.issues:
            issues_payload.append(_serialize_issue(iss, uid, sheet_id=sh.sheet_id, decimals=decimals))
            uid += 1
    for iss in mrep.global_issues:
        issues_payload.append(_serialize_issue(iss, uid, sheet_id="GLOBAL", decimals=decimals))
        uid += 1
    _sort_serialized_issues(issues_payload)
    return sheets_meta, issues_payload, ms_union


def export_html_report(
    cad_path: str | Path,
    output_path: str | Path,
    *,
    report: DiagnosticReport | None = None,
    multi_report: MultiSheetReport | None = None,
    after_path: str | Path | None = None,
    fix_report: FixReport | MultiSheetFixReport | None = None,
    config: CheckConfig | None = None,
    render_filter: RenderFilter | None = None,
    theme_name: str = "blueprint",
) -> Path:
    """Export a standalone zero-dependency offline interactive HTML5 Canvas diagnostic studio.

    Features CAD layer visibility/solo controls, text toggle, 3-state review triage checklist
    with localStorage persistence + CSV export, OSNAP distance ruler, dynamic scale bar, and
    optional same-viewport Before <-> After diffing when `fix_report` is supplied.
    """
    p = Path(cad_path)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    cfg = config or CheckConfig()
    lang = resolve_lang(cfg.lang)
    rf = render_filter or RenderFilter()

    doc = load_cad_document(p)
    scene = build_scene_index(doc, cfg)
    decimals = _coord_decimals(scene.core_bbox or scene.full_bbox)

    sheets_meta: list[dict[str, Any]] = []
    issues_payload: list[dict[str, Any]] = []

    if isinstance(fix_report, MultiSheetFixReport) and multi_report is None:
        multi_report = fix_report.before
    elif isinstance(fix_report, FixReport) and report is None and multi_report is None:
        report = fix_report.before

    if multi_report is not None:
        score = multi_report.overall_score
        passed = multi_report.passed
        entity_count = multi_report.summary.entity_count
        dxf_version = multi_report.summary.dxf_version
        sheets_meta, issues_payload, ms_union = _pack_multi_issues(multi_report, start_uid=1, decimals=decimals)
        base_bbox = ms_union or scene.core_bbox or scene.full_bbox or (0.0, 0.0, 100.0, 100.0)
    else:
        rep = report or diagnose_document(doc, file_path=str(p), config=cfg)
        score = rep.score
        passed = rep.passed
        entity_count = rep.summary.entity_count
        dxf_version = rep.summary.dxf_version
        for idx, iss in enumerate(rep.issues, start=1):
            issues_payload.append(_serialize_issue(iss, idx, sheet_id="MODEL", decimals=decimals))
        base_bbox = scene.core_bbox or scene.full_bbox or (0.0, 0.0, 100.0, 100.0)

    # Optional Before <-> After comparison state
    compare_payload: dict[str, Any] | None = None
    if fix_report is not None:
        after_src = Path(after_path) if after_path is not None else Path(fix_report.output_path)
        if after_src.is_file():
            doc_after = load_cad_document(after_src)
            scene_after = build_scene_index(doc_after, cfg)
            base_bbox = bbox_union(base_bbox, scene_after.core_bbox) or base_bbox
            after_sheets: list[dict[str, Any]] = []
            if isinstance(fix_report, MultiSheetFixReport):
                after_sheets, after_issues, _ = _pack_multi_issues(fix_report.after, start_uid=100_000, decimals=decimals)
                after_score = fix_report.after.overall_score
                after_passed = fix_report.after.passed
            else:
                after_issues = [
                    _serialize_issue(iss, 100_000 + idx, sheet_id="MODEL", decimals=decimals)
                    for idx, iss in enumerate(fix_report.after.issues, start=1)
                ]
                after_score = fix_report.after.score
                after_passed = fix_report.after.passed
            actions_payload = [
                _serialize_action(act, 200_000 + idx, decimals=decimals)
                for idx, act in enumerate(fix_report.actions, start=1)
            ]
            compare_payload = {
                "score": after_score,
                "passed": after_passed,
                "sheets": after_sheets,
                "scene": _serialize_scene(scene_after, decimals=decimals),
                "issues": after_issues,
                "actions": actions_payload,
            }

    bw = max(base_bbox[2] - base_bbox[0], 1e-3)
    bh = max(base_bbox[3] - base_bbox[1], 1e-3)
    pad = max(bw, bh) * 0.06
    view_bbox = [
        _r(base_bbox[0] - pad, decimals),
        _r(base_bbox[1] - pad, decimals),
        _r(base_bbox[2] + pad, decimals),
        _r(base_bbox[3] + pad, decimals),
    ]

    default_mode = "focus" if len(issues_payload) > 15 else "cluster"
    payload: dict[str, Any] = {
        "fileName": p.name,
        "dxfVersion": dxf_version,
        "entityCount": entity_count,
        "unitName": scene.scale.unit_name if scene.scale else "unitless",
        "decimals": decimals,
        "score": score,
        "passed": passed,
        "lang": lang,
        "theme": "light" if theme_name == "light" else "blueprint",
        "viewBbox": view_bbox,
        "defaultMode": default_mode,
        "initialFilter": {
            "minSeverity": rf.min_severity,
            "manualOnly": rf.manual_only,
            "rules": sorted(rf.rules) if rf.rules else [],
        },
        "sheets": sheets_meta,
        "issues": issues_payload,
        "scene": _serialize_scene(scene, decimals=decimals),
        "after": compare_payload,
    }

    rendered = _HTML_TEMPLATE.replace("__DXF_DOCTOR_JSON__", _safe_json_for_script(payload))
    rendered = rendered.replace("__PAGE_TITLE__", f"DXF Doctor Studio — {html_lib.escape(p.name, quote=True)}")
    out.write_text(rendered, encoding="utf-8")
    return out


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<meta name="color-scheme" content="dark light" />
<title>__PAGE_TITLE__</title>
<style>
:root {
  --bg: #090f1a;
  --panel: #0f172a;
  --card: #131f36;
  --card-hover: #1a2a47;
  --border: #23324d;
  --text: #f1f5f9;
  --muted: #94a3b8;
  --accent: #38bdf8;
  --err: #f43f5e;
  --warn: #f59e0b;
  --info: #38bdf8;
  --ok: #10b981;
  --ruler: #22d3ee;
  --canvas-bg: #0c1424;
  --grid: rgba(56, 189, 248, 0.06);
  --geom0: #e2e8f0;
  --geom1: #38bdf8;
  --geom2: #22d3ee;
  --geom3: #64748b;
  --geom4: #475569;
  --geom5: #94a3b8;
  --hatch: rgba(71, 85, 105, 0.16);
  --text-cad: rgba(226, 232, 240, 0.88);
  color-scheme: dark;
}
html[data-theme="light"] {
  --bg: #eef2f6;
  --panel: #ffffff;
  --card: #f8fafc;
  --card-hover: #edf2f7;
  --border: #cbd5e1;
  --text: #0f172a;
  --muted: #475569;
  --accent: #0284c7;
  --err: #dc2626;
  --warn: #d97706;
  --info: #0284c7;
  --ok: #059669;
  --ruler: #0284c7;
  --canvas-bg: #ffffff;
  --grid: rgba(15, 23, 42, 0.06);
  --geom0: #0f172a;
  --geom1: #0284c7;
  --geom2: #0e7490;
  --geom3: #94a3b8;
  --geom4: #94a3b8;
  --geom5: #64748b;
  --hatch: rgba(148, 163, 184, 0.16);
  --text-cad: rgba(15, 23, 42, 0.85);
  color-scheme: light;
}
* { box-sizing: border-box; }
html, body {
  margin: 0; padding: 0; height: 100%; overflow: hidden;
  background: var(--bg); color: var(--text);
  font-family: "Microsoft YaHei", "PingFang SC", "Segoe UI", system-ui, -apple-system, sans-serif;
  font-size: 13px;
}
.app { display: flex; flex-direction: column; height: 100vh; }
.topbar {
  height: 50px; padding: 0 12px; display: flex; align-items: center; gap: 7px;
  background: var(--panel); border-bottom: 1px solid var(--border); flex-shrink: 0;
}
.brand { font-weight: 800; letter-spacing: 0.5px; font-size: 14px; white-space: nowrap; }
.brand span { color: var(--accent); }
.fname { color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 195px; }
.pill {
  display: inline-flex; align-items: center; gap: 5px; padding: 3px 9px;
  border-radius: 999px; font-weight: 700; font-size: 11.5px; white-space: nowrap;
}
.pill-ok { background: color-mix(in srgb, var(--ok) 18%, transparent); color: var(--ok); border: 1px solid color-mix(in srgb, var(--ok) 45%, transparent); }
.pill-err { background: color-mix(in srgb, var(--err) 18%, transparent); color: var(--err); border: 1px solid color-mix(in srgb, var(--err) 45%, transparent); }
.spacer { flex: 1; }
.seg {
  display: inline-flex; background: var(--card); border: 1px solid var(--border);
  border-radius: 8px; padding: 2px; gap: 2px;
}
.seg button, .tbtn {
  background: transparent; color: var(--muted); border: 0; padding: 5px 8px;
  border-radius: 6px; cursor: pointer; font-size: 12px; font-weight: 600; white-space: nowrap;
}
.seg button:hover, .tbtn:hover { color: var(--text); background: var(--card-hover); }
.seg button.active { background: var(--accent); color: #090f1a; }
.seg button.active-ok { background: var(--ok); color: #090f1a; }
.seg button.active-err { background: var(--err); color: #ffffff; }
.tbtn { border: 1px solid var(--border); background: var(--card); }
.tbtn.active { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 18%, var(--card)); color: var(--accent); }
.tbtn.ok-active { border-color: var(--ok); background: color-mix(in srgb, var(--ok) 18%, var(--card)); color: var(--ok); }
.tbtn.warn-active { border-color: var(--warn); background: color-mix(in srgb, var(--warn) 18%, var(--card)); color: var(--warn); }
.main { flex: 1; display: flex; min-height: 0; position: relative; }
.sidebar {
  width: 382px; min-width: 300px; max-width: 45vw; background: var(--panel);
  border-right: 1px solid var(--border); display: flex; flex-direction: column; min-height: 0;
}
.sec { padding: 8px 12px; border-bottom: 1px solid var(--border); flex-shrink: 0; }
.sec-title { font-size: 11px; text-transform: uppercase; letter-spacing: 0.6px; color: var(--muted); margin-bottom: 5px; display: flex; justify-content: space-between; align-items: center; }
.search-row { display: flex; gap: 6px; margin-bottom: 6px; }
.search-row input, .search-row select {
  background: var(--card); color: var(--text); border: 1px solid var(--border);
  border-radius: 6px; padding: 6px 8px; font-size: 12px; outline: none;
}
.search-row input { flex: 1; min-width: 0; }
.search-row select { max-width: 135px; }
.search-row input:focus, .search-row select:focus { border-color: var(--accent); }
.manual-toggle {
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  padding: 5px 10px; border-radius: 7px; border: 1px solid var(--border);
  background: var(--card); cursor: pointer; margin-bottom: 6px; user-select: none;
}
.manual-toggle.active {
  border-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 14%, var(--card));
}
.manual-toggle input { accent-color: var(--accent); cursor: pointer; }
.chips { display: flex; flex-wrap: wrap; gap: 4px; max-height: 76px; overflow-y: auto; scrollbar-width: thin; }
.chip {
  font-size: 11px; padding: 3px 7px; border-radius: 6px; border: 1px solid var(--border);
  background: var(--card); color: var(--muted); cursor: pointer; user-select: none;
  display: inline-flex; align-items: center; gap: 4px;
}
.chip:hover { color: var(--text); border-color: var(--accent); }
.chip.active { background: var(--accent); color: #090f1a; border-color: var(--accent); font-weight: 700; }
.dot { width: 7px; height: 7px; border-radius: 50%; display: inline-block; flex-shrink: 0; }
.dot-error { background: var(--err); }
.dot-warning { background: var(--warn); }
.dot-info { background: var(--info); }
.dot-ok { background: var(--ok); }
.sheet-strip { display: flex; flex-wrap: wrap; gap: 4px; max-height: 68px; overflow-y: auto; scrollbar-width: thin; }
.triage-bar {
  display: flex; align-items: center; gap: 5px; margin-top: 6px; flex-wrap: wrap;
}
.progress-track {
  height: 4px; background: var(--card); border-radius: 99px; overflow: hidden; margin-top: 5px;
}
.progress-fill { height: 100%; background: var(--ok); transition: width 0.2s ease; }
.list-wrap {
  flex: 1; overflow-y: auto; min-height: 0; padding: 6px 8px;
  scrollbar-width: thin; scrollbar-color: var(--border) transparent;
}
.item {
  padding: 7px 9px; margin-bottom: 5px; border-radius: 7px; border: 1px solid var(--border);
  background: var(--card); cursor: pointer; border-left: 3px solid var(--info);
}
.item.sev-error { border-left-color: var(--err); }
.item.sev-warning { border-left-color: var(--warn); }
.item.sev-fixed { border-left-color: var(--ok); }
.item.triage-dismissed { opacity: 0.56; }
.item.triage-dismissed .item-msg { text-decoration: line-through; }
.item:hover { background: var(--card-hover); }
.item.selected {
  border-color: var(--accent); border-left-width: 4px;
  background: color-mix(in srgb, var(--accent) 15%, var(--card));
}
.item-head { display: flex; align-items: center; gap: 5px; margin-bottom: 3px; font-size: 11.5px; }
.item-id { font-family: ui-monospace, Consolas, monospace; font-weight: 700; }
.item-rule { font-family: ui-monospace, Consolas, monospace; padding: 1px 5px; border-radius: 4px; background: color-mix(in srgb, var(--text) 10%, transparent); font-size: 11px; }
.item-tag { font-size: 10.5px; padding: 1px 5px; border-radius: 4px; margin-left: auto; white-space: nowrap; }
.tag-manual { background: color-mix(in srgb, var(--err) 18%, transparent); color: var(--err); }
.tag-auto { background: color-mix(in srgb, var(--ok) 15%, transparent); color: var(--ok); }
.tag-confirmed { background: color-mix(in srgb, var(--ok) 22%, transparent); color: var(--ok); font-weight: 700; }
.tag-dismissed { background: color-mix(in srgb, var(--muted) 22%, transparent); color: var(--muted); }
.item-msg { font-size: 12px; line-height: 1.38; color: var(--text); word-break: break-word; }
.item-meta { font-size: 11px; color: var(--muted); margin-top: 3px; display: flex; gap: 8px; }
.more-btn {
  width: 100%; padding: 8px; border-radius: 7px; border: 1px dashed var(--border);
  background: transparent; color: var(--accent); cursor: pointer; font-weight: 600; margin: 4px 0 8px;
}
.more-btn:hover { background: var(--card-hover); }
.stage { flex: 1; position: relative; background: var(--canvas-bg); overflow: hidden; min-width: 0; }
canvas { display: block; width: 100%; height: 100%; cursor: grab; }
canvas.dragging { cursor: grabbing; }
canvas.measuring { cursor: crosshair !important; }
.hud-top-right {
  position: absolute; top: 12px; right: 12px; display: flex; gap: 6px; z-index: 6; flex-wrap: wrap; justify-content: flex-end;
}
.hud-btn {
  background: color-mix(in srgb, var(--panel) 90%, transparent); color: var(--text);
  border: 1px solid var(--border); border-radius: 7px; padding: 6px 9px;
  cursor: pointer; font-weight: 700; font-size: 12px; backdrop-filter: blur(6px);
}
.hud-btn:hover { border-color: var(--accent); color: var(--accent); }
.hud-btn.active { border-color: var(--ruler); color: var(--ruler); background: color-mix(in srgb, var(--ruler) 15%, var(--panel)); }
.layer-drawer {
  position: absolute; top: 52px; right: 12px; width: 280px; max-height: calc(100% - 135px);
  background: color-mix(in srgb, var(--panel) 95%, transparent);
  border: 1px solid var(--border); border-radius: 10px; z-index: 8;
  display: flex; flex-direction: column; backdrop-filter: blur(10px);
  box-shadow: 0 10px 28px rgba(0, 0, 0, 0.42);
}
.layer-drawer.hidden { display: none; }
.ld-head {
  padding: 9px 11px; border-bottom: 1px solid var(--border);
  display: flex; align-items: center; gap: 6px;
}
.ld-head strong { font-size: 12.5px; }
.ld-tools { padding: 7px 10px; border-bottom: 1px solid var(--border); display: flex; gap: 5px; }
.ld-tools input {
  flex: 1; min-width: 0; background: var(--card); color: var(--text);
  border: 1px solid var(--border); border-radius: 6px; padding: 4px 7px; font-size: 11.5px; outline: none;
}
.ld-list { overflow-y: auto; padding: 6px 8px; scrollbar-width: thin; }
.ld-row {
  display: flex; align-items: center; gap: 6px; padding: 4px 5px; border-radius: 5px; font-size: 12px;
}
.ld-row:hover { background: var(--card-hover); }
.ld-row input { accent-color: var(--accent); cursor: pointer; }
.ld-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; cursor: pointer; }
.ld-cnt { font-size: 10.5px; color: var(--muted); font-family: ui-monospace, Consolas, monospace; }
.ld-solo {
  border: 1px solid var(--border); background: transparent; color: var(--muted);
  border-radius: 4px; padding: 1px 5px; font-size: 10px; cursor: pointer;
}
.ld-solo:hover, .ld-solo.active { border-color: var(--accent); color: var(--accent); }
.help-modal {
  position: absolute; top: 54px; left: 50%; transform: translateX(-50%);
  width: min(460px, 92%); background: color-mix(in srgb, var(--panel) 96%, transparent);
  border: 1px solid var(--accent); border-radius: 10px; padding: 14px 16px; z-index: 12;
  box-shadow: 0 14px 36px rgba(0, 0, 0, 0.5); backdrop-filter: blur(10px);
}
.help-modal.hidden { display: none; }
.help-grid { display: grid; grid-template-columns: auto 1fr; gap: 6px 14px; margin-top: 8px; font-size: 12px; }
.help-grid kbd {
  background: var(--card); border: 1px solid var(--border); border-radius: 4px;
  padding: 1px 6px; font-family: ui-monospace, Consolas, monospace; font-size: 11px; color: var(--accent);
}
.hud-bottom {
  position: absolute; left: 12px; right: 12px; bottom: 12px; pointer-events: none;
  display: flex; align-items: flex-end; justify-content: space-between; gap: 10px; z-index: 5;
}
.inspector {
  pointer-events: auto; max-width: 600px; background: color-mix(in srgb, var(--panel) 94%, transparent);
  border: 1px solid var(--accent); border-radius: 9px; padding: 10px 12px;
  backdrop-filter: blur(8px); box-shadow: 0 8px 24px rgba(0,0,0,0.35);
}
.inspector.hidden { display: none; }
.insp-head { display: flex; align-items: center; gap: 6px; margin-bottom: 5px; flex-wrap: wrap; }
.insp-msg { font-size: 12.5px; line-height: 1.4; margin-bottom: 6px; }
.insp-actions { display: flex; align-items: center; gap: 6px; margin-bottom: 6px; flex-wrap: wrap; }
.insp-grid { display: flex; flex-wrap: wrap; gap: 10px; font-size: 11.5px; color: var(--muted); align-items: center; }
.insp-grid code { font-family: ui-monospace, Consolas, monospace; color: var(--text); background: var(--card); padding: 2px 5px; border-radius: 4px; }
.hud-bottom-right { margin-left: auto; display: flex; flex-direction: column; align-items: flex-end; gap: 6px; }
.scalebar-box {
  pointer-events: none; background: color-mix(in srgb, var(--panel) 84%, transparent);
  border: 1px solid var(--border); border-radius: 6px; padding: 4px 8px;
  display: flex; align-items: center; gap: 7px; font-family: ui-monospace, Consolas, monospace; font-size: 11px; color: var(--muted);
}
.scalebar-line {
  height: 6px; border: 1.5px solid var(--accent); border-top: 0; min-width: 30px;
}
.coords {
  pointer-events: auto; background: color-mix(in srgb, var(--panel) 88%, transparent);
  border: 1px solid var(--border); border-radius: 7px; padding: 5px 10px;
  font-family: ui-monospace, Consolas, monospace; font-size: 11.5px; color: var(--muted);
  white-space: nowrap;
}
.tooltip {
  position: absolute; pointer-events: none; z-index: 10; max-width: 320px;
  background: var(--panel); border: 1px solid var(--border); border-radius: 7px;
  padding: 6px 9px; font-size: 11.5px; box-shadow: 0 6px 18px rgba(0,0,0,0.35);
  display: none;
}
.empty-state { text-align: center; color: var(--muted); padding: 26px 12px; font-size: 12.5px; }
</style>
</head>
<body>
<div class="app">
  <header class="topbar">
    <div class="brand">DXF <span>DOCTOR</span></div>
    <div class="fname" id="fname"></div>
    <div class="pill" id="statusPill"></div>
    <div class="seg" id="stageSeg" style="display:none" role="group" aria-label="Before or After">
      <button data-stage="before" id="btnBefore"></button>
      <button data-stage="after" id="btnAfter"></button>
    </div>
    <div class="spacer"></div>
    <div class="seg" id="modeSeg" role="group" aria-label="Overlay Mode">
      <button data-mode="focus" id="mFocus"></button>
      <button data-mode="cluster" id="mCluster"></button>
      <button data-mode="all" id="mAll"></button>
      <button data-mode="raw" id="mRaw"></button>
    </div>
    <button class="tbtn" id="btnLayers" aria-expanded="false"></button>
    <button class="tbtn" id="btnTexts"></button>
    <button class="tbtn" id="langBtn"></button>
    <button class="tbtn" id="themeBtn"></button>
    <button class="tbtn" id="btnHelp" title="Shortcuts (?)">?</button>
  </header>
  <div class="main">
    <aside class="sidebar">
      <div class="sec" id="sheetSec" style="display:none">
        <div class="sec-title"><span id="lblSheets"></span><span id="sheetCount"></span></div>
        <div class="sheet-strip" id="sheetStrip"></div>
      </div>
      <div class="sec">
        <div class="search-row">
          <input id="searchInput" type="search" />
          <select id="layerSelect"></select>
        </div>
        <label class="manual-toggle" id="manualLabel">
          <span><input type="checkbox" id="manualCheck" /> <strong id="lblManual"></strong></span>
          <span id="manualCount" style="font-size:11.5px;color:var(--muted)"></span>
        </label>
        <div class="chips" id="sevChips" style="margin-bottom:5px"></div>
        <div class="sec-title"><span id="lblRules"></span><button class="tbtn" id="clearFiltersBtn" style="padding:2px 6px;font-size:11px"></button></div>
        <div class="chips" id="ruleChips"></div>
        <div class="triage-bar" id="triageChips"></div>
        <div class="progress-track" title="Review progress"><div class="progress-fill" id="triageProgFill" style="width:0%"></div></div>
      </div>
      <div class="sec" style="padding:6px 12px;display:flex;justify-content:space-between;align-items:center;gap:6px">
        <span id="listSummary" style="font-weight:700;font-size:12px"></span>
        <div style="display:flex;align-items:center;gap:6px">
          <span id="triageSummary" style="font-size:11px;color:var(--ok)"></span>
          <button class="tbtn" id="btnExportCsv" style="padding:2px 7px;font-size:11px"></button>
        </div>
      </div>
      <div class="list-wrap" id="issueList"></div>
    </aside>
    <main class="stage" id="stage">
      <canvas id="cadCanvas"></canvas>
      <div class="hud-top-right">
        <button class="hud-btn" id="btnRuler" title="Measure Distance (M)"></button>
        <button class="hud-btn" id="btnZoomIn" title="Zoom In">+</button>
        <button class="hud-btn" id="btnZoomOut" title="Zoom Out">-</button>
        <button class="hud-btn" id="btnFit" title="Fit View (0)"></button>
      </div>
      <aside class="layer-drawer hidden" id="layerDrawer" aria-label="CAD Layers">
        <div class="ld-head">
          <strong id="lblLayerDrawer"></strong>
          <div class="spacer"></div>
          <button class="tbtn" id="btnLayersAll" style="padding:2px 6px;font-size:11px"></button>
          <button class="tbtn" id="btnLayersNone" style="padding:2px 6px;font-size:11px"></button>
          <button class="tbtn" id="btnLayersClose" style="padding:2px 6px;font-size:11px">&times;</button>
        </div>
        <div class="ld-tools"><input id="layerSearch" type="search" /></div>
        <div class="ld-list" id="layerList"></div>
      </aside>
      <div class="help-modal hidden" id="helpModal" role="dialog" aria-label="Keyboard Shortcuts">
        <div style="display:flex;align-items:center;justify-content:space-between">
          <strong id="lblHelpTitle"></strong>
          <button class="tbtn" id="btnHelpClose" style="padding:2px 7px">&times;</button>
        </div>
        <div class="help-grid" id="helpGrid"></div>
      </div>
      <div class="tooltip" id="tooltip"></div>
      <div class="hud-bottom">
        <div class="inspector hidden" id="inspector">
          <div class="insp-head">
            <span class="item-id" id="inspId"></span>
            <span class="item-rule" id="inspRule"></span>
            <span class="item-tag" id="inspTag"></span>
            <div class="spacer"></div>
            <button class="tbtn" id="btnPrev" style="padding:2px 7px">&uarr;</button>
            <button class="tbtn" id="btnNext" style="padding:2px 7px">&darr;</button>
            <button class="tbtn" id="btnCopyZoom" style="padding:2px 7px"></button>
            <button class="tbtn" id="btnCloseInsp" style="padding:2px 7px">&times;</button>
          </div>
          <div class="insp-msg" id="inspMsg"></div>
          <div class="insp-actions" id="inspTriageRow">
            <button class="tbtn" id="btnMarkConfirmed" style="padding:2px 8px;font-size:11.5px"></button>
            <button class="tbtn" id="btnMarkDismissed" style="padding:2px 8px;font-size:11.5px"></button>
            <button class="tbtn" id="btnMarkOpen" style="padding:2px 8px;font-size:11.5px"></button>
          </div>
          <div class="insp-grid" id="inspMeta"></div>
        </div>
        <div class="hud-bottom-right">
          <div class="scalebar-box" id="scaleBarBox">
            <div class="scalebar-line" id="scaleBarLine"></div>
            <span id="scaleBarText">100</span>
          </div>
          <div class="coords" id="coordsHud">X: 0.0  Y: 0.0</div>
        </div>
      </div>
    </main>
  </div>
</div>
<script id="dxf-data" type="application/json">__DXF_DOCTOR_JSON__</script>
<script>
(() => {
  const DATA = JSON.parse(document.getElementById("dxf-data").textContent);
  const STORAGE_KEY = `dxf-doctor-triage:${DATA.fileName}:${DATA.entityCount}`;
  const STRINGS = {
    zh: {
      pass: "通过", fail: "未通过", score: "评分",
      mFocus: "智能聚焦", mCluster: "动态聚合", mAll: "全部标圈", mRaw: "纯原图 (H)",
      layersBtn: (vis, tot) => `图层 ${vis}/${tot}`,
      textsOn: "文字: 开 (T)", textsOff: "文字: 关 (T)",
      layerDrawer: "CAD 图层管理 (L)", layersAll: "全显", layersNone: "全隐",
      layerSearchPh: "筛选图层名...", solo: "孤立",
      themeDark: "蓝图暗色", themeLight: "图纸亮色", langBtn: "EN",
      beforeBtn: (s) => `修复前 (${s})`, afterBtn: (s, n) => `修复后 (${s}) · 已修 ${n}`,
      sheets: "图幅切换", allSheets: "全部图幅",
      searchPh: "搜规则/图层/句柄/关键词...", allLayers: "全部图层",
      manual: "仅看需人工处理", manualSub: (m, t) => `${m}/${t} 项`,
      rules: "按规则筛选", clear: "重置筛选",
      sevAll: "全部", sevErr: "错误", sevWarn: "警告", sevInfo: "提示",
      triageAll: "全部状态", triageOpen: "未审", triageConfirmed: "已确认", triageDismissed: "已忽略",
      triageProg: (done, tot) => `已审 ${done}/${tot}`,
      markConfirmed: "✓ 确认需改 (C)", markDismissed: "✕ 误报忽略 (I)", markOpen: "↺ 重置未审 (U)",
      tagConfirmed: "已确认", tagDismissed: "已忽略",
      listSum: (n, t) => `显示 ${n} / ${t} 项`,
      ruler: "测距 (M)", rulerActive: "测距中 · 自动捕捉端点 (Esc)",
      exportCsv: "导出审图 CSV",
      fit: "复位 (0)", tagManual: "需人工", tagAuto: "可自动修", tagFixed: "已自动修复",
      copyZoom: "复制 CAD 定位命令", copied: "已复制!", copyManual: "请复制以下 CAD 命令：",
      loadMore: (rem) => `加载更多（剩余 ${rem} 项）`,
      empty: "当前筛选条件下没有问题。",
      emptyAfter: (n) => `全部缺陷已自动修复（共执行 ${n} 项修复动作），点击绿圈查看修复明细。`,
      layer: "图层", handle: "句柄", coord: "坐标", action: "修复动作",
      clusterTip: (n, rule) => `此处聚合 ${n} 处问题（最高优：${rule}）— 点击放大展开`,
      fixedTip: (rule, desc) => `[已修复 ${rule}] ${desc}`,
      helpTitle: "审图台快捷键",
      shortcuts: [
        ["↑ / ↓", "逐条定位上一项 / 下一项问题"],
        ["C / I / U", "标记当前问题：已确认 / 误报忽略 / 重置"],
        ["L", "打开或关闭 CAD 图层管理面板"],
        ["T", "一键开关图纸文字显示"],
        ["M", "开关 2 点 CAD 测距尺（自动 OSNAP 端点/圆心）"],
        ["H", "一键切换纯原图 / 标圈视图"],
        ["0 / 双击", "缩放复位至当前图幅或全图"],
        ...(DATA.after ? [["Space", "同视口瞬切「修复前 ↔ 修复后」"]] : []),
        ["Esc", "退出测距 / 关闭弹窗或取消选中"],
      ],
    },
    en: {
      pass: "PASS", fail: "FAIL", score: "Score",
      mFocus: "Focus", mCluster: "Cluster", mAll: "All Pins", mRaw: "Raw (H)",
      layersBtn: (vis, tot) => `Layers ${vis}/${tot}`,
      textsOn: "Text: ON (T)", textsOff: "Text: OFF (T)",
      layerDrawer: "CAD Layers (L)", layersAll: "All", layersNone: "None",
      layerSearchPh: "Filter layers...", solo: "Solo",
      themeDark: "Blueprint", themeLight: "Light CAD", langBtn: "中文",
      beforeBtn: (s) => `Before (${s})`, afterBtn: (s, n) => `After (${s}) · ${n} Fixed`,
      sheets: "Sheets", allSheets: "All Sheets",
      searchPh: "Search rule, layer, handle...", allLayers: "All Layers",
      manual: "Manual Review Only", manualSub: (m, t) => `${m}/${t}`,
      rules: "Filter by Rule", clear: "Reset",
      sevAll: "All", sevErr: "Error", sevWarn: "Warning", sevInfo: "Info",
      triageAll: "All States", triageOpen: "Open", triageConfirmed: "Confirmed", triageDismissed: "Dismissed",
      triageProg: (done, tot) => `Reviewed ${done}/${tot}`,
      markConfirmed: "✓ Confirm (C)", markDismissed: "✕ Dismiss (I)", markOpen: "↺ Reopen (U)",
      tagConfirmed: "Confirmed", tagDismissed: "Dismissed",
      listSum: (n, t) => `Showing ${n} / ${t}`,
      ruler: "Measure (M)", rulerActive: "Measuring · OSNAP (Esc)",
      exportCsv: "Export CSV",
      fit: "Fit (0)", tagManual: "Manual", tagAuto: "Autofix", tagFixed: "Autofixed",
      copyZoom: "Copy CAD ZOOM", copied: "Copied!", copyManual: "Copy this CAD command:",
      loadMore: (rem) => `Load more (${rem} remaining)`,
      empty: "No issues match the current filters.",
      emptyAfter: (n) => `All defects resolved (${n} autofixes applied, click emerald markers for details).`,
      layer: "Layer", handle: "Handle", coord: "Coord", action: "Fix Action",
      clusterTip: (n, rule) => `${n} clustered issues (top: ${rule}) — click to zoom in`,
      fixedTip: (rule, desc) => `[Fixed ${rule}] ${desc}`,
      helpTitle: "Keyboard Shortcuts",
      shortcuts: [
        ["↑ / ↓", "Step to previous / next issue"],
        ["C / I / U", "Mark selected issue Confirmed / Dismissed / Open"],
        ["L", "Toggle CAD Layer Manager panel"],
        ["T", "Toggle CAD text rendering"],
        ["M", "Toggle 2-point CAD Distance Ruler (with OSNAP)"],
        ["H", "Toggle Raw CAD view / diagnostic overlays"],
        ["0 / DblClick", "Fit view to active sheet or full drawing"],
        ...(DATA.after ? [["Space", "Flip Before <-> After at identical viewport"]] : []),
        ["Esc", "Exit ruler / close panel or clear selection"],
      ],
    },
  };

  function loadTriageMap() {
    try {
      const raw = window.localStorage.getItem(STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object") return parsed;
      }
    } catch (_) {}
    return {};
  }

  function saveTriageMap(map) {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(map));
    } catch (_) {}
  }

  let state = {
    lang: DATA.lang === "zh" ? "zh" : "en",
    theme: DATA.theme || "blueprint",
    stage: "before",
    mode: DATA.defaultMode || "focus",
    sheet: "ALL",
    sev: DATA.initialFilter?.minSeverity || "all",
    manualOnly: Boolean(DATA.initialFilter?.manualOnly),
    rules: new Set(DATA.initialFilter?.rules || []),
    layer: "ALL",
    triageFilter: "all", // "all" | "open" | "confirmed" | "dismissed"
    search: "",
    selectedUid: null,
    selectedActionUid: null,
    listLimit: 120,
    cam: { cx: 0, cy: 0, scale: 1 },
    measuring: false,
    measureP1: null,
    measureP2: null,
    mouseWorld: null,
    snapPoint: null,
    showTexts: true,
    layerDrawerOpen: false,
    layerSearch: "",
    hiddenLayers: new Set(),
    soloLayerName: null,
    triage: loadTriageMap(),
  };
  const DP = Math.max(1, Number(DATA.decimals || 2));
  if (state.sev === "info") state.sev = "all";

  const T = () => STRINGS[state.lang] || STRINGS.en;
  const activeScene = () => (state.stage === "after" && DATA.after ? DATA.after.scene : DATA.scene);
  const activeSheets = () =>
    (state.stage === "after" && DATA.after && DATA.after.sheets && DATA.after.sheets.length)
      ? DATA.after.sheets
      : DATA.sheets;
  const activeIssues = () => (state.stage === "after" && DATA.after ? DATA.after.issues : DATA.issues);
  const activeActions = () => (state.stage === "after" && DATA.after ? DATA.after.actions : []);
  const getTriage = (iss) => state.triage[iss.key] || "open";

  const canvas = document.getElementById("cadCanvas");
  const ctx = canvas.getContext("2d");
  const stageEl = document.getElementById("stage");
  const tooltip = document.getElementById("tooltip");

  let filtered = [];
  let screenClusters = [];
  let screenActions = [];
  let dpr = Math.min(window.devicePixelRatio || 1, 2);
  let cw = 800, ch = 600;
  let animRaf = 0;

  function viewScaleBounds() {
    const bw = Math.max(DATA.viewBbox[2] - DATA.viewBbox[0], 1e-6);
    const bh = Math.max(DATA.viewBbox[3] - DATA.viewBbox[1], 1e-6);
    const base = Math.min(cw / bw, ch / bh);
    return [Math.max(base * 0.05, 1e-9), Math.max(base * 8000, 1e4)];
  }

  function hiddenLayerIdsForScene(sc) {
    const out = new Set();
    if (!state.hiddenLayers.size) return out;
    for (const ly of (sc.layers || [])) {
      if (state.hiddenLayers.has(ly.name)) out.add(ly.id);
    }
    return out;
  }

  function applyTheme() {
    document.documentElement.setAttribute("data-theme", state.theme);
    document.getElementById("themeBtn").textContent = state.theme === "light" ? T().themeDark : T().themeLight;
    draw();
  }

  function cssVar(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  function fitBbox(bb, padFrac = 0.08, animate = false) {
    const bw = Math.max(bb[2] - bb[0], 1e-5);
    const bh = Math.max(bb[3] - bb[1], 1e-5);
    const sx = (cw * (1 - padFrac * 2)) / bw;
    const sy = (ch * (1 - padFrac * 2)) / bh;
    const tx = (bb[0] + bb[2]) * 0.5;
    const ty = (bb[1] + bb[3]) * 0.5;
    const [minS, maxS] = viewScaleBounds();
    const ts = Math.max(Math.min(Math.min(sx, sy), maxS), minS);

    if (animRaf) { cancelAnimationFrame(animRaf); animRaf = 0; }
    if (!animate) {
      state.cam.cx = tx; state.cam.cy = ty; state.cam.scale = ts;
      draw();
      return;
    }
    const sx0 = state.cam.cx, sy0 = state.cam.cy, ss0 = state.cam.scale;
    const t0 = performance.now();
    const dur = 230;
    const tick = (now) => {
      const p = Math.min(1, (now - t0) / dur);
      const ease = 1 - Math.pow(1 - p, 3);
      state.cam.cx = sx0 + (tx - sx0) * ease;
      state.cam.cy = sy0 + (ty - sy0) * ease;
      state.cam.scale = ss0 * Math.pow(ts / ss0, ease);
      draw();
      if (p < 1) animRaf = requestAnimationFrame(tick);
      else animRaf = 0;
    };
    animRaf = requestAnimationFrame(tick);
  }

  function w2s(wx, wy) {
    return [
      (wx - state.cam.cx) * state.cam.scale + cw * 0.5,
      ch * 0.5 - (wy - state.cam.cy) * state.cam.scale,
    ];
  }

  function s2w(sx, sy) {
    return [
      (sx - cw * 0.5) / state.cam.scale + state.cam.cx,
      state.cam.cy - (sy - ch * 0.5) / state.cam.scale,
    ];
  }

  function sheetScopedIssues() {
    const src = activeIssues();
    if (state.sheet === "ALL") return src;
    return src.filter(i => i.sheet === state.sheet);
  }

  function recomputeFilters() {
    const base = sheetScopedIssues();
    const q = state.search.trim().toLowerCase();
    filtered = base.filter(i => {
      if (state.manualOnly && i.autofixable) return false;
      if (state.sev !== "all" && i.severity !== state.sev) return false;
      if (state.rules.size > 0 && !state.rules.has(i.rule)) return false;
      if (state.layer !== "ALL" && i.layer !== state.layer) return false;
      if (state.triageFilter !== "all" && getTriage(i) !== state.triageFilter) return false;
      if (q) {
        const hay = `${i.rule} ${i.layer} ${i.message} ${(i.handles || []).join(" ")} #${i.id}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    if (state.selectedUid !== null && !filtered.some(i => i.uid === state.selectedUid)) {
      state.selectedUid = null;
      renderInspector();
    }
    state.listLimit = 120;
    renderFilterControls(base);
    renderIssueList();
    draw();
  }

  function updateLayerButtonText() {
    const tr = T();
    const sc = activeScene();
    const tot = (sc.layers || []).length;
    const vis = (sc.layers || []).filter(l => !state.hiddenLayers.has(l.name)).length;
    const btn = document.getElementById("btnLayers");
    btn.textContent = tr.layersBtn(vis, tot);
    btn.classList.toggle("active", state.layerDrawerOpen || vis < tot);
    btn.setAttribute("aria-expanded", state.layerDrawerOpen ? "true" : "false");
  }

  function renderLayerDrawer() {
    const tr = T();
    document.getElementById("lblLayerDrawer").textContent = tr.layerDrawer;
    document.getElementById("btnLayersAll").textContent = tr.layersAll;
    document.getElementById("btnLayersNone").textContent = tr.layersNone;
    document.getElementById("layerSearch").placeholder = tr.layerSearchPh;
    updateLayerButtonText();

    const listEl = document.getElementById("layerList");
    listEl.textContent = "";
    const sc = activeScene();
    const q = state.layerSearch.trim().toLowerCase();
    const styleColors = [
      cssVar("--geom0"), cssVar("--geom1"), cssVar("--geom2"),
      cssVar("--geom3"), cssVar("--geom4"), cssVar("--geom5"),
    ];
    const layersSorted = [...(sc.layers || [])].sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
    for (const ly of layersSorted) {
      if (q && !ly.name.toLowerCase().includes(q)) continue;
      const row = document.createElement("div");
      row.className = "ld-row";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = !state.hiddenLayers.has(ly.name);
      cb.addEventListener("change", () => {
        state.soloLayerName = null;
        if (cb.checked) state.hiddenLayers.delete(ly.name);
        else state.hiddenLayers.add(ly.name);
        renderLayerDrawer();
        draw();
      });
      const dot = document.createElement("span");
      dot.className = "dot";
      dot.style.background = styleColors[ly.style] || styleColors[0];
      const nm = document.createElement("span");
      nm.className = "ld-name";
      nm.textContent = ly.name;
      nm.title = ly.name;
      nm.addEventListener("click", () => { cb.checked = !cb.checked; cb.dispatchEvent(new Event("change")); });
      const cnt = document.createElement("span");
      cnt.className = "ld-cnt";
      cnt.textContent = String(ly.count);
      const solo = document.createElement("button");
      solo.type = "button";
      solo.className = `ld-solo ${state.soloLayerName === ly.name ? "active" : ""}`;
      solo.textContent = tr.solo;
      solo.addEventListener("click", () => {
        if (state.soloLayerName === ly.name) {
          state.soloLayerName = null;
          state.hiddenLayers.clear();
        } else {
          state.soloLayerName = ly.name;
          state.hiddenLayers = new Set((sc.layers || []).map(x => x.name).filter(n => n !== ly.name));
        }
        renderLayerDrawer();
        draw();
      });
      row.append(cb, dot, nm, cnt, solo);
      listEl.appendChild(row);
    }
  }

  function renderHelpModal() {
    const tr = T();
    document.getElementById("lblHelpTitle").textContent = tr.helpTitle;
    const grid = document.getElementById("helpGrid");
    grid.textContent = "";
    for (const [k, desc] of tr.shortcuts) {
      const kEl = document.createElement("kbd");
      kEl.textContent = k;
      const dEl = document.createElement("span");
      dEl.textContent = desc;
      grid.append(kEl, dEl);
    }
  }

  function renderStaticLabels() {
    const tr = T();
    document.getElementById("fname").textContent = `${DATA.fileName} (${DATA.entityCount} ents)`;
    const curScore = state.stage === "after" && DATA.after ? DATA.after.score : DATA.score;
    const curPassed = state.stage === "after" && DATA.after ? DATA.after.passed : DATA.passed;
    const pill = document.getElementById("statusPill");
    pill.textContent = `${curPassed ? tr.pass : tr.fail} · ${tr.score} ${curScore}/100`;
    pill.className = `pill ${curPassed ? "pill-ok" : "pill-err"}`;

    if (DATA.after) {
      const sSeg = document.getElementById("stageSeg");
      sSeg.style.display = "";
      const bBef = document.getElementById("btnBefore");
      const bAft = document.getElementById("btnAfter");
      bBef.textContent = tr.beforeBtn(DATA.score);
      bAft.textContent = tr.afterBtn(DATA.after.score, DATA.after.actions.length);
      bBef.className = state.stage === "before" ? "active-err" : "";
      bAft.className = state.stage === "after" ? "active-ok" : "";
    }

    document.getElementById("mFocus").textContent = tr.mFocus;
    document.getElementById("mCluster").textContent = tr.mCluster;
    document.getElementById("mAll").textContent = tr.mAll;
    document.getElementById("mRaw").textContent = tr.mRaw;
    const tBtn = document.getElementById("btnTexts");
    tBtn.textContent = state.showTexts ? tr.textsOn : tr.textsOff;
    tBtn.classList.toggle("active", !state.showTexts);
    updateLayerButtonText();

    document.getElementById("langBtn").textContent = tr.langBtn;
    document.getElementById("themeBtn").textContent = state.theme === "light" ? tr.themeDark : tr.themeLight;
    document.getElementById("lblSheets").textContent = tr.sheets;
    document.getElementById("searchInput").placeholder = tr.searchPh;
    document.getElementById("lblManual").textContent = tr.manual;
    document.getElementById("lblRules").textContent = tr.rules;
    document.getElementById("clearFiltersBtn").textContent = tr.clear;
    document.getElementById("btnExportCsv").textContent = tr.exportCsv;
    document.getElementById("btnFit").textContent = tr.fit;
    document.getElementById("btnCopyZoom").textContent = tr.copyZoom;
    document.getElementById("btnMarkConfirmed").textContent = tr.markConfirmed;
    document.getElementById("btnMarkDismissed").textContent = tr.markDismissed;
    document.getElementById("btnMarkOpen").textContent = tr.markOpen;

    const rBtn = document.getElementById("btnRuler");
    rBtn.textContent = state.measuring ? tr.rulerActive : tr.ruler;
    rBtn.classList.toggle("active", state.measuring);
    canvas.classList.toggle("measuring", state.measuring);
    document.getElementById("manualCheck").checked = state.manualOnly;
    document.getElementById("manualLabel").classList.toggle("active", state.manualOnly);
    updateModeButtons();
    renderHelpModal();
  }

  function updateModeButtons() {
    for (const btn of document.querySelectorAll("#modeSeg button")) {
      btn.classList.toggle("active", btn.dataset.mode === state.mode);
    }
  }

  function renderSheetsBar() {
    const tr = T();
    const sec = document.getElementById("sheetSec");
    const sheets = activeSheets();
    if (!sheets || sheets.length <= 1) {
      sec.style.display = "none";
      return;
    }
    sec.style.display = "";
    document.getElementById("sheetCount").textContent = `${sheets.length}`;
    const strip = document.getElementById("sheetStrip");
    strip.textContent = "";

    const mkChip = (id, label, dotCls, onClick) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = `chip ${state.sheet === id ? "active" : ""}`;
      if (dotCls) {
        const d = document.createElement("span");
        d.className = `dot ${dotCls}`;
        b.appendChild(d);
      }
      b.appendChild(document.createTextNode(label));
      b.addEventListener("click", onClick);
      strip.appendChild(b);
    };

    mkChip("ALL", `${tr.allSheets} (${activeIssues().length})`, "", () => {
      state.sheet = "ALL";
      state.selectedUid = null;
      state.selectedActionUid = null;
      renderSheetsBar();
      recomputeFilters();
      fitBbox(DATA.viewBbox, 0.04, true);
    });

    for (const sh of sheets) {
      const cls = sh.errors > 0 ? "dot-error" : (sh.warnings > 0 ? "dot-warning" : "dot-ok");
      mkChip(sh.id, `${sh.id} (${sh.total})`, cls, () => {
        state.sheet = sh.id;
        state.selectedUid = null;
        state.selectedActionUid = null;
        renderSheetsBar();
        recomputeFilters();
        if (sh.mode !== "layout" && sh.bbox) fitBbox(sh.bbox, 0.09, true);
      });
    }
  }

  function renderFilterControls(base) {
    const tr = T();
    const manualCnt = base.filter(i => !i.autofixable).length;
    document.getElementById("manualCount").textContent = tr.manualSub(manualCnt, base.length);
    document.getElementById("manualLabel").classList.toggle("active", state.manualOnly);

    const layerSel = document.getElementById("layerSelect");
    const layers = [...new Set(base.map(i => i.layer))].sort();
    const curLayer = state.layer;
    layerSel.textContent = "";
    const optAll = document.createElement("option");
    optAll.value = "ALL";
    optAll.textContent = tr.allLayers;
    layerSel.appendChild(optAll);
    for (const ly of layers) {
      const o = document.createElement("option");
      o.value = ly;
      o.textContent = ly;
      layerSel.appendChild(o);
    }
    layerSel.value = layers.includes(curLayer) ? curLayer : "ALL";
    if (layerSel.value !== curLayer) state.layer = "ALL";

    const sevCounts = { all: 0, error: 0, warning: 0, info: 0 };
    const tCounts = { all: 0, open: 0, confirmed: 0, dismissed: 0 };
    const ruleCounts = new Map();
    const rulePrio = new Map();
    for (const i of base) {
      if (state.manualOnly && i.autofixable) continue;
      sevCounts[i.severity] = (sevCounts[i.severity] || 0) + 1;
      const st = getTriage(i);
      tCounts[st] = (tCounts[st] || 0) + 1;
      ruleCounts.set(i.rule, (ruleCounts.get(i.rule) || 0) + 1);
      if (!rulePrio.has(i.rule)) rulePrio.set(i.rule, i.priority);
    }
    sevCounts.all = sevCounts.error + sevCounts.warning + sevCounts.info;
    tCounts.all = tCounts.open + tCounts.confirmed + tCounts.dismissed;
    const reviewed = tCounts.confirmed + tCounts.dismissed;

    const sevBox = document.getElementById("sevChips");
    sevBox.textContent = "";
    for (const [key, lbl, dotCls] of [
      ["all", tr.sevAll, ""],
      ["error", tr.sevErr, "dot-error"],
      ["warning", tr.sevWarn, "dot-warning"],
      ["info", tr.sevInfo, "dot-info"],
    ]) {
      const c = document.createElement("button");
      c.type = "button";
      c.className = `chip ${state.sev === key ? "active" : ""}`;
      if (dotCls) {
        const d = document.createElement("span");
        d.className = `dot ${dotCls}`;
        c.appendChild(d);
      }
      c.appendChild(document.createTextNode(`${lbl} (${sevCounts[key]})`));
      c.addEventListener("click", () => { state.sev = key; recomputeFilters(); });
      sevBox.appendChild(c);
    }

    const rBox = document.getElementById("ruleChips");
    rBox.textContent = "";
    const sortedRules = [...ruleCounts.entries()].sort((a, b) => (rulePrio.get(a[0]) ?? 50) - (rulePrio.get(b[0]) ?? 50));
    for (const [rule, cnt] of sortedRules) {
      const c = document.createElement("button");
      c.type = "button";
      c.className = `chip ${state.rules.has(rule) ? "active" : ""}`;
      c.textContent = `${rule} · ${cnt}`;
      c.addEventListener("click", (ev) => {
        if (ev.shiftKey) {
          if (state.rules.has(rule)) state.rules.delete(rule);
          else state.rules.add(rule);
        } else if (state.rules.size === 1 && state.rules.has(rule)) {
          state.rules.clear();
        } else {
          state.rules = new Set([rule]);
        }
        recomputeFilters();
      });
      rBox.appendChild(c);
    }

    const tBox = document.getElementById("triageChips");
    tBox.textContent = "";
    for (const [key, lbl] of [
      ["all", tr.triageAll],
      ["open", tr.triageOpen],
      ["confirmed", tr.triageConfirmed],
      ["dismissed", tr.triageDismissed],
    ]) {
      const c = document.createElement("button");
      c.type = "button";
      c.className = `chip ${state.triageFilter === key ? "active" : ""}`;
      c.textContent = `${lbl} (${tCounts[key]})`;
      c.addEventListener("click", () => { state.triageFilter = key; recomputeFilters(); });
      tBox.appendChild(c);
    }

    const pct = tCounts.all > 0 ? Math.round((reviewed / tCounts.all) * 100) : 0;
    document.getElementById("triageProgFill").style.width = `${pct}%`;
    document.getElementById("triageSummary").textContent = tCounts.all > 0 ? tr.triageProg(reviewed, tCounts.all) : "";
    document.getElementById("listSummary").textContent = tr.listSum(filtered.length, base.length);
  }

  function renderIssueList() {
    const tr = T();
    const wrap = document.getElementById("issueList");
    wrap.textContent = "";
    if (!filtered.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      const acts = activeActions();
      if (state.stage === "after" && acts.length) {
        empty.textContent = tr.emptyAfter(acts.length);
        wrap.appendChild(empty);
        for (const act of acts.slice(0, 80)) {
          const card = document.createElement("div");
          card.className = `item sev-fixed${act.uid === state.selectedActionUid ? " selected" : ""}`;
          const head = document.createElement("div");
          head.className = "item-head";
          const rEl = document.createElement("span");
          rEl.className = "item-rule";
          rEl.textContent = act.rule;
          const tag = document.createElement("span");
          tag.className = "item-tag tag-auto";
          tag.textContent = tr.tagFixed;
          head.append(rEl, tag);
          const msg = document.createElement("div");
          msg.className = "item-msg";
          msg.textContent = act.description;
          card.append(head, msg);
          card.addEventListener("click", () => selectAction(act, true));
          wrap.appendChild(card);
        }
      } else {
        empty.textContent = tr.empty;
        wrap.appendChild(empty);
      }
      return;
    }
    const slice = filtered.slice(0, state.listLimit);
    const frag = document.createDocumentFragment();
    for (const iss of slice) {
      const tst = getTriage(iss);
      const card = document.createElement("div");
      card.className = `item sev-${iss.severity} triage-${tst}${iss.uid === state.selectedUid ? " selected" : ""}`;
      card.dataset.uid = String(iss.uid);

      const head = document.createElement("div");
      head.className = "item-head";
      const idEl = document.createElement("span");
      idEl.className = "item-id";
      idEl.textContent = `#${iss.id}`;
      const rEl = document.createElement("span");
      rEl.className = "item-rule";
      rEl.textContent = iss.rule;
      head.append(idEl, rEl);

      if (tst !== "open") {
        const tb = document.createElement("span");
        tb.className = `item-tag ${tst === "confirmed" ? "tag-confirmed" : "tag-dismissed"}`;
        tb.style.marginLeft = "0";
        tb.textContent = tst === "confirmed" ? `✓ ${tr.tagConfirmed}` : tr.tagDismissed;
        head.appendChild(tb);
      }

      const tag = document.createElement("span");
      tag.className = `item-tag ${iss.autofixable ? "tag-auto" : "tag-manual"}`;
      tag.textContent = iss.autofixable ? tr.tagAuto : tr.tagManual;
      head.appendChild(tag);

      const msg = document.createElement("div");
      msg.className = "item-msg";
      msg.textContent = iss.message;

      const meta = document.createElement("div");
      meta.className = "item-meta";
      const s1 = document.createElement("span");
      s1.textContent = `${tr.layer}: ${iss.layer}`;
      meta.appendChild(s1);
      if (activeSheets().length > 1) {
        const s2 = document.createElement("span");
        s2.textContent = iss.sheet;
        meta.appendChild(s2);
      }

      card.append(head, msg, meta);
      card.addEventListener("click", () => selectIssue(iss, true));
      frag.appendChild(card);
    }
    if (filtered.length > state.listLimit) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "more-btn";
      btn.textContent = tr.loadMore(filtered.length - state.listLimit);
      btn.addEventListener("click", () => { state.listLimit += 200; renderIssueList(); });
      frag.appendChild(btn);
    }
    wrap.appendChild(frag);
  }

  function selectIssue(iss, zoomTo) {
    state.selectedUid = iss ? iss.uid : null;
    state.selectedActionUid = null;
    for (const el of document.querySelectorAll(".item.selected")) el.classList.remove("selected");
    if (iss) {
      const card = document.querySelector(`.item[data-uid="${iss.uid}"]`);
      if (card) {
        card.classList.add("selected");
        card.scrollIntoView({ block: "nearest" });
      }
      if (zoomTo && iss.spatial) {
        let refSpan = Math.max(DATA.viewBbox[2] - DATA.viewBbox[0], DATA.viewBbox[3] - DATA.viewBbox[1]) * 0.14;
        const sheets = activeSheets();
        if (sheets.length > 1) {
          const sh = sheets.find(s => s.id === iss.sheet);
          if (sh && sh.bbox) refSpan = Math.max(sh.bbox[2] - sh.bbox[0], sh.bbox[3] - sh.bbox[1]) * 0.24;
        }
        let targetBb;
        if (iss.bbox) {
          const bw = Math.max(iss.bbox[2] - iss.bbox[0], refSpan * 0.45);
          const bh = Math.max(iss.bbox[3] - iss.bbox[1], refSpan * 0.45);
          const cx = (iss.bbox[0] + iss.bbox[2]) * 0.5;
          const cy = (iss.bbox[1] + iss.bbox[3]) * 0.5;
          targetBb = [cx - bw * 1.1, cy - bh * 1.1, cx + bw * 1.1, cy + bh * 1.1];
        } else {
          targetBb = [iss.x - refSpan * 0.5, iss.y - refSpan * 0.5, iss.x + refSpan * 0.5, iss.y + refSpan * 0.5];
        }
        fitBbox(targetBb, 0.16, true);
      }
    }
    renderInspector();
    draw();
  }

  function selectAction(act, zoomTo) {
    state.selectedUid = null;
    state.selectedActionUid = act ? act.uid : null;
    if (act && zoomTo) {
      const span = Math.max(DATA.viewBbox[2] - DATA.viewBbox[0], DATA.viewBbox[3] - DATA.viewBbox[1]) * 0.14;
      fitBbox([act.x - span * 0.5, act.y - span * 0.5, act.x + span * 0.5, act.y + span * 0.5], 0.15, true);
    }
    renderIssueList();
    renderInspector();
    draw();
  }

  function setSelectedTriage(nextStatus) {
    const prevIdx = filtered.findIndex(i => i.uid === state.selectedUid);
    if (prevIdx < 0) return;
    const iss = filtered[prevIdx];
    if (nextStatus === "open") delete state.triage[iss.key];
    else state.triage[iss.key] = nextStatus;
    saveTriageMap(state.triage);
    recomputeFilters();
    if (state.selectedUid === null && filtered.length > 0) {
      selectIssue(filtered[Math.min(prevIdx, filtered.length - 1)], true);
    } else {
      renderInspector();
    }
  }

  function renderInspector() {
    const tr = T();
    const box = document.getElementById("inspector");
    const triageRow = document.getElementById("inspTriageRow");
    const iss = filtered.find(i => i.uid === state.selectedUid);
    const act = !iss ? activeActions().find(a => a.uid === state.selectedActionUid) : null;
    if (!iss && !act) { box.classList.add("hidden"); return; }

    box.classList.remove("hidden");
    const meta = document.getElementById("inspMeta");
    meta.textContent = "";
    const addPair = (k, v) => {
      const sp = document.createElement("span");
      sp.appendChild(document.createTextNode(`${k}: `));
      const cd = document.createElement("code");
      cd.textContent = v;
      sp.appendChild(cd);
      meta.appendChild(sp);
    };

    if (iss) {
      triageRow.style.display = "flex";
      document.getElementById("inspId").textContent = `#${iss.id}`;
      document.getElementById("inspRule").textContent = iss.rule;
      const tag = document.getElementById("inspTag");
      tag.textContent = iss.autofixable ? tr.tagAuto : tr.tagManual;
      tag.className = `item-tag ${iss.autofixable ? "tag-auto" : "tag-manual"}`;
      document.getElementById("inspMsg").textContent = iss.message;
      const tst = getTriage(iss);
      document.getElementById("btnMarkConfirmed").classList.toggle("ok-active", tst === "confirmed");
      document.getElementById("btnMarkDismissed").classList.toggle("warn-active", tst === "dismissed");
      document.getElementById("btnMarkOpen").classList.toggle("active", tst === "open");
      addPair(tr.layer, iss.layer);
      addPair(tr.coord, `${iss.x}, ${iss.y}`);
      if (iss.handles && iss.handles.length) addPair(tr.handle, iss.handles.join(", "));
    } else if (act) {
      triageRow.style.display = "none";
      document.getElementById("inspId").textContent = "FIX";
      document.getElementById("inspRule").textContent = act.rule;
      const tag = document.getElementById("inspTag");
      tag.textContent = tr.tagFixed;
      tag.className = "item-tag tag-auto";
      document.getElementById("inspMsg").textContent = act.description;
      addPair(tr.action, act.action);
      addPair(tr.layer, act.layer);
      addPair(tr.coord, `${act.x}, ${act.y}`);
      if (act.handles && act.handles.length) addPair(tr.handle, act.handles.join(", "));
    }
  }

  function updateScaleBar() {
    const targetPx = 92;
    const rawWorld = targetPx / Math.max(state.cam.scale, 1e-9);
    const pow10 = Math.pow(10, Math.floor(Math.log10(rawWorld)));
    const norm = rawWorld / pow10;
    const nice = norm >= 5 ? 5 : (norm >= 2 ? 2 : 1);
    const worldLen = nice * pow10;
    const px = Math.max(24, Math.min(180, worldLen * state.cam.scale));
    const unitShort = { millimeters: "mm", meters: "m", inches: "in", centimeters: "cm", feet: "ft" }[DATA.unitName] || "";
    const txt = worldLen >= 1 ? `${Number(worldLen.toFixed(2))}` : `${Number(worldLen.toPrecision(2))}`;
    document.getElementById("scaleBarLine").style.width = `${Math.round(px)}px`;
    document.getElementById("scaleBarText").textContent = unitShort ? `${txt} ${unitShort}` : txt;
  }

  function sevColor(sev) {
    if (sev === "error") return cssVar("--err");
    if (sev === "warning") return cssVar("--warn");
    return cssVar("--info");
  }

  function draw() {
    ctx.save();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = cssVar("--canvas-bg");
    ctx.fillRect(0, 0, cw, ch);

    const gridStep = 64;
    ctx.strokeStyle = cssVar("--grid");
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let x = 0; x < cw; x += gridStep) { ctx.moveTo(x, 0); ctx.lineTo(x, ch); }
    for (let y = 0; y < ch; y += gridStep) { ctx.moveTo(0, y); ctx.lineTo(cw, y); }
    ctx.stroke();

    const sc = activeScene();
    const hiddenIds = hiddenLayerIdsForScene(sc);
    const scale = state.cam.scale;
    const cx = state.cam.cx, cy = state.cam.cy;
    const hw = cw * 0.5, hh = ch * 0.5;
    const [vx0, vy1] = s2w(0, 0);
    const [vx1, vy0] = s2w(cw, ch);

    if (sc.hatches && sc.hatches.length) {
      ctx.fillStyle = cssVar("--hatch");
      for (const poly of sc.hatches) {
        if (hiddenIds.has(poly[0])) continue;
        ctx.beginPath();
        for (let k = 1; k < poly.length; k += 2) {
          const sx = (poly[k] - cx) * scale + hw;
          const sy = hh - (poly[k + 1] - cy) * scale;
          if (k === 1) ctx.moveTo(sx, sy);
          else ctx.lineTo(sx, sy);
        }
        ctx.closePath();
        ctx.fill();
      }
    }

    const styleColors = [
      cssVar("--geom0"), cssVar("--geom1"), cssVar("--geom2"),
      cssVar("--geom3"), cssVar("--geom4"), cssVar("--geom5"),
    ];
    const styleWidths = [1.25, 1.15, 1.2, 0.9, 0.75, 0.85];
    for (const grp of (sc.segGroups || [])) {
      if (hiddenIds.has(grp.ly)) continue;
      const arr = grp.pts;
      if (!arr || !arr.length) continue;
      const s = grp.st;
      ctx.strokeStyle = styleColors[s] || styleColors[0];
      ctx.lineWidth = styleWidths[s] || 1;
      ctx.setLineDash(s === 4 || s === 5 ? [5, 4] : []);
      ctx.beginPath();
      for (let i = 0; i < arr.length; i += 4) {
        const x0 = arr[i], y0 = arr[i + 1], x1 = arr[i + 2], y1 = arr[i + 3];
        if ((x0 < vx0 && x1 < vx0) || (x0 > vx1 && x1 > vx1) || (y0 < vy0 && y1 < vy0) || (y0 > vy1 && y1 > vy1)) continue;
        ctx.moveTo((x0 - cx) * scale + hw, hh - (y0 - cy) * scale);
        ctx.lineTo((x1 - cx) * scale + hw, hh - (y1 - cy) * scale);
      }
      ctx.stroke();
    }
    ctx.setLineDash([]);

    const circs = sc.circles || [];
    for (let i = 0; i < circs.length; i += 5) {
      const lid = circs[i + 4];
      if (hiddenIds.has(lid)) continue;
      const x = circs[i], y = circs[i + 1], r = circs[i + 2], s = circs[i + 3];
      if (x + r < vx0 || x - r > vx1 || y + r < vy0 || y - r > vy1) continue;
      const sr = r * scale;
      if (sr < 0.4) continue;
      ctx.strokeStyle = styleColors[s] || styleColors[0];
      ctx.lineWidth = styleWidths[s] || 1;
      ctx.beginPath();
      ctx.arc((x - cx) * scale + hw, hh - (y - cy) * scale, sr, 0, Math.PI * 2);
      ctx.stroke();
    }

    if (state.showTexts) {
      const texts = sc.texts || [];
      ctx.fillStyle = cssVar("--text-cad");
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      for (let i = 0; i < texts.length; i++) {
        const [tx, ty, th, rot, txt, lid] = texts[i];
        if (hiddenIds.has(lid)) continue;
        if (tx < vx0 || tx > vx1 || ty < vy0 || ty > vy1) continue;
        const px = th * scale;
        if (px < 5.5) continue;
        const sx = (tx - cx) * scale + hw;
        const sy = hh - (ty - cy) * scale;
        ctx.save();
        ctx.translate(sx, sy);
        if (Math.abs(rot) > 0.5) ctx.rotate((-rot * Math.PI) / 180);
        ctx.font = `${Math.min(Math.max(px, 6), 28)}px "Microsoft YaHei", sans-serif`;
        ctx.fillText(txt, 0, 0);
        ctx.restore();
      }
    }

    const sheets = activeSheets();
    if (sheets.length > 1 && state.sheet === "ALL") {
      for (const sh of sheets) {
        if (sh.mode === "layout" || !sh.bbox) continue;
        const [x0, y0] = w2s(sh.bbox[0], sh.bbox[3]);
        const [x1, y1] = w2s(sh.bbox[2], sh.bbox[1]);
        const col = sh.errors > 0 ? cssVar("--err") : (sh.warnings > 0 ? cssVar("--warn") : cssVar("--ok"));
        ctx.strokeStyle = col;
        ctx.lineWidth = 1.2;
        ctx.setLineDash([6, 4]);
        ctx.strokeRect(x0, y0, x1 - x0, y1 - y0);
        ctx.setLineDash([]);
        ctx.fillStyle = col;
        ctx.font = "bold 11px ui-monospace, Consolas, monospace";
        ctx.textAlign = "left";
        ctx.textBaseline = "bottom";
        ctx.fillText(`${sh.id} (${sh.total})`, x0 + 4, y0 - 4);
      }
    }

    screenActions = [];
    if (state.stage === "after" && state.mode !== "raw") {
      const okCol = cssVar("--ok");
      for (const act of activeActions()) {
        if (state.sheet !== "ALL" && act.sheet !== state.sheet) continue;
        const [sx, sy] = w2s(act.x, act.y);
        if (sx < -25 || sx > cw + 25 || sy < -25 || sy > ch + 25) continue;
        const isSel = act.uid === state.selectedActionUid;
        ctx.fillStyle = okCol;
        ctx.globalAlpha = isSel ? 0.28 : 0.16;
        ctx.beginPath();
        ctx.arc(sx, sy, isSel ? 18 : 14, 0, Math.PI * 2);
        ctx.fill();
        ctx.globalAlpha = 0.95;
        ctx.strokeStyle = okCol;
        ctx.lineWidth = isSel ? 2.4 : 1.6;
        ctx.beginPath();
        ctx.arc(sx, sy, isSel ? 12 : 9.5, 0, Math.PI * 2);
        ctx.stroke();
        ctx.fillStyle = okCol;
        ctx.beginPath();
        ctx.arc(sx, sy, 3, 0, Math.PI * 2);
        ctx.fill();
        screenActions.push({ sx, sy, r: 12, action: act });
      }
      ctx.globalAlpha = 1;
    }

    screenClusters = [];
    if (state.mode !== "raw") {
      const spatial = filtered.filter(i => i.spatial);
      if (state.mode === "focus") {
        for (const iss of spatial) {
          if (iss.uid === state.selectedUid) continue;
          const [sx, sy] = w2s(iss.x, iss.y);
          if (sx < -20 || sx > cw + 20 || sy < -20 || sy > ch + 20) continue;
          ctx.fillStyle = sevColor(iss.severity);
          ctx.globalAlpha = getTriage(iss) === "dismissed" ? 0.22 : 0.45;
          ctx.beginPath();
          ctx.arc(sx, sy, 2.5, 0, Math.PI * 2);
          ctx.fill();
          screenClusters.push({ sx, sy, r: 6, primary: iss, members: [iss] });
        }
        ctx.globalAlpha = 1;
      } else if (state.mode === "cluster") {
        const clusterR = 32;
        const clusters = [];
        for (const iss of spatial) {
          const [sx, sy] = w2s(iss.x, iss.y);
          if (sx < -40 || sx > cw + 40 || sy < -40 || sy > ch + 40) continue;
          let host = null;
          for (const cl of clusters) {
            if (Math.hypot(sx - cl.sx, sy - cl.sy) <= clusterR) { host = cl; break; }
          }
          if (host) host.members.push(iss);
          else clusters.push({ sx, sy, r: 12, primary: iss, members: [iss] });
        }
        for (const cl of clusters) {
          const col = sevColor(cl.primary.severity);
          const count = cl.members.length;
          if (count > 1) {
            ctx.fillStyle = col;
            ctx.globalAlpha = 0.22;
            ctx.beginPath();
            ctx.arc(cl.sx, cl.sy, 18, 0, Math.PI * 2);
            ctx.fill();
            ctx.globalAlpha = 1;
            ctx.fillStyle = col;
            ctx.beginPath();
            ctx.arc(cl.sx, cl.sy, 12, 0, Math.PI * 2);
            ctx.fill();
            ctx.strokeStyle = cssVar("--canvas-bg");
            ctx.lineWidth = 1.6;
            ctx.stroke();
            ctx.fillStyle = cl.primary.severity === "warning" && state.theme !== "light" ? "#090f1a" : "#ffffff";
            ctx.font = "bold 10.5px ui-monospace, Consolas, monospace";
            ctx.textAlign = "center";
            ctx.textBaseline = "middle";
            ctx.fillText(`×${count}`, cl.sx, cl.sy);
            cl.r = 14;
          } else {
            ctx.strokeStyle = col;
            ctx.lineWidth = 1.6;
            ctx.beginPath();
            ctx.arc(cl.sx, cl.sy, 9, 0, Math.PI * 2);
            ctx.stroke();
            ctx.fillStyle = col;
            ctx.beginPath();
            ctx.arc(cl.sx, cl.sy, 3.2, 0, Math.PI * 2);
            ctx.fill();
            cl.r = 10;
          }
          screenClusters.push(cl);
        }
      } else if (state.mode === "all") {
        for (const iss of spatial) {
          const [sx, sy] = w2s(iss.x, iss.y);
          if (sx < -20 || sx > cw + 20 || sy < -20 || sy > ch + 20) continue;
          const col = sevColor(iss.severity);
          ctx.strokeStyle = col;
          ctx.lineWidth = 1.5;
          ctx.beginPath();
          ctx.arc(sx, sy, 10, 0, Math.PI * 2);
          ctx.stroke();
          ctx.fillStyle = col;
          ctx.beginPath();
          ctx.arc(sx, sy, 3, 0, Math.PI * 2);
          ctx.fill();
          screenClusters.push({ sx, sy, r: 11, primary: iss, members: [iss] });
        }
      }

      const sel = filtered.find(i => i.uid === state.selectedUid);
      if (sel && sel.spatial) {
        const col = sevColor(sel.severity);
        const [sx, sy] = w2s(sel.x, sel.y);
        if (sel.bbox) {
          const [bx0, by0] = w2s(sel.bbox[0], sel.bbox[3]);
          const [bx1, by1] = w2s(sel.bbox[2], sel.bbox[1]);
          ctx.fillStyle = col;
          ctx.globalAlpha = 0.16;
          ctx.fillRect(bx0 - 4, by0 - 4, (bx1 - bx0) + 8, (by1 - by0) + 8);
          ctx.globalAlpha = 1;
          ctx.strokeStyle = col;
          ctx.lineWidth = 2;
          ctx.setLineDash([6, 4]);
          ctx.strokeRect(bx0 - 4, by0 - 4, (bx1 - bx0) + 8, (by1 - by0) + 8);
          ctx.setLineDash([]);
        }
        ctx.strokeStyle = col;
        ctx.lineWidth = 2.4;
        ctx.beginPath();
        ctx.arc(sx, sy, 16, 0, Math.PI * 2);
        ctx.stroke();
        ctx.globalAlpha = 0.35;
        ctx.beginPath();
        ctx.arc(sx, sy, 26, 0, Math.PI * 2);
        ctx.stroke();
        ctx.globalAlpha = 1;
        const badge = `#${sel.id} ${sel.rule}`;
        ctx.font = "bold 11.5px ui-monospace, Consolas, monospace";
        const tw = ctx.measureText(badge).width + 12;
        ctx.fillStyle = col;
        ctx.fillRect(sx + 18, sy - 24, tw, 20);
        ctx.fillStyle = sel.severity === "warning" && state.theme !== "light" ? "#090f1a" : "#ffffff";
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        ctx.fillText(badge, sx + 24, sy - 14);
      }
    }

    // CAD Interactive Distance Measurement Ruler overlay (with OSNAP vertex indicator)
    if (state.measuring && state.snapPoint) {
      const rCol = cssVar("--ruler");
      const [ssx, ssy] = w2s(state.snapPoint[0], state.snapPoint[1]);
      ctx.strokeStyle = rCol;
      ctx.lineWidth = 2;
      ctx.strokeRect(ssx - 5.5, ssy - 5.5, 11, 11);
    }
    const p1 = state.measureP1;
    const p2 = state.measureP2 || (state.measuring ? (state.snapPoint || state.mouseWorld) : null);
    if (p1 && p2) {
      const rCol = cssVar("--ruler");
      const [sx1, sy1] = w2s(p1[0], p1[1]);
      const [sx2, sy2] = w2s(p2[0], p2[1]);
      ctx.strokeStyle = rCol;
      ctx.lineWidth = 1.8;
      ctx.setLineDash([6, 4]);
      ctx.beginPath();
      ctx.moveTo(sx1, sy1);
      ctx.lineTo(sx2, sy2);
      ctx.stroke();
      ctx.setLineDash([]);
      for (const [px, py] of [[sx1, sy1], [sx2, sy2]]) {
        ctx.fillStyle = rCol;
        ctx.beginPath();
        ctx.arc(px, py, 4, 0, Math.PI * 2);
        ctx.fill();
      }
      const dx = p2[0] - p1[0];
      const dy = p2[1] - p1[1];
      const len = Math.hypot(dx, dy);
      const lbl = `L = ${len.toFixed(DP)}  (ΔX ${Math.abs(dx).toFixed(DP)}, ΔY ${Math.abs(dy).toFixed(DP)})`;
      const mx = (sx1 + sx2) * 0.5, my = (sy1 + sy2) * 0.5;
      ctx.font = "bold 11.5px ui-monospace, Consolas, monospace";
      const lw = ctx.measureText(lbl).width + 14;
      ctx.fillStyle = cssVar("--panel");
      ctx.strokeStyle = rCol;
      ctx.lineWidth = 1.3;
      ctx.fillRect(mx - lw * 0.5, my - 26, lw, 22);
      ctx.strokeRect(mx - lw * 0.5, my - 26, lw, 22);
      ctx.fillStyle = rCol;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(lbl, mx, my - 15);
    }

    ctx.restore();
    updateScaleBar();
  }

  function findOsnapPoint(mx, my) {
    const snapPx = 12;
    const sc = activeScene();
    const hiddenIds = hiddenLayerIdsForScene(sc);
    const scale = state.cam.scale;
    const cx = state.cam.cx, cy = state.cam.cy;
    const hw = cw * 0.5, hh = ch * 0.5;
    const [vx0, vy1] = s2w(Math.max(0, mx - snapPx - 4), Math.max(0, my - snapPx - 4));
    const [vx1, vy0] = s2w(Math.min(cw, mx + snapPx + 4), Math.min(ch, my + snapPx + 4));
    let best = null, bestD = snapPx;
    const testPt = (wx, wy) => {
      if (wx < vx0 || wx > vx1 || wy < vy0 || wy > vy1) return;
      const sx = (wx - cx) * scale + hw;
      const sy = hh - (wy - cy) * scale;
      const d = Math.hypot(mx - sx, my - sy);
      if (d < bestD) { bestD = d; best = [wx, wy]; }
    };
    for (const grp of (sc.segGroups || [])) {
      if (hiddenIds.has(grp.ly)) continue;
      const arr = grp.pts;
      if (!arr) continue;
      for (let i = 0; i < arr.length; i += 4) {
        testPt(arr[i], arr[i + 1]);
        testPt(arr[i + 2], arr[i + 3]);
      }
    }
    const circs = sc.circles || [];
    for (let i = 0; i < circs.length; i += 5) {
      if (hiddenIds.has(circs[i + 4])) continue;
      testPt(circs[i], circs[i + 1]);
    }
    return best;
  }

  async function copyTextSafe(text) {
    if (navigator.clipboard && window.isSecureContext) {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch (_) {}
    }
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.top = "-9999px";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      if (ok) return true;
    } catch (_) {}
    try {
      window.prompt(T().copyManual, text);
    } catch (_) {}
    return false;
  }

  function resize() {
    const rect = stageEl.getBoundingClientRect();
    cw = Math.max(rect.width, 100);
    ch = Math.max(rect.height, 100);
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(cw * dpr);
    canvas.height = Math.round(ch * dpr);
    draw();
  }

  let dragging = false, moved = false, dragStart = [0, 0], camStart = [0, 0];
  canvas.addEventListener("mousedown", (e) => {
    if (e.button !== 0) return;
    if (state.measuring) {
      const rect = canvas.getBoundingClientRect();
      const mx = e.clientX - rect.left, my = e.clientY - rect.top;
      const pt = findOsnapPoint(mx, my) || s2w(mx, my);
      if (!state.measureP1 || state.measureP2) {
        state.measureP1 = pt;
        state.measureP2 = null;
      } else {
        state.measureP2 = pt;
      }
      draw();
      return;
    }
    dragging = true; moved = false;
    dragStart = [e.clientX, e.clientY];
    camStart = [state.cam.cx, state.cam.cy];
    canvas.classList.add("dragging");
  });
  window.addEventListener("mousemove", (e) => {
    const rect = canvas.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    if (mx >= 0 && my >= 0 && mx <= cw && my <= ch) {
      const [wx, wy] = s2w(mx, my);
      state.mouseWorld = [wx, wy];
      if (state.measuring) {
        state.snapPoint = findOsnapPoint(mx, my);
        const cur = state.snapPoint || state.mouseWorld;
        document.getElementById("coordsHud").textContent =
          `X: ${cur[0].toFixed(DP)}  Y: ${cur[1].toFixed(DP)}${state.snapPoint ? "  [OSNAP]" : ""}`;
        draw();
      } else {
        state.snapPoint = null;
        document.getElementById("coordsHud").textContent = `X: ${wx.toFixed(DP)}  Y: ${wy.toFixed(DP)}`;
      }
    }
    if (dragging) {
      const dx = e.clientX - dragStart[0];
      const dy = e.clientY - dragStart[1];
      if (Math.hypot(dx, dy) > 3) moved = true;
      state.cam.cx = camStart[0] - dx / state.cam.scale;
      state.cam.cy = camStart[1] + dy / state.cam.scale;
      tooltip.style.display = "none";
      draw();
      return;
    }
    if (!state.measuring && mx >= 0 && my >= 0 && mx <= cw && my <= ch && state.mode !== "raw") {
      let hit = null;
      for (let i = screenClusters.length - 1; i >= 0; i--) {
        const cl = screenClusters[i];
        if (Math.hypot(mx - cl.sx, my - cl.sy) <= cl.r + 3) { hit = cl; break; }
      }
      if (hit) {
        tooltip.style.display = "block";
        tooltip.style.left = `${Math.min(mx + 14, cw - 320)}px`;
        tooltip.style.top = `${Math.min(my + 14, ch - 70)}px`;
        tooltip.textContent = hit.members.length > 1
          ? T().clusterTip(hit.members.length, hit.primary.rule)
          : `#${hit.primary.id} [${hit.primary.rule}] ${hit.primary.message}`;
        canvas.style.cursor = "pointer";
        return;
      }
      let actHit = null;
      for (let i = screenActions.length - 1; i >= 0; i--) {
        const ac = screenActions[i];
        if (Math.hypot(mx - ac.sx, my - ac.sy) <= ac.r + 3) { actHit = ac; break; }
      }
      if (actHit) {
        tooltip.style.display = "block";
        tooltip.style.left = `${Math.min(mx + 14, cw - 320)}px`;
        tooltip.style.top = `${Math.min(my + 14, ch - 70)}px`;
        tooltip.textContent = T().fixedTip(actHit.action.rule, actHit.action.description);
        canvas.style.cursor = "pointer";
        return;
      }
      tooltip.style.display = "none";
      canvas.style.cursor = "grab";
    } else {
      tooltip.style.display = "none";
    }
  });
  window.addEventListener("mouseup", (e) => {
    if (!dragging) return;
    dragging = false;
    canvas.classList.remove("dragging");
    if (!moved) {
      const rect = canvas.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;
      for (let i = screenClusters.length - 1; i >= 0; i--) {
        const cl = screenClusters[i];
        if (Math.hypot(mx - cl.sx, my - cl.sy) <= cl.r + 4) {
          if (cl.members.length > 1) {
            let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
            for (const m of cl.members) {
              x0 = Math.min(x0, m.x); y0 = Math.min(y0, m.y);
              x1 = Math.max(x1, m.x); y1 = Math.max(y1, m.y);
            }
            const span = Math.max(x1 - x0, y1 - y0, 100 / state.cam.scale);
            fitBbox([x0 - span * 0.35, y0 - span * 0.35, x1 + span * 0.35, y1 + span * 0.35], 0.14, true);
          } else {
            selectIssue(cl.primary, false);
          }
          return;
        }
      }
      for (let i = screenActions.length - 1; i >= 0; i--) {
        const ac = screenActions[i];
        if (Math.hypot(mx - ac.sx, my - ac.sy) <= ac.r + 4) {
          selectAction(ac.action, false);
          return;
        }
      }
    }
  });
  canvas.addEventListener("wheel", (e) => {
    e.preventDefault();
    if (animRaf) { cancelAnimationFrame(animRaf); animRaf = 0; }
    const rect = canvas.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    const [wx, wy] = s2w(mx, my);
    const factor = e.deltaY < 0 ? 1.22 : 1 / 1.22;
    const [minS, maxS] = viewScaleBounds();
    state.cam.scale = Math.max(Math.min(state.cam.scale * factor, maxS), minS);
    state.cam.cx = wx - (mx - cw * 0.5) / state.cam.scale;
    state.cam.cy = wy + (my - ch * 0.5) / state.cam.scale;
    draw();
  }, { passive: false });
  canvas.addEventListener("dblclick", () => { if (!state.measuring) document.getElementById("btnFit").click(); });

  function setStage(nextStage) {
    if (!DATA.after) return;
    state.stage = nextStage;
    state.selectedUid = null;
    state.selectedActionUid = null;
    renderStaticLabels();
    renderSheetsBar();
    renderLayerDrawer();
    recomputeFilters();
    renderInspector();
  }

  for (const btn of document.querySelectorAll("#modeSeg button")) {
    btn.addEventListener("click", () => { state.mode = btn.dataset.mode; updateModeButtons(); draw(); });
  }
  document.getElementById("btnBefore").addEventListener("click", () => setStage("before"));
  document.getElementById("btnAfter").addEventListener("click", () => setStage("after"));
  document.getElementById("btnLayers").addEventListener("click", () => {
    state.layerDrawerOpen = !state.layerDrawerOpen;
    document.getElementById("layerDrawer").classList.toggle("hidden", !state.layerDrawerOpen);
    renderLayerDrawer();
  });
  document.getElementById("btnLayersClose").addEventListener("click", () => {
    state.layerDrawerOpen = false;
    document.getElementById("layerDrawer").classList.add("hidden");
    updateLayerButtonText();
  });
  document.getElementById("btnLayersAll").addEventListener("click", () => {
    state.soloLayerName = null;
    state.hiddenLayers.clear();
    renderLayerDrawer();
    draw();
  });
  document.getElementById("btnLayersNone").addEventListener("click", () => {
    state.soloLayerName = null;
    state.hiddenLayers = new Set((activeScene().layers || []).map(l => l.name));
    renderLayerDrawer();
    draw();
  });
  document.getElementById("layerSearch").addEventListener("input", (e) => {
    state.layerSearch = e.target.value;
    renderLayerDrawer();
  });
  document.getElementById("btnTexts").addEventListener("click", () => {
    state.showTexts = !state.showTexts;
    renderStaticLabels();
    draw();
  });
  document.getElementById("langBtn").addEventListener("click", () => {
    state.lang = state.lang === "zh" ? "en" : "zh";
    renderStaticLabels();
    renderSheetsBar();
    renderLayerDrawer();
    recomputeFilters();
    renderInspector();
  });
  document.getElementById("themeBtn").addEventListener("click", () => {
    state.theme = state.theme === "light" ? "blueprint" : "light";
    applyTheme();
  });
  document.getElementById("btnHelp").addEventListener("click", () => {
    document.getElementById("helpModal").classList.toggle("hidden");
  });
  document.getElementById("btnHelpClose").addEventListener("click", () => {
    document.getElementById("helpModal").classList.add("hidden");
  });
  document.getElementById("btnRuler").addEventListener("click", () => {
    state.measuring = !state.measuring;
    if (!state.measuring) { state.measureP1 = null; state.measureP2 = null; state.snapPoint = null; }
    renderStaticLabels();
    draw();
  });
  document.getElementById("manualCheck").addEventListener("change", (e) => { state.manualOnly = e.target.checked; recomputeFilters(); });
  document.getElementById("searchInput").addEventListener("input", (e) => { state.search = e.target.value; recomputeFilters(); });
  document.getElementById("layerSelect").addEventListener("change", (e) => { state.layer = e.target.value; recomputeFilters(); });
  document.getElementById("clearFiltersBtn").addEventListener("click", () => {
    state.sev = "all"; state.manualOnly = false; state.rules.clear(); state.layer = "ALL";
    state.triageFilter = "all"; state.search = "";
    document.getElementById("searchInput").value = "";
    document.getElementById("manualCheck").checked = false;
    recomputeFilters();
  });
  document.getElementById("btnZoomIn").addEventListener("click", () => {
    const [, maxS] = viewScaleBounds();
    state.cam.scale = Math.min(state.cam.scale * 1.35, maxS);
    draw();
  });
  document.getElementById("btnZoomOut").addEventListener("click", () => {
    const [minS] = viewScaleBounds();
    state.cam.scale = Math.max(state.cam.scale / 1.35, minS);
    draw();
  });
  document.getElementById("btnFit").addEventListener("click", () => {
    if (state.sheet !== "ALL") {
      const sh = activeSheets().find(s => s.id === state.sheet);
      if (sh && sh.bbox && sh.mode !== "layout") { fitBbox(sh.bbox, 0.09, true); return; }
    }
    fitBbox(DATA.viewBbox, 0.04, true);
  });
  document.getElementById("btnCloseInsp").addEventListener("click", () => {
    state.selectedUid = null;
    state.selectedActionUid = null;
    renderIssueList();
    renderInspector();
    draw();
  });
  document.getElementById("btnMarkConfirmed").addEventListener("click", () => setSelectedTriage("confirmed"));
  document.getElementById("btnMarkDismissed").addEventListener("click", () => setSelectedTriage("dismissed"));
  document.getElementById("btnMarkOpen").addEventListener("click", () => setSelectedTriage("open"));

  const stepIssue = (delta) => {
    if (!filtered.length) return;
    const idx = filtered.findIndex(i => i.uid === state.selectedUid);
    const nextIdx = idx < 0 ? 0 : (idx + delta + filtered.length) % filtered.length;
    selectIssue(filtered[nextIdx], true);
  };
  document.getElementById("btnPrev").addEventListener("click", () => stepIssue(-1));
  document.getElementById("btnNext").addEventListener("click", () => stepIssue(1));
  document.getElementById("btnCopyZoom").addEventListener("click", async () => {
    const iss = filtered.find(i => i.uid === state.selectedUid);
    const act = !iss ? activeActions().find(a => a.uid === state.selectedActionUid) : null;
    const target = iss || act;
    if (!target) return;
    const vw = Math.max(DATA.viewBbox[2] - DATA.viewBbox[0], 1e-3);
    const vh = Math.max(DATA.viewBbox[3] - DATA.viewBbox[1], 1e-3);
    const zWin = Math.max(Math.min(vw, vh) * 0.08, 0.5).toFixed(DP);
    const cmd = `_ZOOM C ${target.x},${target.y} ${zWin}`;
    const ok = await copyTextSafe(cmd);
    if (ok) {
      const b = document.getElementById("btnCopyZoom");
      b.textContent = T().copied;
      setTimeout(() => { b.textContent = T().copyZoom; }, 1200);
    }
  });
  document.getElementById("btnExportCsv").addEventListener("click", () => {
    const esc = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const triageLabel = (st) => {
      if (state.lang === "zh") return { open: "未审", confirmed: "已确认需改", dismissed: "误报忽略" }[st] || st;
      return st;
    };
    const header = state.lang === "zh"
      ? ["编号", "图幅", "复核状态", "规则", "级别", "处理方式", "图层", "坐标X", "坐标Y", "句柄", "问题描述"]
      : ["ID", "Sheet", "Triage", "Rule", "Severity", "FixMode", "Layer", "X", "Y", "Handles", "Message"];
    const rows = [header.map(esc).join(",")];
    for (const i of filtered) {
      rows.push([
        i.id, i.sheet, triageLabel(getTriage(i)), i.rule, i.severity,
        i.autofixable ? "autofix" : "manual",
        i.layer, i.x, i.y, (i.handles || []).join(" "), i.message,
      ].map(esc).join(","));
    }
    const blob = new Blob(["\uFEFF" + rows.join("\r\n")], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${DATA.fileName.replace(/\.[^.]+$/, "")}_issues.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
  window.addEventListener("keydown", (e) => {
    if (e.target && (e.target.tagName === "INPUT" || e.target.tagName === "SELECT" || e.target.tagName === "TEXTAREA")) return;
    if (e.key === "ArrowDown") { e.preventDefault(); stepIssue(1); }
    else if (e.key === "ArrowUp") { e.preventDefault(); stepIssue(-1); }
    else if (e.key === "c" || e.key === "C") { setSelectedTriage("confirmed"); }
    else if (e.key === "i" || e.key === "I") { setSelectedTriage("dismissed"); }
    else if (e.key === "u" || e.key === "U") { setSelectedTriage("open"); }
    else if (e.key === "l" || e.key === "L") { document.getElementById("btnLayers").click(); }
    else if (e.key === "t" || e.key === "T") { document.getElementById("btnTexts").click(); }
    else if (e.key === "?") { document.getElementById("helpModal").classList.toggle("hidden"); }
    else if (e.key === "Escape") {
      if (!document.getElementById("helpModal").classList.contains("hidden")) {
        document.getElementById("helpModal").classList.add("hidden");
      } else if (state.layerDrawerOpen) {
        document.getElementById("btnLayersClose").click();
      } else if (state.measuring || state.measureP1) {
        state.measuring = false; state.measureP1 = null; state.measureP2 = null; state.snapPoint = null;
        renderStaticLabels(); draw();
      } else {
        document.getElementById("btnCloseInsp").click();
      }
    } else if (e.key === "0") { document.getElementById("btnFit").click(); }
    else if (e.key === "m" || e.key === "M") { document.getElementById("btnRuler").click(); }
    else if (e.key === "h" || e.key === "H") {
      state.mode = state.mode === "raw" ? (DATA.defaultMode || "focus") : "raw";
      updateModeButtons(); draw();
    } else if (e.key === " " && DATA.after) {
      e.preventDefault();
      setStage(state.stage === "before" ? "after" : "before");
    }
  });
  window.addEventListener("resize", resize);

  renderStaticLabels();
  renderSheetsBar();
  renderLayerDrawer();
  applyTheme();
  resize();
  recomputeFilters();
  fitBbox(DATA.viewBbox, 0.04, false);
})();
</script>
</body>
</html>
"""
