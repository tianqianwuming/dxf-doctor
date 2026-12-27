"""Core data models for dxf-doctor diagnostics, configuration, and autofix reports."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

Point2D = tuple[float, float]
BBox = tuple[float, float, float, float]


class Severity(StrEnum):
    """Severity level of a diagnostic finding."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


SEVERITY_RANK: dict[Severity, int] = {
    Severity.ERROR: 0,
    Severity.WARNING: 1,
    Severity.INFO: 2,
}

# Engineering risk priority (lower number = surfaced first in reports, overlays, and legends)
RULE_PRIORITY: dict[str, int] = {
    "DXF018": 0,   # load-bearing wall demolition / structural cutout
    "DXF014": 1,   # hardcoded dimension text override
    "DXF021": 2,   # hole interference / thin wall / breakout
    "DXF011": 3,   # door-swing furniture collision
    "DXF010": 4,   # furniture penetrates wall
    "DXF016": 5,   # self-intersecting polyline
    "DXF019": 6,   # near-orthogonal skewed line
    "DXF020": 7,   # mirrored text or text-bearing block
    "DXF015": 8,   # non-plot / Defpoints geometry
    "DXF017": 9,   # paper-space viewport scale / unlocked
    "DXF012": 10,  # non-coplanar Z elevation
    "DXF013": 11,  # proxy entity / unresolved XREF
    "DXF004": 12,  # open contour / corner gap / T-junction
    "DXF005": 13,  # overshoot / micro spur
    "DXF006": 14,  # text-geometry collision
    "DXF007": 15,  # text-text overlap
    "DXF008": 16,  # far spatial outlier
    "DXF003": 17,  # collinear overlap
    "DXF001": 18,  # zero-length / degenerate entity
    "DXF002": 19,  # duplicate entity
    "DXF009": 20,  # all entities on layer 0
}


def sort_issues_by_priority(issues: list[Issue]) -> list[Issue]:
    """Sort issues in-place by severity, manual-review urgency, engineering risk, and coordinates."""
    issues.sort(
        key=lambda i: (
            SEVERITY_RANK.get(i.severity, 9),
            0 if not i.autofixable else 1,
            RULE_PRIORITY.get(i.rule.upper(), 50),
            i.rule,
            i.location[0],
            i.location[1],
        )
    )
    return issues


@dataclass(frozen=True)
class RenderFilter:
    """Visual overlay / export filter controls to keep dense drawings clean and readable."""

    min_severity: str = "info"  # "error", "warning", or "info"
    rules: frozenset[str] | None = None
    manual_only: bool = False
    max_pins: int = 12  # <= 0 disables pin cap
    cluster: bool = True

    @classmethod
    def from_options(
        cls,
        *,
        min_severity: str = "info",
        rules: set[str] | list[str] | tuple[str, ...] | frozenset[str] | None = None,
        manual_only: bool = False,
        max_pins: int = 12,
        cluster: bool = True,
    ) -> RenderFilter:
        sev = (min_severity or "info").strip().lower()
        if sev not in ("error", "warning", "info"):
            sev = "info"
        norm_rules = (
            frozenset(r.strip().upper() for r in rules if r and r.strip())
            if rules
            else None
        )
        return cls(
            min_severity=sev,
            rules=norm_rules,
            manual_only=bool(manual_only),
            max_pins=int(max_pins),
            cluster=bool(cluster),
        )

    @property
    def is_filtered(self) -> bool:
        return self.min_severity != "info" or self.rules is not None or self.manual_only


def filter_issues(issues: list[Issue], rf: RenderFilter | None = None) -> list[Issue]:
    """Filter issues according to severity threshold, rule allowlist, and manual-only flag."""
    if rf is None or not rf.is_filtered:
        return list(issues)
    max_rank = {"error": 0, "warning": 1, "info": 2}.get(rf.min_severity, 2)
    out: list[Issue] = []
    for iss in issues:
        if SEVERITY_RANK.get(iss.severity, 2) > max_rank:
            continue
        if rf.rules is not None and iss.rule.upper() not in rf.rules:
            continue
        if rf.manual_only and iss.autofixable:
            continue
        out.append(iss)
    return out


