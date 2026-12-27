"""Crisp headless CAD renderer for diagnostic overlays and before/after comparison sheets."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.patches as patches
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.axes import Axes
from matplotlib.collections import LineCollection

from dxf_doctor.checker import diagnose_document
from dxf_doctor.dwg import load_cad_document
from dxf_doctor.geometry import bbox_diagonal, bbox_expand, bbox_union, dist
from dxf_doctor.i18n import ui_text
from dxf_doctor.models import (
    BBox,
    CheckConfig,
    DiagnosticReport,
    FixAction,
    FixReport,
    Issue,
    MultiSheetFixReport,
    MultiSheetReport,
    Point2D,
    RenderFilter,
    Severity,
    SheetReport,
    filter_issues,
)
from dxf_doctor.rules import SceneIndex, build_scene_index

_PREFERRED_CJK_FONTS = (
    "Microsoft YaHei",
    "SimHei",
    "PingFang SC",
    "Hiragino Sans GB",
    "Noto Sans CJK SC",
    "WenQuanYi Micro Hei",
    "Arial Unicode MS",
)


def _configure_fonts() -> None:
    """Configure sans-serif font stack with installed CJK fallback so Unicode labels never render as tofu."""
    available = {f.name for f in font_manager.fontManager.ttflist}
    chosen = [name for name in _PREFERRED_CJK_FONTS if name in available]
    font_stack = ["DejaVu Sans", *chosen] if not chosen else [*chosen, "DejaVu Sans"]
    plt.rcParams["font.sans-serif"] = font_stack
    plt.rcParams["axes.unicode_minus"] = False


_configure_fonts()


@dataclass(frozen=True)
class ThemePalette:
    name: str
    fig_bg: str
    panel_bg: str
    card_bg: str
    border: str
    grid: str
    text_primary: str
    text_muted: str
    geom_default: str
    geom_door: str
    geom_hole: str
    geom_furn: str
    geom_center: str
    geom_text: str
    error: str
    warning: str
    info: str
    success: str
    badge_text_dark: str
    badge_text_light: str


THEMES: dict[str, ThemePalette] = {
    "blueprint": ThemePalette(
        name="blueprint",
        fig_bg="#090F1A",
        panel_bg="#0F172A",
        card_bg="#131F36",
        border="#23324D",
        grid="#1A2740",
        text_primary="#F1F5F9",
        text_muted="#94A3B8",
        geom_default="#E2E8F0",
        geom_door="#38BDF8",
        geom_hole="#22D3EE",
        geom_furn="#64748B",
        geom_center="#475569",
        geom_text="#E2E8F0",
        error="#F43F5E",
        warning="#F59E0B",
        info="#38BDF8",
        success="#10B981",
        badge_text_dark="#090F1A",
        badge_text_light="#FFFFFF",
    ),
    "light": ThemePalette(
        name="light",
        fig_bg="#F1F5F9",
        panel_bg="#FFFFFF",
        card_bg="#F8FAFC",
        border="#CBD5E1",
        grid="#E2E8F0",
        text_primary="#0F172A",
        text_muted="#475569",
        geom_default="#0F172A",
        geom_door="#0284C7",
        geom_hole="#0E7490",
        geom_furn="#94A3B8",
        geom_center="#94A3B8",
        geom_text="#1E293B",
        error="#DC2626",
        warning="#D97706",
        info="#0284C7",
        success="#059669",
        badge_text_dark="#FFFFFF",
        badge_text_light="#FFFFFF",
    ),
}


def _layer_style(layer: str, theme: ThemePalette) -> tuple[str, float, str]:
    upper = layer.upper()
    if any(k in upper for k in ("DOOR", "WIN", "OPEN", "门", "窗")):
        return (theme.geom_door, 1.35, "solid")
    if any(k in upper for k in ("HOLE", "BORE", "DRILL")):
        return (theme.geom_hole, 1.45, "solid")
    if any(k in upper for k in ("CENTER", "GRID", "AXIS", "DIM", "HATCH", "轴", "中心", "填充", "标注")):
        return (theme.geom_center, 0.85, "dashed")
    if any(k in upper for k in ("FURN", "EQUIP", "SANITARY", "CABINET", "PLANT", "家具", "洁具", "厨卫", "软装", "植物", "柜")):
        return (theme.geom_furn, 1.05, "solid")
    return (theme.geom_default, 1.85, "solid")


def _severity_color(sev: Severity, theme: ThemePalette) -> str:
    if sev == Severity.ERROR:
        return theme.error
    if sev == Severity.WARNING:
        return theme.warning
    return theme.info


def _compute_view_bounds(scene: SceneIndex) -> BBox:
    base = scene.core_bbox or scene.full_bbox or (0.0, 0.0, 100.0, 100.0)
    w = max(base[2] - base[0], 1.0)
    h = max(base[3] - base[1], 1.0)
    pad = max(w, h) * 0.11
    return (base[0] - pad, base[1] - pad, base[2] + pad, base[3] + pad)


def _draw_scene(
    ax: Axes,
    scene: SceneIndex,
    view_bbox: BBox,
    theme: ThemePalette,
    *,
    draw_texts: bool = True,
    clip_to_view: bool = False,
    max_bg_segments: int = 25000,
) -> None:
    """Render DXF lines, polylines, circles, arcs, and proportionally scaled texts onto ax."""
    ax.set_facecolor(theme.panel_bg)
    ax.set_xlim(view_bbox[0], view_bbox[2])
    ax.set_ylim(view_bbox[1], view_bbox[3])
    ax.set_aspect("equal", adjustable="box")

    # Subtle technical drafting grid
    ax.grid(True, color=theme.grid, linewidth=0.5, linestyle="-", alpha=0.65, zorder=0)
    ax.tick_params(colors=theme.text_muted, labelsize=7, length=2)
    for spine in ax.spines.values():
        spine.set_edgecolor(theme.border)
        spine.set_linewidth(1.0)

    # Batch segments by style for crisp, fast vector rendering (with LOD guard for giant drawings)
    seg_iter = (
        scene.all_geom_seg_grid.query_bbox(view_bbox)
        if clip_to_view
        else (*scene.all_segments, *scene.block_segments)
    )
    arc_iter = (
        scene.arc_grid.query_bbox(view_bbox)
        if clip_to_view
        else (*scene.arcs, *scene.block_arcs)
    )
    circ_iter = (
        scene.circle_grid.query_bbox(view_bbox)
        if clip_to_view
        else (*scene.circles, *scene.block_circles)
    )

    # Subtle HATCH boundary fills (mechanical sections, architectural floor/wall hatches)
    for _layer, loop in scene.hatch_loops:
        if len(loop) < 3:
            continue
        if clip_to_view:
            xs = [p[0] for p in loop]
            ys = [p[1] for p in loop]
            if max(xs) < view_bbox[0] or min(xs) > view_bbox[2] or max(ys) < view_bbox[1] or min(ys) > view_bbox[3]:
                continue
        poly = patches.Polygon(
            loop,
            closed=True,
            facecolor=theme.geom_center,
            edgecolor=theme.geom_center,
            linewidth=0.55,
            alpha=0.14,
            zorder=1,
        )
        ax.add_patch(poly)

    grouped: dict[tuple[str, float, str], list[list[Point2D]]] = {}
    for seg in seg_iter:
        color, lw, ls = _layer_style(seg.layer, theme)
        if seg.is_dashed:
            ls = "dashed"
            lw = min(lw, 1.0)
        grouped.setdefault((color, lw, ls), []).append([seg.start, seg.end])

    for _layer, s, e in scene.leader_segments:
        grouped.setdefault((theme.geom_center, 0.95, "solid"), []).append([s, e])

    for arc in arc_iter:
        style = _layer_style(arc.layer, theme)
        for s, e in arc.segments:
            grouped.setdefault(style, []).append([s, e])

    for (color, lw, ls), segs in grouped.items():
        if ls == "dashed" and len(segs) > max_bg_segments:
            stride = max(2, len(segs) // max_bg_segments)
            segs = segs[::stride]
        lc = LineCollection(segs, colors=color, linewidths=lw, linestyles=ls, capstyle="round", zorder=2)
        ax.add_collection(lc)

    # Circles (standalone + block)
    for circ in circ_iter:
        color, lw, ls = _layer_style(circ.layer, theme)
        patch = patches.Circle(
            circ.center,
            radius=circ.radius,
            fill=False,
            edgecolor=color,
            linewidth=lw,
            linestyle=ls,
            zorder=2,
        )
        ax.add_patch(patch)

    if not draw_texts:
        return

    # Proportionally scaled TEXT/MTEXT labels so collisions look faithful to CAD geometry
    fig = ax.figure
    pos = ax.get_position()
    axes_h_pt = pos.height * fig.get_figheight() * 72.0
    axes_w_pt = pos.width * fig.get_figwidth() * 72.0
    view_w = max(view_bbox[2] - view_bbox[0], 1e-6)
    view_h = max(view_bbox[3] - view_bbox[1], 1e-6)
    pts_per_unit = min(axes_w_pt / view_w, axes_h_pt / view_h)

    for tg in (*scene.texts, *scene.block_texts):
        if clip_to_view and (
            tg.bbox[2] < view_bbox[0]
            or tg.bbox[0] > view_bbox[2]
            or tg.bbox[3] < view_bbox[1]
            or tg.bbox[1] > view_bbox[3]
        ):
            continue
        fontsize = max(5.5, min(14.0, tg.height * pts_per_unit * 0.92))
        cx = (tg.bbox[0] + tg.bbox[2]) * 0.5
        cy = (tg.bbox[1] + tg.bbox[3]) * 0.5
        ax.text(
            cx,
            cy,
            tg.content,
            color=theme.geom_text,
            fontsize=fontsize,
            fontfamily="sans-serif",
            ha="center",
            va="center",
            rotation=tg.rotation_deg,
            zorder=4,
            alpha=0.92,
            parse_math=False,
        )


def _layout_pin_positions(
    points: list[Point2D],
    view_bbox: BBox,
) -> list[Point2D]:
    """Offset numbered callout pins slightly from defect points so nearby pins never stack."""
    w = max(view_bbox[2] - view_bbox[0], 1.0)
    h = max(view_bbox[3] - view_bbox[1], 1.0)
    base_offset = min(w, h) * 0.055
    min_sep = min(w, h) * 0.068

    candidate_angles = (
        45.0,
        135.0,
        315.0,
        225.0,
        90.0,
        0.0,
        270.0,
        180.0,
        67.5,
        112.5,
        292.5,
        247.5,
    )
    placed: list[Point2D] = []
    xmin, ymin, xmax, ymax = view_bbox
    margin_x = w * 0.045
    margin_y = h * 0.045

    for pt in points:
        best: Point2D | None = None
        for scale_mult in (1.0, 1.45, 1.95):
            r = base_offset * scale_mult
            for ang in candidate_angles:
                rad = math.radians(ang)
                cand = (pt[0] + r * math.cos(rad), pt[1] + r * math.sin(rad))
                if not (xmin + margin_x <= cand[0] <= xmax - margin_x and ymin + margin_y <= cand[1] <= ymax - margin_y):
                    continue
                if all(dist(cand, prev) >= min_sep for prev in placed):
                    best = cand
                    break
            if best is not None:
                break
        if best is None:
            best = (
                max(xmin + margin_x, min(xmax - margin_x, pt[0] + base_offset)),
                max(ymin + margin_y, min(ymax - margin_y, pt[1] + base_offset)),
            )
        placed.append(best)
    return placed


@dataclass
class IssueCluster:
    """Spatial group of nearby defects led by the highest-priority primary issue."""

    primary: Issue
    members: list[Issue]

    @property
    def extra_count(self) -> int:
        return max(0, len(self.members) - 1)


@dataclass
class OverlaySummary:
    """Metadata returned by _draw_issue_overlays so legend cards match canvas pins 1-to-1."""

    clusters: list[IssueCluster]
    non_spatial: list[Issue]
    background_count: int
    total_visible: int

    @property
    def absorbed_count(self) -> int:
        return sum(c.extra_count for c in self.clusters)


def _format_filter_criteria(rf: RenderFilter, lang: str) -> str:
    parts: list[str] = []
    if rf.manual_only:
        parts.append("仅需人工" if lang == "zh" else "manual-only")
    if rf.min_severity != "info":
        parts.append(f"severity>={rf.min_severity}")
    if rf.rules:
        parts.append("rules=" + ",".join(sorted(rf.rules)))
    return ", ".join(parts)


def _cluster_issues_for_overlay(
    visible_issues: list[Issue],
    view_bbox: BBox,
    *,
    max_pins: int = 12,
    cluster: bool = True,
) -> tuple[list[IssueCluster], list[Issue]]:
    """Group spatially stacked defects around highest-priority representatives within pin budget."""
    if not visible_issues:
        return [], []
    w = max(view_bbox[2] - view_bbox[0], 1.0)
    h = max(view_bbox[3] - view_bbox[1], 1.0)
    cap = max_pins if max_pins > 0 else len(visible_issues)
    crowded = len(visible_issues) > cap

    if not cluster:
        chosen = [IssueCluster(primary=i, members=[i]) for i in visible_issues[:cap]]
        return chosen, list(visible_issues[cap:])

    # Keep small clean drawings 1-to-1 unless two issues share virtually the same coordinate;
    # switch to generous spatial clustering when crowded so CAD linework stays crystal clear.
    cluster_r = min(w, h) * (0.042 if crowded else 0.010)
    clusters: list[IssueCluster] = []
    background: list[Issue] = []

    for iss in visible_issues:
        nearest: IssueCluster | None = None
        nearest_d = cluster_r
        for cl in clusters:
            d = dist(iss.location, cl.primary.location)
            if d <= nearest_d:
                nearest = cl
                nearest_d = d
        if nearest is not None:
            nearest.members.append(iss)
        elif len(clusters) < cap:
            clusters.append(IssueCluster(primary=iss, members=[iss]))
        else:
            background.append(iss)

    return clusters, background


def _draw_issue_overlays(
    ax: Axes,
    issues: list[Issue],
    view_bbox: BBox,
    theme: ThemePalette,
    *,
    max_pins: int = 12,
    cluster: bool = True,
) -> OverlaySummary:
    """Draw decluttered issue highlights: top-priority clustered pins + subtle micro-dots for clutter."""
    if not issues:
        return OverlaySummary(clusters=[], non_spatial=[], background_count=0, total_visible=0)
    w = max(view_bbox[2] - view_bbox[0], 1.0)
    h = max(view_bbox[3] - view_bbox[1], 1.0)

    # Filter visual overlays to spatial issues inside (or near) view_bbox so far outliers
    # and non-spatial document/layout rules (DXF009/DXF017) don't clutter model geometry
    visible_issues: list[Issue] = []
    non_spatial: list[Issue] = []
    expanded = bbox_expand(view_bbox, max(w, h) * 0.15)
    for iss in issues:
        if iss.rule in ("DXF009", "DXF017"):
            non_spatial.append(iss)
            continue
        lx, ly = iss.location
        if expanded[0] <= lx <= expanded[2] and expanded[1] <= ly <= expanded[3]:
            visible_issues.append(iss)

    clusters, background = _cluster_issues_for_overlay(
        visible_issues,
        view_bbox,
        max_pins=max_pins,
        cluster=cluster,
    )

    # Adaptive ring size: crisp & proportional even when a large titleblock surrounds small details
    crowded = len(visible_issues) > max(max_pins, 12)
    ring_r = min(w, h) * (0.015 if crowded else 0.021)

    # 1. Draw lower-priority background issues as unobtrusive translucent micro-dots
    if background:
        for sev in (Severity.INFO, Severity.WARNING, Severity.ERROR):
            pts = [i.location for i in background if i.severity == sev]
            if not pts:
                continue
            ax.scatter(
                [p[0] for p in pts],
                [p[1] for p in pts],
                s=14,
                color=_severity_color(sev, theme),
                alpha=0.36,
                edgecolors="none",
                zorder=4,
            )

    # 2. Draw subtle dots for secondary issues absorbed into clusters so spatial spread remains visible
    absorbed_pts: dict[Severity, list[Point2D]] = {}
    for cl in clusters:
        for mem in cl.members[1:]:
            absorbed_pts.setdefault(mem.severity, []).append(mem.location)
    for sev, pts in absorbed_pts.items():
        ax.scatter(
            [p[0] for p in pts],
            [p[1] for p in pts],
            s=16,
            color=_severity_color(sev, theme),
            alpha=0.45,
            edgecolors="none",
            zorder=5,
        )

    # 3. Draw top-priority cluster anchors, target rings, leaders, and numbered badges
    pin_coords = _layout_pin_positions([c.primary.location for c in clusters], view_bbox)

    for cl, pin in zip(clusters, pin_coords, strict=True):
        iss = cl.primary
        col = _severity_color(iss.severity, theme)

        # Highlight swept door-swing sector for DXF011 interferences
        if iss.rule == "DXF011" and iss.details.get("sector"):
            scx, scy, sr, sa, ea = iss.details["sector"]
            wedge = patches.Wedge(
                (scx, scy),
                sr,
                sa,
                ea,
                facecolor=col,
                edgecolor=col,
                linewidth=1.4,
                linestyle="--",
                alpha=0.22,
                zorder=5,
            )
            ax.add_patch(wedge)

        # Draw highlight box if bbox is meaningful and compact
        if iss.bbox is not None:
            bw = iss.bbox[2] - iss.bbox[0]
            bh = iss.bbox[3] - iss.bbox[1]
            if 0 < max(bw, bh) < bbox_diagonal(view_bbox) * 0.45:
                pad = max(ring_r * 0.25, min(w, h) * 0.006)
                rect = patches.FancyBboxPatch(
                    (iss.bbox[0] - pad, iss.bbox[1] - pad),
                    bw + 2 * pad,
                    bh + 2 * pad,
                    boxstyle=f"round,pad=0,rounding_size={pad * 0.6}",
                    linewidth=1.2,
                    linestyle="--",
                    edgecolor=col,
                    facecolor=col,
                    alpha=0.12,
                    zorder=5,
                )
                ax.add_patch(rect)
                rect_edge = patches.FancyBboxPatch(
                    (iss.bbox[0] - pad, iss.bbox[1] - pad),
                    bw + 2 * pad,
                    bh + 2 * pad,
                    boxstyle=f"round,pad=0,rounding_size={pad * 0.6}",
                    linewidth=1.2,
                    linestyle="--",
                    edgecolor=col,
                    facecolor="none",
                    alpha=0.88,
                    zorder=6,
                )
                ax.add_patch(rect_edge)

        # Target ring around exact defect coordinate
        ring = patches.Circle(
            iss.location,
            radius=ring_r,
            fill=False,
            edgecolor=col,
            linewidth=1.55,
            alpha=0.95,
            zorder=7,
        )
        ax.add_patch(ring)
        ax.plot(
            [iss.location[0], pin[0]],
            [iss.location[1], pin[1]],
            color=col,
            linewidth=1.05,
            alpha=0.85,
            zorder=7,
        )

        # Crisp numbered badge pin (pill with '+k' suffix when cluster absorbs nearby issues)
        badge_fg = (
            theme.badge_text_dark
            if iss.severity == Severity.WARNING and theme.name == "blueprint"
            else theme.badge_text_light
        )
        if cl.extra_count > 0:
            label_txt = f"{iss.id} +{cl.extra_count}"
            bstyle = "round,pad=0.26"
        else:
            label_txt = str(iss.id)
            bstyle = "circle,pad=0.26"
        ax.text(
            pin[0],
            pin[1],
            label_txt,
            color=badge_fg,
            fontsize=7.6,
            fontweight="bold",
            ha="center",
            va="center",
            zorder=9,
            parse_math=False,
            bbox={
                "boxstyle": bstyle,
                "facecolor": col,
                "edgecolor": theme.panel_bg,
                "linewidth": 1.15,
            },
        )

    return OverlaySummary(
        clusters=clusters,
        non_spatial=non_spatial,
        background_count=len(background),
        total_visible=len(visible_issues),
    )


def _draw_fixed_markers(
    ax: Axes,
    actions: list[FixAction],
    view_bbox: BBox,
    theme: ThemePalette,
) -> None:
    """Draw emerald repair highlights showing where autofixes healed the drawing."""
    if not actions:
        return
    w = max(view_bbox[2] - view_bbox[0], 1.0)
    h = max(view_bbox[3] - view_bbox[1], 1.0)
    ring_r = min(w, h) * 0.024

    for act in actions:
        if act.action == "nudge_text" and act.details.get("bbox"):
            bx0, by0, bx1, by1 = act.details["bbox"]
            pad = max(ring_r * 0.25, min(w, h) * 0.008)
            rect_fill = patches.FancyBboxPatch(
                (bx0 - pad, by0 - pad),
                (bx1 - bx0) + 2 * pad,
                (by1 - by0) + 2 * pad,
                boxstyle=f"round,pad=0,rounding_size={pad * 0.6}",
                linewidth=0,
                facecolor=theme.success,
                alpha=0.12,
                zorder=3,
            )
            rect_edge = patches.FancyBboxPatch(
                (bx0 - pad, by0 - pad),
                (bx1 - bx0) + 2 * pad,
                (by1 - by0) + 2 * pad,
                boxstyle=f"round,pad=0,rounding_size={pad * 0.6}",
                linewidth=1.35,
                linestyle="--",
                edgecolor=theme.success,
                facecolor="none",
                alpha=0.88,
                zorder=6,
            )
            ax.add_patch(rect_fill)
            ax.add_patch(rect_edge)
            continue

        halo = patches.Circle(
            act.location,
            radius=ring_r * 1.45,
            facecolor=theme.success,
            edgecolor="none",
            alpha=0.14,
            zorder=5,
        )
        ring = patches.Circle(
            act.location,
            radius=ring_r,
            fill=False,
            edgecolor=theme.success,
            linewidth=1.45,
            linestyle="-",
            alpha=0.9,
            zorder=6,
        )
        ax.add_patch(halo)
        ax.add_patch(ring)
        ax.scatter(
            [act.location[0]],
            [act.location[1]],
            s=18,
            color=theme.success,
            zorder=7,
        )


def _truncate(text: str, limit: int = 72) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _draw_legend_rows(
    card_ax: Axes,
    overlay: OverlaySummary,
    *,
    filtered_issues: list[Issue],
    total_issues_count: int,
    rf: RenderFilter,
    theme: ThemePalette,
    lang: str,
    max_rows: int = 12,
    y_top: float = 0.92,
    y_span: float = 0.88,
    fontsize: float = 8.2,
    tag_x: float = 0.015,
    msg_x: float = 0.18,
    msg_limit: int = 108,
) -> None:
    """Render legend rows matching canvas pins 1-to-1, plus clear declutter/filter notes."""
    if not filtered_issues:
        banner_key = "filtered_clean_banner" if rf.is_filtered and total_issues_count > 0 else "no_defects_banner"
        card_ax.text(
            tag_x,
            0.5,
            ui_text(banner_key, lang, total=total_issues_count),
            color=theme.success,
            fontsize=fontsize + 1.0,
            fontweight="bold",
            va="center",
            transform=card_ax.transAxes,
            parse_math=False,
        )
        return

    # Entries matching exact pinned clusters + non-spatial items (e.g. DXF009/DXF017)
    entries: list[tuple[Issue, int]] = [(cl.primary, cl.extra_count) for cl in overlay.clusters]
    for ns in overlay.non_spatial:
        entries.append((ns, 0))
    if not entries:
        entries = [(i, 0) for i in filtered_issues[:max_rows]]

    has_declutter = overlay.absorbed_count > 0 or overlay.background_count > 0
    has_filter_note = rf.is_filtered
    footer_notes: list[str] = []
    if has_filter_note:
        footer_notes.append(
            ui_text(
                "filtered_note",
                lang,
                shown=len(filtered_issues),
                total=total_issues_count,
                criteria=_format_filter_criteria(rf, lang),
            )
        )
    if has_declutter:
        footer_notes.append(
            ui_text(
                "declutter_note",
                lang,
                pins=len(overlay.clusters),
                absorbed=overlay.absorbed_count,
                dots=overlay.background_count,
            )
        )

    avail_rows = max(1, max_rows - len(footer_notes))
    overflow_entries = len(entries) > avail_rows
    if overflow_entries:
        shown = entries[: max(1, avail_rows - 1)]
        rem = len(entries) - len(shown)
        footer_notes.insert(0, ui_text("more_issues", lang, rem=rem))
    else:
        shown = entries

    total_lines = len(shown) + len(footer_notes)
    step = y_span / max(total_lines, 1)

    for idx, (iss, extra) in enumerate(shown):
        y = y_top - idx * step
        col = _severity_color(iss.severity, theme)
        plus = f"+{extra}" if extra > 0 else ""
        tag = f"#{iss.id}{plus:<3} [{iss.rule}]" if plus else f"#{iss.id:<3} [{iss.rule}]"
        card_ax.text(
            tag_x,
            y,
            tag,
            color=col,
            fontsize=fontsize,
            fontweight="bold",
            fontfamily="DejaVu Sans Mono",
            va="top",
            transform=card_ax.transAxes,
            parse_math=False,
        )
        card_ax.text(
            msg_x,
            y,
            _truncate(iss.message, msg_limit),
            color=theme.text_primary,
            fontsize=fontsize,
            fontfamily="sans-serif",
            va="top",
            transform=card_ax.transAxes,
            parse_math=False,
        )

    for n_idx, note in enumerate(footer_notes):
        y = y_top - (len(shown) + n_idx) * step
        card_ax.text(
            tag_x,
            y,
            note,
            color=theme.text_muted,
            fontsize=max(7.2, fontsize - 0.3),
            style="italic",
            va="top",
            transform=card_ax.transAxes,
            parse_math=False,
        )


def render_diagnostics(
    dxf_path: str | Path,
    output_path: str | Path,
    *,
    report: DiagnosticReport | None = None,
    config: CheckConfig | None = None,
    render_filter: RenderFilter | None = None,
    view_bbox: BBox | None = None,
    title_override: str | None = None,
    theme_name: str = "blueprint",
    dpi: int = 180,
) -> Path:
    """Render a single annotated diagnostic sheet (PNG or SVG) for a DXF drawing."""
    theme = THEMES.get(theme_name, THEMES["blueprint"])
    p = Path(dxf_path)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    cfg = config or CheckConfig()
    rf = render_filter or RenderFilter()
    doc = load_cad_document(p)
    rep = report or diagnose_document(doc, file_path=str(p), config=cfg)
    scene = build_scene_index(doc, cfg)
    vb = view_bbox or _compute_view_bounds(scene)

    shown_issues = filter_issues(rep.issues, rf)
    max_pin_budget = rf.max_pins if rf.max_pins > 0 else len(shown_issues)
    legend_lines = max(1, min(max(len(shown_issues), 1), max(12, min(max_pin_budget, 14))) + (1 if rf.is_filtered else 0))
    legend_lines = min(legend_lines, 14)
    extra_h = 0.75 + legend_lines * 0.24
    fig = plt.figure(figsize=(11.5, 6.8 + extra_h), dpi=dpi, facecolor=theme.fig_bg)

    # Main drawing axes
    bottom_frac = (extra_h + 0.35) / (6.8 + extra_h)
    ax = fig.add_axes([0.06, bottom_frac, 0.88, 0.90 - bottom_frac])
    _draw_scene(ax, scene, vb, theme, clip_to_view=view_bbox is not None)
    overlay = _draw_issue_overlays(
        ax,
        shown_issues,
        vb,
        theme,
        max_pins=rf.max_pins,
        cluster=rf.cluster,
    )

    # Header bar
    lang = cfg.lang
    status_color = theme.success if rep.passed else theme.error
    status_label = ui_text("pass" if rep.passed else "fail", lang)
    fig.text(
        0.06,
        0.955,
        title_override or f"DXF DOCTOR  ·  {p.name}",
        color=theme.text_primary,
        fontsize=13,
        fontweight="bold",
        va="center",
        parse_math=False,
    )
    fig.text(
        0.94,
        0.955,
        ui_text("diag_badge", lang, status=status_label, score=rep.score, err=rep.error_count, warn=rep.warning_count),
        color=theme.badge_text_light,
        fontsize=9.5,
        fontweight="bold",
        ha="right",
        va="center",
        bbox={"boxstyle": "round,pad=0.35", "facecolor": status_color, "edgecolor": "none"},
        parse_math=False,
    )

    # Footer legend card
    card_ax = fig.add_axes([0.06, 0.025, 0.88, bottom_frac - 0.065])
    card_ax.set_facecolor(theme.card_bg)
    card_ax.set_xticks([])
    card_ax.set_yticks([])
    for sp in card_ax.spines.values():
        sp.set_edgecolor(theme.border)
        sp.set_linewidth(0.9)

    _draw_legend_rows(
        card_ax,
        overlay,
        filtered_issues=shown_issues,
        total_issues_count=len(rep.issues),
        rf=rf,
        theme=theme,
        lang=lang,
        max_rows=13,
    )

    fig.savefig(str(out), dpi=dpi, facecolor=theme.fig_bg)
    plt.close(fig)
    return out


def render_comparison(
    before_path: str | Path,
    after_path: str | Path,
    fix_report: FixReport,
    output_path: str | Path,
    *,
    config: CheckConfig | None = None,
    render_filter: RenderFilter | None = None,
    theme_name: str = "blueprint",
    dpi: int = 180,
) -> Path:
    """Render a side-by-side BEFORE vs AFTER visual comparison sheet (PNG or SVG)."""
    theme = THEMES.get(theme_name, THEMES["blueprint"])
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    cfg = config or CheckConfig()
    rf = render_filter or RenderFilter()

    doc_before = load_cad_document(before_path)
    doc_after = load_cad_document(after_path)
    scene_before = build_scene_index(doc_before, cfg)
    scene_after = build_scene_index(doc_after, cfg)

    # Shared viewport bounds so BEFORE and AFTER align pixel-for-pixel
    shared_core = bbox_union(scene_before.core_bbox, scene_after.core_bbox)
    if shared_core is None:
        shared_core = (0.0, 0.0, 100.0, 100.0)
    sw = max(shared_core[2] - shared_core[0], 1.0)
    sh = max(shared_core[3] - shared_core[1], 1.0)
    pad = max(sw, sh) * 0.115
    view_bbox = (shared_core[0] - pad, shared_core[1] - pad, shared_core[2] + pad, shared_core[3] + pad)

    before_issues = filter_issues(fix_report.before.issues, rf)
    after_issues = filter_issues(fix_report.after.issues, rf)

    max_rows = max(len(before_issues), len(fix_report.actions), 1)
    shown_rows = min(max_rows, 10)
    footer_in = 0.55 + shown_rows * 0.22
    total_h = 6.2 + footer_in
    fig = plt.figure(figsize=(16.0, total_h), dpi=dpi, facecolor=theme.fig_bg)

    bottom_frac = (footer_in + 0.35) / total_h
    plot_h = 0.865 - bottom_frac

    ax_left = fig.add_axes([0.04, bottom_frac, 0.44, plot_h])
    ax_right = fig.add_axes([0.52, bottom_frac, 0.44, plot_h])

    _draw_scene(ax_left, scene_before, view_bbox, theme)
    overlay_before = _draw_issue_overlays(
        ax_left,
        before_issues,
        view_bbox,
        theme,
        max_pins=rf.max_pins,
        cluster=rf.cluster,
    )

    _draw_scene(ax_right, scene_after, view_bbox, theme)
    _draw_fixed_markers(ax_right, fix_report.actions, view_bbox, theme)
    if after_issues:
        _draw_issue_overlays(
            ax_right,
            after_issues,
            view_bbox,
            theme,
            max_pins=rf.max_pins,
            cluster=rf.cluster,
        )

    # Top title banner
    lang = cfg.lang
    name = Path(before_path).name
    fig.text(
        0.04,
        0.955,
        ui_text("compare_header", lang, name=name),
        color=theme.text_primary,
        fontsize=13.5,
        fontweight="bold",
        va="center",
        parse_math=False,
    )
    delta_col = theme.success if fix_report.after.passed else theme.warning
    fig.text(
        0.96,
        0.955,
        ui_text("compare_badge", lang, s1=fix_report.before.score, s2=fix_report.after.score, n=len(fix_report.actions)),
        color=theme.badge_text_light,
        fontsize=9.8,
        fontweight="bold",
        ha="right",
        va="center",
        bbox={"boxstyle": "round,pad=0.35", "facecolor": delta_col, "edgecolor": "none"},
        parse_math=False,
    )

    # Sub-panel titles
    before_status = ui_text("pass" if fix_report.before.passed else "fail", lang)
    before_col = theme.success if fix_report.before.passed else theme.error
    ax_left.set_title(
        ui_text("before_title", lang, status=before_status, score=fix_report.before.score, count=len(fix_report.before.issues)),
        color=before_col,
        fontsize=10.5,
        fontweight="bold",
        loc="left",
        pad=10,
    )

    after_status = ui_text("pass" if fix_report.after.passed else "fail", lang)
    after_col = theme.success if fix_report.after.passed else theme.error
    ax_right.set_title(
        ui_text("after_title", lang, status=after_status, score=fix_report.after.score, count=len(fix_report.after.issues)),
        color=after_col,
        fontsize=10.5,
        fontweight="bold",
        loc="left",
        pad=10,
    )

    # Bottom dual cards: Detected Defects (left) + Applied Fixes (right)
    card_h = bottom_frac - 0.068
    left_card = fig.add_axes([0.04, 0.022, 0.44, card_h])
    right_card = fig.add_axes([0.52, 0.022, 0.44, card_h])
    for card, header_txt, header_col in (
        (left_card, ui_text("detected_defects", lang), theme.error if not fix_report.before.passed else theme.warning),
        (right_card, ui_text("applied_autofixes", lang), theme.success),
    ):
        card.set_facecolor(theme.card_bg)
        card.set_xticks([])
        card.set_yticks([])
        for sp in card.spines.values():
            sp.set_edgecolor(theme.border)
            sp.set_linewidth(0.9)
        card.text(
            0.02,
            0.94,
            header_txt,
            color=header_col,
            fontsize=8.3,
            fontweight="bold",
            va="top",
            transform=card.transAxes,
            parse_math=False,
        )

    max_card_rows = 10
    row_step = 0.78 / max(shown_rows, 1)
    _draw_legend_rows(
        left_card,
        overlay_before,
        filtered_issues=before_issues,
        total_issues_count=len(fix_report.before.issues),
        rf=rf,
        theme=theme,
        lang=lang,
        max_rows=max_card_rows,
        y_top=0.80,
        y_span=0.78,
        fontsize=7.6,
        tag_x=0.02,
        msg_x=0.22,
        msg_limit=68,
    )

    actions_overflow = len(fix_report.actions) > max_card_rows
    actions_shown = (
        fix_report.actions[: max_card_rows - 1] if actions_overflow else fix_report.actions
    )
    if not actions_shown:
        right_card.text(
            0.02,
            0.78,
            ui_text("no_autofix_needed", lang),
            color=theme.text_muted,
            fontsize=8.0,
            va="top",
            transform=right_card.transAxes,
            parse_math=False,
        )
    else:
        for idx, act in enumerate(actions_shown):
            y = 0.80 - idx * row_step
            right_card.text(
                0.02,
                y,
                f"[OK] [{act.rule}]",
                color=theme.success,
                fontsize=7.6,
                fontweight="bold",
                fontfamily="DejaVu Sans Mono",
                va="top",
                transform=right_card.transAxes,
                parse_math=False,
            )
            right_card.text(
                0.195,
                y,
                _truncate(act.description, 72),
                color=theme.text_primary,
                fontsize=7.6,
                fontfamily="sans-serif",
                va="top",
                transform=right_card.transAxes,
                parse_math=False,
            )
        if actions_overflow:
            rem = len(fix_report.actions) - len(actions_shown)
            y = 0.80 - len(actions_shown) * row_step
            right_card.text(
                0.02,
                y,
                ui_text("more_actions", lang, rem=rem),
                color=theme.text_muted,
                fontsize=7.5,
                style="italic",
                va="top",
                transform=right_card.transAxes,
                parse_math=False,
            )

    fig.savefig(str(out), dpi=dpi, facecolor=theme.fig_bg)
    plt.close(fig)
    return out


def _sheet_status_color(sheet: SheetReport, theme: ThemePalette) -> str:
    if sheet.error_count > 0:
        return theme.error
    if sheet.warning_count > 0:
        return theme.warning
    return theme.success


def render_sheet_overview(
    dxf_path: str | Path,
    multi_report: MultiSheetReport,
    output_path: str | Path,
    *,
    config: CheckConfig | None = None,
    theme_name: str = "blueprint",
    dpi: int = 180,
) -> Path:
    """Render a bird's-eye traffic-light overview dashboard covering all detected sheets."""
    theme = THEMES.get(theme_name, THEMES["blueprint"])
    p = Path(dxf_path)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    cfg = config or CheckConfig()

    doc = load_cad_document(p)
    scene = build_scene_index(doc, cfg)

    # Frame the union of Model Space sheets (Paper Space layouts still appear in the status matrix card)
    ms_sheets = [sh for sh in multi_report.sheets if sh.detection_mode != "layout"]
    sheets_union: BBox | None = None
    for sh in ms_sheets:
        sheets_union = bbox_union(sheets_union, sh.bbox)
    base = sheets_union or scene.core_bbox or (0.0, 0.0, 100.0, 100.0)
    bw = max(base[2] - base[0], 1.0)
    bh = max(base[3] - base[1], 1.0)
    pad = max(bw, bh) * 0.06
    view_bbox: BBox = (base[0] - pad, base[1] - pad, base[2] + pad, base[3] + pad)

    cols = 4 if len(multi_report.sheets) >= 12 else (2 if len(multi_report.sheets) >= 4 else 1)
    rows_needed = max(1, math.ceil(len(multi_report.sheets) / cols))
    card_h_in = 0.55 + rows_needed * 0.25
    total_h = 7.4 + card_h_in

    fig = plt.figure(figsize=(16.0, total_h), dpi=dpi, facecolor=theme.fig_bg)
    bottom_frac = (card_h_in + 0.35) / total_h
    ax = fig.add_axes([0.04, bottom_frac, 0.92, 0.89 - bottom_frac])

    # Skip microscopic text on crowded overview canvases (>= 6 sheets) so layout stays crisp and fast
    _draw_scene(ax, scene, view_bbox, theme, draw_texts=len(ms_sheets) < 6)

    # Draw color-coded traffic-light frames and pill tags around every Model Space sheet
    for sh in ms_sheets:
        col = _sheet_status_color(sh, theme)
        sw = max(sh.bbox[2] - sh.bbox[0], 1.0)
        sh_h = max(sh.bbox[3] - sh.bbox[1], 1.0)
        spad = min(sw, sh_h) * 0.035

        wash = patches.FancyBboxPatch(
            (sh.bbox[0] - spad, sh.bbox[1] - spad),
            sw + 2 * spad,
            sh_h + 2 * spad,
            boxstyle=f"round,pad=0,rounding_size={spad * 0.8}",
            facecolor=col,
            edgecolor="none",
            alpha=0.10 if sh.passed else 0.16,
            zorder=4,
        )
        border = patches.FancyBboxPatch(
            (sh.bbox[0] - spad, sh.bbox[1] - spad),
            sw + 2 * spad,
            sh_h + 2 * spad,
            boxstyle=f"round,pad=0,rounding_size={spad * 0.8}",
            facecolor="none",
            edgecolor=col,
            linewidth=2.0 if not sh.passed else 1.4,
            linestyle="-" if sh.passed else "--",
            alpha=0.95,
            zorder=6,
        )
        ax.add_patch(wash)
        ax.add_patch(border)

        pill_text = (
            f"{sh.sheet_id} · {sh.score}"
            if not sh.issues
            else f"{sh.sheet_id} · {sh.score} ({len(sh.issues)})"
        )
        badge_fg = (
            theme.badge_text_dark
            if sh.error_count == 0 and sh.warning_count > 0 and theme.name == "blueprint"
            else theme.badge_text_light
        )
        ax.text(
            sh.bbox[0] + sw * 0.5,
            sh.bbox[3] + spad * 1.15,
            pill_text,
            color=badge_fg,
            fontsize=7.6 if len(multi_report.sheets) >= 12 else 8.8,
            fontweight="bold",
            fontfamily="DejaVu Sans Mono",
            ha="center",
            va="bottom",
            zorder=9,
            bbox={"boxstyle": "round,pad=0.24", "facecolor": col, "edgecolor": theme.panel_bg, "linewidth": 0.9},
        )

    # Top banner
    lang = cfg.lang
    status_col = theme.success if multi_report.passed else (
        theme.error if any(s.error_count > 0 for s in multi_report.sheets) else theme.warning
    )
    fig.text(
        0.04,
        0.955,
        ui_text("overview_header", lang, name=p.name),
        color=theme.text_primary,
        fontsize=13.5,
        fontweight="bold",
        va="center",
        parse_math=False,
    )
    fig.text(
        0.96,
        0.955,
        ui_text(
            "overview_badge",
            lang,
            passed=multi_report.passed_sheets,
            total=multi_report.sheet_count,
            score=multi_report.overall_score,
            issues=multi_report.total_issues,
            sec=multi_report.elapsed_seconds,
        ),
        color=theme.badge_text_light,
        fontsize=9.3,
        fontweight="bold",
        ha="right",
        va="center",
        bbox={"boxstyle": "round,pad=0.35", "facecolor": status_col, "edgecolor": "none"},
        parse_math=False,
    )

    # Bottom sheet-status matrix card
    card = fig.add_axes([0.04, 0.02, 0.92, bottom_frac - 0.055])
    card.set_facecolor(theme.card_bg)
    card.set_xticks([])
    card.set_yticks([])
    for sp in card.spines.values():
        sp.set_edgecolor(theme.border)
        sp.set_linewidth(0.9)

    header_note = ui_text(
        "sheet_matrix",
        lang,
        sheets=multi_report.sheet_count,
        ents=multi_report.summary.entity_count,
        outliers=len(multi_report.global_issues),
    )
    card.text(
        0.015,
        0.93,
        header_note,
        color=theme.text_muted,
        fontsize=8.1,
        fontweight="bold",
        va="top",
        transform=card.transAxes,
        parse_math=False,
    )

    col_w = 0.97 / cols
    row_step = 0.76 / max(rows_needed, 1)
    for idx, sh in enumerate(multi_report.sheets):
        r = idx // cols
        c = idx % cols
        x0 = 0.015 + c * col_w
        y0 = 0.77 - r * row_step
        col = _sheet_status_color(sh, theme)
        st_lbl = ui_text("pass" if sh.passed else "fail", lang)
        title_short = _truncate(sh.title, 14 if cols >= 4 else 28)
        card.text(
            x0,
            y0,
            f"● {sh.sheet_id}",
            color=col,
            fontsize=7.7,
            fontweight="bold",
            fontfamily="DejaVu Sans Mono",
            va="top",
            transform=card.transAxes,
        )
        card.text(
            x0 + col_w * 0.22,
            y0,
            f"{title_short}",
            color=theme.text_primary,
            fontsize=7.5,
            fontfamily="sans-serif",
            va="top",
            transform=card.transAxes,
            parse_math=False,
        )
        card.text(
            x0 + col_w * 0.94,
            y0,
            f"{st_lbl} {sh.score:>3} ({len(sh.issues)})",
            color=col,
            fontsize=7.4,
            fontweight="bold",
            fontfamily="sans-serif",
            ha="right",
            va="top",
            transform=card.transAxes,
            parse_math=False,
        )

    fig.savefig(str(out), dpi=dpi, facecolor=theme.fig_bg)
    plt.close(fig)
    return out


