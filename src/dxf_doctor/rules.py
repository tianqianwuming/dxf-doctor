"""Modular DXF geometric and drafting quality rules (DXF001 - DXF017)."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from ezdxf.document import Drawing
from ezdxf.entities import DXFGraphic
from ezdxf.entities.dimstyleoverride import DimStyleOverride

from dxf_doctor.geometry import (
    TextGeometry,
    angle_diff_deg,
    bbox_area,
    bbox_center,
    bbox_diagonal,
    bbox_expand,
    bbox_from_points,
    bbox_overlap_area,
    bbox_union,
    circle_stroke_intersects_bbox,
    clean_cad_text,
    collinear_overlap_info,
    dist,
    entity_bbox,
    extract_hatch_loops,
    extract_leader_segments,
    extract_mline_segments,
    extract_text_geometry,
    extract_wipeout_polygon,
    iter_expanded_dimension,
    iter_expanded_insert,
    line_line_intersection,
    midpoint,
    point_in_polygon,
    point_to_bbox_distance,
    point_to_infinite_line_distance,
    point_to_segment_projection,
    polyline_segments_2d,
    polyline_vertices_2d,
    sample_arc_segments,
    sample_ellipse_segments,
    sample_spline_segments,
    seg_length,
    segment_hits_circular_sector,
    segment_intersects_quad,
    segment_segment_intersection,
    signed_distance_to_line,
)
from dxf_doctor.models import (
    INSUNITS_NAMES,
    BBox,
    CheckConfig,
    Issue,
    Point2D,
    ScaleProfile,
    Severity,
)
from dxf_doctor.spatial import SpatialGrid, choose_cell_size

_DASHED_LINETYPE_HINTS = (
    "CENTER",
    "DASH",
    "HIDDEN",
    "PHANTOM",
    "DOT",
    "DIVIDE",
    "BORDER",
    "ACAD_ISO0",
    "JIS_",
)


def is_layer_hidden(doc: Drawing, layer_name: str) -> bool:
    """Return True if layer exists in doc.layers and is turned OFF or FROZEN."""
    try:
        if layer_name in doc.layers:
            ly = doc.layers.get(layer_name)
            return bool(ly.is_off() or ly.is_frozen())
    except Exception:
        pass
    return False


def is_layer_non_plot(doc: Drawing, layer_name: str) -> bool:
    """Return True if layer is explicitly flagged as Do Not Plot (plot == 0)."""
    try:
        if layer_name in doc.layers:
            ly = doc.layers.get(layer_name)
            return int(ly.dxf.get("plot", 1)) == 0
    except Exception:
        pass
    return False


def _resolve_linetype(doc: Drawing, entity: DXFGraphic, effective_layer: str) -> str:
    raw_lt = str(entity.dxf.get("linetype", "BYLAYER")).strip()
    if raw_lt and raw_lt.upper() not in ("BYLAYER", "BYBLOCK"):
        return raw_lt
    try:
        if effective_layer in doc.layers:
            return str(doc.layers.get(effective_layer).dxf.get("linetype", "Continuous"))
    except Exception:
        pass
    return "Continuous"


def _is_dashed_linetype(linetype: str) -> bool:
    upper = linetype.upper()
    return any(h in upper for h in _DASHED_LINETYPE_HINTS)


@dataclass
class LineRecord:
    handle: str
    layer: str
    start: Point2D
    end: Point2D
    length: float
    bbox: BBox
    source_type: str  # "LINE" or "POLYLINE_EDGE"
    parent_handle: str
    linetype: str = "Continuous"
    is_dashed: bool = False


@dataclass
class CircleRecord:
    handle: str
    layer: str
    center: Point2D
    radius: float
    bbox: BBox


@dataclass
class ArcRecord:
    handle: str
    layer: str
    center: Point2D
    radius: float
    start_angle: float
    end_angle: float
    segments: list[tuple[Point2D, Point2D]]
    bbox: BBox


@dataclass
class PolylineRecord:
    handle: str
    layer: str
    vertices: list[Point2D]
    segments: list[tuple[Point2D, Point2D]]
    closed: bool
    has_bulge: bool
    bbox: BBox | None
    is_dashed: bool = False


@dataclass
class InsertRecord:
    handle: str
    block_name: str
    layer: str
    insert: Point2D
    rotation_deg: float
    xscale: float
    yscale: float
    bbox: BBox
    has_text: bool = False


@dataclass
class FurnitureObject:
    """Grouped geometry for a single furniture piece (an INSERT block or standalone entity)."""

    handle: str
    label: str
    layer: str
    bbox: BBox
    segments: list[tuple[Point2D, Point2D]]
    vertices: list[Point2D]
    is_block: bool


@dataclass
class SceneIndex:
    """Normalized 2D geometry extracted from a DXF modelspace (including expanded INSERT blocks)."""

    entities: list[DXFGraphic]
    entity_bboxes: dict[str, BBox]
    lines: list[LineRecord]  # standalone LINE entities only (non-zero)
    all_segments: list[LineRecord]  # standalone LINE + polyline + curve edges
    block_segments: list[LineRecord]  # segments expanded from INSERT blocks
    circles: list[CircleRecord]  # standalone CIRCLEs
    block_circles: list[CircleRecord]  # CIRCLEs expanded from INSERT blocks
    arcs: list[ArcRecord]  # standalone ARCs
    block_arcs: list[ArcRecord]  # ARCs expanded from INSERT blocks
    polylines: list[PolylineRecord]
    texts: list[TextGeometry]
    inserts: list[InsertRecord]
    furniture_objects: list[FurnitureObject]
    proxy_entities: list[tuple[str, str, BBox | None]]
    xref_blocks: list[tuple[str, str, str, BBox | None]]  # (insert_handle, block_name, xref_path, bbox)
    full_bbox: BBox | None
    core_bbox: BBox | None
    scale: ScaleProfile | None
    seg_grid: SpatialGrid[LineRecord]
    all_geom_seg_grid: SpatialGrid[LineRecord]
    circle_grid: SpatialGrid[CircleRecord]
    arc_grid: SpatialGrid[ArcRecord]
    furn_grid: SpatialGrid[FurnitureObject]
    doc: Drawing | None = None
    dimensions: list[DXFGraphic] = field(default_factory=list)
    hatch_loops: list[tuple[str, list[Point2D]]] = field(default_factory=list)
    leader_segments: list[tuple[str, Point2D, Point2D]] = field(default_factory=list)
    wipeout_polys: list[list[Point2D]] = field(default_factory=list)
    xlines_rays: list[tuple[str, str, str, Point2D]] = field(default_factory=list)
    viewport_layout_scope: str | None = "__ALL__"  # "__ALL__", None (skip), or exact layout name
    block_texts: list[TextGeometry] = field(default_factory=list)  # display-only INSERT texts/ATTRIBs


def _compute_robust_core_bbox(entity_bboxes: dict[str, BBox]) -> tuple[BBox | None, BBox | None]:
    """Compute both full bbox and outlier-resistant core bbox."""
    boxes = list(entity_bboxes.values())
    if not boxes:
        return None, None

    full: BBox | None = None
    for b in boxes:
        full = bbox_union(full, b)

    if len(boxes) < 6:
        return full, full

    centers = [bbox_center(b) for b in boxes]
    xs = sorted(c[0] for c in centers)
    ys = sorted(c[1] for c in centers)
    n = len(centers)
    med_x = xs[n // 2]
    med_y = ys[n // 2]

    dists = sorted(math.hypot(c[0] - med_x, c[1] - med_y) for c in centers)
    q75 = dists[int(0.75 * (n - 1))]
    q25 = dists[int(0.25 * (n - 1))]
    iqr = max(q75 - q25, 1e-6)
    # Keep entities inside generous robust envelope so normal drawings keep 100% of entities
    cutoff = max(q75 + 4.5 * iqr, dists[int(0.85 * (n - 1))] * 1.5, 1.0)

    core: BBox | None = None
    kept = 0
    for b, c in zip(boxes, centers, strict=True):
        if math.hypot(c[0] - med_x, c[1] - med_y) <= cutoff:
            core = bbox_union(core, b)
            kept += 1

    if kept < max(3, int(n * 0.5)) or core is None:
        return full, full
    return full, core


def compute_scale_profile(doc: Drawing, core_bbox: BBox | None, config: CheckConfig) -> ScaleProfile | None:
    """Derive scale-adaptive geometric tolerances from drawing extents and $INSUNITS."""
    if core_bbox is None:
        return None
    width = max(0.0, core_bbox[2] - core_bbox[0])
    height = max(0.0, core_bbox[3] - core_bbox[1])
    diag = max(math.hypot(width, height), 1e-6)
    insunits = int(doc.header.get("$INSUNITS", 0))
    unit_name = INSUNITS_NAMES.get(insunits, f"code_{insunits}")

    zero_tol = config.zero_tol if config.zero_tol is not None else max(1e-9, diag * 1e-6)
    snap_tol = config.snap_tol if config.snap_tol is not None else max(1e-7, diag * 2e-4)
    gap_tol = config.gap_tol if config.gap_tol is not None else max(1e-6, diag * 5e-3)
    overshoot_tol = config.overshoot_tol if config.overshoot_tol is not None else max(2e-6, diag * 8e-3)
    spur_tol = config.spur_tol if config.spur_tol is not None else max(2e-6, diag * 6e-3)
    collinear_dist_tol = max(snap_tol, diag * 1.5e-4)

    return ScaleProfile(
        bbox=core_bbox,
        width=width,
        height=height,
        diagonal=diag,
        insunits=insunits,
        unit_name=unit_name,
        zero_tol=zero_tol,
        snap_tol=snap_tol,
        gap_tol=gap_tol,
        overshoot_tol=overshoot_tol,
        spur_tol=spur_tol,
        collinear_angle_deg=config.collinear_angle_deg,
        collinear_dist_tol=collinear_dist_tol,
    )


def _circle_sample_segments(center: Point2D, radius: float, steps: int = 24) -> list[tuple[Point2D, Point2D]]:
    return sample_arc_segments(center, radius, 0.0, 360.0, steps_per_circle=steps)


def build_scene_index(
    doc: Drawing,
    config: CheckConfig,
    *,
    entities: list[DXFGraphic] | None = None,
    precomputed_bboxes: dict[str, BBox] | None = None,
    viewport_layout_scope: str | None = "__ALL__",
) -> SceneIndex:
    """Extract normalized primitives and spatial grids from modelspace (or a sheet subset)."""
    raw_entities = list(doc.modelspace()) if entities is None else list(entities)
    if config.include_hidden_layers:
        visible_entities = raw_entities
    else:
        visible_entities = [
            ent for ent in raw_entities if not is_layer_hidden(doc, str(ent.dxf.get("layer", "0")))
        ]
    entities = visible_entities
    entity_bboxes: dict[str, BBox] = {}
    for ent in entities:
        h = ent.dxf.handle
        b = precomputed_bboxes.get(h) if precomputed_bboxes is not None else None
        if b is None:
            b = entity_bbox(ent)
        if b is not None:
            entity_bboxes[h] = b

    full_bbox, core_bbox = _compute_robust_core_bbox(entity_bboxes)
    scale = compute_scale_profile(doc, core_bbox, config)
    zero_tol = scale.zero_tol if scale else 1e-4

    lines: list[LineRecord] = []
    all_segments: list[LineRecord] = []
    block_segments: list[LineRecord] = []
    circles: list[CircleRecord] = []
    block_circles: list[CircleRecord] = []
    arcs: list[ArcRecord] = []
    block_arcs: list[ArcRecord] = []
    polylines: list[PolylineRecord] = []
    texts: list[TextGeometry] = []
    block_texts: list[TextGeometry] = []
    inserts: list[InsertRecord] = []
    furniture_objects: list[FurnitureObject] = []
    proxy_entities: list[tuple[str, str, BBox | None]] = []
    xref_blocks: list[tuple[str, str, str, BBox | None]] = []
    dimensions: list[DXFGraphic] = []
    hatch_loops: list[tuple[str, list[Point2D]]] = []
    leader_segments: list[tuple[str, Point2D, Point2D]] = []
    wipeout_polys: list[list[Point2D]] = []
    xlines_rays: list[tuple[str, str, str, Point2D]] = []

    xref_lookup: dict[str, str] = {}
    for blk in doc.blocks:
        try:
            if blk.block.is_xref:
                xref_lookup[blk.name] = str(blk.block.dxf.get("xref_path", ""))
        except Exception:
            continue

    for ent in entities:
        dxftype = ent.dxftype()
        handle = ent.dxf.handle
        layer = ent.dxf.get("layer", "0")

        if dxftype == "LINE":
            s = (float(ent.dxf.start.x), float(ent.dxf.start.y))
            e = (float(ent.dxf.end.x), float(ent.dxf.end.y))
            length = seg_length(s, e)
            if length > zero_tol:
                box = bbox_from_points((s, e))
                assert box is not None
                lt = _resolve_linetype(doc, ent, layer)
                rec = LineRecord(handle, layer, s, e, length, box, "LINE", handle, lt, _is_dashed_linetype(lt))
                lines.append(rec)
                all_segments.append(rec)

        elif dxftype in ("LWPOLYLINE", "POLYLINE"):
            verts = polyline_vertices_2d(ent)
            segs = polyline_segments_2d(ent)
            closed = bool(ent.closed) if dxftype == "LWPOLYLINE" else bool(ent.is_closed)
            has_bulge = False
            if dxftype == "LWPOLYLINE":
                has_bulge = any(abs(p[2]) > 1e-9 for p in ent.get_points("xyb"))
            pbox = entity_bboxes.get(handle)
            lt = _resolve_linetype(doc, ent, layer)
            dashed = _is_dashed_linetype(lt)
            polylines.append(PolylineRecord(handle, layer, verts, segs, closed, has_bulge, pbox, dashed))
            valid_segs: list[tuple[Point2D, Point2D]] = []
            for idx, (s, e) in enumerate(segs):
                length = seg_length(s, e)
                if length > zero_tol:
                    box = bbox_from_points((s, e))
                    assert box is not None
                    all_segments.append(
                        LineRecord(f"{handle}#{idx}", layer, s, e, length, box, "POLYLINE_EDGE", handle, lt, dashed)
                    )
                    valid_segs.append((s, e))
            if config.is_furniture_layer(layer) and pbox is not None and valid_segs:
                fverts = [p for seg in valid_segs for p in seg]
                furniture_objects.append(
                    FurnitureObject(handle, f"{dxftype}:{handle}", layer, pbox, valid_segs, fverts, is_block=False)
                )

        elif dxftype == "CIRCLE":
            c = (float(ent.dxf.center.x), float(ent.dxf.center.y))
            r = float(ent.dxf.radius)
            if r > zero_tol:
                box = (c[0] - r, c[1] - r, c[0] + r, c[1] + r)
                circles.append(CircleRecord(handle, layer, c, r, box))
                if config.is_furniture_layer(layer):
                    csegs = _circle_sample_segments(c, r)
                    cverts = [s for s, _ in csegs]
                    furniture_objects.append(
                        FurnitureObject(handle, f"CIRCLE:{handle}", layer, box, csegs, cverts, is_block=False)
                    )

        elif dxftype == "ARC":
            c = (float(ent.dxf.center.x), float(ent.dxf.center.y))
            r = float(ent.dxf.radius)
            if r > zero_tol:
                sa = float(ent.dxf.start_angle)
                ea = float(ent.dxf.end_angle)
                segs = sample_arc_segments(c, r, sa, ea)
                box = entity_bboxes.get(handle) or (c[0] - r, c[1] - r, c[0] + r, c[1] + r)
                arcs.append(ArcRecord(handle, layer, c, r, sa, ea, segs, box))

        elif dxftype in ("ELLIPSE", "SPLINE"):
            segs = sample_ellipse_segments(ent) if dxftype == "ELLIPSE" else sample_spline_segments(ent)
            valid_segs = []
            for idx, (s, e) in enumerate(segs):
                length = seg_length(s, e)
                if length > zero_tol:
                    box = bbox_from_points((s, e))
                    assert box is not None
                    all_segments.append(
                        LineRecord(f"{handle}#c{idx}", layer, s, e, length, box, "CURVE_EDGE", handle)
                    )
                    valid_segs.append((s, e))
            cbox = entity_bboxes.get(handle)
            if config.is_furniture_layer(layer) and cbox is not None and valid_segs:
                fverts = [p for seg in valid_segs for p in seg]
                furniture_objects.append(
                    FurnitureObject(handle, f"{dxftype}:{handle}", layer, cbox, valid_segs, fverts, is_block=False)
                )

        elif dxftype in ("TEXT", "MTEXT"):
            tg = extract_text_geometry(ent, doc=doc)
            if tg is not None:
                texts.append(tg)

        elif dxftype == "HATCH":
            for loop in extract_hatch_loops(ent):
                hatch_loops.append((layer, loop))

        elif dxftype in ("LEADER", "MULTILEADER"):
            for s, e in extract_leader_segments(ent):
                leader_segments.append((layer, s, e))

        elif dxftype == "WIPEOUT":
            poly = extract_wipeout_polygon(ent)
            if poly is not None:
                wipeout_polys.append(poly)

        elif dxftype == "MLINE":
            lt = _resolve_linetype(doc, ent, layer)
            dashed = _is_dashed_linetype(lt)
            for idx, (s, e) in enumerate(extract_mline_segments(ent)):
                length = seg_length(s, e)
                if length > zero_tol:
                    box = bbox_from_points((s, e))
                    assert box is not None
                    all_segments.append(
                        LineRecord(f"{handle}#ml{idx}", layer, s, e, length, box, "MLINE_EDGE", handle, lt, dashed)
                    )

        elif dxftype in ("XLINE", "RAY"):
            st_pt = ent.dxf.get("start", None)
            loc = (float(st_pt.x), float(st_pt.y)) if st_pt is not None else (0.0, 0.0)
            xlines_rays.append((handle, dxftype, layer, loc))

        elif dxftype == "ACAD_PROXY_ENTITY":
            proxy_entities.append((handle, layer, entity_bboxes.get(handle)))

        elif dxftype == "DIMENSION":
            dimensions.append(ent)
            for d_idx, (sub, eff_layer) in enumerate(iter_expanded_dimension(ent)):
                if not config.include_hidden_layers and is_layer_hidden(doc, eff_layer):
                    continue
                st = sub.dxftype()
                if st == "LINE":
                    s = (float(sub.dxf.start.x), float(sub.dxf.start.y))
                    e = (float(sub.dxf.end.x), float(sub.dxf.end.y))
                    length = seg_length(s, e)
                    if length > zero_tol:
                        box = bbox_from_points((s, e))
                        assert box is not None
                        block_segments.append(
                            LineRecord(f"{handle}#dl{d_idx}", eff_layer, s, e, length, box, "DIM_LINE", handle)
                        )
                elif st == "ARC":
                    c = (float(sub.dxf.center.x), float(sub.dxf.center.y))
                    r = abs(float(sub.dxf.radius))
                    if r > zero_tol:
                        sa = float(sub.dxf.start_angle)
                        ea = float(sub.dxf.end_angle)
                        asegs = sample_arc_segments(c, r, sa, ea)
                        box = bbox_from_points(p for seg in asegs for p in seg) or (
                            c[0] - r,
                            c[1] - r,
                            c[0] + r,
                            c[1] + r,
                        )
                        block_arcs.append(
                            ArcRecord(f"{handle}#da{d_idx}", eff_layer, c, r, sa, ea, asegs, box)
                        )
                elif st in ("TEXT", "MTEXT"):
                    tg = extract_text_geometry(sub, doc=doc)
                    if tg is not None:
                        texts.append(
                            TextGeometry(
                                handle=f"{handle}#dt{d_idx}",
                                dxftype=tg.dxftype,
                                layer=eff_layer,
                                content=tg.content,
                                anchor=tg.anchor,
                                height=tg.height,
                                rotation_deg=tg.rotation_deg,
                                bbox=tg.bbox,
                                quad=tg.quad,
                                parent_dim_handle=handle,
                                has_bg_mask=tg.has_bg_mask,
                            )
                        )

        elif dxftype == "INSERT":
            block_name = str(ent.dxf.get("name", ""))
            if block_name in xref_lookup:
                xref_blocks.append((handle, block_name, xref_lookup[block_name], entity_bboxes.get(handle)))
            ins_pt = (float(ent.dxf.insert.x), float(ent.dxf.insert.y))
            rot = float(ent.dxf.get("rotation", 0.0)) % 360.0
            xscale = float(ent.dxf.get("xscale", 1.0))
            yscale = float(ent.dxf.get("yscale", 1.0))

            expanded = iter_expanded_insert(ent)
            blk_segs_raw: list[tuple[Point2D, Point2D]] = []
            blk_bbox: BBox | None = None
            blk_layers: set[str] = {layer}
            blk_has_text = bool(getattr(ent, "attribs", None))
            for att_idx, att in enumerate(getattr(ent, "attribs", [])):
                att_layer = str(att.dxf.get("layer", layer))
                if not config.include_hidden_layers and is_layer_hidden(doc, att_layer):
                    continue
                atg = extract_text_geometry(att, doc=doc)
                if atg is not None:
                    block_texts.append(
                        TextGeometry(
                            handle=f"{handle}#ba{att_idx}",
                            dxftype=atg.dxftype,
                            layer=att_layer if att_layer != "0" else layer,
                            content=atg.content,
                            anchor=atg.anchor,
                            height=atg.height,
                            rotation_deg=atg.rotation_deg,
                            bbox=atg.bbox,
                            quad=atg.quad,
                            has_bg_mask=atg.has_bg_mask,
                        )
                    )

            for sub_idx, (sub, eff_layer) in enumerate(expanded):
                if not config.include_hidden_layers and is_layer_hidden(doc, eff_layer):
                    continue
                st = sub.dxftype()
                blk_layers.add(eff_layer)

                if st in ("TEXT", "MTEXT"):
                    blk_has_text = True
                    btg = extract_text_geometry(sub, doc=doc)
                    if btg is not None:
                        block_texts.append(
                            TextGeometry(
                                handle=f"{handle}#bt{sub_idx}",
                                dxftype=btg.dxftype,
                                layer=eff_layer,
                                content=btg.content,
                                anchor=btg.anchor,
                                height=btg.height,
                                rotation_deg=btg.rotation_deg,
                                bbox=btg.bbox,
                                quad=btg.quad,
                                has_bg_mask=btg.has_bg_mask,
                            )
                        )
                elif st == "WIPEOUT":
                    wp = extract_wipeout_polygon(sub)
                    if wp is not None:
                        wipeout_polys.append(wp)
                elif st == "LINE":
                    s = (float(sub.dxf.start.x), float(sub.dxf.start.y))
                    e = (float(sub.dxf.end.x), float(sub.dxf.end.y))
                    length = seg_length(s, e)
                    if length > zero_tol:
                        box = bbox_from_points((s, e))
                        assert box is not None
                        block_segments.append(
                            LineRecord(f"{handle}#b{sub_idx}", eff_layer, s, e, length, box, "BLOCK_LINE", handle)
                        )
                        blk_segs_raw.append((s, e))
                        blk_bbox = bbox_union(blk_bbox, box)

                elif st in ("LWPOLYLINE", "POLYLINE"):
                    for p_idx, (s, e) in enumerate(polyline_segments_2d(sub)):
                        length = seg_length(s, e)
                        if length > zero_tol:
                            box = bbox_from_points((s, e))
                            assert box is not None
                            block_segments.append(
                                LineRecord(
                                    f"{handle}#bp{sub_idx}_{p_idx}",
                                    eff_layer,
                                    s,
                                    e,
                                    length,
                                    box,
                                    "BLOCK_POLYLINE",
                                    handle,
                                )
                            )
                            blk_segs_raw.append((s, e))
                            blk_bbox = bbox_union(blk_bbox, box)

                elif st == "CIRCLE":
                    c = (float(sub.dxf.center.x), float(sub.dxf.center.y))
                    r = abs(float(sub.dxf.radius))
                    if r > zero_tol:
                        box = (c[0] - r, c[1] - r, c[0] + r, c[1] + r)
                        block_circles.append(CircleRecord(f"{handle}#bc{sub_idx}", eff_layer, c, r, box))
                        blk_segs_raw.extend(_circle_sample_segments(c, r, steps=20))
                        blk_bbox = bbox_union(blk_bbox, box)

                elif st == "ARC":
                    c = (float(sub.dxf.center.x), float(sub.dxf.center.y))
                    r = abs(float(sub.dxf.radius))
                    if r > zero_tol:
                        sa = float(sub.dxf.start_angle)
                        ea = float(sub.dxf.end_angle)
                        asegs = sample_arc_segments(c, r, sa, ea)
                        box = bbox_from_points(p for seg in asegs for p in seg) or (
                            c[0] - r,
                            c[1] - r,
                            c[0] + r,
                            c[1] + r,
                        )
                        block_arcs.append(
                            ArcRecord(f"{handle}#ba{sub_idx}", eff_layer, c, r, sa, ea, asegs, box)
                        )
                        blk_segs_raw.extend(asegs)
                        blk_bbox = bbox_union(blk_bbox, box)

                elif st in ("ELLIPSE", "SPLINE"):
                    csegs = sample_ellipse_segments(sub) if st == "ELLIPSE" else sample_spline_segments(sub)
                    for c_idx, (s, e) in enumerate(csegs):
                        length = seg_length(s, e)
                        if length > zero_tol:
                            box = bbox_from_points((s, e))
                            assert box is not None
                            block_segments.append(
                                LineRecord(
                                    f"{handle}#be{sub_idx}_{c_idx}",
                                    eff_layer,
                                    s,
                                    e,
                                    length,
                                    box,
                                    "BLOCK_CURVE",
                                    handle,
                                )
                            )
                            blk_segs_raw.append((s, e))
                            blk_bbox = bbox_union(blk_bbox, box)

            final_box = blk_bbox or entity_bboxes.get(handle) or (ins_pt[0], ins_pt[1], ins_pt[0], ins_pt[1])
            inserts.append(InsertRecord(handle, block_name, layer, ins_pt, rot, xscale, yscale, final_box, blk_has_text))

            # Register as a furniture object if placed on a furniture/fixture layer (and not a door block)
            is_furn = any(config.is_furniture_layer(ly) for ly in blk_layers) and not config.is_door_layer(layer)
            if is_furn and blk_segs_raw:
                fverts = [p for seg in blk_segs_raw for p in seg]
                furniture_objects.append(
                    FurnitureObject(
                        handle=handle,
                        label=block_name or f"BLOCK:{handle}",
                        layer=layer,
                        bbox=final_box,
                        segments=blk_segs_raw,
                        vertices=fverts,
                        is_block=True,
                    )
                )

    diag = scale.diagonal if scale is not None else 1000.0
    cell_size = choose_cell_size([s.bbox for s in all_segments] + [s.bbox for s in block_segments], diag)

    seg_grid: SpatialGrid[LineRecord] = SpatialGrid(cell_size)
    all_geom_seg_grid: SpatialGrid[LineRecord] = SpatialGrid(cell_size)
    for rec in all_segments:
        seg_grid.insert(rec.bbox, rec)
        all_geom_seg_grid.insert(rec.bbox, rec)
    for rec in block_segments:
        all_geom_seg_grid.insert(rec.bbox, rec)

    circle_grid: SpatialGrid[CircleRecord] = SpatialGrid(cell_size)
    for c in (*circles, *block_circles):
        circle_grid.insert(c.bbox, c)

    arc_grid: SpatialGrid[ArcRecord] = SpatialGrid(cell_size)
    for a in (*arcs, *block_arcs):
        arc_grid.insert(a.bbox, a)

    furn_grid: SpatialGrid[FurnitureObject] = SpatialGrid(max(cell_size, diag / 16.0))
    for fobj in furniture_objects:
        furn_grid.insert(fobj.bbox, fobj)

    return SceneIndex(
        entities=entities,
        entity_bboxes=entity_bboxes,
        lines=lines,
        all_segments=all_segments,
        block_segments=block_segments,
        circles=circles,
        block_circles=block_circles,
        arcs=arcs,
        block_arcs=block_arcs,
        polylines=polylines,
        texts=texts,
        inserts=inserts,
        furniture_objects=furniture_objects,
        proxy_entities=proxy_entities,
        xref_blocks=xref_blocks,
        full_bbox=full_bbox,
        core_bbox=core_bbox,
        scale=scale,
        seg_grid=seg_grid,
        all_geom_seg_grid=all_geom_seg_grid,
        circle_grid=circle_grid,
        arc_grid=arc_grid,
        furn_grid=furn_grid,
        doc=doc,
        dimensions=dimensions,
        hatch_loops=hatch_loops,
        leader_segments=leader_segments,
        wipeout_polys=wipeout_polys,
        xlines_rays=xlines_rays,
        viewport_layout_scope=viewport_layout_scope,
        block_texts=block_texts,
    )


def _new_issue(
    rule: str,
    slug: str,
    severity: Severity,
    message: str,
    location: Point2D,
    *,
    bbox: BBox | None = None,
    handles: list[str] | None = None,
    layer: str = "0",
    autofixable: bool = False,
    details: dict[str, Any] | None = None,
) -> Issue:
    return Issue(
        id=0,
        rule=rule,
        slug=slug,
        severity=severity,
        message=message,
        location=location,
        bbox=bbox,
        handles=handles or [],
        layer=layer,
        autofixable=autofixable,
        details=details or {},
    )


def check_zero_length_entities(scene: SceneIndex, config: CheckConfig) -> list[Issue]:
    """DXF001: Detect zero-length LINEs, zero-radius CIRCLE/ARCs, and degenerate polylines."""
    if not config.is_rule_enabled("DXF001") or scene.scale is None:
        return []
    tol = scene.scale.zero_tol
    issues: list[Issue] = []

    for ent in scene.entities:
        dxftype = ent.dxftype()
        handle = ent.dxf.handle
        layer = ent.dxf.get("layer", "0")

        if dxftype == "LINE":
            s = (float(ent.dxf.start.x), float(ent.dxf.start.y))
            e = (float(ent.dxf.end.x), float(ent.dxf.end.y))
            length = seg_length(s, e)
            if length <= tol:
                issues.append(
                    _new_issue(
                        "DXF001",
                        "zero-length-entity",
                        Severity.ERROR,
                        f"Zero-length LINE (length={length:.5g}) on layer '{layer}'",
                        s,
                        bbox=bbox_expand((s[0], s[1], s[0], s[1]), scene.scale.gap_tol),
                        handles=[handle],
                        layer=layer,
                        autofixable=True,
                        details={"dxftype": "LINE", "length": round(length, 6)},
                    )
                )

        elif dxftype in ("CIRCLE", "ARC"):
            r = float(ent.dxf.radius)
            c = (float(ent.dxf.center.x), float(ent.dxf.center.y))
            if r <= tol:
                issues.append(
                    _new_issue(
                        "DXF001",
                        "zero-length-entity",
                        Severity.ERROR,
                        f"Degenerate {dxftype} with radius={r:.5g} on layer '{layer}'",
                        c,
                        bbox=bbox_expand((c[0], c[1], c[0], c[1]), scene.scale.gap_tol),
                        handles=[handle],
                        layer=layer,
                        autofixable=True,
                        details={"dxftype": dxftype, "radius": round(r, 6)},
                    )
                )

        elif dxftype in ("LWPOLYLINE", "POLYLINE"):
            verts = polyline_vertices_2d(ent)
            segs = polyline_segments_2d(ent)
            total_len = sum(seg_length(a, b) for a, b in segs)
            if len(verts) < 2 or total_len <= tol:
                loc = verts[0] if verts else (0.0, 0.0)
                issues.append(
                    _new_issue(
                        "DXF001",
                        "zero-length-entity",
                        Severity.ERROR,
                        f"Degenerate {dxftype} (vertices={len(verts)}, length={total_len:.5g}) on layer '{layer}'",
                        loc,
                        bbox=bbox_expand((loc[0], loc[1], loc[0], loc[1]), scene.scale.gap_tol),
                        handles=[handle],
                        layer=layer,
                        autofixable=True,
                        details={"dxftype": dxftype, "vertices": len(verts), "length": round(total_len, 6)},
                    )
                )
            else:
                # Check consecutive duplicate vertices inside a valid polyline
                dup_count = sum(1 for i in range(len(verts) - 1) if dist(verts[i], verts[i + 1]) <= tol)
                if dup_count > 0:
                    first_dup = next(
                        verts[i] for i in range(len(verts) - 1) if dist(verts[i], verts[i + 1]) <= tol
                    )
                    issues.append(
                        _new_issue(
                            "DXF001",
                            "zero-length-entity",
                            Severity.WARNING,
                            f"{dxftype} has {dup_count} consecutive duplicate vertex/vertices on layer '{layer}'",
                            first_dup,
                            bbox=scene.entity_bboxes.get(handle),
                            handles=[handle],
                            layer=layer,
                            autofixable=True,
                            details={"dxftype": dxftype, "duplicate_vertices": dup_count},
                        )
                    )

    return issues


def check_duplicate_entities(scene: SceneIndex, config: CheckConfig) -> list[Issue]:
    """DXF002: Detect exact or near-exact duplicate LINE, CIRCLE, ARC, TEXT, and INSERT entities."""
    if not config.is_rule_enabled("DXF002") or scene.scale is None:
        return []
    tol = scene.scale.snap_tol
    cell = max(tol * 20.0, scene.scale.diagonal / 32.0)
    issues: list[Issue] = []

    # 1. Duplicate LINEs (indexed by midpoint spatial grid -> O(N))
    seen_lines_grid: SpatialGrid[LineRecord] = SpatialGrid(cell)
    for rec in scene.lines:
        mid = midpoint(rec.start, rec.end)
        matched: LineRecord | None = None
        for prev in seen_lines_grid.query_point(mid, tol * 2.0):
            if not config.check_cross_layer_duplicates and prev.layer != rec.layer:
                continue
            same_dir = dist(rec.start, prev.start) <= tol and dist(rec.end, prev.end) <= tol
            rev_dir = dist(rec.start, prev.end) <= tol and dist(rec.end, prev.start) <= tol
            if same_dir or rev_dir:
                matched = prev
                break
        if matched is not None:
            same_layer = matched.layer == rec.layer
            issues.append(
                _new_issue(
                    "DXF002",
                    "duplicate-entity",
                    Severity.ERROR if same_layer else Severity.WARNING,
                    (
                        f"Duplicate LINE on layer '{rec.layer}' (matches {matched.handle})"
                        if same_layer
                        else f"Cross-layer duplicate LINE on '{rec.layer}' (matches {matched.handle} on '{matched.layer}')"
                    ),
                    mid,
                    bbox=rec.bbox,
                    handles=[matched.handle, rec.handle],
                    layer=rec.layer,
                    autofixable=same_layer,
                    details={
                        "dxftype": "LINE",
                        "same_layer": same_layer,
                        "matched_layer": matched.layer,
                        "duplicate_handle": rec.handle,
                    },
                )
            )
        else:
            seen_lines_grid.insert((mid[0], mid[1], mid[0], mid[1]), rec)

    # 2. Duplicate CIRCLEs
    seen_circles_grid: SpatialGrid[CircleRecord] = SpatialGrid(cell)
    for c in scene.circles:
        matched_c: CircleRecord | None = None
        for prev in seen_circles_grid.query_point(c.center, tol * 2.0):
            if not config.check_cross_layer_duplicates and prev.layer != c.layer:
                continue
            if dist(c.center, prev.center) <= tol and abs(c.radius - prev.radius) <= tol:
                matched_c = prev
                break
        if matched_c is not None:
            same_layer = matched_c.layer == c.layer
            issues.append(
                _new_issue(
                    "DXF002",
                    "duplicate-entity",
                    Severity.ERROR if same_layer else Severity.WARNING,
                    f"Duplicate CIRCLE (r={c.radius:.2f}) on layer '{c.layer}' (matches {matched_c.handle})",
                    c.center,
                    bbox=c.bbox,
                    handles=[matched_c.handle, c.handle],
                    layer=c.layer,
                    autofixable=same_layer,
                    details={
                        "dxftype": "CIRCLE",
                        "same_layer": same_layer,
                        "matched_layer": matched_c.layer,
                        "radius": round(c.radius, 4),
                        "duplicate_handle": c.handle,
                    },
                )
            )
        else:
            seen_circles_grid.insert((c.center[0], c.center[1], c.center[0], c.center[1]), c)

    # 3. Duplicate ARCs
    seen_arcs_grid: SpatialGrid[ArcRecord] = SpatialGrid(cell)
    for a in scene.arcs:
        matched_a: ArcRecord | None = None
        for prev in seen_arcs_grid.query_point(a.center, tol * 2.0):
            if not config.check_cross_layer_duplicates and prev.layer != a.layer:
                continue
            sa_diff = abs((a.start_angle - prev.start_angle + 180.0) % 360.0 - 180.0)
            ea_diff = abs((a.end_angle - prev.end_angle + 180.0) % 360.0 - 180.0)
            if (
                dist(a.center, prev.center) <= tol
                and abs(a.radius - prev.radius) <= tol
                and sa_diff <= 0.5
                and ea_diff <= 0.5
            ):
                matched_a = prev
                break
        if matched_a is not None:
            same_layer = matched_a.layer == a.layer
            issues.append(
                _new_issue(
                    "DXF002",
                    "duplicate-entity",
                    Severity.ERROR if same_layer else Severity.WARNING,
                    f"Duplicate ARC (r={a.radius:.2f}) on layer '{a.layer}' (matches {matched_a.handle})",
                    a.center,
                    bbox=a.bbox,
                    handles=[matched_a.handle, a.handle],
                    layer=a.layer,
                    autofixable=same_layer,
                    details={
                        "dxftype": "ARC",
                        "same_layer": same_layer,
                        "matched_layer": matched_a.layer,
                        "radius": round(a.radius, 4),
                        "duplicate_handle": a.handle,
                    },
                )
            )
        else:
            seen_arcs_grid.insert((a.center[0], a.center[1], a.center[0], a.center[1]), a)

    # 4. Duplicate TEXT / MTEXT (skip virtual texts inside DIMENSION blocks)
    seen_texts_grid: SpatialGrid[TextGeometry] = SpatialGrid(cell)
    for t in scene.texts:
        if t.parent_dim_handle is not None:
            continue
        matched_t: TextGeometry | None = None
        search_r = max(tol * 2.0, t.height * 0.15)
        for prev in seen_texts_grid.query_point(t.anchor, search_r):
            if not config.check_cross_layer_duplicates and prev.layer != t.layer:
                continue
            if prev.content == t.content and dist(prev.anchor, t.anchor) <= max(tol, t.height * 0.1):
                matched_t = prev
                break
        if matched_t is not None:
            same_layer = matched_t.layer == t.layer
            issues.append(
                _new_issue(
                    "DXF002",
                    "duplicate-entity",
                    Severity.ERROR if same_layer else Severity.WARNING,
                    f"Duplicate text '{t.content[:24]}' on layer '{t.layer}' (matches {matched_t.handle})",
                    bbox_center(t.bbox),
                    bbox=t.bbox,
                    handles=[matched_t.handle, t.handle],
                    layer=t.layer,
                    autofixable=same_layer,
                    details={
                        "dxftype": t.dxftype,
                        "same_layer": same_layer,
                        "matched_layer": matched_t.layer,
                        "text": t.content[:24],
                        "duplicate_handle": t.handle,
                    },
                )
            )
        else:
            seen_texts_grid.insert((t.anchor[0], t.anchor[1], t.anchor[0], t.anchor[1]), t)

    # 5. Duplicate INSERT block references
    seen_inserts_grid: SpatialGrid[InsertRecord] = SpatialGrid(cell)
    for ins in scene.inserts:
        matched_ins: InsertRecord | None = None
        for prev in seen_inserts_grid.query_point(ins.insert, tol * 2.0):
            if not config.check_cross_layer_duplicates and prev.layer != ins.layer:
                continue
            rot_diff = abs((ins.rotation_deg - prev.rotation_deg + 180.0) % 360.0 - 180.0)
            if (
                ins.block_name == prev.block_name
                and dist(ins.insert, prev.insert) <= tol
                and rot_diff <= 1.0
                and abs(ins.xscale - prev.xscale) <= 0.02
                and abs(ins.yscale - prev.yscale) <= 0.02
            ):
                matched_ins = prev
                break
        if matched_ins is not None:
            same_layer = matched_ins.layer == ins.layer
            issues.append(
                _new_issue(
                    "DXF002",
                    "duplicate-entity",
                    Severity.ERROR if same_layer else Severity.WARNING,
                    f"Duplicate block INSERT '{ins.block_name}' on layer '{ins.layer}' (matches {matched_ins.handle})",
                    bbox_center(ins.bbox),
                    bbox=ins.bbox,
                    handles=[matched_ins.handle, ins.handle],
                    layer=ins.layer,
                    autofixable=same_layer,
                    details={
                        "dxftype": "INSERT",
                        "block_name": ins.block_name,
                        "same_layer": same_layer,
                        "matched_layer": matched_ins.layer,
                        "duplicate_handle": ins.handle,
                    },
                )
            )
        else:
            seen_inserts_grid.insert((ins.insert[0], ins.insert[1], ins.insert[0], ins.insert[1]), ins)

    # 6. Duplicate LWPOLYLINE / POLYLINE contours (same/reversed/cyclic vertices within tol)
    def _polylines_match(va: list[Point2D], vb: list[Point2D], closed: bool) -> bool:
        n = len(va)
        if n != len(vb) or n < 2:
            return False
        if not closed:
            fwd = all(dist(va[k], vb[k]) <= tol for k in range(n))
            rev = all(dist(va[k], vb[n - 1 - k]) <= tol for k in range(n))
            return fwd or rev
        # For closed loops, align starting vertex to match vb[0]
        anchor = va[0]
        for start_k in range(n):
            if dist(anchor, vb[start_k]) <= tol:
                if all(dist(va[k], vb[(start_k + k) % n]) <= tol for k in range(n)):
                    return True
                if all(dist(va[k], vb[(start_k - k) % n]) <= tol for k in range(n)):
                    return True
        return False

    seen_polys_grid: SpatialGrid[PolylineRecord] = SpatialGrid(cell)
    for pl in scene.polylines:
        if pl.bbox is None or len(pl.vertices) < 2:
            continue
        ctr = bbox_center(pl.bbox)
        matched_pl: PolylineRecord | None = None
        for prev in seen_polys_grid.query_point(ctr, tol * 2.5):
            if not config.check_cross_layer_duplicates and prev.layer != pl.layer:
                continue
            if prev.closed != pl.closed or len(prev.vertices) != len(pl.vertices):
                continue
            if _polylines_match(pl.vertices, prev.vertices, pl.closed):
                matched_pl = prev
                break
        if matched_pl is not None:
            same_layer = matched_pl.layer == pl.layer
            issues.append(
                _new_issue(
                    "DXF002",
                    "duplicate-entity",
                    Severity.ERROR if same_layer else Severity.WARNING,
                    (
                        f"Duplicate POLYLINE ({len(pl.vertices)} vertices) on layer '{pl.layer}' (matches {matched_pl.handle})"
                        if same_layer
                        else f"Cross-layer duplicate POLYLINE on '{pl.layer}' (matches {matched_pl.handle} on '{matched_pl.layer}')"
                    ),
                    ctr,
                    bbox=pl.bbox,
                    handles=[matched_pl.handle, pl.handle],
                    layer=pl.layer,
                    autofixable=same_layer,
                    details={
                        "dxftype": "LWPOLYLINE",
                        "same_layer": same_layer,
                        "matched_layer": matched_pl.layer,
                        "vertices": len(pl.vertices),
                        "duplicate_handle": pl.handle,
                    },
                )
            )
        else:
            seen_polys_grid.insert((ctr[0], ctr[1], ctr[0], ctr[1]), pl)

    return issues


def check_collinear_overlaps(scene: SceneIndex, config: CheckConfig) -> list[Issue]:
    """DXF003: Detect partially or fully overlapping collinear LINE segments on the same layer."""
    if not config.is_rule_enabled("DXF003") or scene.scale is None:
        return []
    scale = scene.scale
    issues: list[Issue] = []

    by_layer: dict[str, list[LineRecord]] = defaultdict(list)
    for rec in scene.lines:
        by_layer[rec.layer].append(rec)

    for layer, layer_lines in by_layer.items():
        if len(layer_lines) < 2:
            continue
        grid: SpatialGrid[tuple[int, LineRecord]] = SpatialGrid(
            choose_cell_size([r.bbox for r in layer_lines], scale.diagonal)
        )
        for idx, rec in enumerate(layer_lines):
            grid.insert(rec.bbox, (idx, rec))

        for i, a in enumerate(layer_lines):
            for j, b in grid.query_bbox(a.bbox, margin=scale.collinear_dist_tol):
                if j <= i:
                    continue
                same_dir = dist(a.start, b.start) <= scale.snap_tol and dist(a.end, b.end) <= scale.snap_tol
                rev_dir = dist(a.start, b.end) <= scale.snap_tol and dist(a.end, b.start) <= scale.snap_tol
                if same_dir or rev_dir:
                    continue

                ov = collinear_overlap_info(
                    a.start,
                    a.end,
                    b.start,
                    b.end,
                    angle_tol_deg=scale.collinear_angle_deg,
                    dist_tol=scale.collinear_dist_tol,
                    min_overlap=scale.snap_tol * 2.0,
                )
                if ov is not None:
                    ov_len, ov_mid, u_start, u_end = ov
                    box = bbox_union(a.bbox, b.bbox)
                    issues.append(
                        _new_issue(
                            "DXF003",
                            "collinear-overlap",
                            Severity.WARNING,
                            f"Collinear LINE overlap ({ov_len:.2f} units) on layer '{layer}'",
                            ov_mid,
                            bbox=box,
                            handles=[a.handle, b.handle],
                            layer=layer,
                            autofixable=True,
                            details={
                                "overlap_length": round(ov_len, 4),
                                "merged_start": [round(u_start[0], 4), round(u_start[1], 4)],
                                "merged_end": [round(u_end[0], 4), round(u_end[1], 4)],
                            },
                        )
                    )

    return issues


def _find_free_endpoints(
    lines: list[LineRecord],
    seg_grid: SpatialGrid[LineRecord],
    snap_tol: float,
) -> list[tuple[LineRecord, int, Point2D]]:
    """Find LINE endpoints (degree-1 tips) that do not touch any other segment using spatial grid."""
    free: list[tuple[LineRecord, int, Point2D]] = []
    for rec in lines:
        for ep_idx, pt in ((0, rec.start), (1, rec.end)):
            connected = False
            for other in seg_grid.query_point(pt, snap_tol):
                if other.handle == rec.handle or other.layer != rec.layer:
                    continue
                _, d, _, _ = point_to_segment_projection(pt, other.start, other.end)
                if d <= snap_tol:
                    connected = True
                    break
            if not connected:
                free.append((rec, ep_idx, pt))
    return free


def check_open_contour_gaps(scene: SceneIndex, config: CheckConfig) -> list[Issue]:
    """DXF004: Detect near-closed polyline gaps, corner micro-gaps, and T-junction undershoots."""
    if not config.is_rule_enabled("DXF004") or scene.scale is None:
        return []
    scale = scene.scale
    issues: list[Issue] = []

    # 1. Open LWPOLYLINE / POLYLINE whose endpoints nearly meet
    for pl in scene.polylines:
        if pl.closed or len(pl.vertices) < 3:
            continue
        p_first = pl.vertices[0]
        p_last = pl.vertices[-1]
        gap = dist(p_first, p_last)
        if gap <= scale.zero_tol:
            # Coincident endpoints but closed flag not set -> subtle CAD/CAM bug!
            issues.append(
                _new_issue(
                    "DXF004",
                    "open-contour-gap",
                    Severity.WARNING,
                    f"Polyline endpoints meet but closed flag is False on layer '{pl.layer}'",
                    p_first,
                    bbox=bbox_expand((p_first[0], p_first[1], p_first[0], p_first[1]), scale.gap_tol),
                    handles=[pl.handle],
                    layer=pl.layer,
                    autofixable=True,
                    details={"kind": "unflagged_closed_polyline", "gap": round(gap, 6)},
                )
            )
            continue

        adj_len = min(seg_length(pl.vertices[0], pl.vertices[1]), seg_length(pl.vertices[-2], pl.vertices[-1]))
        perimeter = sum(seg_length(a, b) for a, b in pl.segments)
        if gap <= scale.gap_tol and adj_len > scale.zero_tol and gap < 0.35 * adj_len and gap < 0.08 * perimeter:
            # Skip intentional open-ended U-channels (closing chord ~90 deg to both adjacent edges)
            ang_first = angle_diff_deg(p_last, p_first, pl.vertices[0], pl.vertices[1])
            ang_last = angle_diff_deg(p_last, p_first, pl.vertices[-2], pl.vertices[-1])
            if 75.0 <= ang_first <= 105.0 and 75.0 <= ang_last <= 105.0:
                continue
            # Skip open polylines whose endpoints are already joined to other segments (panel caps / chains)
            ep_joined = 0
            for ep in (p_first, p_last):
                for other in scene.seg_grid.query_point(ep, scale.snap_tol):
                    if other.parent_handle == pl.handle or other.layer != pl.layer:
                        continue
                    _, d_ep, _, _ = point_to_segment_projection(ep, other.start, other.end)
                    if d_ep <= scale.snap_tol:
                        ep_joined += 1
                        break
            if ep_joined == 2:
                continue
            mid = midpoint(p_first, p_last)
            issues.append(
                _new_issue(
                    "DXF004",
                    "open-contour-gap",
                    Severity.ERROR,
                    f"Open polyline micro-gap ({gap:.2f} units) on layer '{pl.layer}'",
                    mid,
                    bbox=bbox_expand(bbox_from_points((p_first, p_last)) or (mid[0], mid[1], mid[0], mid[1]), scale.gap_tol * 0.5),
                    handles=[pl.handle],
                    layer=pl.layer,
                    autofixable=True,
                    details={"kind": "open_polyline_gap", "gap": round(gap, 4)},
                )
            )

    # 2. Free endpoints of standalone continuous LINEs on non-annotation layers
    structural_lines = [
        rec for rec in scene.lines if not config.is_annotation_layer(rec.layer) and not rec.is_dashed
    ]
    free_eps = _find_free_endpoints(structural_lines, scene.seg_grid, scale.snap_tol)

    ep_grid: SpatialGrid[int] = SpatialGrid(max(scale.gap_tol * 2.0, 1e-3))
    for i, (_, _, pt) in enumerate(free_eps):
        ep_grid.insert((pt[0], pt[1], pt[0], pt[1]), i)

    paired_ep_keys: set[tuple[str, int]] = set()
    # 2a. Pairwise near-meeting free endpoints (corner micro-gaps) via spatial grid
    for i in range(len(free_eps)):
        rec_a, idx_a, pt_a = free_eps[i]
        if (rec_a.handle, idx_a) in paired_ep_keys:
            continue
        best_j: int | None = None
        best_d = scale.gap_tol + 1.0
        for j in ep_grid.query_point(pt_a, scale.gap_tol):
            if j <= i:
                continue
            rec_b, idx_b, pt_b = free_eps[j]
            if rec_a.handle == rec_b.handle or rec_a.layer != rec_b.layer:
                continue
            if (rec_b.handle, idx_b) in paired_ep_keys:
                continue
            d = dist(pt_a, pt_b)
            if scale.snap_tol < d <= scale.gap_tol:
                min_len = min(rec_a.length, rec_b.length)
                if d >= 0.25 * min_len or d >= best_d:
                    continue
                ang = angle_diff_deg(rec_a.start, rec_a.end, rec_b.start, rec_b.end)
                if ang < 15.0:
                    # Reject parallel offset lines (stair treads, double walls, channels);
                    # only accept true collinear end-to-end micro-breaks along the SAME line.
                    if ang > 5.0:
                        continue
                    if (
                        point_to_infinite_line_distance(pt_b, rec_a.start, rec_a.end) > scale.collinear_dist_tol
                        or point_to_infinite_line_distance(pt_a, rec_b.start, rec_b.end) > scale.collinear_dist_tol
                    ):
                        continue
                best_d = d
                best_j = j

        if best_j is not None:
            rec_b, idx_b, pt_b = free_eps[best_j]
            paired_ep_keys.add((rec_a.handle, idx_a))
            paired_ep_keys.add((rec_b.handle, idx_b))
            mid = midpoint(pt_a, pt_b)
            # Prefer exact intersection point when the two segments meet at a clear angle
            target = mid
            ang = angle_diff_deg(rec_a.start, rec_a.end, rec_b.start, rec_b.end)
            if ang >= 15.0:
                hit = line_line_intersection(rec_a.start, rec_a.end, rec_b.start, rec_b.end)
                if hit is not None:
                    ix_pt, _, _ = hit
                    if dist(ix_pt, pt_a) <= scale.gap_tol * 1.5 and dist(ix_pt, pt_b) <= scale.gap_tol * 1.5:
                        target = ix_pt

            issues.append(
                _new_issue(
                    "DXF004",
                    "open-contour-gap",
                    Severity.ERROR,
                    f"Open corner micro-gap ({best_d:.2f} units) between LINEs on layer '{rec_a.layer}'",
                    target,
                    bbox=bbox_expand(bbox_from_points((pt_a, pt_b)) or (target[0], target[1], target[0], target[1]), scale.gap_tol * 0.5),
                    handles=[rec_a.handle, rec_b.handle],
                    layer=rec_a.layer,
                    autofixable=True,
                    details={
                        "kind": "corner_micro_gap",
                        "gap": round(best_d, 4),
                        "endpoint_a": idx_a,
                        "endpoint_b": idx_b,
                        "snap_target": [round(target[0], 4), round(target[1], 4)],
                    },
                )
            )

    # 2b. T-junction undershoot: free endpoint pointing directly at another segment's interior
    for rec, ep_idx, pt in free_eps:
        if (rec.handle, ep_idx) in paired_ep_keys:
            continue
        other_ep = rec.end if ep_idx == 0 else rec.start
        best_hit: tuple[float, LineRecord, Point2D] | None = None
        for target_seg in scene.seg_grid.query_point(pt, scale.gap_tol * 1.5):
            if target_seg.parent_handle == rec.handle or target_seg.layer != rec.layer:
                continue
            if target_seg.is_dashed or target_seg.source_type not in ("LINE", "POLYLINE_EDGE"):
                continue
            if angle_diff_deg(rec.start, rec.end, target_seg.start, target_seg.end) < 15.0:
                continue
            hit = line_line_intersection(other_ep, pt, target_seg.start, target_seg.end)
            if hit is None:
                continue
            ix_pt, t_ray, u_target = hit
            # Ray from other_ep -> pt reaches pt at t=1.0; undershoot means t_ray > 1.0
            if t_ray <= 1.0 or not (0.02 <= u_target <= 0.98):
                continue
            ext_dist = dist(pt, ix_pt)
            if (
                scale.snap_tol < ext_dist <= scale.gap_tol * 1.25
                and ext_dist < 0.25 * rec.length
                and (best_hit is None or ext_dist < best_hit[0])
            ):
                best_hit = (ext_dist, target_seg, ix_pt)

        if best_hit is not None:
            ext_dist, target_seg, ix_pt = best_hit
            issues.append(
                _new_issue(
                    "DXF004",
                    "open-contour-gap",
                    Severity.ERROR,
                    f"T-junction undershoot ({ext_dist:.2f} units short) on layer '{rec.layer}'",
                    midpoint(pt, ix_pt),
                    bbox=bbox_expand(bbox_from_points((pt, ix_pt)) or (pt[0], pt[1], pt[0], pt[1]), scale.gap_tol * 0.5),
                    handles=[rec.handle, target_seg.parent_handle],
                    layer=rec.layer,
                    autofixable=True,
                    details={
                        "kind": "t_junction_undershoot",
                        "gap": round(ext_dist, 4),
                        "endpoint_index": ep_idx,
                        "extend_target": [round(ix_pt[0], 4), round(ix_pt[1], 4)],
                    },
                )
            )

    return issues


def check_dangling_spurs(scene: SceneIndex, config: CheckConfig) -> list[Issue]:
    """DXF005: Detect corner overshoots and completely isolated stray micro-line fragments."""
    if not config.is_rule_enabled("DXF005") or scene.scale is None:
        return []
    scale = scene.scale
    issues: list[Issue] = []

    structural_lines = [
        rec for rec in scene.lines if not config.is_annotation_layer(rec.layer) and not rec.is_dashed
    ]
    free_eps = _find_free_endpoints(structural_lines, scene.seg_grid, scale.snap_tol)
    free_ep_set = {(rec.handle, idx) for rec, idx, _ in free_eps}

    # 1. Corner overshoot: segment crosses another non-parallel segment near its free tip
    reported_overshoots: set[tuple[str, int]] = set()
    for rec, ep_idx, tip in free_eps:
        best_stub: tuple[float, Point2D, str] | None = None
        for other in scene.seg_grid.query_bbox(rec.bbox, margin=scale.snap_tol):
            if other.parent_handle == rec.handle or other.layer != rec.layer:
                continue
            if other.is_dashed or other.source_type not in ("LINE", "POLYLINE_EDGE"):
                continue
            if angle_diff_deg(rec.start, rec.end, other.start, other.end) < 15.0:
                continue
            hit = segment_segment_intersection(rec.start, rec.end, other.start, other.end, eps=1e-6)
            if hit is None:
                continue
            ix_pt, _, _ = hit
            stub_len = dist(tip, ix_pt)
            if (
                scale.snap_tol < stub_len <= scale.overshoot_tol
                and stub_len < 0.2 * rec.length
                and (best_stub is None or stub_len < best_stub[0])
            ):
                best_stub = (stub_len, ix_pt, other.parent_handle)

        if best_stub is not None and (rec.handle, ep_idx) not in reported_overshoots:
            reported_overshoots.add((rec.handle, ep_idx))
            stub_len, ix_pt, other_handle = best_stub
            issues.append(
                _new_issue(
                    "DXF005",
                    "dangling-spur",
                    Severity.WARNING,
                    f"Corner overshoot stub ({stub_len:.2f} units past junction) on layer '{rec.layer}'",
                    midpoint(tip, ix_pt),
                    bbox=bbox_expand(bbox_from_points((tip, ix_pt)) or (tip[0], tip[1], tip[0], tip[1]), scale.gap_tol * 0.5),
                    handles=[rec.handle, other_handle],
                    layer=rec.layer,
                    autofixable=True,
                    details={
                        "kind": "corner_overshoot",
                        "stub_length": round(stub_len, 4),
                        "endpoint_index": ep_idx,
                        "trim_target": [round(ix_pt[0], 4), round(ix_pt[1], 4)],
                    },
                )
            )

    # 2. Isolated tiny stray LINE fragment (both endpoints free, far from all other geometry)
    for rec in structural_lines:
        if rec.length > scale.spur_tol:
            continue
        if (rec.handle, 0) not in free_ep_set or (rec.handle, 1) not in free_ep_set:
            continue
        # Ensure it does not cross or nearly touch any other segment
        touches_any = False
        for other in scene.seg_grid.query_bbox(rec.bbox, margin=scale.gap_tol):
            if other.handle == rec.handle:
                continue
            if segment_segment_intersection(rec.start, rec.end, other.start, other.end) is not None:
                touches_any = True
                break
            _, d0, _, _ = point_to_segment_projection(rec.start, other.start, other.end)
            _, d1, _, _ = point_to_segment_projection(rec.end, other.start, other.end)
            if min(d0, d1) <= scale.gap_tol:
                touches_any = True
                break
        if not touches_any:
            issues.append(
                _new_issue(
                    "DXF005",
                    "dangling-spur",
                    Severity.WARNING,
                    f"Isolated stray micro-line ({rec.length:.2f} units) on layer '{rec.layer}'",
                    midpoint(rec.start, rec.end),
                    bbox=bbox_expand(rec.bbox, scale.gap_tol * 0.5),
                    handles=[rec.handle],
                    layer=rec.layer,
                    autofixable=True,
                    details={"kind": "isolated_micro_spur", "length": round(rec.length, 4)},
                )
            )

    return issues


def check_text_geometry_collisions(scene: SceneIndex, config: CheckConfig) -> list[Issue]:
    """DXF006: Detect TEXT/MTEXT labels whose bounding box collides with geometry strokes."""
    if not config.is_rule_enabled("DXF006") or scene.scale is None:
        return []
    issues: list[Issue] = []

    for tg in scene.texts:
        # Intentional MTEXT background mask or WIPEOUT behind text clears lines visually
        if tg.has_bg_mask:
            continue
        t_center = bbox_center(tg.bbox)
        if scene.wipeout_polys and any(point_in_polygon(t_center, wp) for wp in scene.wipeout_polys):
            continue

        colliding_handles: list[str] = []
        hits_structure = False
        is_dim = tg.parent_dim_handle is not None
        owner_handle = tg.parent_dim_handle or tg.handle
        text_in_frame = config.is_frame_layer(tg.layer)

        for seg in scene.all_geom_seg_grid.query_bbox(tg.bbox):
            if config.is_background_layer(seg.layer):
                continue
            if text_in_frame and config.is_frame_layer(seg.layer):
                continue
            if is_dim and (seg.parent_handle == tg.parent_dim_handle or seg.source_type == "DIM_LINE"):
                continue
            if segment_intersects_quad(seg.start, seg.end, tg.quad) and seg.parent_handle not in colliding_handles:
                colliding_handles.append(seg.parent_handle)
                if not config.is_furniture_layer(seg.layer):
                    hits_structure = True

        for circ in scene.circle_grid.query_bbox(tg.bbox):
            if config.is_background_layer(circ.layer):
                continue
            if circle_stroke_intersects_bbox(circ.center, circ.radius, tg.bbox):
                root_h = circ.handle.split("#", 1)[0]
                if is_dim and root_h == tg.parent_dim_handle:
                    continue
                if root_h not in colliding_handles:
                    colliding_handles.append(root_h)
                    if not config.is_furniture_layer(circ.layer):
                        hits_structure = True

        for arc in scene.arc_grid.query_bbox(tg.bbox):
            if config.is_background_layer(arc.layer):
                continue
            if any(segment_intersects_quad(s, e, tg.quad) for s, e in arc.segments):
                root_h = arc.handle.split("#", 1)[0]
                if is_dim and root_h == tg.parent_dim_handle:
                    continue
                if root_h not in colliding_handles:
                    colliding_handles.append(root_h)
                    if not config.is_furniture_layer(arc.layer):
                        hits_structure = True

        if colliding_handles:
            preview = tg.content.replace("\n", " ")[:28]
            noun = "entity" if len(colliding_handles) == 1 else "entities"
            target_kind = "geometry" if hits_structure else "furniture"
            label_kind = "Dimension text" if is_dim else "Text"
            issues.append(
                _new_issue(
                    "DXF006",
                    "text-geometry-collision",
                    Severity.WARNING,
                    f"{label_kind} '{preview}' collides with {len(colliding_handles)} {target_kind} {noun}",
                    bbox_center(tg.bbox),
                    bbox=tg.bbox,
                    handles=[owner_handle, *colliding_handles[:3]],
                    layer=tg.layer,
                    autofixable=not is_dim,
                    details={
                        "text": preview,
                        "text_handle": owner_handle,
                        "is_dimension": is_dim,
                        "colliding_count": len(colliding_handles),
                        "hits_structure": hits_structure,
                    },
                )
            )

    return issues


def check_text_overlaps(scene: SceneIndex, config: CheckConfig) -> list[Issue]:
    """DXF007: Detect overlapping TEXT/MTEXT labels."""
    if not config.is_rule_enabled("DXF007") or scene.scale is None:
        return []
    issues: list[Issue] = []

    text_grid: SpatialGrid[tuple[int, TextGeometry]] = SpatialGrid(
        choose_cell_size([t.bbox for t in scene.texts], scene.scale.diagonal)
    )
    for idx, t in enumerate(scene.texts):
        text_grid.insert(t.bbox, (idx, t))

    for i, a in enumerate(scene.texts):
        area_a = bbox_area(a.bbox)
        if area_a <= 1e-9:
            continue
        for j, b in text_grid.query_bbox(a.bbox):
            if j <= i:
                continue
            # Exact duplicates already reported by DXF002
            if a.content == b.content and dist(a.anchor, b.anchor) <= max(scene.scale.snap_tol, a.height * 0.1):
                continue
            area_b = bbox_area(b.bbox)
            if area_b <= 1e-9:
                continue
            ov = bbox_overlap_area(a.bbox, b.bbox)
            ratio = ov / min(area_a, area_b)
            if ratio >= 0.08:
                union = bbox_union(a.bbox, b.bbox)
                assert union is not None
                pa = a.content.replace("\n", " ")[:18]
                pb = b.content.replace("\n", " ")[:18]
                a_dim = a.parent_dim_handle is not None
                b_dim = b.parent_dim_handle is not None
                if a_dim and b_dim:
                    move_h = None
                    can_fix = False
                elif b_dim:
                    move_h = a.handle
                    can_fix = True
                else:
                    move_h = b.handle
                    can_fix = True
                ha = a.parent_dim_handle or a.handle
                hb = b.parent_dim_handle or b.handle
                issues.append(
                    _new_issue(
                        "DXF007",
                        "text-overlap",
                        Severity.WARNING,
                        f"Overlapping labels '{pa}' and '{pb}' ({ratio * 100:.0f}% overlap)",
                        bbox_center(union),
                        bbox=union,
                        handles=[ha, hb],
                        layer=b.layer,
                        autofixable=can_fix,
                        details={
                            "overlap_ratio": round(ratio, 3),
                            "text_a": pa,
                            "text_b": pb,
                            "move_handle": move_h,
                        },
                    )
                )

    return issues


def check_spatial_outliers(scene: SceneIndex, config: CheckConfig) -> list[Issue]:
    """DXF008: Detect stray entities positioned far outside the main drawing cluster."""
    if not config.is_rule_enabled("DXF008") or scene.core_bbox is None or len(scene.entity_bboxes) < 6:
        return []
    core_diag = max(bbox_diagonal(scene.core_bbox), 1.0)
    threshold = core_diag * config.outlier_factor
    issues: list[Issue] = []

    for ent in scene.entities:
        handle = ent.dxf.handle
        b = scene.entity_bboxes.get(handle)
        if b is None:
            continue
        c = bbox_center(b)
        d = point_to_bbox_distance(c, scene.core_bbox)
        if d > threshold:
            layer = ent.dxf.get("layer", "0")
            issues.append(
                _new_issue(
                    "DXF008",
                    "spatial-outlier",
                    Severity.WARNING,
                    f"Far spatial outlier {ent.dxftype()} ({d:.1f} units outside main drawing) on layer '{layer}'",
                    c,
                    bbox=b,
                    handles=[handle],
                    layer=layer,
                    autofixable=False,
                    details={
                        "dxftype": ent.dxftype(),
                        "distance_from_core": round(d, 2),
                        "core_diagonal": round(core_diag, 2),
                    },
                )
            )

    return issues


def check_layer_hygiene(scene: SceneIndex, config: CheckConfig) -> list[Issue]:
    """DXF009: Flag complex drawings where all entities are dumped on default layer '0'."""
    if not config.is_rule_enabled("DXF009") or scene.core_bbox is None:
        return []
    if len(scene.entities) < 12:
        return []
    layers = {ent.dxf.get("layer", "0") for ent in scene.entities}
    types = {ent.dxftype() for ent in scene.entities}
    has_text = bool(types & {"TEXT", "MTEXT"})
    has_geom = bool(types & {"LINE", "LWPOLYLINE", "POLYLINE", "CIRCLE", "ARC"})
    if layers == {"0"} and has_text and has_geom:
        return [
            _new_issue(
                "DXF009",
                "single-layer-dump",
                Severity.INFO,
                f"All {len(scene.entities)} entities (geometry + text) are dumped on layer '0'; consider separating layers",
                bbox_center(scene.core_bbox),
                bbox=scene.core_bbox,
                handles=[],
                layer="0",
                autofixable=False,
                details={"entity_count": len(scene.entities)},
            )
        ]
    return []


def check_furniture_wall_overlaps(scene: SceneIndex, config: CheckConfig) -> list[Issue]:
    """DXF010: Detect furniture/fixture objects piercing strictly through wall lines.

    Flush placement against a wall (0 penetration) is valid and never flagged;
    only true bilateral penetration deeper than the adaptive clearance threshold is reported.
    """
    if not config.is_rule_enabled("DXF010") or scene.scale is None or not scene.furniture_objects:
        return []
    scale = scene.scale
    wall_segments = [
        seg
        for seg in (*scene.all_segments, *scene.block_segments)
        if config.is_wall_layer(seg.layer) and not config.is_furniture_layer(seg.layer)
    ]
    if not wall_segments:
        return []

    wall_grid: SpatialGrid[LineRecord] = SpatialGrid(
        choose_cell_size([w.bbox for w in wall_segments], scale.diagonal)
    )
    for w in wall_segments:
        wall_grid.insert(w.bbox, w)

    issues: list[Issue] = []
    for furn in scene.furniture_objects:
        fw = furn.bbox[2] - furn.bbox[0]
        fh = furn.bbox[3] - furn.bbox[1]
        if min(fw, fh) <= scale.snap_tol or not furn.vertices:
            continue
        pen_tol = max(scale.snap_tol * 4.0, min(fw, fh) * 0.06, scale.diagonal * 0.0012)

        worst_hit: tuple[float, Point2D, LineRecord] | None = None
        for wall in wall_grid.query_bbox(furn.bbox):

            # Confirm the wall segment physically crosses at least one edge of the furniture
            cross_pts: list[Point2D] = []
            for fs, fe in furn.segments:
                hit = segment_segment_intersection(wall.start, wall.end, fs, fe, eps=1e-6)
                if hit is not None:
                    cross_pts.append(hit[0])
            if not cross_pts:
                continue

            signed_vals = [signed_distance_to_line(v, wall.start, wall.end) for v in furn.vertices]
            neg_depth = max(0.0, -min(signed_vals))
            pos_depth = max(0.0, max(signed_vals))
            pen_depth = min(neg_depth, pos_depth)
            if pen_depth > pen_tol and (worst_hit is None or pen_depth > worst_hit[0]):
                cx = sum(p[0] for p in cross_pts) / len(cross_pts)
                cy = sum(p[1] for p in cross_pts) / len(cross_pts)
                worst_hit = (pen_depth, (cx, cy), wall)

        if worst_hit is not None:
            pen_depth, hit_pt, wall = worst_hit
            issues.append(
                _new_issue(
                    "DXF010",
                    "furniture-wall-overlap",
                    Severity.WARNING,
                    f"Furniture '{furn.label}' clips wall on '{wall.layer}' by {pen_depth:.1f} units",
                    hit_pt,
                    bbox=furn.bbox,
                    handles=[furn.handle, wall.parent_handle],
                    layer=furn.layer,
                    autofixable=False,
                    details={
                        "furniture": furn.label,
                        "wall_layer": wall.layer,
                        "penetration": round(pen_depth, 2),
                    },
                )
            )

    return issues


def check_door_swing_interferences(scene: SceneIndex, config: CheckConfig) -> list[Issue]:
    """DXF011: Detect door swing sectors colliding with furniture or fixture objects."""
    if not config.is_rule_enabled("DXF011") or scene.scale is None or not scene.furniture_objects:
        return []
    scale = scene.scale
    min_door_r = scale.diagonal * 0.018

    door_arcs = [
        arc
        for arc in (*scene.arcs, *scene.block_arcs)
        if config.is_door_layer(arc.layer)
        and arc.radius >= min_door_r
        and 40.0 <= ((arc.end_angle - arc.start_angle) % 360.0) <= 185.0
    ]
    if not door_arcs:
        return []

    issues: list[Issue] = []
    for arc in door_arcs:
        sector_box: BBox = (
            arc.center[0] - arc.radius,
            arc.center[1] - arc.radius,
            arc.center[0] + arc.radius,
            arc.center[1] + arc.radius,
        )
        for furn in scene.furn_grid.query_bbox(sector_box):
            witness: Point2D | None = None
            for fs, fe in furn.segments:
                hit = segment_hits_circular_sector(
                    fs,
                    fe,
                    arc.center,
                    arc.radius,
                    arc.start_angle,
                    arc.end_angle,
                )
                if hit is not None:
                    witness = hit
                    break
            if witness is not None:
                door_root = arc.handle.split("#", 1)[0]
                issues.append(
                    _new_issue(
                        "DXF011",
                        "door-swing-interference",
                        Severity.WARNING,
                        f"Door swing (R={arc.radius:.0f}) collides with furniture '{furn.label}'",
                        witness,
                        bbox=bbox_union(arc.bbox, furn.bbox),
                        handles=[door_root, furn.handle],
                        layer=arc.layer,
                        autofixable=False,
                        details={
                            "furniture": furn.label,
                            "door_radius": round(arc.radius, 2),
                            "sector": [
                                round(arc.center[0], 2),
                                round(arc.center[1], 2),
                                round(arc.radius, 2),
                                round(arc.start_angle, 2),
                                round(arc.end_angle, 2),
                            ],
                        },
                    )
                )

    return issues


def _entity_nonzero_zs(entity: DXFGraphic, z_tol: float) -> list[float]:
    """Extract any non-zero Z elevations on a 2D drafting entity."""
    dt = entity.dxftype()
    zs: list[float] = []
    if dt == "LINE":
        zs = [float(entity.dxf.start.z), float(entity.dxf.end.z)]
    elif dt == "LWPOLYLINE":
        zs = [float(entity.dxf.get("elevation", 0.0))]
    elif dt == "POLYLINE":
        zs = [float(v.dxf.location.z) for v in entity.vertices]
    elif dt in ("CIRCLE", "ARC", "ELLIPSE"):
        zs = [float(entity.dxf.center.z)]
    elif dt in ("TEXT", "MTEXT", "INSERT"):
        zs = [float(entity.dxf.insert.z)]
    return [z for z in zs if abs(z) > z_tol]


def _is_true_3d_model(scene: SceneIndex, z_tol: float) -> bool:
    """Return True if model contains genuine 3D solids/meshes or purely vertical 3D lines."""
    solid_types = {"3DFACE", "3DSOLID", "MESH", "SURFACE", "BODY", "REGION"}
    for ent in scene.entities:
        dt = ent.dxftype()
        if dt in solid_types:
            return True
        if dt == "LINE":
            s, e = ent.dxf.start, ent.dxf.end
            xy_len = math.hypot(float(e.x) - float(s.x), float(e.y) - float(s.y))
            dz = abs(float(e.z) - float(s.z))
            if xy_len <= z_tol and dz > z_tol:
                return True
    return False


def check_non_coplanar_z(scene: SceneIndex, config: CheckConfig) -> list[Issue]:
    """DXF012: Detect 2.5D dirty Z elevations in 2D drawings (e.g. Revit/SketchUp exports)."""
    if not config.is_rule_enabled("DXF012") or scene.scale is None:
        return []
    z_tol = 1e-4
    if _is_true_3d_model(scene, z_tol):
        return []

    dirty: list[tuple[DXFGraphic, list[float]]] = []
    for ent in scene.entities:
        nz = _entity_nonzero_zs(ent, z_tol)
        if nz:
            dirty.append((ent, nz))

    if not dirty:
        return []

    issues: list[Issue] = []
    if len(dirty) <= 5:
        for ent, nz in dirty:
            handle = ent.dxf.handle
            layer = str(ent.dxf.get("layer", "0"))
            b = scene.entity_bboxes.get(handle)
            loc = bbox_center(b) if b is not None else (0.0, 0.0)
            z_range = f"Z={nz[0]:.4g}" if len({round(v, 4) for v in nz}) == 1 else f"Z=[{min(nz):.4g}, {max(nz):.4g}]"
            issues.append(
                _new_issue(
                    "DXF012",
                    "non-coplanar-z",
                    Severity.WARNING,
                    f"Non-coplanar {ent.dxftype()} ({z_range}) on layer '{layer}'",
                    loc,
                    bbox=b,
                    handles=[handle],
                    layer=layer,
                    autofixable=True,
                    details={
                        "dxftype": ent.dxftype(),
                        "z_min": round(min(nz), 4),
                        "z_max": round(max(nz), 4),
                        "count": 1,
                    },
                )
            )
        return issues

    # Group by layer when > 5 entities have dirty Z values so report stays crisp
    by_layer: dict[str, list[tuple[DXFGraphic, list[float]]]] = defaultdict(list)
    for ent, nz in dirty:
        by_layer[str(ent.dxf.get("layer", "0"))].append((ent, nz))

    for layer, items in sorted(by_layer.items()):
        all_zs = [z for _, nz in items for z in nz]
        handles = [ent.dxf.handle for ent, _ in items]
        ubox: BBox | None = None
        for h in handles:
            ubox = bbox_union(ubox, scene.entity_bboxes.get(h))
        loc = bbox_center(ubox) if ubox is not None else (0.0, 0.0)
        issues.append(
            _new_issue(
                "DXF012",
                "non-coplanar-z",
                Severity.WARNING,
                f"{len(items)} non-coplanar entities on layer '{layer}' (Z in [{min(all_zs):.4g}, {max(all_zs):.4g}])",
                loc,
                bbox=ubox,
                handles=handles,
                layer=layer,
                autofixable=True,
                details={
                    "z_min": round(min(all_zs), 4),
                    "z_max": round(max(all_zs), 4),
                    "count": len(items),
                },
            )
        )
    return issues


def check_external_or_proxy_dependencies(scene: SceneIndex, config: CheckConfig) -> list[Issue]:
    """DXF013: Warn on ACAD_PROXY_ENTITY (e.g. TArch) and unbound XREF external references."""
    if not config.is_rule_enabled("DXF013"):
        return []
    issues: list[Issue] = []

    if scene.proxy_entities:
        by_layer: dict[str, list[tuple[str, BBox | None]]] = defaultdict(list)
        for h, ly, b in scene.proxy_entities:
            by_layer[ly].append((h, b))
        for layer, items in sorted(by_layer.items()):
            ubox: BBox | None = None
            for _, b in items:
                ubox = bbox_union(ubox, b)
            loc = bbox_center(ubox) if ubox is not None else (bbox_center(scene.core_bbox) if scene.core_bbox else (0.0, 0.0))
            issues.append(
                _new_issue(
                    "DXF013",
                    "external-or-proxy-dependency",
                    Severity.WARNING,
                    f"{len(items)} ACAD_PROXY_ENTITY object(s) on '{layer}' (e.g. TArch); export to standard DXF/T3 for full audit",
                    loc,
                    bbox=ubox,
                    handles=[h for h, _ in items[:5]],
                    layer=layer,
                    autofixable=False,
                    details={"kind": "proxy_entity", "count": len(items)},
                )
            )

    seen_xrefs: set[str] = set()
    for handle, blk_name, xref_path, b in scene.xref_blocks:
        if blk_name in seen_xrefs:
            continue
        seen_xrefs.add(blk_name)
        loc = bbox_center(b) if b is not None else (bbox_center(scene.core_bbox) if scene.core_bbox else (0.0, 0.0))
        path_note = f" ({xref_path})" if xref_path else ""
        issues.append(
            _new_issue(
                "DXF013",
                "external-or-proxy-dependency",
                Severity.WARNING,
                f"Unbound XREF '{blk_name}'{path_note}; bind XREF or audit referenced file separately",
                loc,
                bbox=b,
                handles=[handle],
                layer="0",
                autofixable=False,
                details={"kind": "unbound_xref", "block_name": blk_name, "xref_path": xref_path},
            )
        )

    return issues


_RE_IMPERIAL_FT_IN = re.compile(
    r"^\s*(?:[ØΦR±≈~]\s*)?(\d+)\s*'\s*-?\s*(\d+(?:\.\d+)?)(?:\s+(\d+)\s*/\s*(\d+))?\s*\"?\s*$"
)
_RE_PURE_NUMERIC_DIM = re.compile(
    r"^\s*(?:S?Ø|S?Φ|SR|R|±|≈)?\s*(\d+(?:\.\d+)?)\s*(?:mm|cm|m|in|\"|'|°|deg)?(?:\s*[±+-]\s*\d+(?:\.\d+)?)?\s*$",
    re.I,
)


def _parse_overridden_dimension_value(cleaned_text: str) -> float | None:
    """Parse a standalone hardcoded numeric dimension override (metric or feet-inches)."""
    s = cleaned_text.strip()
    if not s:
        return None
    m_imp = _RE_IMPERIAL_FT_IN.match(s)
    if m_imp:
        feet = float(m_imp.group(1))
        inches = float(m_imp.group(2))
        frac = float(m_imp.group(3)) / float(m_imp.group(4)) if m_imp.group(3) and m_imp.group(4) and float(m_imp.group(4)) != 0 else 0.0
        return feet * 12.0 + inches + frac
    m_num = _RE_PURE_NUMERIC_DIM.match(s)
    if m_num:
        try:
            return float(m_num.group(1))
        except ValueError:
            return None
    return None


def check_dimension_overrides(scene: SceneIndex, config: CheckConfig) -> list[Issue]:
    """DXF014: Detect hardcoded DIMENSION text overrides that contradict true CAD geometry."""
    if not config.is_rule_enabled("DXF014") or not scene.dimensions:
        return []
    issues: list[Issue] = []

    for dim in scene.dimensions:
        raw_override = str(dim.dxf.get("text", "")).strip()
        if not raw_override or "<>" in raw_override:
            continue
        cleaned = clean_cad_text(raw_override, is_mtext=True).strip()
        override_val = _parse_overridden_dimension_value(cleaned)
        if override_val is None:
            continue
        try:
            actual = abs(float(dim.get_measurement()))
        except Exception:
            continue
        if not math.isfinite(actual) or actual <= 1e-6:
            continue

        dimlfac = 1.0
        try:
            ds = dim.get_dim_style()
            dimlfac = abs(float(ds.dxf.get("dimlfac", 1.0)))
            if dimlfac <= 1e-9:
                dimlfac = 1.0
        except Exception:
            dimlfac = 1.0

        # Also check dim entity's own XDATA/override for dimlfac
        try:
            ov_lfac = DimStyleOverride(dim).get("dimlfac")
            if ov_lfac is not None and abs(float(ov_lfac)) > 1e-9:
                dimlfac = abs(float(ov_lfac))
        except Exception:
            pass

        expected_candidates = [actual, actual * dimlfac]
        # Allow unit conversion factor (e.g. model in meters vs mm override, or inches vs feet)
        min_diff = min(abs(override_val - exp) for exp in expected_candidates)
        ref_val = min(expected_candidates, key=lambda exp: abs(override_val - exp))
        tol = max(0.05, ref_val * 0.005)
        if min_diff > tol:
            handle = dim.dxf.handle
            layer = str(dim.dxf.get("layer", "0"))
            b = scene.entity_bboxes.get(handle)
            loc = bbox_center(b) if b is not None else (0.0, 0.0)
            issues.append(
                _new_issue(
                    "DXF014",
                    "dimension-text-override",
                    Severity.ERROR,
                    f"Hardcoded dimension override '{cleaned}' contradicts actual geometry ({ref_val:.2f}) on '{layer}'",
                    loc,
                    bbox=b,
                    handles=[handle],
                    layer=layer,
                    autofixable=False,
                    details={
                        "override_text": cleaned,
                        "override_value": round(override_val, 4),
                        "actual_measurement": round(actual, 4),
                        "expected_value": round(ref_val, 4),
                        "dimlfac": round(dimlfac, 4),
                    },
                )
            )

    return issues


def check_non_plot_and_construction_entities(scene: SceneIndex, config: CheckConfig) -> list[Issue]:
    """DXF015: Detect drafted geometry on DEFPOINTS/non-plot layers and printable XLINE/RAY rays."""
    if not config.is_rule_enabled("DXF015") or scene.doc is None:
        return []
    issues: list[Issue] = []

    defpoints_ents: list[DXFGraphic] = []
    accidental_non_plot: dict[str, list[DXFGraphic]] = defaultdict(list)

    for ent in scene.entities:
        dt = ent.dxftype()
        if dt in ("POINT", "VIEWPORT", "XLINE", "RAY"):
            continue
        layer = str(ent.dxf.get("layer", "0"))
        if layer.upper() == "DEFPOINTS":
            defpoints_ents.append(ent)
        elif is_layer_non_plot(scene.doc, layer) and not config.is_non_plot_allowed_layer(layer):
            accidental_non_plot[layer].append(ent)

    def _emit_grouped(ents: list[DXFGraphic], layer: str, kind: str, msg_single: str, msg_multi: str) -> None:
        if not ents:
            return
        if len(ents) <= 3:
            for e in ents:
                h = e.dxf.handle
                b = scene.entity_bboxes.get(h)
                loc = bbox_center(b) if b is not None else (bbox_center(scene.core_bbox) if scene.core_bbox else (0.0, 0.0))
                issues.append(
                    _new_issue(
                        "DXF015",
                        "non-plot-or-construction-entity",
                        Severity.WARNING,
                        msg_single.format(dxftype=e.dxftype(), layer=layer),
                        loc,
                        bbox=b,
                        handles=[h],
                        layer=layer,
                        autofixable=False,
                        details={"kind": kind, "count": 1, "dxftype": e.dxftype()},
                    )
                )
        else:
            ubox: BBox | None = None
            for e in ents:
                ubox = bbox_union(ubox, scene.entity_bboxes.get(e.dxf.handle))
            loc = bbox_center(ubox) if ubox is not None else (bbox_center(scene.core_bbox) if scene.core_bbox else (0.0, 0.0))
            issues.append(
                _new_issue(
                    "DXF015",
                    "non-plot-or-construction-entity",
                    Severity.WARNING,
                    msg_multi.format(count=len(ents), layer=layer),
                    loc,
                    bbox=ubox,
                    handles=[e.dxf.handle for e in ents[:5]],
                    layer=layer,
                    autofixable=False,
                    details={"kind": kind, "count": len(ents)},
                )
            )

    _emit_grouped(
        defpoints_ents,
        "Defpoints",
        "defpoints_geometry",
        "Drafted {dxftype} placed on non-plotting 'Defpoints' layer (invisible on plot)",
        "{count} drafted entities placed on non-plotting 'Defpoints' layer (invisible on plot)",
    )
    for layer, ents in sorted(accidental_non_plot.items()):
        _emit_grouped(
            ents,
            layer,
            "non_plot_layer_geometry",
            "Drafted {dxftype} on non-plotting layer '{layer}' (plot=0; invisible on plot)",
            "{count} drafted entities on non-plotting layer '{layer}' (plot=0; invisible on plot)",
        )

    # Printable infinite construction lines (XLINE / RAY) left in modelspace
    for handle, dt, layer, loc in scene.xlines_rays:
        if layer.upper() == "DEFPOINTS" or is_layer_non_plot(scene.doc, layer) or config.is_non_plot_allowed_layer(layer):
            continue
        issues.append(
            _new_issue(
                "DXF015",
                "non-plot-or-construction-entity",
                Severity.WARNING,
                f"Infinite construction {dt} left on printable layer '{layer}'",
                loc,
                bbox=bbox_expand((loc[0], loc[1], loc[0], loc[1]), scene.scale.gap_tol if scene.scale else 10.0),
                handles=[handle],
                layer=layer,
                autofixable=False,
                details={"kind": "printable_construction_line", "dxftype": dt},
            )
        )

    return issues


def check_self_intersecting_polylines(scene: SceneIndex, config: CheckConfig) -> list[Issue]:
    """DXF016: Detect self-intersecting LWPOLYLINE / POLYLINE contours."""
    if not config.is_rule_enabled("DXF016") or scene.scale is None:
        return []
    scale = scene.scale
    issues: list[Issue] = []

    for pl in scene.polylines:
        if pl.is_dashed or config.is_annotation_layer(pl.layer):
            continue
        segs = pl.segments
        n = len(segs)
        if n < 4:
            continue

        seg_boxes = [bbox_from_points(s) for s in segs]
        use_grid = n > 24
        grid: SpatialGrid[int] | None = None
        if use_grid:
            valid_boxes = [b for b in seg_boxes if b is not None]
            if valid_boxes:
                grid = SpatialGrid(choose_cell_size(valid_boxes, scale.diagonal))
                for idx, b in enumerate(seg_boxes):
                    if b is not None:
                        grid.insert(b, idx)

        hits: list[Point2D] = []
        end_clearance = max(scale.snap_tol * 2.0, 1e-5)

        for i in range(n):
            a1, a2 = segs[i]
            bi = seg_boxes[i]
            if bi is None or seg_length(a1, a2) <= scale.zero_tol:
                continue
            cand_js = grid.query_bbox(bi) if grid is not None else range(i + 2, n)
            for j in cand_js:
                if j <= i + 1:
                    continue
                if pl.closed and i == 0 and j == n - 1:
                    continue
                b1, b2 = segs[j]
                if seg_length(b1, b2) <= scale.zero_tol:
                    continue
                hit = segment_segment_intersection(a1, a2, b1, b2, eps=1e-9)
                if hit is None:
                    continue
                pt, t, u = hit
                if not (1e-4 < t < 1.0 - 1e-4 and 1e-4 < u < 1.0 - 1e-4):
                    continue
                if min(dist(pt, a1), dist(pt, a2), dist(pt, b1), dist(pt, b2)) <= end_clearance:
                    continue
                hits.append(pt)
                if len(hits) >= 20:
                    break
            if len(hits) >= 20:
                break

        if hits:
            first_pt = hits[0]
            issues.append(
                _new_issue(
                    "DXF016",
                    "self-intersecting-polyline",
                    Severity.ERROR,
                    f"Self-intersecting POLYLINE ({len(hits)} crossing(s)) on layer '{pl.layer}'",
                    first_pt,
                    bbox=pl.bbox,
                    handles=[pl.handle],
                    layer=pl.layer,
                    autofixable=False,
                    details={"crossings": len(hits)},
                )
            )

    return issues


_STANDARD_VIEWPORT_SCALES: tuple[float, ...] = (
    # Metric & engineering ratios (model units per paper unit, including 3:4, 2:1, 4:1, 5:1, 10:1)
    0.05, 0.1, 0.2, 0.25, 0.4, 0.5, 0.75, 1.0, 1.25, 4.0 / 3.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0,
    8.0, 10.0, 12.0, 15.0, 16.0, 20.0, 24.0, 25.0, 30.0, 32.0, 40.0, 48.0, 50.0, 60.0, 64.0,
    75.0, 96.0, 100.0, 120.0, 125.0, 150.0, 192.0, 200.0, 240.0, 250.0, 300.0, 384.0, 400.0,
    480.0, 500.0, 600.0, 750.0, 1000.0, 1200.0, 1500.0, 2000.0, 2500.0, 5000.0, 10000.0,
)


def _is_standard_viewport_scale(ratio: float) -> bool:
    """Return True if model-to-paper viewport scale matches a standard metric or imperial ratio."""
    if ratio <= 0.0 or not math.isfinite(ratio):
        return False
    # Check raw ratio plus common unit-pair multipliers (m<->mm, in<->mm)
    for mult in (1.0, 1000.0, 0.001, 25.4, 1.0 / 25.4, 12.0, 1.0 / 12.0):
        val = ratio * mult
        for std in _STANDARD_VIEWPORT_SCALES:
            if abs(val - std) / std <= 0.015:
                return True
    return False


def check_layout_viewports(scene: SceneIndex, config: CheckConfig) -> list[Issue]:
    """DXF017: Audit active Paper Space VIEWPORT lock status and scale calibration."""
    if not config.is_rule_enabled("DXF017") or scene.doc is None or scene.viewport_layout_scope is None:
        return []
    issues: list[Issue] = []

    if scene.viewport_layout_scope == "__ALL__":
        layout_names = [n for n in scene.doc.layout_names() if n.lower() != "model"]
    else:
        layout_names = [scene.viewport_layout_scope] if scene.viewport_layout_scope in scene.doc.layout_names() else []

    fallback_loc = bbox_center(scene.core_bbox) if scene.core_bbox else (0.0, 0.0)

    for lname in layout_names:
        layout = scene.doc.layouts.get(lname)
        unlocked_handles: list[str] = []
        for vp in layout:
            if vp.dxftype() != "VIEWPORT":
                continue
            vp_id = int(vp.dxf.get("id", 0))
            status = int(vp.dxf.get("status", 0))
            if vp_id <= 1 or status <= 0:
                continue
            h = float(vp.dxf.get("height", 0.0))
            vh = float(vp.dxf.get("view_height", 0.0))
            flags = int(vp.dxf.get("flags", 0))
            locked = bool(flags & 0x4000)
            if not locked:
                unlocked_handles.append(vp.dxf.handle)
            if h > 1e-6 and vh > 1e-6:
                ratio = vh / h
                if not _is_standard_viewport_scale(ratio):
                    scale_desc = f"1:{ratio:.2f}" if ratio >= 1.0 else f"{1.0 / ratio:.2f}:1"
                    issues.append(
                        _new_issue(
                            "DXF017",
                            "layout-viewport-hygiene",
                            Severity.WARNING,
                            f"Viewport {vp.dxf.handle} in layout '{lname}' uses non-standard scale {scale_desc}",
                            fallback_loc,
                            bbox=None,
                            handles=[vp.dxf.handle],
                            layer=str(vp.dxf.get("layer", "0")),
                            autofixable=False,
                            details={
                                "kind": "non_standard_viewport_scale",
                                "layout": lname,
                                "ratio": round(ratio, 4),
                            },
                        )
                    )
        if unlocked_handles:
            issues.append(
                _new_issue(
                    "DXF017",
                    "layout-viewport-hygiene",
                    Severity.INFO,
                    f"{len(unlocked_handles)} active viewport(s) in layout '{lname}' are unlocked (risk of accidental zoom)",
                    fallback_loc,
                    bbox=None,
                    handles=unlocked_handles[:5],
                    layer="0",
                    autofixable=False,
                    details={
                        "kind": "unlocked_viewport",
                        "layout": lname,
                        "count": len(unlocked_handles),
                    },
                )
            )

    return issues


def _polygon_segments(loop: list[Point2D]) -> list[tuple[Point2D, Point2D]]:
    if len(loop) < 2:
        return []
    segs = [(loop[i], loop[i + 1]) for i in range(len(loop) - 1)]
    if len(loop) >= 3 and dist(loop[-1], loop[0]) > 1e-6:
        segs.append((loop[-1], loop[0]))
    return segs


def check_structural_demolition_conflicts(scene: SceneIndex, config: CheckConfig) -> list[Issue]:
    """DXF018: Flag demolition, cutout, or opening geometry encroaching on protected structural zones.

    Covers load-bearing/shear walls, structural columns, flues, and utility shafts when explicit
    structural and demolition/opening layers are present in the drawing.
    """
    if not config.is_rule_enabled("DXF018") or scene.scale is None:
        return []
    scale = scene.scale

    struct_segs: list[LineRecord] = [
        seg
        for seg in (*scene.all_segments, *scene.block_segments)
        if config.is_protected_structural_layer(seg.layer) and not config.is_demolition_layer(seg.layer)
    ]
    struct_polys: list[tuple[str, str, list[Point2D], BBox]] = []
    for pl in scene.polylines:
        if pl.closed and pl.bbox is not None and config.is_protected_structural_layer(pl.layer) and not config.is_demolition_layer(pl.layer):
            struct_polys.append((pl.handle, pl.layer, pl.vertices, pl.bbox))
    for h_idx, (h_layer, loop) in enumerate(scene.hatch_loops):
        if config.is_protected_structural_layer(h_layer) and not config.is_demolition_layer(h_layer):
            hb = bbox_from_points(loop)
            if hb is not None:
                struct_polys.append((f"HATCH#{h_idx}", h_layer, loop, hb))
                for s_idx, (sa, sb) in enumerate(_polygon_segments(loop)):
                    sbx = bbox_from_points((sa, sb))
                    if sbx is not None and seg_length(sa, sb) > scale.zero_tol:
                        struct_segs.append(
                            LineRecord(f"HATCH#{h_idx}_{s_idx}", h_layer, sa, sb, seg_length(sa, sb), sbx, "HATCH_EDGE", f"HATCH#{h_idx}")
                        )

    if not struct_segs and not struct_polys:
        return []

    s_grid: SpatialGrid[LineRecord] = SpatialGrid(
        choose_cell_size([s.bbox for s in struct_segs] or [p[3] for p in struct_polys], scale.diagonal)
    )
    for seg in struct_segs:
        s_grid.insert(seg.bbox, seg)

    issues: list[Issue] = []
    reported_actors: set[str] = set()

    # 1. Group demolition/cutout segments by parent handle
    demo_groups: dict[str, tuple[str, list[tuple[Point2D, Point2D]], BBox | None]] = {}
    for seg in (*scene.all_segments, *scene.block_segments):
        if not config.is_demolition_layer(seg.layer):
            continue
        cur_ly, cur_segs, cur_box = demo_groups.get(seg.parent_handle, (seg.layer, [], None))
        cur_segs.append((seg.start, seg.end))
        demo_groups[seg.parent_handle] = (cur_ly, cur_segs, bbox_union(cur_box, seg.bbox))
    for h_idx, (h_layer, loop) in enumerate(scene.hatch_loops):
        if not config.is_demolition_layer(h_layer):
            continue
        hb = bbox_from_points(loop)
        if hb is not None:
            demo_groups[f"DEMO_HATCH#{h_idx}"] = (h_layer, _polygon_segments(loop), hb)

    for actor_h, (demo_layer, d_segs, d_box) in demo_groups.items():
        if d_box is None or actor_h in reported_actors:
            continue
        hit_pt: Point2D | None = None
        hit_struct_layer: str = ""
        hit_struct_h: str = ""

        # 1a. Check segment intersections or collinear overlap with protected structural edges
        for s_seg in s_grid.query_bbox(d_box, margin=scale.snap_tol * 2.0):
            for da, db in d_segs:
                ix = segment_segment_intersection(da, db, s_seg.start, s_seg.end, eps=1e-6)
                if ix is not None:
                    hit_pt = ix[0]
                    hit_struct_layer = s_seg.layer
                    hit_struct_h = s_seg.parent_handle
                    break
                ov = collinear_overlap_info(
                    da, db, s_seg.start, s_seg.end,
                    angle_tol_deg=max(scale.collinear_angle_deg, 1.0),
                    dist_tol=max(scale.collinear_dist_tol, scale.snap_tol * 4.0),
                    min_overlap=scale.snap_tol * 2.0,
                )
                if ov is not None:
                    hit_pt = ov[1]
                    hit_struct_layer = s_seg.layer
                    hit_struct_h = s_seg.parent_handle
                    break
            if hit_pt is not None:
                break

        # 1b. Check demolition geometry sitting inside a closed structural wall/column/flue polygon
        if hit_pt is None and d_segs:
            sample_pts = [midpoint(a, b) for a, b in d_segs[:12]]
            for sh, sly, spoly, sbox in struct_polys:
                if not (d_box[2] < sbox[0] or sbox[2] < d_box[0] or d_box[3] < sbox[1] or sbox[3] < d_box[1]):
                    for pt in sample_pts:
                        if point_in_polygon(pt, spoly):
                            hit_pt = pt
                            hit_struct_layer = sly
                            hit_struct_h = sh
                            break
                if hit_pt is not None:
                    break

        if hit_pt is not None:
            reported_actors.add(actor_h)
            issues.append(
                _new_issue(
                    "DXF018",
                    "structural-demolition-conflict",
                    Severity.ERROR,
                    f"Demolition/cutout on '{demo_layer}' encroaches on protected structural layer '{hit_struct_layer}'",
                    hit_pt,
                    bbox=d_box,
                    handles=[actor_h, hit_struct_h],
                    layer=demo_layer,
                    autofixable=False,
                    details={
                        "kind": "demolition_on_structure",
                        "demo_layer": demo_layer,
                        "structural_layer": hit_struct_layer,
                    },
                )
            )

    # 2. Detect door/opening objects strictly piercing through an intact protected structural line
    opening_groups: dict[str, tuple[str, list[tuple[Point2D, Point2D]], BBox | None]] = {}
    for seg in (*scene.all_segments, *scene.block_segments):
        u_ly = seg.layer.upper()
        is_opening = config.is_door_layer(seg.layer) or any(k in u_ly for k in ("WINDOW", "OPENING", "门", "窗", "洞"))
        if not is_opening or config.is_protected_structural_layer(seg.layer) or config.is_demolition_layer(seg.layer):
            continue
        cur_ly, cur_segs, cur_box = opening_groups.get(seg.parent_handle, (seg.layer, [], None))
        cur_segs.append((seg.start, seg.end))
        opening_groups[seg.parent_handle] = (cur_ly, cur_segs, bbox_union(cur_box, seg.bbox))

    for actor_h, (op_layer, o_segs, o_box) in opening_groups.items():
        if o_box is None or actor_h in reported_actors or not o_segs:
            continue
        ow = o_box[2] - o_box[0]
        oh = o_box[3] - o_box[1]
        if min(ow, oh) <= scale.snap_tol:
            continue
        o_verts = [p for seg in o_segs for p in seg]
        pen_tol = max(scale.snap_tol * 4.0, min(ow, oh) * 0.08, scale.diagonal * 0.0015)

        for s_seg in s_grid.query_bbox(o_box):
            cross_pts: list[Point2D] = []
            for oa, ob in o_segs:
                hit = segment_segment_intersection(s_seg.start, s_seg.end, oa, ob, eps=1e-6)
                # Ignore clean doorway jamb touches right at the ends of a broken wall segment
                if hit is not None and 0.02 < hit[1] < 0.98:
                    cross_pts.append(hit[0])
            if not cross_pts:
                continue
            signed_vals = [signed_distance_to_line(v, s_seg.start, s_seg.end) for v in o_verts]
            pen_depth = min(max(0.0, -min(signed_vals)), max(0.0, max(signed_vals)))
            if pen_depth > pen_tol:
                reported_actors.add(actor_h)
                cx = sum(p[0] for p in cross_pts) / len(cross_pts)
                cy = sum(p[1] for p in cross_pts) / len(cross_pts)
                issues.append(
                    _new_issue(
                        "DXF018",
                        "structural-demolition-conflict",
                        Severity.ERROR,
                        f"Opening/door on '{op_layer}' cuts across intact structural element on '{s_seg.layer}'",
                        (cx, cy),
                        bbox=o_box,
                        handles=[actor_h, s_seg.parent_handle],
                        layer=op_layer,
                        autofixable=False,
                        details={
                            "kind": "opening_pierces_structure",
                            "opening_layer": op_layer,
                            "structural_layer": s_seg.layer,
                            "penetration": round(pen_depth, 2),
                        },
                    )
                )
                break

    return issues


def check_near_orthogonal_skew(scene: SceneIndex, config: CheckConfig) -> list[Issue]:
    """DXF019: Detect accidentally crooked lines deviating slightly (0.05-1.0 deg) from H/V."""
    if not config.is_rule_enabled("DXF019") or scene.scale is None:
        return []
    scale = scene.scale
    min_len = max(scale.diagonal * 0.015, scale.gap_tol * 4.0)
    min_drift = max(scale.snap_tol * 2.0, 1e-3)

    candidates: list[tuple[LineRecord, float, float, float, str]] = []
    # (rec, skew_deg, signed_mod90, drift, axis)
    for seg in scene.all_segments:
        if seg.source_type not in ("LINE", "POLYLINE_EDGE") or seg.is_dashed:
            continue
        if seg.length < min_len:
            continue
        ly = seg.layer
        if (
            config.is_annotation_layer(ly)
            or config.is_background_layer(ly)
            or config.is_furniture_layer(ly)
            or config.is_door_layer(ly)
            or config.is_frame_layer(ly)
            or config.is_slope_or_site_layer(ly)
        ):
            continue
        dx = seg.end[0] - seg.start[0]
        dy = seg.end[1] - seg.start[1]
        ang_abs = math.degrees(math.atan2(abs(dy), abs(dx)))  # [0, 90]
        skew_h = ang_abs
        skew_v = 90.0 - ang_abs
        if skew_h <= skew_v:
            skew = skew_h
            axis = "horizontal"
        else:
            skew = skew_v
            axis = "vertical"
        if not (0.05 <= skew <= 1.0):
            continue
        drift = seg.length * math.sin(math.radians(skew))
        if drift <= min_drift:
            continue
        signed_mod90 = math.degrees(math.atan2(dy, dx)) % 90.0
        candidates.append((seg, skew, signed_mod90, drift, axis))

    if not candidates:
        return []

    # Guard against intentionally rotated building wings / survey north angles:
    # if >= 4 long lines share the same signed angle within 0.08 deg, treat as intentional rotation.
    issues: list[Issue] = []
    reported_parents: set[str] = set()
    for seg, skew, sm90, drift, axis in candidates:
        same_angle_cnt = sum(
            1
            for _, _, other_a, _, _ in candidates
            if min(abs(sm90 - other_a), 90.0 - abs(sm90 - other_a)) <= 0.08
        )
        if same_angle_cnt >= 4:
            continue
        if seg.parent_handle in reported_parents:
            continue
        reported_parents.add(seg.parent_handle)
        issues.append(
            _new_issue(
                "DXF019",
                "near-orthogonal-skew",
                Severity.WARNING,
                f"Near-{axis} segment skewed by {skew:.2f} deg (drift={drift:.2f} units) on layer '{seg.layer}'",
                midpoint(seg.start, seg.end),
                bbox=seg.bbox,
                handles=[seg.parent_handle],
                layer=seg.layer,
                autofixable=False,
                details={
                    "axis": axis,
                    "skew_deg": round(skew, 3),
                    "drift": round(drift, 3),
                    "length": round(seg.length, 2),
                },
            )
        )

    return issues


def check_mirrored_text_or_blocks(scene: SceneIndex, config: CheckConfig) -> list[Issue]:
    """DXF020: Detect mirrored/upside-down TEXT/MTEXT and negatively-scaled text-bearing INSERT blocks."""
    if not config.is_rule_enabled("DXF020"):
        return []
    issues: list[Issue] = []

    for ent in scene.entities:
        dt = ent.dxftype()
        handle = ent.dxf.handle
        layer = str(ent.dxf.get("layer", "0"))
        if dt == "TEXT":
            gen_flag = int(ent.dxf.get("text_generation_flag", 0))
            if gen_flag & 6:
                mode = "backward+upside-down" if (gen_flag & 6) == 6 else ("backward" if (gen_flag & 2) else "upside-down")
                b = scene.entity_bboxes.get(handle)
                loc = bbox_center(b) if b is not None else (float(ent.dxf.insert.x), float(ent.dxf.insert.y))
                preview = clean_cad_text(str(ent.dxf.get("text", "")), is_mtext=False).strip()[:24]
                issues.append(
                    _new_issue(
                        "DXF020",
                        "mirrored-text-or-block",
                        Severity.WARNING,
                        f"Mirrored TEXT '{preview}' ({mode}) on layer '{layer}'",
                        loc,
                        bbox=b,
                        handles=[handle],
                        layer=layer,
                        autofixable=False,
                        details={"kind": "mirrored_text", "mode": mode, "text": preview},
                    )
                )
        elif dt == "MTEXT":
            try:
                ext = ent.dxf.extrusion
                if float(ext.z) < -0.5:
                    b = scene.entity_bboxes.get(handle)
                    loc = bbox_center(b) if b is not None else (float(ent.dxf.insert.x), float(ent.dxf.insert.y))
                    preview = clean_cad_text(ent.plain_text(), is_mtext=True).replace("\n", " ").strip()[:24]
                    issues.append(
                        _new_issue(
                            "DXF020",
                            "mirrored-text-or-block",
                            Severity.WARNING,
                            f"Flipped/mirrored MTEXT '{preview}' (inverted extrusion Z) on layer '{layer}'",
                            loc,
                            bbox=b,
                            handles=[handle],
                            layer=layer,
                            autofixable=False,
                            details={"kind": "flipped_mtext", "text": preview},
                        )
                    )
            except Exception:
                pass

    for ins in scene.inserts:
        if ins.has_text and (ins.xscale < 0.0 or ins.yscale < 0.0):
            issues.append(
                _new_issue(
                    "DXF020",
                    "mirrored-text-or-block",
                    Severity.WARNING,
                    f"Mirrored block INSERT '{ins.block_name}' contains text (xscale={ins.xscale:.2g}, yscale={ins.yscale:.2g}) on '{ins.layer}'",
                    bbox_center(ins.bbox),
                    bbox=ins.bbox,
                    handles=[ins.handle],
                    layer=ins.layer,
                    autofixable=False,
                    details={
                        "kind": "mirrored_text_block",
                        "block_name": ins.block_name,
                        "xscale": round(ins.xscale, 4),
                        "yscale": round(ins.yscale, 4),
                    },
                )
            )

    return issues


_CIRCLE_SKIP_LAYER_HINTS = (
    "BUBBLE",
    "TAG",
    "SYMBOL",
    "SIGN",
    "COLUMN",
    "COLM",
    "BOLT",
    "TREE",
    "PLANT",
    "标",
    "符",
    "轴",
    "树",
    "绿",
)


def check_hole_interference_or_thin_wall(scene: SceneIndex, config: CheckConfig) -> list[Issue]:
    """DXF021: Basic 2D DFM check for overlapping non-concentric holes, thin webs, and edge breakouts."""
    if not config.is_rule_enabled("DXF021") or scene.scale is None or not scene.circles:
        return []
    scale = scene.scale

    # Filter out architectural bubbles, tags, furniture, and annotation circles
    part_circles: list[CircleRecord] = []
    for c in scene.circles:
        ly = c.layer
        u_ly = ly.upper()
        if (
            config.is_annotation_layer(ly)
            or config.is_background_layer(ly)
            or config.is_furniture_layer(ly)
            or config.is_door_layer(ly)
            or config.is_frame_layer(ly)
            or config.is_slope_or_site_layer(ly)
            or any(h in u_ly for h in _CIRCLE_SKIP_LAYER_HINTS)
        ):
            continue
        # Skip grid bubbles / tag circles that enclose a text label
        if any(
            point_to_bbox_distance(c.center, t.bbox) <= c.radius * 0.4
            and bbox_diagonal(t.bbox) < c.radius * 2.1
            for t in scene.texts
        ):
            continue
        part_circles.append(c)

    if not part_circles:
        return []

    issues: list[Issue] = []

    # 1. Pairwise non-concentric circle overlap or paper-thin web on the same layer
    by_layer: dict[str, list[CircleRecord]] = defaultdict(list)
    for c in part_circles:
        by_layer[c.layer].append(c)

    for layer, clist in by_layer.items():
        if len(clist) >= 2:
            cgrid: SpatialGrid[int] = SpatialGrid(choose_cell_size([c.bbox for c in clist], scale.diagonal))
            for idx, c in enumerate(clist):
                cgrid.insert(c.bbox, idx)

            thin_limit_global = scale.diagonal * 0.006
            for i, ca in enumerate(clist):
                margin = max(ca.radius * 0.2, thin_limit_global)
                for j in cgrid.query_bbox(ca.bbox, margin=margin):
                    if j <= i:
                        continue
                    cb = clist[j]
                    cd = dist(ca.center, cb.center)
                    min_r = min(ca.radius, cb.radius)
                    # Skip concentric circles (counterbores, tapped holes, pipes) and exact duplicates (DXF002)
                    if cd <= max(scale.snap_tol * 2.0, min_r * 0.05):
                        continue
                    clearance = max(scale.snap_tol * 2.0, min_r * 0.03)
                    r_sum = ca.radius + cb.radius
                    r_diff = abs(ca.radius - cb.radius)

                    if r_diff + clearance < cd < r_sum - clearance:
                        issues.append(
                            _new_issue(
                                "DXF021",
                                "hole-interference-or-thin-wall",
                                Severity.ERROR,
                                f"Overlapping non-concentric holes (r={ca.radius:.2f}, r={cb.radius:.2f}) intersect on '{layer}'",
                                midpoint(ca.center, cb.center),
                                bbox=bbox_union(ca.bbox, cb.bbox),
                                handles=[ca.handle, cb.handle],
                                layer=layer,
                                autofixable=False,
                                details={
                                    "kind": "hole_overlap",
                                    "r1": round(ca.radius, 3),
                                    "r2": round(cb.radius, 3),
                                    "center_dist": round(cd, 3),
                                },
                            )
                        )
                    else:
                        web = cd - r_sum
                        thin_thresh = min(min_r * 0.12, thin_limit_global)
                        if scale.snap_tol < web < thin_thresh:
                            issues.append(
                                _new_issue(
                                    "DXF021",
                                    "hole-interference-or-thin-wall",
                                    Severity.WARNING,
                                    f"Thin wall web ({web:.2f} units) between adjacent holes on layer '{layer}'",
                                    midpoint(ca.center, cb.center),
                                    bbox=bbox_union(ca.bbox, cb.bbox),
                                    handles=[ca.handle, cb.handle],
                                    layer=layer,
                                    autofixable=False,
                                    details={
                                        "kind": "thin_hole_web",
                                        "web_thickness": round(web, 3),
                                        "r1": round(ca.radius, 3),
                                        "r2": round(cb.radius, 3),
                                    },
                                )
                            )

    # 2. Hole circle breaking strictly through a continuous part edge on the same layer
    for c in part_circles:
        clearance = max(scale.snap_tol * 2.5, c.radius * 0.04)
        ep_ring_tol = max(scale.snap_tol * 3.0, c.radius * 0.05)
        for seg in scene.seg_grid.query_bbox(c.bbox):
            if seg.layer != c.layer or seg.is_dashed or seg.source_type not in ("LINE", "POLYLINE_EDGE"):
                continue
            proj, d_min, _, _ = point_to_segment_projection(c.center, seg.start, seg.end)
            d0 = dist(c.center, seg.start)
            d1 = dist(c.center, seg.end)
            # Must pass strictly inside the hole AND extend strictly outside it
            if d_min >= c.radius - clearance or max(d0, d1) <= c.radius + clearance:
                continue
            # Ignore clean slot/boss/chord lines whose endpoints terminate right on the circle boundary
            if abs(d0 - c.radius) <= ep_ring_tol or abs(d1 - c.radius) <= ep_ring_tol:
                continue
            issues.append(
                _new_issue(
                    "DXF021",
                    "hole-interference-or-thin-wall",
                    Severity.ERROR,
                    f"Circle/hole (r={c.radius:.2f}) breaks through part edge on layer '{c.layer}'",
                    proj,
                    bbox=c.bbox,
                    handles=[c.handle, seg.parent_handle],
                    layer=c.layer,
                    autofixable=False,
                    details={
                        "kind": "hole_edge_breakout",
                        "radius": round(c.radius, 3),
                        "penetration": round(c.radius - d_min, 3),
                    },
                )
            )
            break

    return issues


ALL_RULE_CHECKS = (
    check_zero_length_entities,
    check_duplicate_entities,
    check_collinear_overlaps,
    check_open_contour_gaps,
    check_dangling_spurs,
    check_text_geometry_collisions,
    check_text_overlaps,
    check_spatial_outliers,
    check_layer_hygiene,
    check_furniture_wall_overlaps,
    check_door_swing_interferences,
    check_non_coplanar_z,
    check_external_or_proxy_dependencies,
    check_dimension_overrides,
    check_non_plot_and_construction_entities,
    check_self_intersecting_polylines,
    check_layout_viewports,
    check_structural_demolition_conflicts,
    check_near_orthogonal_skew,
    check_mirrored_text_or_blocks,
    check_hole_interference_or_thin_wall,
)


def compute_health_score(issues: list[Issue]) -> int:
    """Compute a 0..100 drawing health score from detected issues."""
    penalty = 0
    for issue in issues:
        if issue.severity == Severity.ERROR:
            penalty += 16
        elif issue.severity == Severity.WARNING:
            penalty += 8
        else:
            penalty += 2
    return max(0, 100 - penalty)