INSUNITS_NAMES: dict[int, str] = {
    0: "unitless",
    1: "inches",
    2: "feet",
    3: "miles",
    4: "millimeters",
    5: "centimeters",
    6: "meters",
    7: "kilometers",
    8: "microinches",
    9: "mils",
    10: "yards",
    11: "angstroms",
    12: "nanometers",
    13: "microns",
    14: "decimeters",
    15: "decameters",
    16: "hectometers",
    17: "gigameters",
    18: "astronomical_units",
    19: "light_years",
    20: "parsecs",
}


@dataclass(frozen=True)
class ScaleProfile:
    """Drawing extent and scale-adaptive tolerances."""

    bbox: BBox
    width: float
    height: float
    diagonal: float
    insunits: int
    unit_name: str
    zero_tol: float
    snap_tol: float
    gap_tol: float
    overshoot_tol: float
    spur_tol: float
    collinear_angle_deg: float
    collinear_dist_tol: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "bbox": [round(v, 4) for v in self.bbox],
            "width": round(self.width, 4),
            "height": round(self.height, 4),
            "diagonal": round(self.diagonal, 4),
            "insunits": self.insunits,
            "unit_name": self.unit_name,
            "tolerances": {
                "zero_tol": self.zero_tol,
                "snap_tol": self.snap_tol,
                "gap_tol": self.gap_tol,
                "overshoot_tol": self.overshoot_tol,
                "spur_tol": self.spur_tol,
                "collinear_angle_deg": self.collinear_angle_deg,
                "collinear_dist_tol": self.collinear_dist_tol,
            },
        }