def render_sheet_slices(
    before_path: str | Path,
    after_path: str | Path,
    fix_report: MultiSheetFixReport,
    output_dir: str | Path,
    *,
    config: CheckConfig | None = None,
    render_filter: RenderFilter | None = None,
    theme_name: str = "blueprint",
    dpi: int = 160,
    only_affected: bool = True,
    max_sheets: int = 25,
) -> list[Path]:
    """Render zoomed per-sheet BEFORE vs AFTER comparison images for defective sheets."""
    theme = THEMES.get(theme_name, THEMES["blueprint"])
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cfg = config or CheckConfig()
    rf = render_filter or RenderFilter()

    doc_before = load_cad_document(before_path)
    doc_after = load_cad_document(after_path)
    scene_before = build_scene_index(doc_before, cfg)
    scene_after = build_scene_index(doc_after, cfg)

    after_by_id = {s.sheet_id: s for s in fix_report.after.sheets}
    actions_by_id: dict[str, list[FixAction]] = {}
    for act in fix_report.actions:
        if act.sheet_id:
            actions_by_id.setdefault(act.sheet_id, []).append(act)

    rendered: list[Path] = []
    for sh_before in fix_report.before.sheets:
        if only_affected and not sh_before.issues:
            continue
        if len(rendered) >= max_sheets:
            break
        sh_after = after_by_id.get(sh_before.sheet_id)
        sh_actions = actions_by_id.get(sh_before.sheet_id, [])

        cur_scene_before = scene_before
        cur_scene_after = scene_after
        if sh_before.detection_mode == "layout" and sh_before.title.startswith("[Layout] "):
            lname = sh_before.title.removeprefix("[Layout] ")
            if lname in doc_before.layout_names():
                cur_scene_before = build_scene_index(
                    doc_before,
                    cfg,
                    entities=[e for e in doc_before.layouts.get(lname) if e.dxftype() != "VIEWPORT"],
                )
            if lname in doc_after.layout_names():
                cur_scene_after = build_scene_index(
                    doc_after,
                    cfg,
                    entities=[e for e in doc_after.layouts.get(lname) if e.dxftype() != "VIEWPORT"],
                )

        box = bbox_union(sh_before.bbox, sh_after.bbox if sh_after else None) or sh_before.bbox
        sw = max(box[2] - box[0], 1.0)
        sh_h = max(box[3] - box[1], 1.0)
        pad = max(sw, sh_h) * 0.11
        view_bbox: BBox = (box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad)

        after_issues = sh_after.issues if sh_after else []
        after_score = sh_after.score if sh_after else sh_before.score
        after_passed = sh_after.passed if sh_after else sh_before.passed

        max_rows = max(len(sh_before.issues), len(sh_actions), 1)
        shown_rows = min(max_rows, 10)
        footer_in = 0.55 + shown_rows * 0.22
        total_h = 6.2 + footer_in
        fig = plt.figure(figsize=(16.0, total_h), dpi=dpi, facecolor=theme.fig_bg)

        bottom_frac = (footer_in + 0.35) / total_h
        plot_h = 0.865 - bottom_frac
        ax_left = fig.add_axes([0.04, bottom_frac, 0.44, plot_h])
        ax_right = fig.add_axes([0.52, bottom_frac, 0.44, plot_h])

        _draw_scene(ax_left, cur_scene_before, view_bbox, theme, clip_to_view=True)
        sh_before_filtered = filter_issues(sh_before.issues, rf)
        overlay_left = _draw_issue_overlays(
            ax_left,
            sh_before_filtered,
            view_bbox,
            theme,
            max_pins=rf.max_pins,
            cluster=rf.cluster,
        )

        _draw_scene(ax_right, cur_scene_after, view_bbox, theme, clip_to_view=True)
        _draw_fixed_markers(ax_right, sh_actions, view_bbox, theme)
        after_filtered = filter_issues(after_issues, rf)
        if after_filtered:
            _draw_issue_overlays(
                ax_right,
                after_filtered,
                view_bbox,
                theme,
                max_pins=rf.max_pins,
                cluster=rf.cluster,
            )

        lang = cfg.lang
        fig.text(
            0.04,
            0.955,
            f"DXF DOCTOR  ·  {sh_before.sheet_id}: {sh_before.title}  ({Path(before_path).name})",
            color=theme.text_primary,
            fontsize=13.0,
            fontweight="bold",
            va="center",
            parse_math=False,
        )
        delta_col = theme.success if after_passed else theme.warning
        fig.text(
            0.96,
            0.955,
            ui_text("compare_badge", lang, s1=sh_before.score, s2=after_score, n=len(sh_actions)),
            color=theme.badge_text_light,
            fontsize=9.6,
            fontweight="bold",
            ha="right",
            va="center",
            bbox={"boxstyle": "round,pad=0.35", "facecolor": delta_col, "edgecolor": "none"},
            parse_math=False,
        )

        ax_left.set_title(
            ui_text("before_title", lang, status=ui_text("pass" if sh_before.passed else "fail", lang), score=sh_before.score, count=len(sh_before.issues)),
            color=theme.success if sh_before.passed else theme.error,
            fontsize=10.3,
            fontweight="bold",
            loc="left",
            pad=10,
        )
        ax_right.set_title(
            ui_text("after_title", lang, status=ui_text("pass" if after_passed else "fail", lang), score=after_score, count=len(after_issues)),
            color=theme.success if after_passed else theme.error,
            fontsize=10.3,
            fontweight="bold",
            loc="left",
            pad=10,
        )

        card_h = bottom_frac - 0.068
        left_card = fig.add_axes([0.04, 0.022, 0.44, card_h])
        right_card = fig.add_axes([0.52, 0.022, 0.44, card_h])
        for card, header_txt, header_col in (
            (left_card, ui_text("sheet_detected_defects", lang, sid=sh_before.sheet_id), theme.error if not sh_before.passed else theme.warning),
            (right_card, ui_text("sheet_applied_autofixes", lang, sid=sh_before.sheet_id), theme.success),
        ):
            card.set_facecolor(theme.card_bg)
            card.set_xticks([])
            card.set_yticks([])
            for sp in card.spines.values():
                sp.set_edgecolor(theme.border)
                sp.set_linewidth(0.9)
            card.text(0.02, 0.94, header_txt, color=header_col, fontsize=8.3, fontweight="bold", va="top", transform=card.transAxes, parse_math=False)

        row_step = 0.78 / max(shown_rows, 1)
        _draw_legend_rows(
            left_card,
            overlay_left,
            filtered_issues=sh_before_filtered,
            total_issues_count=len(sh_before.issues),
            rf=rf,
            theme=theme,
            lang=lang,
            max_rows=10,
            y_top=0.80,
            y_span=0.78,
            fontsize=7.6,
            tag_x=0.02,
            msg_x=0.22,
            msg_limit=68,
        )

        if not sh_actions:
            right_card.text(0.02, 0.78, ui_text("no_autofix_needed", lang), color=theme.text_muted, fontsize=8.0, va="top", transform=right_card.transAxes, parse_math=False)
        else:
            for idx, act in enumerate(sh_actions[:10]):
                y = 0.80 - idx * row_step
                right_card.text(0.02, y, f"[OK] [{act.rule}]", color=theme.success, fontsize=7.6, fontweight="bold", fontfamily="DejaVu Sans Mono", va="top", transform=right_card.transAxes, parse_math=False)
                right_card.text(0.195, y, _truncate(act.description, 72), color=theme.text_primary, fontsize=7.6, fontfamily="sans-serif", va="top", transform=right_card.transAxes, parse_math=False)

        slice_path = out_dir / f"{sh_before.sheet_id}_compare.png"
        fig.savefig(str(slice_path), dpi=dpi, facecolor=theme.fig_bg)
        plt.close(fig)
        rendered.append(slice_path)

    return rendered


