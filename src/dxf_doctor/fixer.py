"""Deterministic, conservative autofixer for DXF geometry and label defects."""

from __future__ import annotations

import math
from collections import defaultdict
from pathlib import Path

from ezdxf.document import Drawing
from ezdxf.entities import DXFGraphic

from dxf_doctor.checker import diagnose_document
from dxf_doctor.dwg import is_dwg_path, load_cad_document, save_cad_document
from dxf_doctor.geometry import (
    TextGeometry,
    bbox_center,
    bbox_intersects,
    circle_stroke_intersects_bbox,
    collinear_overlap_info,
    dist,
    extract_text_geometry,
    midpoint,
    point_to_segment_projection,
    seg_length,
    segment_intersects_quad,
)
from dxf_doctor.i18n import localize_actions
from dxf_doctor.models import BBox, CheckConfig, FixAction, FixReport
from dxf_doctor.rules import (
    SceneIndex,
    build_scene_index,
    check_dangling_spurs,
    check_duplicate_entities,
    check_non_coplanar_z,
    check_open_contour_gaps,
    check_text_geometry_collisions,
    check_text_overlaps,
    check_zero_length_entities,
)
from dxf_doctor.spatial import SpatialGrid, choose_cell_size


def _handle_map(doc: Drawing) -> dict[str, DXFGraphic]:
    return {ent.dxf.handle: ent for ent in doc.modelspace()}


def _live_subset(doc: Drawing, allowed_handles: set[str] | None) -> list[DXFGraphic] | None:
    if allowed_handles is None:
        return None
    return [ent for ent in doc.modelspace() if ent.dxf.handle in allowed_handles]


def _fix_zero_length(
    doc: Drawing,
    config: CheckConfig,
    allowed_handles: set[str] | None = None,
) -> list[FixAction]:
    """Pass 1: Remove degenerate entities and consecutive duplicate polyline vertices."""
    if not config.is_rule_enabled("DXF001"):
        return []
    scene = build_scene_index(doc, config, entities=_live_subset(doc, allowed_handles))
    if scene.scale is None:
        return []
    issues = check_zero_length_entities(scene, config)
    if not issues:
        return []

    msp = doc.modelspace()
    by_handle = _handle_map(doc)
    actions: list[FixAction] = []
    tol = scene.scale.zero_tol

    for issue in issues:
        if not issue.handles:
            continue
        handle = issue.handles[0]
        ent = by_handle.get(handle)
        if ent is None:
            continue

        if "duplicate_vertices" in issue.details and ent.dxftype() == "LWPOLYLINE":
            pts = list(ent.get_points("xyseb"))
            cleaned = [pts[0]]
            for p in pts[1:]:
                if dist((p[0], p[1]), (cleaned[-1][0], cleaned[-1][1])) > tol:
                    cleaned.append(p)
            if len(cleaned) >= 2:
                ent.set_points(cleaned, format="xyseb")
                actions.append(
                    FixAction(
                        rule="DXF001",
                        action="clean_duplicate_vertices",
                        description=f"Removed {len(pts) - len(cleaned)} duplicate vertex/vertices from LWPOLYLINE {handle}",
                        location=issue.location,
                        handles=[handle],
                        layer=issue.layer,
                        details={"removed_vertices": len(pts) - len(cleaned)},
                    )
                )
                continue

        msp.delete_entity(ent)
        actions.append(
            FixAction(
                rule="DXF001",
                action="delete_zero_length",
                description=f"Deleted degenerate {ent.dxftype()} {handle} on layer '{issue.layer}'",
                location=issue.location,
                handles=[handle],
                layer=issue.layer,
                details={"dxftype": ent.dxftype()},
            )
        )

    return actions


