"""Automatic multi-sheet detection and per-sheet diagnostic/autofix orchestration."""

from __future__ import annotations

import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from pathlib import Path

from ezdxf.document import Drawing
from ezdxf.entities import DXFGraphic

from dxf_doctor.dwg import is_dwg_path, load_cad_document, save_cad_document
from dxf_doctor.fixer import fix_entity_subset
from dxf_doctor.geometry import (
    bbox_area,
    bbox_center,
    bbox_diagonal,
    bbox_intersects,
    bbox_union,
    entity_bbox,
    extract_text_geometry,
    point_to_bbox_distance,
)
from dxf_doctor.i18n import localize_actions, localize_issues
from dxf_doctor.models import (
    BBox,
    CheckConfig,
    DrawingSummary,
    FixAction,
    Issue,
    MultiSheetFixReport,
    MultiSheetReport,
    Severity,
    SheetReport,
    sort_issues_by_priority,
)
from dxf_doctor.rules import (
    ALL_RULE_CHECKS,
    build_scene_index,
    compute_health_score,
    is_layer_hidden,
)
from dxf_doctor.spatial import SpatialGrid, choose_cell_size


@dataclass
class DetectedSheet:
    """Single drawing sheet region detected inside modelspace or paperspace."""

    index: int
    sheet_id: str
    title: str
    bbox: BBox
    entities: list[DXFGraphic]
    detection_mode: str  # "frame", "cluster", "single", or "layout"
    space: str = "modelspace"


class _UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def _box_contains_center(outer: BBox, inner: BBox, pad: float = 0.0) -> bool:
    cx, cy = bbox_center(inner)
    return (outer[0] - pad) <= cx <= (outer[2] + pad) and (outer[1] - pad) <= cy <= (outer[3] + pad)