@dataclass
class CheckConfig:
    """Configuration for DXF diagnostic checks and autofixes."""

    zero_tol: float | None = None
    snap_tol: float | None = None
    gap_tol: float | None = None
    overshoot_tol: float | None = None
    spur_tol: float | None = None
    collinear_angle_deg: float = 0.5
    outlier_factor: float = 5.0
    check_cross_layer_duplicates: bool = True
    include_hidden_layers: bool = False
    strict: bool = False
    lang: str = "en"
    ignore_rules: set[str] = field(default_factory=set)
    only_rules: set[str] | None = None
    annotation_layer_hints: tuple[str, ...] = (
        "DIM",
        "ANNO",
        "TEXT",
        "NOTE",
        "LABEL",
        "GRID",
        "AXIS",
        "CENTER",
        "CEN",
        "CL",
        "HATCH",
        "DEFPOINTS",
        "PROJ",
        "PROJECTION",
        "NIVEL",
        "CONTOUR",
        "TOPO",
        "ELEV",
        "SECTION",
        "CUT",
        "HIDDEN",
        "DASH",
        "REF",
        "AUX",
        "TEMP",
        "STAIR",
        "STEP",
        "SLOPE",
        "LEADER",
        "CALLOUT",
        "FRAME",
        "BORDER",
        "TITLE",
        "TBLK",
        "FURN",
        "DOOR",
        "WINDOW",
        "SYMBOL",
        "SANITARY",
        "PLUMB",
        "LIGHT",
        "PLANT",
        "FIXTURE",
        "CABINET",
        "MILLWORK",
        "CASEWORK",
        "EQUIP",
        "标注",
        "文字",
        "说明",
        "轴线",
        "轴网",
        "中心",
        "点画",
        "虚线",
        "剖切",
        "剖面",
        "折断",
        "等高",
        "地形",
        "楼梯",
        "踏步",
        "引线",
        "填充",
        "家具",
        "洁具",
        "厨卫",
        "软装",
        "灯具",
        "灯位",
        "绿化",
        "植物",
        "门窗",
        "门",
        "窗",
        "图框",
        "边框",
        "标题栏",
        "索引",
        "符号",
        "柜",
        "橱柜",
        "地砖",
        "拼花",
    )
    non_plot_allowed_hints: tuple[str, ...] = (
        "VIEWPORT",
        "VIEW PORT",
        "VPORT",
        "VP",
        "NPLT",
        "NOPLOT",
        "NO-PLOT",
        "NO_PLOT",
        "TEMP",
        "AUX",
        "REF",
        "HELPER",
        "CONSTRUCTION",
        "XLINE",
        "GUIDE",
        "视口",
        "辅助",
        "不打印",
        "参考",
    )
    background_layer_hints: tuple[str, ...] = (
        "GRID",
        "AXIS",
        "CENTER",
        "HATCH",
        "DEFPOINTS",
        "TILE",
        "FLOOR_PAT",
        "轴线",
        "轴网",
        "中心",
        "填充",
        "地砖",
        "拼花",
        "标高",
    )
    wall_layer_hints: tuple[str, ...] = (
        "WALL",
        "墙",
        "剪力墙",
        "隔墙",
        "结构墙",
        "承重墙",
    )
    furniture_layer_hints: tuple[str, ...] = (
        "FURN",
        "FIXTURE",
        "SANITARY",
        "CABINET",
        "MILLWORK",
        "CASEWORK",
        "EQUIP",
        "PLANT",
        "家具",
        "洁具",
        "厨卫",
        "软装",
        "柜",
        "橱柜",
        "植物",
        "绿化",
    )
    door_layer_hints: tuple[str, ...] = (
        "DOOR",
        "SWING",
        "门",
    )
    frame_layer_hints: tuple[str, ...] = (
        "FRAME",
        "BORDER",
        "TITLE",
        "SHEET",
        "TBLK",
        "图框",
        "边框",
        "标题栏",
    )
    protected_structural_layer_hints: tuple[str, ...] = (
        "LOAD_BEARING",
        "LOADBEARING",
        "BEARING",
        "SHEAR",
        "STRUCT_WALL",
        "S-WALL",
        "S_WALL",
        "CONCRETE_WALL",
        "COLUMN",
        "COLM",
        "STRUCT_COL",
        "S-COL",
        "S_COL",
        "FLUE",
        "SHAFT",
        "RISER",
        "CHASE",
        "承重墙",
        "剪力墙",
        "结构墙",
        "砼墙",
        "混凝土墙",
        "结构柱",
        "框架柱",
        "承重柱",
        "暗柱",
        "混凝土柱",
        "烟道",
        "风道",
        "管井",
        "管道井",
        "排烟道",
        "强电井",
        "弱电井",
    )
    demolition_layer_hints: tuple[str, ...] = (
        "DEMO",
        "DEMOLISH",
        "REMOVE",
        "CUTOUT",
        "CUT_OUT",
        "拆除",
        "拆墙",
        "打拆",
        "砸墙",
        "开洞",
        "开槽",
        "挖空",
        "拆改",
    )
    slope_or_site_layer_hints: tuple[str, ...] = (
        "SLOPE",
        "ROOF",
        "DRAIN",
        "TOPO",
        "SITE",
        "LAND",
        "RAMP",
        "CONTOUR",
        "TERRAIN",
        "TREE",
        "PLANT",
        "TRUSS",
        "CLAD",
        "STAIR",
        "坡",
        "屋面",
        "排水",
        "地形",
        "总图",
        "景观",
        "绿化",
        "树",
    )

    def is_rule_enabled(self, code: str) -> bool:
        code_upper = code.upper()
        if self.only_rules is not None:
            return code_upper in {r.upper() for r in self.only_rules}
        return code_upper not in {r.upper() for r in self.ignore_rules}

    def is_annotation_layer(self, layer: str) -> bool:
        upper = layer.upper()
        return any(hint in upper for hint in self.annotation_layer_hints)

    def is_background_layer(self, layer: str) -> bool:
        """Layers like GRID/AXIS/CENTER/HATCH that text labels may legitimately cross."""
        upper = layer.upper()
        return any(hint in upper for hint in self.background_layer_hints)

    def is_wall_layer(self, layer: str) -> bool:
        upper = layer.upper()
        return any(hint in upper for hint in self.wall_layer_hints)

    def is_furniture_layer(self, layer: str) -> bool:
        upper = layer.upper()
        return any(hint in upper for hint in self.furniture_layer_hints)

    def is_door_layer(self, layer: str) -> bool:
        upper = layer.upper()
        return any(hint in upper for hint in self.door_layer_hints)

    def is_frame_layer(self, layer: str) -> bool:
        upper = layer.upper()
        return any(hint in upper for hint in self.frame_layer_hints)

    def is_non_plot_allowed_layer(self, layer: str) -> bool:
        upper = layer.upper()
        return any(hint in upper for hint in self.non_plot_allowed_hints)

    def is_protected_structural_layer(self, layer: str) -> bool:
        upper = layer.upper()
        if upper in ("柱", "承重", "剪力"):
            return True
        return any(hint in upper for hint in self.protected_structural_layer_hints)

    def is_demolition_layer(self, layer: str) -> bool:
        upper = layer.upper()
        return any(hint in upper for hint in self.demolition_layer_hints)

    def is_slope_or_site_layer(self, layer: str) -> bool:
        upper = layer.upper()
        return any(hint in upper for hint in self.slope_or_site_layer_hints)