@dataclass
class HotspotRegion:
    """Detected dense defect cluster region for automatic zoomed detail crops."""

    issues: list[Issue]
    crop_bbox: BBox
    risk_score: int


def _grid_connected_components(issues: list[Issue], link_dist: float) -> list[list[Issue]]:
    """Group issues into spatial connected components in O(N) using a uniform grid."""
    cell = max(link_dist, 1e-6)
    buckets: dict[tuple[int, int], list[int]] = {}
    for idx, iss in enumerate(issues):
        cx = math.floor(iss.location[0] / cell)
        cy = math.floor(iss.location[1] / cell)
        buckets.setdefault((cx, cy), []).append(idx)

    parent = list(range(len(issues)))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    for (gx, gy), idxs in buckets.items():
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                neigh = buckets.get((gx + dx, gy + dy))
                if not neigh:
                    continue
                for i in idxs:
                    pi = issues[i].location
                    for j in neigh:
                        if j <= i:
                            continue
                        if dist(pi, issues[j].location) <= link_dist:
                            _union(i, j)

    groups: dict[int, list[Issue]] = {}
    for idx, iss in enumerate(issues):
        groups.setdefault(_find(idx), []).append(iss)
    return list(groups.values())


def _hotspot_risk(comp: list[Issue]) -> int:
    total = 0
    for iss in comp:
        if iss.severity == Severity.ERROR and not iss.autofixable:
            total += 12
        elif iss.severity == Severity.ERROR:
            total += 5
        elif not iss.autofixable:
            total += 4
        else:
            total += 1
    return total