def _sort_reading_order(items: list[tuple[BBox, list[DXFGraphic]]]) -> list[tuple[BBox, list[DXFGraphic]]]:
    """Sort sheets top-to-bottom by row band, then left-to-right within each row."""
    if len(items) <= 1:
        return items
    heights = sorted(max(b[3] - b[1], 1.0) for b, _ in items)
    med_h = heights[len(heights) // 2]
    row_tol = med_h * 0.55

    # Sort descending by center Y first, then group into horizontal rows
    by_y = sorted(items, key=lambda pair: -bbox_center(pair[0])[1])
    rows: list[list[tuple[BBox, list[DXFGraphic]]]] = []
    for item in by_y:
        cy = bbox_center(item[0])[1]
        placed = False
        for row in rows:
            row_y = sum(bbox_center(b)[1] for b, _ in row) / len(row)
            if abs(cy - row_y) <= row_tol:
                row.append(item)
                placed = True
                break
        if not placed:
            rows.append([item])

    rows.sort(key=lambda r: -sum(bbox_center(b)[1] for b, _ in r) / len(r))
    ordered: list[tuple[BBox, list[DXFGraphic]]] = []
    for row in rows:
        row.sort(key=lambda pair: bbox_center(pair[0])[0])
        ordered.extend(row)
    return ordered


_NON_TITLE_PAT = re.compile(
    r"^(?:[+-±]?\d+(?:\.\d+)?(?:\s*(?:mm|cm|m|in|ft|%|㎡|m2|°))?|\d+\s*[:/]\s*\d+|EQ|TYP\.?|[A-Z]\d?)$",
    re.IGNORECASE,
)


def _extract_sheet_title(entities: list[DXFGraphic], sheet_bbox: BBox, fallback: str) -> str:
    """Heuristically pick the sheet title from TEXT/MTEXT entities inside a sheet."""
    title_hints = (
        "平面",
        "立面",
        "剖面",
        "大样",
        "详图",
        "节点",
        "布置",
        "吊顶",
        "铺装",
        "水电",
        "拆改",
        "隔断",
        "原始",
        "结构",
        "PLAN",
        "DETAIL",
        "SECTION",
        "ELEVATION",
        "SHEET",
        "FLANGE",
        "BRACKET",
    )
    candidates: list[tuple[float, str]] = []
    sh = max(sheet_bbox[3] - sheet_bbox[1], 1.0)

    def _consider(raw_txt: str, height: float, cy: float) -> None:
        txt = raw_txt.splitlines()[0].strip()
        if not txt or len(txt) > 40:
            return
        # Skip 1-2 char grid/axis bubbles, pure dimensions ('500', '1200'), scales ('1:50'), elevations ('±0.000')
        if len(txt) <= 2 and txt.isascii() and txt.isalnum():
            return
        if _NON_TITLE_PAT.match(txt):
            return
        if not any(ch.isalpha() for ch in txt):
            return
        score = max(height, 1.0)
        upper = txt.upper()
        if any(h in upper for h in title_hints):
            score *= 3.5
        if len(txt) >= 3 and txt[:2].isdigit() and txt[2] in " ._-":
            score *= 1.5
        rel_y = (cy - sheet_bbox[1]) / sh
        if rel_y <= 0.18:
            score *= 1.7
        elif rel_y >= 0.84:
            score *= 1.25
        candidates.append((score, txt))

    for ent in entities:
        dt = ent.dxftype()
        if dt in ("TEXT", "MTEXT"):
            tg = extract_text_geometry(ent)
            if tg is not None:
                _consider(tg.content, tg.height, bbox_center(tg.bbox)[1])
        elif dt in ("ATTDEF", "ATTRIB"):
            raw = str(ent.dxf.get("text", "")).strip() or str(ent.dxf.get("tag", "")).strip()
            ins = ent.dxf.get("insert", None)
            if raw and ins is not None:
                _consider(raw, float(ent.dxf.get("height", 2.5)), float(ins.y))
        elif dt == "INSERT":
            for att in getattr(ent, "attribs", []):
                raw = str(att.dxf.get("text", "")).strip()
                ins = att.dxf.get("insert", None)
                if raw and ins is not None:
                    _consider(raw, float(att.dxf.get("height", 2.5)), float(ins.y))

    if not candidates:
        return fallback
    candidates.sort(key=lambda item: -item[0])
    return candidates[0][1][:28]


def _detect_by_title_frames(
    entities: list[DXFGraphic],
    entity_bboxes: dict[str, BBox],
    config: CheckConfig,
) -> tuple[list[tuple[BBox, list[DXFGraphic]]], list[DXFGraphic]] | None:
    """Priority 1: Detect sheets enclosed by explicit title-block frames (图框 / BORDER / FRAME)."""
    frame_candidates: list[tuple[float, str, BBox]] = []
    for ent in entities:
        layer = str(ent.dxf.get("layer", "0"))
        if not config.is_frame_layer(layer):
            continue
        if ent.dxftype() not in ("LWPOLYLINE", "POLYLINE", "INSERT"):
            continue
        b = entity_bboxes.get(ent.dxf.handle)
        if b is None or bbox_area(b) <= 1e-6:
            continue
        frame_candidates.append((bbox_area(b), ent.dxf.handle, b))

    if len(frame_candidates) < 2:
        return None

    # Sort largest area first and drop inner sub-boxes nested inside a larger frame
    frame_candidates.sort(key=lambda x: -x[0])
    outer_frames: list[tuple[str, BBox]] = []
    for area, handle, box in frame_candidates:
        nested = False
        for _, ob in outer_frames:
            if (
                ob[0] <= box[0] + 1e-3
                and ob[1] <= box[1] + 1e-3
                and box[2] <= ob[2] + 1e-3
                and box[3] <= ob[3] + 1e-3
                and area < bbox_area(ob) * 0.92
            ):
                nested = True
                break
        if not nested:
            outer_frames.append((handle, box))

    if len(outer_frames) < 2:
        return None

    # Assign every entity to its enclosing frame using a spatial grid of frames
    frame_grid: SpatialGrid[int] = SpatialGrid(
        choose_cell_size([b for _, b in outer_frames], max(bbox_diagonal(b) for _, b in outer_frames))
    )
    for idx, (_, fb) in enumerate(outer_frames):
        frame_grid.insert(fb, idx)

    buckets: list[list[DXFGraphic]] = [[] for _ in outer_frames]
    unassigned: list[DXFGraphic] = []
    for ent in entities:
        eb = entity_bboxes.get(ent.dxf.handle)
        if eb is None:
            continue
        matched_idx: int | None = None
        for idx in frame_grid.query_bbox(eb, margin=1e-3):
            fb = outer_frames[idx][1]
            if _box_contains_center(fb, eb, pad=bbox_diagonal(fb) * 0.01):
                matched_idx = idx
                break
        if matched_idx is not None:
            buckets[matched_idx].append(ent)
        else:
            unassigned.append(ent)

    populated = [
        (outer_frames[i][1], buckets[i])
        for i in range(len(outer_frames))
        if len(buckets[i]) >= 4
    ]
    if len(populated) < 2:
        return None
    return populated, unassigned


def _detect_by_spatial_clusters(
    entities: list[DXFGraphic],
    entity_bboxes: dict[str, BBox],
) -> tuple[list[tuple[BBox, list[DXFGraphic]]], list[DXFGraphic]] | None:
    """Priority 2: Scale-invariant spatial island clustering via SpatialGrid + Union-Find."""
    valid_items: list[tuple[DXFGraphic, BBox]] = []
    for ent in entities:
        b = entity_bboxes.get(ent.dxf.handle)
        if b is not None:
            valid_items.append((ent, b))

    n = len(valid_items)
    if n < 12:
        return None

    spans = sorted(max(b[2] - b[0], b[3] - b[1]) for _, b in valid_items if max(b[2] - b[0], b[3] - b[1]) > 0)
    if not spans:
        return None
    med_s = spans[len(spans) // 2]
    p90_s = spans[int(0.90 * (len(spans) - 1))]
    merge_gap = max(med_s * 0.65, p90_s * 0.10, 1e-3)

    grid: SpatialGrid[int] = SpatialGrid(max(merge_gap * 2.5, med_s * 2.0, 1e-3))
    for i, (_, b) in enumerate(valid_items):
        grid.insert(b, i)

    uf = _UnionFind(n)
    for i, (_, bi) in enumerate(valid_items):
        for j in grid.query_bbox(bi, margin=merge_gap):
            if j > i:
                uf.union(i, j)

    groups: dict[int, list[int]] = defaultdict(list)
    for i in range(n):
        groups[uf.find(i)].append(i)

    # Separate major drawing islands (>= 6 entities) from small satellite/outlier fragments
    major: list[tuple[BBox, list[int]]] = []
    minor: list[tuple[BBox, list[int]]] = []
    for idxs in groups.values():
        gbox: BBox | None = None
        for idx in idxs:
            gbox = bbox_union(gbox, valid_items[idx][1])
        assert gbox is not None
        if len(idxs) >= 6 and bbox_diagonal(gbox) > 1e-4:
            major.append((gbox, idxs))
        else:
            minor.append((gbox, idxs))

    if len(major) < 2:
        return None

    # Merge any major islands whose bboxes overlap (e.g. an inner courtyard or inset sub-drawing)
    merged = True
    while merged and len(major) >= 2:
        merged = False
        new_major: list[tuple[BBox, list[int]]] = []
        used = [False] * len(major)
        for i in range(len(major)):
            if used[i]:
                continue
            bi, idxs_i = major[i]
            used[i] = True
            for j in range(i + 1, len(major)):
                if used[j]:
                    continue
                bj, idxs_j = major[j]
                if bbox_intersects(bi, bj):
                    bi = bbox_union(bi, bj) or bi
                    idxs_i = idxs_i + idxs_j
                    used[j] = True
                    merged = True
            new_major.append((bi, idxs_i))
        major = new_major

    if len(major) < 2:
        return None

    # Absorb nearby satellite fragments (e.g. sheet title placed just above a drawing) into nearest sheet
    unassigned: list[DXFGraphic] = []
    for mbox, midxs in minor:
        mc = bbox_center(mbox)
        best_i: int | None = None
        best_d = float("inf")
        for si, (sbox, _) in enumerate(major):
            d = point_to_bbox_distance(mc, sbox)
            if d <= bbox_diagonal(sbox) * 0.35 and d < best_d:
                best_d = d
                best_i = si
        if best_i is not None:
            sbox, sidxs = major[best_i]
            major[best_i] = (bbox_union(sbox, mbox) or sbox, sidxs + midxs)
        else:
            for idx in midxs:
                unassigned.append(valid_items[idx][0])

    sheets_raw = [(sbox, [valid_items[i][0] for i in sidxs]) for sbox, sidxs in major]
    return sheets_raw, unassigned


def detect_sheets(
    doc: Drawing,
    config: CheckConfig | None = None,
) -> tuple[list[DetectedSheet], list[DXFGraphic], dict[str, BBox]]:
    """Detect one or multiple drawing sheets inside modelspace in natural reading order."""
    cfg = config or CheckConfig()
    raw_entities = list(doc.modelspace())
    if cfg.include_hidden_layers:
        entities = raw_entities
    else:
        entities = [e for e in raw_entities if not is_layer_hidden(doc, str(e.dxf.get("layer", "0")))]
    entity_bboxes: dict[str, BBox] = {}
    for ent in entities:
        b = entity_bbox(ent)
        if b is not None:
            entity_bboxes[ent.dxf.handle] = b

    mode = "frame"
    detected = _detect_by_title_frames(entities, entity_bboxes, cfg)
    if detected is None:
        mode = "cluster"
        detected = _detect_by_spatial_clusters(entities, entity_bboxes)

    if detected is None:
        full_box: BBox | None = None
        for b in entity_bboxes.values():
            full_box = bbox_union(full_box, b)
        fallback_box = full_box or (0.0, 0.0, 100.0, 100.0)
        title = _extract_sheet_title(entities, fallback_box, "Sheet 01")
        return (
            [DetectedSheet(1, "S01", title, fallback_box, entities, "single")],
            [],
            entity_bboxes,
        )

    sheets_raw, unassigned = detected
    ordered = _sort_reading_order(sheets_raw)
    sheets: list[DetectedSheet] = []
    for idx, (sbox, sents) in enumerate(ordered, start=1):
        sid = f"S{idx:02d}"
        title = _extract_sheet_title(sents, sbox, f"Sheet {idx:02d}")
        sheets.append(DetectedSheet(idx, sid, title, sbox, sents, mode, space="modelspace"))
    return sheets, unassigned, entity_bboxes


def detect_paperspace_layouts(
    doc: Drawing,
    start_index: int,
) -> tuple[list[DetectedSheet], dict[str, BBox]]:
    """Detect non-empty Paper Space LAYOUT tabs containing drafted geometry/annotations."""
    ps_sheets: list[DetectedSheet] = []
    ps_bboxes: dict[str, BBox] = {}
    idx = start_index

    for name in doc.layout_names():
        if name.lower() == "model":
            continue
        layout = doc.layouts.get(name)
        ents = [e for e in layout if e.dxftype() != "VIEWPORT"]
        if len(ents) < 4:
            continue
        lbox: BBox | None = None
        for ent in ents:
            b = entity_bbox(ent)
            if b is not None:
                ps_bboxes[ent.dxf.handle] = b
                lbox = bbox_union(lbox, b)
        if lbox is None:
            continue
        sid = f"L{idx:02d}"
        title = f"[Layout] {name}"
        ps_sheets.append(DetectedSheet(idx, sid, title, lbox, ents, "layout", space=f"layout:{name}"))
        idx += 1

    return ps_sheets, ps_bboxes


def _run_sheet_diagnostics(
    doc: Drawing,
    sheet: DetectedSheet,
    config: CheckConfig,
    precomputed_bboxes: dict[str, BBox],
    is_multi: bool,
) -> SheetReport:
    # In multi-sheet mode, skip DXF008 inside individual sheets (global outliers handled once across all sheets)
    sheet_cfg = config
    if is_multi and "DXF008" not in config.ignore_rules:
        sheet_cfg = replace(config, ignore_rules=set(config.ignore_rules) | {"DXF008"})

    vp_scope: str | None
    if sheet.detection_mode == "layout" and sheet.space.startswith("layout:"):
        vp_scope = sheet.space.removeprefix("layout:")
    elif not is_multi:
        vp_scope = "__ALL__"
    else:
        vp_scope = None

    scene = build_scene_index(
        doc,
        sheet_cfg,
        entities=sheet.entities,
        precomputed_bboxes=precomputed_bboxes,
        viewport_layout_scope=vp_scope,
    )
    issues: list[Issue] = []
    for rule_fn in ALL_RULE_CHECKS:
        issues.extend(rule_fn(scene, sheet_cfg))

    sort_issues_by_priority(issues)
    for idx, iss in enumerate(issues, start=1):
        iss.id = idx
        iss.sheet_id = sheet.sheet_id
    localize_issues(issues, config.lang)

    score = compute_health_score(issues)
    if config.strict:
        passed = not any(i.severity in (Severity.ERROR, Severity.WARNING) for i in issues)
    else:
        passed = not any(i.severity == Severity.ERROR for i in issues)

    return SheetReport(
        index=sheet.index,
        sheet_id=sheet.sheet_id,
        title=sheet.title,
        bbox=sheet.bbox,
        entity_count=len(sheet.entities),
        scale=scene.scale,
        issues=issues,
        score=score,
        passed=passed,
        detection_mode=sheet.detection_mode,
    )


def _check_global_outliers(
    sheets: list[DetectedSheet],
    unassigned: list[DXFGraphic],
    entity_bboxes: dict[str, BBox],
    config: CheckConfig,
) -> list[Issue]:
    if not unassigned or not config.is_rule_enabled("DXF008") or not sheets:
        return []
    max_sheet_diag = max(bbox_diagonal(s.bbox) for s in sheets)
    threshold = max_sheet_diag * max(config.outlier_factor * 0.5, 1.5)
    issues: list[Issue] = []
    for ent in unassigned:
        b = entity_bboxes.get(ent.dxf.handle)
        if b is None:
            continue
        c = bbox_center(b)
        min_d = min(point_to_bbox_distance(c, s.bbox) for s in sheets)
        if min_d > threshold:
            layer = str(ent.dxf.get("layer", "0"))
            issues.append(
                Issue(
                    id=len(issues) + 1,
                    rule="DXF008",
                    slug="spatial-outlier",
                    severity=Severity.WARNING,
                    message=f"Far spatial outlier {ent.dxftype()} ({min_d:.1f} units outside all sheets) on layer '{layer}'",
                    location=c,
                    bbox=b,
                    handles=[ent.dxf.handle],
                    layer=layer,
                    autofixable=False,
                    details={
                        "dxftype": ent.dxftype(),
                        "distance_from_nearest_sheet": round(min_d, 2),
                    },
                    sheet_id="GLOBAL",
                )
            )
    localize_issues(issues, config.lang)
    return issues


def _build_summary(doc: Drawing, entity_bboxes: dict[str, BBox]) -> DrawingSummary:
    entities = list(doc.modelspace())
    type_counts = Counter(ent.dxftype() for ent in entities)
    layers = sorted({ent.dxf.get("layer", "0") for ent in entities})
    full: BBox | None = None
    for b in entity_bboxes.values():
        full = bbox_union(full, b)
    return DrawingSummary(
        entity_count=len(entities),
        entity_types=dict(sorted(type_counts.items())),
        layers=layers,
        dxf_version=doc.dxfversion,
        bbox=full,
    )


def diagnose_sheets_document(
    doc: Drawing,
    file_path: str = "<memory>",
    config: CheckConfig | None = None,
) -> MultiSheetReport:
    """Detect all Model Space sheets and non-empty Paper Space layouts and diagnose each."""
    t0 = time.perf_counter()
    cfg = config or CheckConfig()
    ms_sheets, unassigned, entity_bboxes = detect_sheets(doc, cfg)
    ps_sheets, ps_bboxes = detect_paperspace_layouts(doc, start_index=len(ms_sheets) + 1)
    all_bboxes = {**entity_bboxes, **ps_bboxes}
    all_sheets = [*ms_sheets, *ps_sheets]
    is_multi = len(all_sheets) > 1

    sheet_reports = [
        _run_sheet_diagnostics(doc, s, cfg, all_bboxes, is_multi=is_multi)
        for s in all_sheets
    ]
    global_issues = _check_global_outliers(ms_sheets, unassigned, entity_bboxes, cfg) if len(ms_sheets) > 1 else []
    summary = _build_summary(doc, entity_bboxes)

    if sheet_reports:
        overall_score = round(sum(s.score for s in sheet_reports) / len(sheet_reports))
        if global_issues:
            overall_score = max(0, overall_score - len(global_issues) * 4)
    else:
        overall_score = 100

    if cfg.strict:
        global_ok = not any(i.severity in (Severity.ERROR, Severity.WARNING) for i in global_issues)
    else:
        global_ok = not any(i.severity == Severity.ERROR for i in global_issues)
    passed = all(s.passed for s in sheet_reports) and global_ok

    return MultiSheetReport(
        file_path=str(file_path),
        summary=summary,
        sheets=sheet_reports,
        global_issues=global_issues,
        overall_score=overall_score,
        passed=passed,
        elapsed_seconds=time.perf_counter() - t0,
    )


def diagnose_sheets(path: str | Path, config: CheckConfig | None = None) -> MultiSheetReport:
    """Load a multi-sheet DXF or DWG file from disk and run per-sheet diagnostics."""
    p = Path(path)
    doc = load_cad_document(p)
    return diagnose_sheets_document(doc, file_path=str(p), config=config)


def fix_sheets_document(
    doc: Drawing,
    input_path: str = "<memory>",
    output_path: str = "<memory>",
    config: CheckConfig | None = None,
) -> MultiSheetFixReport:
    """Autofix each detected Model Space sheet independently using its own local scale tolerances."""
    t0 = time.perf_counter()
    cfg = config or CheckConfig()
    sheets, _, _ = detect_sheets(doc, cfg)
    before = diagnose_sheets_document(doc, file_path=input_path, config=cfg)

    all_actions: list[FixAction] = []
    sheet_by_id = {s.sheet_id: s for s in sheets}
    for srep in before.sheets:
        if not any(i.autofixable for i in srep.issues):
            continue
        dsheet = sheet_by_id.get(srep.sheet_id)
        if dsheet is None:
            continue
        allowed = {ent.dxf.handle for ent in dsheet.entities}
        acts = fix_entity_subset(doc, cfg, allowed_handles=allowed)
        for act in acts:
            act.sheet_id = srep.sheet_id
        all_actions.extend(acts)

    localize_actions(all_actions, cfg.lang)
    after = diagnose_sheets_document(doc, file_path=output_path, config=cfg)
    return MultiSheetFixReport(
        input_path=str(input_path),
        output_path=str(output_path),
        before=before,
        after=after,
        actions=all_actions,
        elapsed_seconds=time.perf_counter() - t0,
    )


def fix_sheets(
    input_path: str | Path,
    output_path: str | Path | None = None,
    config: CheckConfig | None = None,
) -> MultiSheetFixReport:
    """Load a multi-sheet DXF or DWG, autofix all sheets in place, save unified file, and return report."""
    src = Path(input_path)
    default_suffix = ".dxf" if is_dwg_path(src) else src.suffix
    dst = Path(output_path) if output_path is not None else src.with_name(f"{src.stem}_fixed{default_suffix}")
    doc = load_cad_document(src)
    report = fix_sheets_document(doc, input_path=str(src), output_path=str(dst), config=config)
    save_cad_document(doc, dst)
    return report