@dataclass
class Issue:
    """Single diagnostic finding detected in a DXF drawing."""

    id: int
    rule: str
    slug: str
    severity: Severity
    message: str
    location: Point2D
    bbox: BBox | None = None
    handles: list[str] = field(default_factory=list)
    layer: str = "0"
    autofixable: bool = False
    details: dict[str, Any] = field(default_factory=dict)
    sheet_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "rule": self.rule,
            "slug": self.slug,
            "severity": self.severity.value,
            "message": self.message,
            "location": [round(self.location[0], 4), round(self.location[1], 4)],
            "bbox": [round(v, 4) for v in self.bbox] if self.bbox else None,
            "handles": list(self.handles),
            "layer": self.layer,
            "autofixable": self.autofixable,
            "details": self.details,
        }
        if self.sheet_id is not None:
            out["sheet_id"] = self.sheet_id
        return out


@dataclass
class FixAction:
    """Record of a single deterministic autofix mutation."""

    rule: str
    action: str
    description: str
    location: Point2D
    handles: list[str] = field(default_factory=list)
    layer: str = "0"
    details: dict[str, Any] = field(default_factory=dict)
    sheet_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "rule": self.rule,
            "action": self.action,
            "description": self.description,
            "location": [round(self.location[0], 4), round(self.location[1], 4)],
            "handles": list(self.handles),
            "layer": self.layer,
            "details": self.details,
        }
        if self.sheet_id is not None:
            out["sheet_id"] = self.sheet_id
        return out


@dataclass
class DrawingSummary:
    """High-level summary of entities and layers in a DXF document."""

    entity_count: int
    entity_types: dict[str, int]
    layers: list[str]
    dxf_version: str
    bbox: BBox | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "entity_count": self.entity_count,
            "entity_types": dict(self.entity_types),
            "layers": list(self.layers),
            "dxf_version": self.dxf_version,
            "bbox": [round(v, 4) for v in self.bbox] if self.bbox else None,
        }


@dataclass
class DiagnosticReport:
    """Full diagnostic report returned by check operations."""

    file_path: str
    summary: DrawingSummary
    scale: ScaleProfile | None
    issues: list[Issue]
    score: int
    passed: bool

    @property
    def error_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == Severity.ERROR)

    @property
    def warning_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == Severity.WARNING)

    @property
    def info_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == Severity.INFO)

    @property
    def autofixable_count(self) -> int:
        return sum(1 for i in self.issues if i.autofixable)

    def to_dict(self) -> dict[str, Any]:
        return {
            "file_path": self.file_path,
            "passed": self.passed,
            "score": self.score,
            "counts": {
                "total": len(self.issues),
                "errors": self.error_count,
                "warnings": self.warning_count,
                "info": self.info_count,
                "autofixable": self.autofixable_count,
            },
            "summary": self.summary.to_dict(),
            "scale": self.scale.to_dict() if self.scale else None,
            "issues": [i.to_dict() for i in self.issues],
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)