def _fix_duplicates(
    doc: Drawing,
    config: CheckConfig,
    allowed_handles: set[str] | None = None,
) -> list[FixAction]:
    """Pass 2: Delete same-layer duplicate entities, retaining the earliest copy."""
    if not config.is_rule_enabled("DXF002"):
        return []
    scene = build_scene_index(doc, config, entities=_live_subset(doc, allowed_handles))
    if scene.scale is None:
        return []
    issues = check_duplicate_entities(scene, config)
    if not issues:
        return []

    msp = doc.modelspace()
    by_handle = _handle_map(doc)
    deleted: set[str] = set()
    actions: list[FixAction] = []

    for issue in issues:
        if not issue.autofixable:
            continue
        dup_handle = issue.details.get("duplicate_handle")
        if not dup_handle or dup_handle in deleted:
            continue
        ent = by_handle.get(dup_handle)
        if ent is None:
            continue
        msp.delete_entity(ent)
        deleted.add(dup_handle)
        actions.append(
            FixAction(
                rule="DXF002",
                action="remove_duplicate",
                description=f"Removed duplicate {ent.dxftype()} {dup_handle} on layer '{issue.layer}'",
                location=issue.location,
                handles=list(issue.handles),
                layer=issue.layer,
                details={"dxftype": ent.dxftype(), "duplicate_handle": dup_handle},
            )
        )

    return actions


def _fix_collinear_overlaps(
    doc: Drawing,
    config: CheckConfig,
    allowed_handles: set[str] | None = None,
) -> list[FixAction]:
    """Pass 3: Merge overlapping collinear LINEs sharing layer, color, and linetype."""
    if not config.is_rule_enabled("DXF003"):
        return []
    actions: list[FixAction] = []

    # Iterate to fixed point in case 3+ segments overlap in a chain
    for _ in range(8):
        scene = build_scene_index(doc, config, entities=_live_subset(doc, allowed_handles))
        if scene.scale is None or len(scene.lines) < 2:
            break
        scale = scene.scale
        by_handle = _handle_map(doc)
        msp = doc.modelspace()

        # Partition lines by (layer, color, linetype) so visual styling is preserved
        groups: dict[tuple[str, int, str], list[int]] = defaultdict(list)
        for idx, rec in enumerate(scene.lines):
            ent = by_handle.get(rec.handle)
            if ent is None:
                continue
            key = (
                rec.layer,
                int(ent.dxf.get("color", 256)),
                str(ent.dxf.get("linetype", "BYLAYER")),
            )
            groups[key].append(idx)

        merged_this_round = False
        for (layer, _, _), indices in groups.items():
            if len(indices) < 2:
                continue
            # Build connected components via spatial grid -> O(N)
            ggrid: SpatialGrid[int] = SpatialGrid(
                choose_cell_size([scene.lines[idx].bbox for idx in indices], scale.diagonal)
            )
            for idx in indices:
                ggrid.insert(scene.lines[idx].bbox, idx)

            adj: dict[int, set[int]] = defaultdict(set)
            for i in indices:
                la = scene.lines[i]
                for j in ggrid.query_bbox(la.bbox, margin=scale.collinear_dist_tol):
                    if j <= i:
                        continue
                    lb = scene.lines[j]
                    ov = collinear_overlap_info(
                        la.start,
                        la.end,
                        lb.start,
                        lb.end,
                        angle_tol_deg=scale.collinear_angle_deg,
                        dist_tol=scale.collinear_dist_tol,
                        min_overlap=scale.snap_tol * 2.0,
                    )
                    if ov is not None:
                        adj[i].add(j)
                        adj[j].add(i)

            visited: set[int] = set()
            for start_idx in list(adj.keys()):
                if start_idx in visited:
                    continue
                comp: list[int] = []
                stack = [start_idx]
                visited.add(start_idx)
                while stack:
                    cur = stack.pop()
                    comp.append(cur)
                    for nxt in adj[cur]:
                        if nxt not in visited:
                            visited.add(nxt)
                            stack.append(nxt)
                if len(comp) < 2:
                    continue

                comp_lines = [scene.lines[c] for c in comp]
                # Use longest line as reference axis
                ref = max(comp_lines, key=lambda r: r.length)
                ux = (ref.end[0] - ref.start[0]) / ref.length
                uy = (ref.end[1] - ref.start[1]) / ref.length

                all_pts = [p for r in comp_lines for p in (r.start, r.end)]
                proj_vals = [((p[0] - ref.start[0]) * ux + (p[1] - ref.start[1]) * uy) for p in all_pts]
                s_min = min(proj_vals)
                s_max = max(proj_vals)
                new_start = (ref.start[0] + s_min * ux, ref.start[1] + s_min * uy)
                new_end = (ref.start[0] + s_max * ux, ref.start[1] + s_max * uy)

                keep = comp_lines[0]
                keep_ent = by_handle.get(keep.handle)
                if keep_ent is None:
                    continue
                z_start = float(keep_ent.dxf.start.z)
                z_end = float(keep_ent.dxf.end.z)
                keep_ent.dxf.start = (new_start[0], new_start[1], z_start)
                keep_ent.dxf.end = (new_end[0], new_end[1], z_end)

                removed_handles: list[str] = []
                for other in comp_lines[1:]:
                    other_ent = by_handle.get(other.handle)
                    if other_ent is not None:
                        msp.delete_entity(other_ent)
                        removed_handles.append(other.handle)

                merged_this_round = True
                actions.append(
                    FixAction(
                        rule="DXF003",
                        action="merge_collinear",
                        description=(
                            f"Merged {len(comp_lines)} overlapping collinear LINEs into {keep.handle} "
                            f"(length={seg_length(new_start, new_end):.2f}) on layer '{layer}'"
                        ),
                        location=midpoint(new_start, new_end),
                        handles=[keep.handle, *removed_handles],
                        layer=layer,
                        details={
                            "merged_count": len(comp_lines),
                            "merged_length": round(seg_length(new_start, new_end), 4),
                        },
                    )
                )

        if not merged_this_round:
            break

    return actions