def _build_hotspot_bbox(comp: list[Issue], base_bbox: BBox, target_aspect: float = 1.35) -> BBox:
    bw = max(base_bbox[2] - base_bbox[0], 1.0)
    bh = max(base_bbox[3] - base_bbox[1], 1.0)
    bdiag = bbox_diagonal(base_bbox)
    raw: BBox | None = None
    for iss in comp:
        lx, ly = iss.location
        raw = bbox_union(raw, (lx, ly, lx, ly))
        if iss.bbox is not None:
            iw = iss.bbox[2] - iss.bbox[0]
            ih = iss.bbox[3] - iss.bbox[1]
            if 0 < max(iw, ih) < bdiag * 0.35:
                raw = bbox_union(raw, iss.bbox)
    if raw is None:
        return base_bbox
    rw = max(raw[2] - raw[0], 0.0)
    rh = max(raw[3] - raw[1], 0.0)
    min_side = max(min(bw, bh) * 0.16, 1.0)
    pad = max(rw, rh, min_side) * 0.30
    cx = (raw[0] + raw[2]) * 0.5
    cy = (raw[1] + raw[3]) * 0.5
    w = max(rw + 2.0 * pad, min_side * 1.4)
    h = max(rh + 2.0 * pad, min_side * 1.1)
    if w / h < target_aspect * 0.72:
        w = h * target_aspect * 0.85
    elif w / h > target_aspect * 1.45:
        h = w / (target_aspect * 1.25)
    return (cx - w * 0.5, cy - h * 0.5, cx + w * 0.5, cy + h * 0.5)


