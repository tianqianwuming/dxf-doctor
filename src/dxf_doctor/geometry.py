"""2D computational geometry primitives and DXF entity geometry extraction."""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ezdxf.entities import DXFGraphic

from dxf_doctor.models import BBox, Point2D

if TYPE_CHECKING:
    from ezdxf.document import Drawing


def dist(p1: Point2D, p2: Point2D) -> float:
    return math.hypot(p2[0] - p1[0], p2[1] - p1[1])


def midpoint(p1: Point2D, p2: Point2D) -> Point2D:
    return ((p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5)


def seg_length(a: Point2D, b: Point2D) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def bbox_from_points(points: Iterable[Point2D]) -> BBox | None:
    pts = list(points)
    if not pts:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def bbox_union(b1: BBox | None, b2: BBox | None) -> BBox | None:
    if b1 is None:
        return b2
    if b2 is None:
        return b1
    return (min(b1[0], b2[0]), min(b1[1], b2[1]), max(b1[2], b2[2]), max(b1[3], b2[3]))


def bbox_expand(b: BBox, margin: float) -> BBox:
    return (b[0] - margin, b[1] - margin, b[2] + margin, b[3] + margin)


def bbox_center(b: BBox) -> Point2D:
    return ((b[0] + b[2]) * 0.5, (b[1] + b[3]) * 0.5)


def bbox_diagonal(b: BBox) -> float:
    return math.hypot(b[2] - b[0], b[3] - b[1])


def bbox_intersects(b1: BBox, b2: BBox, margin: float = 0.0) -> bool:
    return not (
        b1[2] + margin < b2[0]
        or b2[2] + margin < b1[0]
        or b1[3] + margin < b2[1]
        or b2[3] + margin < b1[1]
    )


def bbox_overlap_area(b1: BBox, b2: BBox) -> float:
    ox = min(b1[2], b2[2]) - max(b1[0], b2[0])
    oy = min(b1[3], b2[3]) - max(b1[1], b2[1])
    if ox <= 0.0 or oy <= 0.0:
        return 0.0
    return ox * oy


def bbox_area(b: BBox) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def point_to_bbox_distance(p: Point2D, b: BBox) -> float:
    dx = max(b[0] - p[0], 0.0, p[0] - b[2])
    dy = max(b[1] - p[1], 0.0, p[1] - b[3])
    return math.hypot(dx, dy)


def point_to_segment_projection(p: Point2D, a: Point2D, b: Point2D) -> tuple[Point2D, float, float, float]:
    """Return (closest_point, distance, t_clamped, t_unclamped)."""
    vx = b[0] - a[0]
    vy = b[1] - a[1]
    len_sq = vx * vx + vy * vy
    if len_sq <= 1e-18:
        return a, dist(p, a), 0.0, 0.0
    t_raw = ((p[0] - a[0]) * vx + (p[1] - a[1]) * vy) / len_sq
    t_clamped = max(0.0, min(1.0, t_raw))
    proj = (a[0] + t_clamped * vx, a[1] + t_clamped * vy)
    return proj, dist(p, proj), t_clamped, t_raw


def line_line_intersection(
    a1: Point2D,
    a2: Point2D,
    b1: Point2D,
    b2: Point2D,
    parallel_eps: float = 1e-9,
) -> tuple[Point2D, float, float] | None:
    """Intersection of two infinite lines (a1->a2) and (b1->b2).

    Returns (point, t_on_a, u_on_b) or None if parallel.
    """
    dax = a2[0] - a1[0]
    day = a2[1] - a1[1]
    dbx = b2[0] - b1[0]
    dby = b2[1] - b1[1]
    denom = dax * dby - day * dbx
    scale = math.hypot(dax, day) * math.hypot(dbx, dby)
    if scale <= 1e-18 or abs(denom) <= parallel_eps * scale:
        return None
    rx = b1[0] - a1[0]
    ry = b1[1] - a1[1]
    t = (rx * dby - ry * dbx) / denom
    u = (rx * day - ry * dax) / denom
    return ((a1[0] + t * dax, a1[1] + t * day), t, u)


def segment_segment_intersection(
    a1: Point2D,
    a2: Point2D,
    b1: Point2D,
    b2: Point2D,
    eps: float = 1e-9,
) -> tuple[Point2D, float, float] | None:
    """Return proper intersection point (p, t, u) when segments cross or touch at a single point."""
    hit = line_line_intersection(a1, a2, b1, b2)
    if hit is None:
        return None
    pt, t, u = hit
    if -eps <= t <= 1.0 + eps and -eps <= u <= 1.0 + eps:
        return (pt, max(0.0, min(1.0, t)), max(0.0, min(1.0, u)))
    return None


def angle_diff_deg(a1: Point2D, a2: Point2D, b1: Point2D, b2: Point2D) -> float:
    """Unsigned angle in degrees [0, 90] between two undirected segments."""
    ux, uy = a2[0] - a1[0], a2[1] - a1[1]
    vx, vy = b2[0] - b1[0], b2[1] - b1[1]
    lu = math.hypot(ux, uy)
    lv = math.hypot(vx, vy)
    if lu <= 1e-12 or lv <= 1e-12:
        return 0.0
    cos_val = abs((ux * vx + uy * vy) / (lu * lv))
    cos_val = max(-1.0, min(1.0, cos_val))
    return math.degrees(math.acos(cos_val))


def point_to_infinite_line_distance(p: Point2D, a: Point2D, b: Point2D) -> float:
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    length = math.hypot(dx, dy)
    if length <= 1e-12:
        return dist(p, a)
    return abs(dy * (p[0] - a[0]) - dx * (p[1] - a[1])) / length


def collinear_overlap_info(
    a1: Point2D,
    a2: Point2D,
    b1: Point2D,
    b2: Point2D,
    angle_tol_deg: float,
    dist_tol: float,
    min_overlap: float,
) -> tuple[float, Point2D, Point2D, Point2D] | None:
    """Check if two segments are collinear and overlap strictly more than min_overlap.

    Returns (overlap_length, overlap_midpoint, union_start, union_end) or None.
    """
    la = seg_length(a1, a2)
    lb = seg_length(b1, b2)
    if la <= min_overlap or lb <= min_overlap:
        return None
    if angle_diff_deg(a1, a2, b1, b2) > angle_tol_deg:
        return None

    # Use longer segment as reference axis for perpendicular distance stability
    if la >= lb:
        ref_a, ref_b = a1, a2
        other_a, other_b = b1, b2
        ref_len = la
    else:
        ref_a, ref_b = b1, b2
        other_a, other_b = a1, a2
        ref_len = lb

    if (
        point_to_infinite_line_distance(other_a, ref_a, ref_b) > dist_tol
        or point_to_infinite_line_distance(other_b, ref_a, ref_b) > dist_tol
    ):
        return None

    ux = (ref_b[0] - ref_a[0]) / ref_len
    uy = (ref_b[1] - ref_a[1]) / ref_len

    def proj_s(p: Point2D) -> float:
        return (p[0] - ref_a[0]) * ux + (p[1] - ref_a[1]) * uy

    s_a0, s_a1 = 0.0, ref_len
    s_b0, s_b1 = sorted((proj_s(other_a), proj_s(other_b)))

    ov_start = max(s_a0, s_b0)
    ov_end = min(s_a1, s_b1)
    overlap_len = ov_end - ov_start
    if overlap_len <= min_overlap:
        return None

    u_start = min(s_a0, s_b0)
    u_end = max(s_a1, s_b1)
    ov_mid_s = 0.5 * (ov_start + ov_end)

    def from_s(s: float) -> Point2D:
        return (ref_a[0] + s * ux, ref_a[1] + s * uy)

    return (overlap_len, from_s(ov_mid_s), from_s(u_start), from_s(u_end))


def segment_intersects_bbox(a: Point2D, b: Point2D, box: BBox) -> bool:
    """Exact Liang-Barsky test: does segment a->b intersect filled rectangle box?"""
    xmin, ymin, xmax, ymax = box
    dx = b[0] - a[0]
    dy = b[1] - a[1]

    t0, t1 = 0.0, 1.0
    checks = (
        (-dx, a[0] - xmin),
        (dx, xmax - a[0]),
        (-dy, a[1] - ymin),
        (dy, ymax - a[1]),
    )
    for p, q in checks:
        if abs(p) <= 1e-12:
            if q < 0.0:
                return False
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return False
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return False
                if r < t1:
                    t1 = r
    return t0 <= t1


def _point_in_convex_quad(p: Point2D, quad: tuple[Point2D, Point2D, Point2D, Point2D]) -> bool:
    sign = 0
    for i in range(4):
        a = quad[i]
        b = quad[(i + 1) % 4]
        cross = (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
        if abs(cross) <= 1e-12:
            continue
        cur = 1 if cross > 0 else -1
        if sign == 0:
            sign = cur
        elif sign != cur:
            return False
    return True


def segment_intersects_quad(a: Point2D, b: Point2D, quad: tuple[Point2D, Point2D, Point2D, Point2D]) -> bool:
    """Exact intersection test between a line segment and a rotated rectangle (quad)."""
    if _point_in_convex_quad(a, quad) or _point_in_convex_quad(b, quad):
        return True
    for i in range(4):
        q1 = quad[i]
        q2 = quad[(i + 1) % 4]
        if segment_segment_intersection(a, b, q1, q2) is not None:
            return True
    return False


def circle_stroke_intersects_bbox(center: Point2D, radius: float, box: BBox) -> bool:
    """Return True iff the circle boundary (stroke) intersects the filled rectangle box."""
    if radius <= 0.0:
        return False
    d_min = point_to_bbox_distance(center, box)
    corners = (
        (box[0], box[1]),
        (box[2], box[1]),
        (box[2], box[3]),
        (box[0], box[3]),
    )
    d_max = max(dist(center, c) for c in corners)
    return d_min <= radius <= d_max


def sample_arc_segments(
    center: Point2D,
    radius: float,
    start_angle_deg: float,
    end_angle_deg: float,
    steps_per_circle: int = 36,
) -> list[tuple[Point2D, Point2D]]:
    """Approximate an ARC as short chords for collision and extent queries."""
    if radius <= 0.0:
        return []
    sweep = (end_angle_deg - start_angle_deg) % 360.0
    if sweep <= 1e-9:
        sweep = 360.0
    n = max(8, math.ceil(sweep / (360.0 / steps_per_circle)))
    pts: list[Point2D] = []
    for i in range(n + 1):
        ang = math.radians(start_angle_deg + sweep * (i / n))
        pts.append((center[0] + radius * math.cos(ang), center[1] + radius * math.sin(ang)))
    return [(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]


def sample_ellipse_segments(entity: DXFGraphic, segments_hint: int = 32) -> list[tuple[Point2D, Point2D]]:
    """Approximate an ELLIPSE entity into clean 2D chords using ezdxf flattening."""
    try:
        major = entity.dxf.major_axis
        maj_len = math.hypot(float(major.x), float(major.y))
        if maj_len <= 1e-9:
            return []
        sagitta = max(maj_len / max(segments_hint * 2.5, 16.0), 1e-4)
        pts = [(float(p.x), float(p.y)) for p in entity.flattening(sagitta)]
        if len(pts) < 2:
            return []
        return [(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
    except Exception:
        return []


def sample_spline_segments(entity: DXFGraphic, segments_hint: int = 24) -> list[tuple[Point2D, Point2D]]:
    """Approximate a SPLINE entity into clean 2D chords using ezdxf flattening."""
    try:
        cpts = [(float(p[0]), float(p[1])) for p in getattr(entity, "control_points", [])]
        if not cpts:
            cpts = [(float(p[0]), float(p[1])) for p in getattr(entity, "fit_points", [])]
        box = bbox_from_points(cpts)
        span = bbox_diagonal(box) if box else 10.0
        sagitta = max(span / max(segments_hint * 4.0, 24.0), 1e-4)
        pts = [(float(p.x), float(p.y)) for p in entity.flattening(sagitta)]
        if len(pts) < 2:
            return []
        return [(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
    except Exception:
        return []


def iter_expanded_insert(
    insert_entity: DXFGraphic,
    *,
    max_depth: int = 8,
) -> list[tuple[DXFGraphic, str]]:
    """Recursively expand an INSERT block reference into (virtual_entity, effective_layer) pairs.

    Preserves DXF layer inheritance (sub-entities on layer '0' inherit parent INSERT's layer)
    and guards against cyclic self-referencing block definitions.
    """
    results: list[tuple[DXFGraphic, str]] = []

    def _walk(ent: DXFGraphic, parent_layer: str, depth: int, ancestors: frozenset[str]) -> None:
        if depth > max_depth:
            return
        blk_name = str(ent.dxf.get("name", ""))
        if blk_name and blk_name in ancestors:
            return
        next_ancestors = ancestors | ({blk_name} if blk_name else frozenset())
        try:
            virtuals = list(ent.virtual_entities())
        except Exception:
            return
        for sub in virtuals:
            raw_layer = str(sub.dxf.get("layer", "0"))
            eff_layer = parent_layer if raw_layer == "0" else raw_layer
            if sub.dxftype() == "INSERT":
                _walk(sub, eff_layer, depth + 1, next_ancestors)
            else:
                results.append((sub, eff_layer))

    root_layer = str(insert_entity.dxf.get("layer", "0"))
    _walk(insert_entity, root_layer, 0, frozenset())
    return results


def point_in_circular_sector(
    p: Point2D,
    center: Point2D,
    min_r: float,
    max_r: float,
    start_deg: float,
    sweep_deg: float,
    angle_inset_deg: float = 3.0,
) -> bool:
    """Return True if point p lies strictly inside a circular wedge (used for door-swing checks)."""
    dx = p[0] - center[0]
    dy = p[1] - center[1]
    r = math.hypot(dx, dy)
    if r < min_r or r > max_r:
        return False
    if sweep_deg <= 2.0 * angle_inset_deg:
        return False
    ang = math.degrees(math.atan2(dy, dx)) % 360.0
    rel = (ang - (start_deg % 360.0)) % 360.0
    return angle_inset_deg <= rel <= (sweep_deg - angle_inset_deg)


def segment_hits_circular_sector(
    a: Point2D,
    b: Point2D,
    center: Point2D,
    radius: float,
    start_deg: float,
    end_deg: float,
    *,
    inner_ratio: float = 0.14,
    outer_ratio: float = 0.95,
    angle_inset_deg: float = 3.5,
) -> Point2D | None:
    """Return a witness collision point if segment a->b penetrates a shrunk door-swing sector."""
    if radius <= 1e-6:
        return None
    sweep = (end_deg - start_deg) % 360.0
    if sweep <= 2.0 * angle_inset_deg:
        return None
    min_r = radius * inner_ratio
    max_r = radius * outer_ratio

    # Quick bbox rejection against full circle
    seg_box = bbox_from_points((a, b))
    if seg_box is None:
        return None
    circ_box: BBox = (center[0] - max_r, center[1] - max_r, center[0] + max_r, center[1] + max_r)
    if not bbox_intersects(seg_box, circ_box):
        return None

    # Sample along segment finely enough that any chord crossing the sector lands inside
    length = seg_length(a, b)
    steps = max(4, min(48, math.ceil(length / max(radius * 0.12, 1e-3))))
    for i in range(steps + 1):
        t = i / steps
        pt = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
        if point_in_circular_sector(pt, center, min_r, max_r, start_deg, sweep, angle_inset_deg):
            return pt
    return None


def signed_distance_to_line(p: Point2D, a: Point2D, b: Point2D) -> float:
    """Signed perpendicular distance from point p to directed infinite line a->b."""
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    length = math.hypot(dx, dy)
    if length <= 1e-12:
        return 0.0
    return (dx * (p[1] - a[1]) - dy * (p[0] - a[0])) / length


_RE_MTEXT_STACK = re.compile(r"\\S([^;^#~/]*)[#^~/]([^;]*);")
_RE_MTEXT_CODE = re.compile(r"\\[A-Za-z][^;]*;")


def clean_cad_text(raw: str, *, is_mtext: bool = False) -> str:
    """Strip AutoCAD MTEXT formatting escapes and decode %%c/%%d/%%p/%%u special sequences."""
    s = raw
    if is_mtext:
        # Handle stacked fractions/superscripts like \S1^2; or \S^1;
        s = _RE_MTEXT_STACK.sub(lambda m: f"{m.group(1)}/{m.group(2)}" if m.group(1) and m.group(2) else (m.group(1) or m.group(2)), s)
        s = s.replace("\\P", "\n").replace("\\N", "\n").replace("\\~", " ")
        s = _RE_MTEXT_CODE.sub("", s)
        s = s.replace("{", "").replace("}", "")
    # Standard AutoCAD control codes (valid in both TEXT and MTEXT)
    s = re.sub(r"%%[cC]", "Ø", s)
    s = re.sub(r"%%[dD]", "°", s)
    s = re.sub(r"%%[pP]", "±", s)
    s = re.sub(r"%%[uUoO]", "", s)
    return s


def point_in_polygon(p: Point2D, poly: list[Point2D]) -> bool:
    """Ray-casting 2D point-in-polygon test."""
    n = len(poly)
    if n < 3:
        return False
    px, py = p
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / ((yj - yi) or 1e-18) + xi):
            inside = not inside
        j = i
    return inside


def _estimate_line_width(text: str, height: float, width_factor: float = 1.0) -> float:
    total = 0.0
    for ch in text:
        code = ord(ch)
        if (
            0x2E80 <= code <= 0x9FFF
            or 0xAC00 <= code <= 0xD7AF
            or 0xF900 <= code <= 0xFAFF
            or 0xFF00 <= code <= 0xFFEF
        ):
            total += 1.0
        elif ch in "ilI1.,:;'|! ":
            total += 0.40
        elif ch in "mwMW@#%":
            total += 0.88
        elif ch.isupper() or ch.isdigit():
            total += 0.72
        else:
            total += 0.62
    return max(height * 0.5, total * height * max(0.2, width_factor))


@dataclass(frozen=True)
class TextGeometry:
    """Extracted placement and rotated bounding box of a TEXT/MTEXT (or DIMENSION label) entity."""

    handle: str
    dxftype: str
    layer: str
    content: str
    anchor: Point2D
    height: float
    rotation_deg: float
    bbox: BBox
    quad: tuple[Point2D, Point2D, Point2D, Point2D]
    parent_dim_handle: str | None = None
    has_bg_mask: bool = False


def _style_width_factor(doc: Drawing | None, style_name: str | None) -> float:
    """Look up the horizontal width factor (e.g. 0.7 for Chinese SHX hztxt) from doc.styles."""
    if doc is None or not style_name:
        return 1.0
    try:
        if style_name in doc.styles:
            wf = float(doc.styles.get(style_name).dxf.get("width", 1.0))
            if 0.15 <= wf <= 3.0:
                return wf
    except Exception:
        pass
    return 1.0


def extract_hatch_loops(entity: DXFGraphic) -> list[list[Point2D]]:
    """Extract 2D polygon boundary loops from a HATCH entity for rendering and spatial checks."""
    loops: list[list[Point2D]] = []
    try:
        paths = getattr(entity, "paths", None)
        if paths is None:
            return loops
        for path in paths.paths:
            pts: list[Point2D] = []
            if hasattr(path, "vertices") and path.vertices:
                for v in path.vertices:
                    pts.append((float(v[0]), float(v[1])))
                if len(pts) >= 3 and dist(pts[0], pts[-1]) > 1e-6:
                    pts.append(pts[0])
            elif hasattr(path, "edges") and path.edges:
                for edge in path.edges:
                    et = getattr(edge, "EDGE_TYPE", "")
                    if et == "LineEdge":
                        s, e = edge.start, edge.end
                        if not pts:
                            pts.append((float(s[0]), float(s[1])))
                        pts.append((float(e[0]), float(e[1])))
                    elif et == "ArcEdge":
                        c = (float(edge.center[0]), float(edge.center[1]))
                        r = abs(float(edge.radius))
                        sa = float(edge.start_angle)
                        ea = float(edge.end_angle)
                        if not getattr(edge, "ccw", True):
                            sa, ea = ea, sa
                        for seg_a, seg_b in sample_arc_segments(c, r, sa, ea, steps_per_circle=24):
                            if not pts:
                                pts.append(seg_a)
                            pts.append(seg_b)
            if len(pts) >= 3:
                loops.append(pts)
    except Exception:
        return loops
    return loops


def extract_leader_segments(entity: DXFGraphic) -> list[tuple[Point2D, Point2D]]:
    """Extract 2D line segments from a LEADER or MULTILEADER entity."""
    dt = entity.dxftype()
    segs: list[tuple[Point2D, Point2D]] = []
    try:
        if dt == "LEADER":
            verts = [(float(v.x), float(v.y)) for v in entity.vertices]
            for i in range(len(verts) - 1):
                if seg_length(verts[i], verts[i + 1]) > 1e-6:
                    segs.append((verts[i], verts[i + 1]))
        elif dt == "MULTILEADER":
            for sub in entity.virtual_entities():
                st = sub.dxftype()
                if st == "LINE":
                    s, e = sub.dxf.start, sub.dxf.end
                    segs.append(((float(s.x), float(s.y)), (float(e.x), float(e.y))))
                elif st in ("LWPOLYLINE", "POLYLINE"):
                    segs.extend(polyline_segments_2d(sub))
    except Exception:
        return segs
    return segs


def extract_wipeout_polygon(entity: DXFGraphic) -> list[Point2D] | None:
    """Extract world-space 2D boundary polygon of a WIPEOUT mask entity."""
    try:
        pts = [(float(p.x), float(p.y)) for p in entity.boundary_path_wcs()]
        if len(pts) >= 3:
            return pts
    except Exception:
        pass
    return None


def extract_mline_segments(entity: DXFGraphic) -> list[tuple[Point2D, Point2D]]:
    """Extract 2D line/arc boundary segments from an AutoCAD MLINE (commonly used for double walls)."""
    segs: list[tuple[Point2D, Point2D]] = []
    try:
        for sub in entity.virtual_entities():
            st = sub.dxftype()
            if st == "LINE":
                s, e = sub.dxf.start, sub.dxf.end
                segs.append(((float(s.x), float(s.y)), (float(e.x), float(e.y))))
            elif st in ("LWPOLYLINE", "POLYLINE"):
                segs.extend(polyline_segments_2d(sub))
            elif st == "ARC":
                c = sub.dxf.center
                segs.extend(
                    sample_arc_segments(
                        (float(c.x), float(c.y)),
                        float(sub.dxf.radius),
                        float(sub.dxf.start_angle),
                        float(sub.dxf.end_angle),
                    )
                )
    except Exception:
        return segs
    return segs


def iter_expanded_dimension(dim_entity: DXFGraphic) -> list[tuple[DXFGraphic, str]]:
    """Expand a DIMENSION entity's anonymous geometry block into (virtual_entity, effective_layer)."""
    root_layer = str(dim_entity.dxf.get("layer", "0"))
    results: list[tuple[DXFGraphic, str]] = []
    try:
        virtuals = list(dim_entity.virtual_entities())
    except Exception:
        return results
    for sub in virtuals:
        raw_layer = str(sub.dxf.get("layer", "0"))
        eff_layer = root_layer if raw_layer == "0" else raw_layer
        results.append((sub, eff_layer))
    return results


def extract_text_geometry(entity: DXFGraphic, *, doc: Drawing | None = None) -> TextGeometry | None:
    """Extract readable plain text and accurate rotated bbox for TEXT/MTEXT."""
    dxftype = entity.dxftype()
    handle = entity.dxf.handle
    layer = entity.dxf.get("layer", "0")
    has_bg_mask = False

    if dxftype in ("TEXT", "ATTRIB"):
        if dxftype == "ATTRIB" and getattr(entity, "is_invisible", False):
            return None
        raw_str = str(entity.dxf.get("text", ""))
        raw = clean_cad_text(raw_str, is_mtext=False).strip()
        if not raw:
            return None
        height = float(entity.dxf.get("height", 2.5))
        if height <= 0.0:
            return None
        raw_wf = float(entity.dxf.get("width", 0.0))
        width_factor = raw_wf if raw_wf > 0.0 else _style_width_factor(doc, entity.dxf.get("style", None))
        rotation = float(entity.dxf.get("rotation", 0.0))
        align, p1, p2 = entity.get_placement()
        anchor_vec = p2 if p2 is not None and align.name != "LEFT" else p1
        ax, ay = float(anchor_vec.x), float(anchor_vec.y)
        w = _estimate_line_width(raw, height, width_factor)
        h = height

        # Horizontal alignment offset
        align_name = align.name
        if "CENTER" in align_name or "MIDDLE" in align_name or align_name in ("ALIGNED", "FIT"):
            x0, x1 = -0.5 * w, 0.5 * w
        elif "RIGHT" in align_name:
            x0, x1 = -w, 0.0
        else:
            x0, x1 = 0.0, w

        # Vertical alignment offset
        if align_name.startswith("TOP"):
            y0, y1 = -h, 0.0
        elif align_name.startswith("MIDDLE"):
            y0, y1 = -0.5 * h, 0.5 * h
        else:
            y0, y1 = 0.0, h

        content = raw

    elif dxftype == "MTEXT":
        try:
            raw = entity.plain_text()
        except Exception:
            raw = str(getattr(entity, "text", ""))
        raw = clean_cad_text(raw, is_mtext=True)
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        if not lines:
            return None
        height = float(entity.dxf.get("char_height", 2.5))
        if height <= 0.0:
            return None
        rotation = float(entity.get_rotation())
        ins = entity.dxf.insert
        ax, ay = float(ins.x), float(ins.y)
        style_wf = _style_width_factor(doc, entity.dxf.get("style", None))
        w = max(_estimate_line_width(ln, height, style_wf) for ln in lines)
        ref_w = float(entity.dxf.get("width", 0.0))
        if ref_w > 0.0:
            w = min(w, ref_w)
        line_spacing = 1.45
        h = height * (1.0 + line_spacing * (len(lines) - 1))
        bg_fill = int(entity.dxf.get("bg_fill", 0))
        has_bg_mask = bg_fill != 0

        ap = int(entity.dxf.get("attachment_point", 1))
        # 1=TL, 2=TC, 3=TR, 4=ML, 5=MC, 6=MR, 7=BL, 8=BC, 9=BR
        col = (ap - 1) % 3
        row = (ap - 1) // 3
        if col == 0:
            x0, x1 = 0.0, w
        elif col == 1:
            x0, x1 = -0.5 * w, 0.5 * w
        else:
            x0, x1 = -w, 0.0

        if row == 0:
            y0, y1 = -h, 0.0
        elif row == 1:
            y0, y1 = -0.5 * h, 0.5 * h
        else:
            y0, y1 = 0.0, h

        content = "\n".join(lines)
    else:
        return None

    # Shrink box slightly (8%) so touching baseline margins don't cause noisy false positives
    pad_x = min(w * 0.04, height * 0.08)
    pad_y = height * 0.06
    local_corners = (
        (x0 + pad_x, y0 + pad_y),
        (x1 - pad_x, y0 + pad_y),
        (x1 - pad_x, y1 - pad_y),
        (x0 + pad_x, y1 - pad_y),
    )

    rad = math.radians(rotation)
    cos_r = math.cos(rad)
    sin_r = math.sin(rad)
    world_corners = tuple(
        (ax + lx * cos_r - ly * sin_r, ay + lx * sin_r + ly * cos_r)
        for lx, ly in local_corners
    )
    box = bbox_from_points(world_corners)
    assert box is not None
    return TextGeometry(
        handle=handle,
        dxftype=dxftype,
        layer=layer,
        content=content,
        anchor=(ax, ay),
        height=height,
        rotation_deg=rotation,
        bbox=box,
        quad=world_corners,  # type: ignore[arg-type]
        has_bg_mask=has_bg_mask,
    )


def polyline_vertices_2d(entity: DXFGraphic) -> list[Point2D]:
    """Extract 2D vertices from LWPOLYLINE or 2D POLYLINE."""
    dxftype = entity.dxftype()
    if dxftype == "LWPOLYLINE":
        return [(float(p[0]), float(p[1])) for p in entity.get_points("xy")]
    if dxftype == "POLYLINE":
        return [(float(v.dxf.location.x), float(v.dxf.location.y)) for v in entity.vertices]
    return []


def polyline_segments_2d(entity: DXFGraphic) -> list[tuple[Point2D, Point2D]]:
    """Extract drawable 2D line segments of a polyline (flattening bulges if present)."""
    dxftype = entity.dxftype()
    if dxftype == "LWPOLYLINE":
        pts_xyb = list(entity.get_points("xyb"))
        if len(pts_xyb) < 2:
            return []
        has_bulge = any(abs(p[2]) > 1e-9 for p in pts_xyb)
        if has_bulge:
            segs: list[tuple[Point2D, Point2D]] = []
            for sub in entity.virtual_entities():
                if sub.dxftype() == "LINE":
                    s, e = sub.dxf.start, sub.dxf.end
                    segs.append(((float(s.x), float(s.y)), (float(e.x), float(e.y))))
                elif sub.dxftype() == "ARC":
                    c = sub.dxf.center
                    segs.extend(
                        sample_arc_segments(
                            (float(c.x), float(c.y)),
                            float(sub.dxf.radius),
                            float(sub.dxf.start_angle),
                            float(sub.dxf.end_angle),
                        )
                    )
            return segs

        pts = [(float(p[0]), float(p[1])) for p in pts_xyb]
        segs = [(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
        if bool(entity.closed) and len(pts) >= 3:
            segs.append((pts[-1], pts[0]))
        return segs

    if dxftype == "POLYLINE":
        pts = polyline_vertices_2d(entity)
        if len(pts) < 2:
            return []
        segs = [(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
        if bool(entity.is_closed) and len(pts) >= 3:
            segs.append((pts[-1], pts[0]))
        return segs

    return []


def entity_bbox(entity: DXFGraphic) -> BBox | None:
    """Compute a fast, reliable 2D bounding box for a modelspace entity."""
    dxftype = entity.dxftype()
    if dxftype == "LINE":
        s, e = entity.dxf.start, entity.dxf.end
        return bbox_from_points(((float(s.x), float(s.y)), (float(e.x), float(e.y))))
    if dxftype in ("LWPOLYLINE", "POLYLINE"):
        segs = polyline_segments_2d(entity)
        if segs:
            pts = [p for seg in segs for p in seg]
            return bbox_from_points(pts)
        pts = polyline_vertices_2d(entity)
        return bbox_from_points(pts)
    if dxftype == "CIRCLE":
        c = entity.dxf.center
        r = abs(float(entity.dxf.radius))
        return (float(c.x) - r, float(c.y) - r, float(c.x) + r, float(c.y) + r)
    if dxftype == "ARC":
        c = entity.dxf.center
        r = abs(float(entity.dxf.radius))
        segs = sample_arc_segments(
            (float(c.x), float(c.y)),
            r,
            float(entity.dxf.start_angle),
            float(entity.dxf.end_angle),
        )
        pts = [p for seg in segs for p in seg]
        return bbox_from_points(pts)
    if dxftype in ("TEXT", "MTEXT"):
        tg = extract_text_geometry(entity)
        return tg.bbox if tg else None
    if dxftype in ("ATTDEF", "ATTRIB"):
        ins = entity.dxf.get("insert", None)
        if ins is not None:
            return (float(ins.x), float(ins.y), float(ins.x), float(ins.y))
        return None
    if dxftype == "POINT":
        loc = entity.dxf.location
        return (float(loc.x), float(loc.y), float(loc.x), float(loc.y))
    if dxftype == "ELLIPSE":
        segs = sample_ellipse_segments(entity)
        if segs:
            return bbox_from_points(p for seg in segs for p in seg)
        c = entity.dxf.center
        major = entity.dxf.major_axis
        r = math.hypot(float(major.x), float(major.y))
        return (float(c.x) - r, float(c.y) - r, float(c.x) + r, float(c.y) + r)
    if dxftype == "SPLINE":
        segs = sample_spline_segments(entity)
        if segs:
            return bbox_from_points(p for seg in segs for p in seg)
        pts = [(float(p[0]), float(p[1])) for p in getattr(entity, "control_points", [])]
        if not pts:
            pts = [(float(p[0]), float(p[1])) for p in getattr(entity, "fit_points", [])]
        return bbox_from_points(pts)
    if dxftype == "INSERT":
        box: BBox | None = None
        for sub, _ in iter_expanded_insert(entity):
            sb = entity_bbox(sub)
            box = bbox_union(box, sb)
        if box is not None:
            return box
        ins = entity.dxf.insert
        return (float(ins.x), float(ins.y), float(ins.x), float(ins.y))
    if dxftype == "DIMENSION":
        box = None
        for sub, _ in iter_expanded_dimension(entity):
            sb = entity_bbox(sub)
            box = bbox_union(box, sb)
        if box is not None:
            return box
        dp = entity.dxf.get("defpoint", None)
        if dp is not None:
            return (float(dp.x), float(dp.y), float(dp.x), float(dp.y))
    if dxftype == "HATCH":
        loops = extract_hatch_loops(entity)
        pts = [p for loop in loops for p in loop]
        return bbox_from_points(pts)
    if dxftype in ("LEADER", "MULTILEADER"):
        segs = extract_leader_segments(entity)
        pts = [p for seg in segs for p in seg]
        return bbox_from_points(pts)
    if dxftype == "WIPEOUT":
        poly = extract_wipeout_polygon(entity)
        return bbox_from_points(poly) if poly else None
    if dxftype == "MLINE":
        segs = extract_mline_segments(entity)
        pts = [p for seg in segs for p in seg]
        return bbox_from_points(pts)
    return None