def _fix_open_gaps(
    doc: Drawing,
    config: CheckConfig,
    allowed_handles: set[str] | None = None,
) -> list[FixAction]:
    """Pass 4: Close micro-gaps on polylines, snap corner gaps, and extend T-undershoots."""
    if not config.is_rule_enabled("DXF004"):
        return []
    scene = build_scene_index(doc, config, entities=_live_subset(doc, allowed_handles))
    if scene.scale is None:
        return []
    issues = check_open_contour_gaps(scene, config)
    if not issues:
        return []

    by_handle = _handle_map(doc)
    actions: list[FixAction] = []
    touched_endpoints: set[tuple[str, int]] = set()

    for issue in issues:
        kind = issue.details.get("kind")

        if kind in ("open_polyline_gap", "unflagged_closed_polyline"):
            handle = issue.handles[0]
            ent = by_handle.get(handle)
            if ent is None:
                continue
            if ent.dxftype() == "LWPOLYLINE":
                pts = list(ent.get_points("xyseb"))
                end_gap = dist((pts[0][0], pts[0][1]), (pts[-1][0], pts[-1][1])) if len(pts) >= 3 else 0.0
                # Drop redundant missed-return tail vertex (exact or within gap_tol on straight edges)
                # so closing snaps directly to pts[0] without leaving a micro-stub or skewed return edge.
                no_tail_bulge = len(pts) >= 4 and abs(pts[-2][4]) < 1e-9 and abs(pts[-1][4]) < 1e-9
                if len(pts) >= 3 and (
                    end_gap <= scene.scale.snap_tol
                    or (no_tail_bulge and end_gap <= scene.scale.gap_tol * 1.05)
                ):
                    pts = pts[:-1]
                    ent.set_points(pts, format="xyseb")
                ent.closed = True
                actions.append(
                    FixAction(
                        rule="DXF004",
                        action="close_polyline",
                        description=f"Closed LWPOLYLINE {handle} (gap={float(issue.details.get('gap', 0)):.2f}) on '{issue.layer}'",
                        location=issue.location,
                        handles=[handle],
                        layer=issue.layer,
                        details={"gap": float(issue.details.get("gap", 0.0))},
                    )
                )
            elif ent.dxftype() == "POLYLINE":
                ent.close(True)
                actions.append(
                    FixAction(
                        rule="DXF004",
                        action="close_polyline",
                        description=f"Closed POLYLINE {handle} on layer '{issue.layer}'",
                        location=issue.location,
                        handles=[handle],
                        layer=issue.layer,
                        details={"gap": float(issue.details.get("gap", 0.0))},
                    )
                )

        elif kind == "corner_micro_gap":
            ha, hb = issue.handles[0], issue.handles[1]
            ea = int(issue.details["endpoint_a"])
            eb = int(issue.details["endpoint_b"])
            if (ha, ea) in touched_endpoints or (hb, eb) in touched_endpoints:
                continue
            ent_a = by_handle.get(ha)
            ent_b = by_handle.get(hb)
            if ent_a is None or ent_b is None:
                continue
            tx, ty = issue.details["snap_target"]

            def _set_ep(entity: DXFGraphic, ep_index: int, x: float, y: float) -> None:
                if ep_index == 0:
                    entity.dxf.start = (x, y, float(entity.dxf.start.z))
                else:
                    entity.dxf.end = (x, y, float(entity.dxf.end.z))

            _set_ep(ent_a, ea, tx, ty)
            _set_ep(ent_b, eb, tx, ty)
            touched_endpoints.add((ha, ea))
            touched_endpoints.add((hb, eb))
            actions.append(
                FixAction(
                    rule="DXF004",
                    action="snap_corner_gap",
                    description=f"Snapped corner gap ({float(issue.details['gap']):.2f}) on {ha}/{hb} to ({tx:.1f}, {ty:.1f})",
                    location=(tx, ty),
                    handles=[ha, hb],
                    layer=issue.layer,
                    details={"gap": float(issue.details["gap"])},
                )
            )

        elif kind == "t_junction_undershoot":
            ha = issue.handles[0]
            ep_idx = int(issue.details["endpoint_index"])
            if (ha, ep_idx) in touched_endpoints:
                continue
            ent_a = by_handle.get(ha)
            if ent_a is None:
                continue
            tx, ty = issue.details["extend_target"]
            if ep_idx == 0:
                ent_a.dxf.start = (tx, ty, float(ent_a.dxf.start.z))
            else:
                ent_a.dxf.end = (tx, ty, float(ent_a.dxf.end.z))
            touched_endpoints.add((ha, ep_idx))
            actions.append(
                FixAction(
                    rule="DXF004",
                    action="extend_to_junction",
                    description=f"Extended LINE {ha} by {float(issue.details['gap']):.2f} units to T-junction",
                    location=(tx, ty),
                    handles=list(issue.handles),
                    layer=issue.layer,
                    details={"gap": float(issue.details["gap"])},
                )
            )

    return actions