def detect_hotspots(
    issues: list[Issue],
    base_bbox: BBox,
    *,
    max_crops: int = 4,
) -> list[HotspotRegion]:
    """Identify up to max_crops dense spatial defect regions ranked by engineering risk."""
    w = max(base_bbox[2] - base_bbox[0], 1.0)
    h = max(base_bbox[3] - base_bbox[1], 1.0)
    expanded = bbox_expand(base_bbox, max(w, h) * 0.15)
    spatial = [
        i
        for i in issues
        if i.rule not in ("DXF009", "DXF017")
        and expanded[0] <= i.location[0] <= expanded[2]
        and expanded[1] <= i.location[1] <= expanded[3]
    ]
    if not spatial:
        return []

    diag = max(bbox_diagonal(base_bbox), 1.0)
    raw_comps = _grid_connected_components(spatial, diag * 0.10)
    # Split any oversized component that still bridges two separate sub-drawings/rooms
    comps: list[list[Issue]] = []
    for comp in raw_comps:
        if len(comp) >= 8:
            xs = [i.location[0] for i in comp]
            ys = [i.location[1] for i in comp]
            span = math.hypot(max(xs) - min(xs), max(ys) - min(ys))
            if span > diag * 0.30:
                sub = _grid_connected_components(comp, diag * 0.065)
                if len(sub) > 1:
                    comps.extend(sub)
                    continue
        comps.append(comp)

    regions = [
        HotspotRegion(
            issues=comp,
            crop_bbox=_build_hotspot_bbox(comp, base_bbox),
            risk_score=_hotspot_risk(comp),
        )
        for comp in comps
    ]
    regions.sort(key=lambda r: (-r.risk_score, -len(r.issues)))
    return regions[: max(1, max_crops)]