@dataclass
class FixReport:
    """Combined before/after report produced by the autofixer."""

    input_path: str
    output_path: str
    before: DiagnosticReport
    after: DiagnosticReport
    actions: list[FixAction]

    @property
    def fixed_count(self) -> int:
        return len(self.actions)

    @property
    def issues_resolved(self) -> int:
        return max(0, len(self.before.issues) - len(self.after.issues))

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_path": self.input_path,
            "output_path": self.output_path,
            "fixed_actions": len(self.actions),
            "issues_before": len(self.before.issues),
            "issues_after": len(self.after.issues),
            "score_before": self.before.score,
            "score_after": self.after.score,
            "passed_after": self.after.passed,
            "actions": [a.to_dict() for a in self.actions],
            "before": self.before.to_dict(),
            "after": self.after.to_dict(),
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)


@dataclass
class SheetReport:
    """Per-sheet diagnostic report inside a multi-sheet DXF modelspace."""

    index: int
    sheet_id: str
    title: str
    bbox: BBox
    entity_count: int
    scale: ScaleProfile | None
    issues: list[Issue]
    score: int
    passed: bool
    detection_mode: str = "cluster"

    @property
    def error_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == Severity.ERROR)

    @property
    def warning_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == Severity.WARNING)

    @property
    def info_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == Severity.INFO)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "sheet_id": self.sheet_id,
            "title": self.title,
            "bbox": [round(v, 4) for v in self.bbox],
            "entity_count": self.entity_count,
            "passed": self.passed,
            "score": self.score,
            "detection_mode": self.detection_mode,
            "counts": {
                "total": len(self.issues),
                "errors": self.error_count,
                "warnings": self.warning_count,
                "info": self.info_count,
            },
            "scale": self.scale.to_dict() if self.scale else None,
            "issues": [i.to_dict() for i in self.issues],
        }


@dataclass
class MultiSheetReport:
    """Aggregated diagnostic report across all detected sheets in a DXF file."""

    file_path: str
    summary: DrawingSummary
    sheets: list[SheetReport]
    global_issues: list[Issue]
    overall_score: int
    passed: bool
    elapsed_seconds: float = 0.0

    @property
    def sheet_count(self) -> int:
        return len(self.sheets)

    @property
    def total_issues(self) -> int:
        return sum(len(s.issues) for s in self.sheets) + len(self.global_issues)

    @property
    def passed_sheets(self) -> int:
        return sum(1 for s in self.sheets if s.passed)

    @property
    def failed_sheets(self) -> int:
        return sum(1 for s in self.sheets if not s.passed)

    def to_dict(self) -> dict[str, Any]:
        return {
            "file_path": self.file_path,
            "passed": self.passed,
            "overall_score": self.overall_score,
            "sheet_count": self.sheet_count,
            "passed_sheets": self.passed_sheets,
            "failed_sheets": self.failed_sheets,
            "total_issues": self.total_issues,
            "elapsed_seconds": round(self.elapsed_seconds, 3),
            "summary": self.summary.to_dict(),
            "global_issues": [i.to_dict() for i in self.global_issues],
            "sheets": [s.to_dict() for s in self.sheets],
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)


@dataclass
class MultiSheetFixReport:
    """Before/after fix report for a multi-sheet DXF file."""

    input_path: str
    output_path: str
    before: MultiSheetReport
    after: MultiSheetReport
    actions: list[FixAction]
    elapsed_seconds: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_path": self.input_path,
            "output_path": self.output_path,
            "sheet_count": self.before.sheet_count,
            "fixed_actions": len(self.actions),
            "issues_before": self.before.total_issues,
            "issues_after": self.after.total_issues,
            "score_before": self.before.overall_score,
            "score_after": self.after.overall_score,
            "passed_sheets_before": self.before.passed_sheets,
            "passed_sheets_after": self.after.passed_sheets,
            "passed_after": self.after.passed,
            "elapsed_seconds": round(self.elapsed_seconds, 3),
            "actions": [a.to_dict() for a in self.actions],
            "before": self.before.to_dict(),
            "after": self.after.to_dict(),
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)