def _fix_dangling_spurs(
    doc: Drawing,
    config: CheckConfig,
    allowed_handles: set[str] | None = None,
) -> list[FixAction]:
    """Pass 5: Trim corner overshoot stubs and remove completely isolated micro-spurs."""
    if not config.is_rule_enabled("DXF005"):
        return []
    scene = build_scene_index(doc, config, entities=_live_subset(doc, allowed_handles))
    if scene.scale is None:
        return []
    issues = check_dangling_spurs(scene, config)
    if not issues:
        return []

    msp = doc.modelspace()
    by_handle = _handle_map(doc)
    actions: list[FixAction] = []

    for issue in issues:
        kind = issue.details.get("kind")
        if kind == "corner_overshoot":
            handle = issue.handles[0]
            ent = by_handle.get(handle)
            if ent is None or ent.dxftype() != "LINE":
                continue
            ep_idx = int(issue.details["endpoint_index"])
            tx, ty = issue.details["trim_target"]
            if ep_idx == 0:
                ent.dxf.start = (tx, ty, float(ent.dxf.start.z))
            else:
                ent.dxf.end = (tx, ty, float(ent.dxf.end.z))
            actions.append(
                FixAction(
                    rule="DXF005",
                    action="trim_overshoot",
                    description=f"Trimmed {float(issue.details['stub_length']):.2f} unit overshoot stub on LINE {handle}",
                    location=(tx, ty),
                    handles=list(issue.handles),
                    layer=issue.layer,
                    details={"stub_length": float(issue.details["stub_length"])},
                )
            )

        elif kind == "isolated_micro_spur":
            handle = issue.handles[0]
            ent = by_handle.get(handle)
            if ent is None:
                continue
            msp.delete_entity(ent)
            actions.append(
                FixAction(
                    rule="DXF005",
                    action="prune_micro_spur",
                    description=f"Removed isolated micro-line {handle} (len={float(issue.details['length']):.2f})",
                    location=issue.location,
                    handles=[handle],
                    layer=issue.layer,
                    details={"length": float(issue.details["length"])},
                )
            )

    return actions