def render_hotspot_crops(
    dxf_path: str | Path,
    output_path: str | Path,
    *,
    report: DiagnosticReport | None = None,
    issues_override: list[Issue] | None = None,
    base_bbox: BBox | None = None,
    title_override: str | None = None,
    scene: SceneIndex | None = None,
    config: CheckConfig | None = None,
    render_filter: RenderFilter | None = None,
    max_crops: int = 4,
    pins_per_crop: int = 8,
    theme_name: str = "blueprint",
    dpi: int = 180,
) -> Path:
    """Render an automatic 2x2 / 1xN zoomed hotspot detail grid so dense drawings stay legible."""
    theme = THEMES.get(theme_name, THEMES["blueprint"])
    p = Path(dxf_path)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    cfg = config or CheckConfig()
    rf = render_filter or RenderFilter()

    if scene is not None and (report is not None or issues_override is not None):
        rep = report
        cur_scene = scene
    else:
        doc = load_cad_document(p)
        rep = report if (report is not None or issues_override is not None) else diagnose_document(doc, file_path=str(p), config=cfg)
        cur_scene = scene or build_scene_index(doc, cfg)
    raw_issues = list(issues_override) if issues_override is not None else (list(rep.issues) if rep is not None else [])
    shown_issues = filter_issues(raw_issues, rf)

    vb = base_bbox or _compute_view_bounds(cur_scene)
    hotspots = detect_hotspots(shown_issues, vb, max_crops=max_crops)

    if not hotspots:
        return render_diagnostics(
            p,
            out,
            report=rep,
            config=cfg,
            render_filter=rf,
            view_bbox=base_bbox,
            title_override=title_override,
            theme_name=theme_name,
            dpi=dpi,
        )

    k = len(hotspots)
    if k == 1:
        nrows, ncols, fig_w, fig_h = 1, 1, 11.8, 8.6
    elif k == 2:
        nrows, ncols, fig_w, fig_h = 1, 2, 16.0, 8.2
    else:
        nrows, ncols, fig_w, fig_h = 2, 2, 16.0, 12.2

    fig = plt.figure(figsize=(fig_w, fig_h), dpi=dpi, facecolor=theme.fig_bg)
    lang = cfg.lang

    covered = sum(len(h.issues) for h in hotspots)
    fig.text(
        0.035,
        0.968,
        title_override or ui_text("hotspot_header", lang, name=p.name),
        color=theme.text_primary,
        fontsize=13.0,
        fontweight="bold",
        va="center",
        parse_math=False,
    )
    badge_col = theme.error if any(i.severity == Severity.ERROR for h in hotspots for i in h.issues) else theme.warning
    fig.text(
        0.965,
        0.968,
        ui_text("hotspot_badge", lang, k=k, shown=covered, total=len(shown_issues)),
        color=theme.badge_text_light,
        fontsize=9.3,
        fontweight="bold",
        ha="right",
        va="center",
        bbox={"boxstyle": "round,pad=0.34", "facecolor": badge_col, "edgecolor": "none"},
        parse_math=False,
    )

    margin_x = 0.04
    gap_x = 0.045
    top_y = 0.915
    bottom_y = 0.025
    gap_y = 0.055 if nrows > 1 else 0.0
    cell_w = (1.0 - 2 * margin_x - (ncols - 1) * gap_x) / ncols
    cell_h = (top_y - bottom_y - (nrows - 1) * gap_y) / nrows

    for idx, hs in enumerate(hotspots):
        r = idx // ncols
        c = idx % ncols
        x0 = margin_x + c * (cell_w + gap_x)
        y_cell_bot = top_y - (r + 1) * cell_h - r * gap_y

        card_h = cell_h * 0.25
        plot_gap = cell_h * 0.045
        plot_h = cell_h - card_h - plot_gap

        ax = fig.add_axes([x0, y_cell_bot + card_h + plot_gap, cell_w, plot_h])
        _draw_scene(ax, cur_scene, hs.crop_bbox, theme, clip_to_view=True)
        ov = _draw_issue_overlays(
            ax,
            hs.issues,
            hs.crop_bbox,
            theme,
            max_pins=pins_per_crop,
            cluster=rf.cluster,
        )

        # Summarize top rules present in this hotspot
        top_rules: list[str] = []
        for iss in hs.issues:
            if iss.rule not in top_rules:
                top_rules.append(iss.rule)
            if len(top_rules) >= 3:
                break
        p_col = theme.error if any(i.severity == Severity.ERROR for i in hs.issues) else theme.warning
        ax.set_title(
            ui_text("hotspot_panel_title", lang, idx=idx + 1, count=len(hs.issues), rules=", ".join(top_rules)),
            color=p_col,
            fontsize=9.6,
            fontweight="bold",
            loc="left",
            pad=7,
        )

        card = fig.add_axes([x0, y_cell_bot, cell_w, card_h])
        card.set_facecolor(theme.card_bg)
        card.set_xticks([])
        card.set_yticks([])
        for sp in card.spines.values():
            sp.set_edgecolor(theme.border)
            sp.set_linewidth(0.85)

        _draw_legend_rows(
            card,
            ov,
            filtered_issues=hs.issues,
            total_issues_count=len(hs.issues),
            rf=RenderFilter(max_pins=pins_per_crop, cluster=rf.cluster),
            theme=theme,
            lang=lang,
            max_rows=5,
            y_top=0.90,
            y_span=0.84,
            fontsize=7.3,
            tag_x=0.02,
            msg_x=0.25 if ncols == 2 else 0.19,
            msg_limit=52 if ncols == 2 else 82,
        )

    fig.savefig(str(out), dpi=dpi, facecolor=theme.fig_bg)
    plt.close(fig)
    return out