def _translated_text_collides(
    tg: TextGeometry,
    dx: float,
    dy: float,
    scene: SceneIndex,
    config: CheckConfig,
    other_text_boxes: dict[str, BBox],
    margin: float,
    *,
    ignore_furniture: bool = False,
) -> bool:
    """Return True if shifting tg by (dx, dy) collides with non-background geometry or other text."""
    quad = tuple((p[0] + dx, p[1] + dy) for p in tg.quad)
    box: BBox = (tg.bbox[0] + dx, tg.bbox[1] + dy, tg.bbox[2] + dx, tg.bbox[3] + dy)
    padded_box: BBox = (box[0] - margin, box[1] - margin, box[2] + margin, box[3] + margin)

    for h, ob in other_text_boxes.items():
        if h == tg.handle:
            continue
        if bbox_intersects(padded_box, ob):
            return True

    for seg in scene.all_geom_seg_grid.query_bbox(padded_box):
        if config.is_background_layer(seg.layer):
            continue
        if ignore_furniture and config.is_furniture_layer(seg.layer):
            continue
        if segment_intersects_quad(seg.start, seg.end, quad):  # type: ignore[arg-type]
            return True
        # Also reject near-touching geometry within small clearance margin
        for corner in quad:
            _, d, _, _ = point_to_segment_projection(corner, seg.start, seg.end)
            if d < margin:
                return True

    for circ in scene.circle_grid.query_bbox(padded_box):
        if config.is_background_layer(circ.layer):
            continue
        if ignore_furniture and config.is_furniture_layer(circ.layer):
            continue
        if circle_stroke_intersects_bbox(circ.center, circ.radius, padded_box):
            return True

    for arc in scene.arc_grid.query_bbox(padded_box):
        if config.is_background_layer(arc.layer):
            continue
        if ignore_furniture and config.is_furniture_layer(arc.layer):
            continue
        if any(segment_intersects_quad(s, e, quad) for s, e in arc.segments):  # type: ignore[arg-type]
            return True

    return False


def _fix_text_collisions(
    doc: Drawing,
    config: CheckConfig,
    allowed_handles: set[str] | None = None,
) -> list[FixAction]:
    """Pass 6: Conservatively nudge colliding or overlapping labels to nearest clean position."""
    if not (config.is_rule_enabled("DXF006") or config.is_rule_enabled("DXF007")):
        return []
    scene = build_scene_index(doc, config, entities=_live_subset(doc, allowed_handles))
    if scene.scale is None or not scene.texts:
        return []

    geom_issues = check_text_geometry_collisions(scene, config)
    overlap_issues = check_text_overlaps(scene, config)
    if not geom_issues and not overlap_issues:
        return []

    targets: list[tuple[str, str, bool]] = []  # (handle, rule_code, hits_structure)
    seen_handles: set[str] = set()
    for iss in geom_issues:
        if not iss.autofixable:
            continue
        h = iss.details.get("text_handle")
        if h and h not in seen_handles:
            seen_handles.add(h)
            targets.append((h, "DXF006", bool(iss.details.get("hits_structure", True))))
    for iss in overlap_issues:
        if not iss.autofixable:
            continue
        h = iss.details.get("move_handle")
        if h and h not in seen_handles:
            seen_handles.add(h)
            targets.append((h, "DXF007", True))

    by_handle = _handle_map(doc)
    text_by_handle = {t.handle: t for t in scene.texts}
    current_boxes: dict[str, BBox] = {t.handle: t.bbox for t in scene.texts}
    actions: list[FixAction] = []

    # 16 compass directions, cardinal axes prioritized for crisp drafting alignment
    angles_deg = (
        90.0,
        270.0,
        0.0,
        180.0,
        45.0,
        135.0,
        225.0,
        315.0,
        22.5,
        67.5,
        112.5,
        157.5,
        202.5,
        247.5,
        292.5,
        337.5,
    )

    for handle, rule_code, hits_structure in targets:
        tg = text_by_handle.get(handle)
        ent = by_handle.get(handle)
        if tg is None or ent is None:
            continue

        h = tg.height
        box_w = tg.bbox[2] - tg.bbox[0]
        box_h = tg.bbox[3] - tg.bbox[1]
        margin = h * 0.45
        max_nudge = max(box_w * 1.25, h * 5.0)
        step_radii = sorted(
            r
            for r in {
                h * 0.6,
                h * 1.0,
                h * 1.45,
                h * 2.0,
                h * 2.7,
                h * 3.6,
                h * 4.8,
                max(box_h * 1.5, h * 1.6),
                max(box_w * 0.55, h * 2.4),
                max(box_w * 0.9, h * 3.8),
                max(box_w * 1.25, h * 5.0),
            }
            if r <= max_nudge + 1e-6
        )

        chosen: tuple[float, float] | None = None
        for r in step_radii:
            for deg in angles_deg:
                rad = math.radians(deg)
                dx = r * math.cos(rad)
                dy = r * math.sin(rad)
                if not _translated_text_collides(tg, dx, dy, scene, config, current_boxes, margin):
                    chosen = (dx, dy)
                    break
            if chosen is not None:
                break

        # Fallback for densely furnished rooms: clear walls/structure without teleporting out of the room
        if chosen is None and hits_structure:
            fallback_cap = max(box_w * 0.85, h * 3.2)
            for r in step_radii:
                if r > fallback_cap:
                    break
                for deg in angles_deg:
                    rad = math.radians(deg)
                    dx = r * math.cos(rad)
                    dy = r * math.sin(rad)
                    if not _translated_text_collides(
                        tg,
                        dx,
                        dy,
                        scene,
                        config,
                        current_boxes,
                        margin,
                        ignore_furniture=True,
                    ):
                        chosen = (dx, dy)
                        break
                if chosen is not None:
                    break

        if chosen is not None:
            dx, dy = chosen
            ent.translate(dx, dy, 0.0)
            updated = extract_text_geometry(ent, doc=doc)
            if updated is not None:
                current_boxes[handle] = updated.bbox
                new_loc = bbox_center(updated.bbox)
                new_bbox = [round(v, 3) for v in updated.bbox]
            else:
                new_loc = (tg.anchor[0] + dx, tg.anchor[1] + dy)
                new_bbox = None
            preview = tg.content.replace("\n", " ")[:24]
            actions.append(
                FixAction(
                    rule=rule_code,
                    action="nudge_text",
                    description=f"Nudged '{preview}' by ({dx:+.1f}, {dy:+.1f}) to clear collision",
                    location=new_loc,
                    handles=[handle],
                    layer=tg.layer,
                    details={"text": preview, "dx": round(dx, 3), "dy": round(dy, 3), "bbox": new_bbox},
                )
            )

    return actions