def render_sheet_diagnostics(
    dxf_path: str | Path,
    multi_report: MultiSheetReport,
    output_dir: str | Path,
    *,
    config: CheckConfig | None = None,
    render_filter: RenderFilter | None = None,
    theme_name: str = "blueprint",
    dpi: int = 160,
    only_affected: bool = True,
    sheet_ids: set[str] | None = None,
    include_hotspots: bool = False,
    max_sheets: int = 25,
) -> list[Path]:
    """Render check-only zoomed per-sheet PNGs (and optional 2x2 hotspot crops) without autofixing."""
    theme = THEMES.get(theme_name, THEMES["blueprint"])
    p = Path(dxf_path)
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cfg = config or CheckConfig()
    rf = render_filter or RenderFilter()
    lang = cfg.lang

    doc = load_cad_document(p)
    ms_scene = build_scene_index(doc, cfg)
    want_ids = {s.upper() for s in sheet_ids} if sheet_ids else None

    rendered: list[Path] = []
    for sh in multi_report.sheets:
        if want_ids is not None and sh.sheet_id.upper() not in want_ids:
            continue
        if only_affected and not sh.issues:
            continue
        if len(rendered) >= max_sheets:
            break

        cur_scene = ms_scene
        if sh.detection_mode == "layout" and sh.title.startswith("[Layout] "):
            lname = sh.title.removeprefix("[Layout] ")
            if lname in doc.layout_names():
                cur_scene = build_scene_index(
                    doc,
                    cfg,
                    entities=[e for e in doc.layouts.get(lname) if e.dxftype() != "VIEWPORT"],
                )

        sw = max(sh.bbox[2] - sh.bbox[0], 1.0)
        sh_h = max(sh.bbox[3] - sh.bbox[1], 1.0)
        pad = max(sw, sh_h) * 0.09
        vb: BBox = (sh.bbox[0] - pad, sh.bbox[1] - pad, sh.bbox[2] + pad, sh.bbox[3] + pad)

        shown_issues = filter_issues(sh.issues, rf)
        legend_lines = max(1, min(max(len(shown_issues), 1), 13))
        extra_h = 0.75 + legend_lines * 0.24
        fig = plt.figure(figsize=(11.8, 6.9 + extra_h), dpi=dpi, facecolor=theme.fig_bg)
        bottom_frac = (extra_h + 0.35) / (6.9 + extra_h)

        ax = fig.add_axes([0.06, bottom_frac, 0.88, 0.90 - bottom_frac])
        _draw_scene(ax, cur_scene, vb, theme, clip_to_view=True)
        overlay = _draw_issue_overlays(
            ax,
            shown_issues,
            vb,
            theme,
            max_pins=rf.max_pins,
            cluster=rf.cluster,
        )

        status_col = theme.success if sh.passed else theme.error
        status_lbl = ui_text("pass" if sh.passed else "fail", lang)
        fig.text(
            0.06,
            0.955,
            ui_text("sheet_zoom_header", lang, sid=sh.sheet_id, title=sh.title, name=p.name),
            color=theme.text_primary,
            fontsize=12.6,
            fontweight="bold",
            va="center",
            parse_math=False,
        )
        fig.text(
            0.94,
            0.955,
            ui_text("diag_badge", lang, status=status_lbl, score=sh.score, err=sh.error_count, warn=sh.warning_count),
            color=theme.badge_text_light,
            fontsize=9.4,
            fontweight="bold",
            ha="right",
            va="center",
            bbox={"boxstyle": "round,pad=0.35", "facecolor": status_col, "edgecolor": "none"},
            parse_math=False,
        )

        card_ax = fig.add_axes([0.06, 0.025, 0.88, bottom_frac - 0.065])
        card_ax.set_facecolor(theme.card_bg)
        card_ax.set_xticks([])
        card_ax.set_yticks([])
        for sp in card_ax.spines.values():
            sp.set_edgecolor(theme.border)
            sp.set_linewidth(0.9)

        _draw_legend_rows(
            card_ax,
            overlay,
            filtered_issues=shown_issues,
            total_issues_count=len(sh.issues),
            rf=rf,
            theme=theme,
            lang=lang,
            max_rows=13,
        )

        out_path = out_dir / f"{sh.sheet_id}_diag.png"
        fig.savefig(str(out_path), dpi=dpi, facecolor=theme.fig_bg)
        plt.close(fig)
        rendered.append(out_path)

        if include_hotspots and len(shown_issues) > max(rf.max_pins, 8):
            hs_path = out_dir / f"{sh.sheet_id}_hotspots.png"
            render_hotspot_crops(
                p,
                hs_path,
                issues_override=sh.issues,
                base_bbox=vb,
                title_override=f"DXF DOCTOR  ·  {sh.sheet_id} {sh.title}  ({p.name})",
                scene=cur_scene,
                config=cfg,
                render_filter=rf,
                theme_name=theme_name,
                dpi=dpi,
            )
            rendered.append(hs_path)

    return rendered