def _fix_non_coplanar_z(
    doc: Drawing,
    config: CheckConfig,
    allowed_handles: set[str] | None = None,
) -> list[FixAction]:
    """Flatten 2.5D dirty non-zero Z elevations to Z=0.0 on 2D drawings."""
    if not config.is_rule_enabled("DXF012"):
        return []
    scene = build_scene_index(doc, config, entities=_live_subset(doc, allowed_handles))
    issues = check_non_coplanar_z(scene, config)
    if not issues:
        return []

    by_handle = _handle_map(doc)
    actions: list[FixAction] = []
    flattened_handles: set[str] = set()

    for issue in issues:
        count = 0
        for h in issue.handles:
            if h in flattened_handles:
                continue
            ent = by_handle.get(h)
            if ent is None:
                continue
            dt = ent.dxftype()
            if dt == "LINE":
                ent.dxf.start = (float(ent.dxf.start.x), float(ent.dxf.start.y), 0.0)
                ent.dxf.end = (float(ent.dxf.end.x), float(ent.dxf.end.y), 0.0)
            elif dt == "LWPOLYLINE":
                ent.dxf.elevation = 0.0
            elif dt == "POLYLINE":
                for v in ent.vertices:
                    v.dxf.location = (float(v.dxf.location.x), float(v.dxf.location.y), 0.0)
            elif dt in ("CIRCLE", "ARC", "ELLIPSE"):
                ent.dxf.center = (float(ent.dxf.center.x), float(ent.dxf.center.y), 0.0)
            elif dt in ("TEXT", "MTEXT", "INSERT"):
                ent.dxf.insert = (float(ent.dxf.insert.x), float(ent.dxf.insert.y), 0.0)
                if dt == "TEXT" and ent.dxf.hasattr("align_point"):
                    ap = ent.dxf.align_point
                    ent.dxf.align_point = (float(ap.x), float(ap.y), 0.0)
            else:
                continue
            flattened_handles.add(h)
            count += 1

        if count > 0:
            actions.append(
                FixAction(
                    rule="DXF012",
                    action="flatten_z",
                    description=f"Flattened {count} non-coplanar entity/entities on layer '{issue.layer}' to Z=0",
                    location=issue.location,
                    handles=list(issue.handles[:10]),
                    layer=issue.layer,
                    details={"flattened_count": count},
                )
            )
    return actions


def fix_entity_subset(
    doc: Drawing,
    config: CheckConfig,
    allowed_handles: set[str] | None = None,
) -> list[FixAction]:
    """Apply all deterministic autofix passes to modelspace (or a single sheet handle subset)."""
    actions: list[FixAction] = []
    actions.extend(_fix_non_coplanar_z(doc, config, allowed_handles))
    actions.extend(_fix_zero_length(doc, config, allowed_handles))
    actions.extend(_fix_duplicates(doc, config, allowed_handles))
    actions.extend(_fix_collinear_overlaps(doc, config, allowed_handles))
    actions.extend(_fix_open_gaps(doc, config, allowed_handles))
    actions.extend(_fix_dangling_spurs(doc, config, allowed_handles))
    actions.extend(_fix_text_collisions(doc, config, allowed_handles))
    return actions


def fix_document(
    doc: Drawing,
    input_path: str = "<memory>",
    output_path: str = "<memory>",
    config: CheckConfig | None = None,
) -> FixReport:
    """Apply all safe deterministic autofixes in place and return before/after FixReport."""
    cfg = config or CheckConfig()
    before = diagnose_document(doc, file_path=input_path, config=cfg)
    actions = fix_entity_subset(doc, cfg)
    localize_actions(actions, cfg.lang)
    after = diagnose_document(doc, file_path=output_path, config=cfg)
    return FixReport(
        input_path=str(input_path),
        output_path=str(output_path),
        before=before,
        after=after,
        actions=actions,
    )


def fix_file(
    input_path: str | Path,
    output_path: str | Path | None = None,
    config: CheckConfig | None = None,
) -> FixReport:
    """Load a DXF or DWG file, apply deterministic autofixes, save fixed file, and return FixReport."""
    src = Path(input_path)
    default_suffix = ".dxf" if is_dwg_path(src) else src.suffix
    dst = Path(output_path) if output_path is not None else src.with_name(f"{src.stem}_fixed{default_suffix}")
    doc = load_cad_document(src)
    report = fix_document(doc, input_path=str(src), output_path=str(dst), config=config)
    save_cad_document(doc, dst)
    return report
