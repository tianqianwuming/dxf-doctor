"""Single source of truth for DXF001-DXF021 rule metadata and project config templates."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from dxf_doctor.config import PRESET_NAMES, PRESETS
from dxf_doctor.i18n import resolve_lang
from dxf_doctor.models import RULE_PRIORITY


@dataclass(frozen=True)
class RuleMeta:
    """Structured metadata for one dxf-doctor diagnostic rule."""

    code: str
    slug: str
    default_severity: str  # "error", "warning", "info"
    autofix: str  # "yes", "partial", "no"
    category: str  # "geometry", "annotation", "architecture", "mechanical", "plotting", "hygiene"
    summary_en: str
    summary_zh: str

    @property
    def priority(self) -> int:
        return RULE_PRIORITY.get(self.code, 50)

    def to_dict(self, lang: str = "en") -> dict[str, Any]:
        zh = resolve_lang(lang) == "zh"
        return {
            "code": self.code,
            "slug": self.slug,
            "severity": self.default_severity,
            "autofix": self.autofix,
            "category": self.category,
            "priority": self.priority,
            "summary": self.summary_zh if zh else self.summary_en,
            "summary_en": self.summary_en,
            "summary_zh": self.summary_zh,
        }


RULE_CATALOG: tuple[RuleMeta, ...] = (
    RuleMeta(
        "DXF001",
        "zero-length-entity",
        "error",
        "yes",
        "geometry",
        "Zero-length or degenerate CAD entity / consecutive duplicate polyline vertices.",
        "零长度直线、零半径圆/弧、退化多段线及连续重复顶点。",
    ),
    RuleMeta(
        "DXF002",
        "duplicate-entity",
        "error",
        "partial",
        "geometry",
        "Exact or near-exact stacked duplicate LINE, LWPOLYLINE, CIRCLE, ARC, TEXT, or INSERT.",
        "完全或近似重合的重复直线、多段线、圆、圆弧、文字及同名同位图块（同层支持自动清理）。",
    ),
    RuleMeta(
        "DXF003",
        "collinear-overlap",
        "warning",
        "yes",
        "geometry",
        "Partially or fully overlapping collinear LINE segments on the same layer.",
        "同层共线局部或完全重叠线段（正常首尾相接不误报）。",
    ),
    RuleMeta(
        "DXF004",
        "open-contour-gap",
        "error",
        "yes",
        "geometry",
        "Open polyline micro-gap, open corner micro-gap, or T-junction undershoot.",
        "未闭合多段线微小开口、转角微缺口与 T 型连接欠伸。",
    ),
    RuleMeta(
        "DXF005",
        "dangling-spur",
        "warning",
        "yes",
        "geometry",
        "Corner overshoot stub past junction or isolated stray micro-line fragment.",
        "转角过冲毛刺与完全孤立的微小碎线头（自动保护虚线/中心线）。",
    ),
    RuleMeta(
        "DXF006",
        "text-geometry-collision",
        "warning",
        "partial",
        "annotation",
        "TEXT, MTEXT, or DIMENSION label colliding with walls (LINE/MLINE), blocks, or geometry.",
        "文字或尺寸标注数字与墙体（含 MLINE 双线墙）、图块或几何线条碰撞压线。",
    ),
    RuleMeta(
        "DXF007",
        "text-overlap",
        "warning",
        "partial",
        "annotation",
        "Overlapping TEXT, MTEXT, or DIMENSION labels.",
        "文字标签或尺寸标注数字互相重叠打架。",
    ),
    RuleMeta(
        "DXF008",
        "spatial-outlier",
        "warning",
        "no",
        "hygiene",
        "Far spatial outlier entity placed outside the main drawing cluster, breaking Zoom Extents.",
        "远离主图区域的漂移孤立图元（导致全图缩放失真）。",
    ),
    RuleMeta(
        "DXF009",
        "single-layer-dump",
        "info",
        "no",
        "hygiene",
        "Complex drawing dumping all geometry and annotations onto default layer 0.",
        "复杂图纸将全部几何和文字堆放在默认 0 图层。",
    ),
    RuleMeta(
        "DXF010",
        "furniture-wall-overlap",
        "warning",
        "no",
        "architecture",
        "Furniture or fixture block/outline strictly piercing through wall linework.",
        "家具或洁具图块/轮廓严格穿入墙体（正常紧贴墙面摆放不误报）。",
    ),
    RuleMeta(
        "DXF011",
        "door-swing-interference",
        "warning",
        "no",
        "architecture",
        "Architectural door swing sector (ARC or door block) colliding with furniture/fixtures.",
        "门扇开启扇区（独立圆弧或门图块）与家具/洁具碰撞打架。",
    ),
    RuleMeta(
        "DXF012",
        "non-coplanar-z",
        "warning",
        "yes",
        "geometry",
        "Non-coplanar 2.5D dirty Z elevation on 2D entities (true 3D models skipped).",
        "二维图纸中的非共面 Z 轴脏数据（支持安全拍平至 Z=0，真三维模型自动跳过）。",
    ),
    RuleMeta(
        "DXF013",
        "external-or-proxy-dependency",
        "warning",
        "no",
        "hygiene",
        "Custom ACAD_PROXY_ENTITY objects (e.g. TArch) or unbound external references (XREF).",
        "未分解的代理实体（如天正对象）或未绑定外部参照（XREF）。",
    ),
    RuleMeta(
        "DXF014",
        "dimension-text-override",
        "error",
        "no",
        "annotation",
        "Hardcoded numeric DIMENSION text override contradicting true CAD geometry (respects <> & DIMLFAC).",
        "假尺寸检测：手工强改 DIMENSION 数值且与真实几何长度矛盾（放行合法 <> 与 DIMLFAC）。",
    ),
    RuleMeta(
        "DXF015",
        "non-plot-or-construction-entity",
        "warning",
        "no",
        "plotting",
        "Drafted geometry placed on Defpoints/non-plot (plot=0) layers, or printable XLINE/RAY.",
        "正式构件误放于 Defpoints 或关闭打印图层（出图消失），或可打印层遗留无限构造线/射线。",
    ),
    RuleMeta(
        "DXF016",
        "self-intersecting-polyline",
        "error",
        "no",
        "geometry",
        "Self-intersecting LWPOLYLINE/POLYLINE contour breaking hatching, BIM extrusion, or CNC paths.",
        "自身交叉打结的多段线轮廓（易导致算量、填充、BIM 翻模或 CNC 刀路失败）。",
    ),
    RuleMeta(
        "DXF017",
        "layout-viewport-hygiene",
        "warning",
        "no",
        "plotting",
        "Active Paper Space VIEWPORT using a non-standard scale or left unlocked.",
        "Paper Space 活动视口使用非标准出图比例或未锁定。",
    ),
    RuleMeta(
        "DXF018",
        "structural-demolition-conflict",
        "error",
        "no",
        "architecture",
        "Demolition/cutout encroaching on protected load-bearing walls (LINE/MLINE), columns, or flues.",
        "承重结构红线：拆除/开洞切入承重墙、剪力墙（含 MLINE）、结构柱或烟道管井。",
    ),
    RuleMeta(
        "DXF019",
        "near-orthogonal-skew",
        "warning",
        "no",
        "mechanical",
        "Accidentally skewed near-horizontal or near-vertical edge (0.05 deg - 1.0 deg).",
        "疑似画歪：近水平或近竖直线段倾斜 0.05°-1.0°（自动放行坡度层与整栋斜翼）。",
    ),
    RuleMeta(
        "DXF020",
        "mirrored-text-or-block",
        "warning",
        "no",
        "mechanical",
        "Horizontally mirrored/upside-down TEXT/MTEXT or negatively-scaled text-bearing INSERT block.",
        "画反检测：水平镜像/倒置文字以及负缩放倒置的含文字图块。",
    ),
    RuleMeta(
        "DXF021",
        "hole-interference-or-thin-wall",
        "error",
        "no",
        "mechanical",
        "Basic 2D DFM: overlapping non-concentric drill holes, paper-thin inter-hole web, or edge breakout.",
        "加工 DFM 检测：非同心圆孔互相切穿、孔间薄壁易撕裂或圆孔切破零件轮廓边。",
    ),
)

RULE_BY_CODE: dict[str, RuleMeta] = {r.code: r for r in RULE_CATALOG}


def list_rules_catalog(
    *,
    preset: str | None = None,
    lang: str = "en",
) -> dict[str, Any]:
    """Return structured rule and preset catalog, optionally filtered/annotated by a preset."""
    resolved_lang = resolve_lang(lang)
    zh = resolved_lang == "zh"
    chosen = preset.strip().lower() if preset else None
    if chosen and chosen not in PRESETS:
        raise ValueError(f"Unknown preset '{chosen}'. Choose one of: {', '.join(PRESET_NAMES)}")

    spec = PRESETS[chosen] if chosen else None
    rules_out: list[dict[str, Any]] = []
    for meta in RULE_CATALOG:
        entry = meta.to_dict(resolved_lang)
        if spec is not None:
            if spec.only_rules is not None:
                entry["enabled"] = meta.code in spec.only_rules
            else:
                entry["enabled"] = meta.code not in spec.ignore_rules
        else:
            entry["enabled"] = True
        rules_out.append(entry)

    presets_out = [
        {
            "name": p.name,
            "strict": p.strict,
            "description": p.description_zh if zh else p.description_en,
            "ignore_rules": sorted(p.ignore_rules),
            "only_rules": sorted(p.only_rules) if p.only_rules is not None else None,
        }
        for p in PRESETS.values()
    ]
    return {
        "lang": resolved_lang,
        "preset": chosen,
        "rule_count": len(rules_out),
        "rules": rules_out,
        "presets": presets_out,
    }


def render_toml_template(*, preset: str = "architecture", lang: str = "en") -> str:
    """Generate a clean, commented .dxf-doctor.toml starter config file."""
    chosen = preset.strip().lower()
    if chosen not in PRESETS:
        raise ValueError(f"Unknown preset '{chosen}'. Choose one of: {', '.join(PRESET_NAMES)}")
    zh = resolve_lang(lang) == "zh"
    spec = PRESETS[chosen]

    if zh:
        return (
            "# dxf-doctor 项目级质检配置（自动从图纸目录向上查找）\n"
            f"# 当前预设: {chosen} — {spec.description_zh}\n"
            "# 可选预设: architecture | interior | mechanical | cnc | strict\n\n"
            f'preset = "{chosen}"\n'
            'lang = "zh"  # "zh" | "en" | "auto"\n'
            f"strict = {'true' if spec.strict else 'false'}\n"
            "\n"
            "# 可选：跳过指定规则（例如 ignore_rules = [\"DXF008\", \"DXF009\"]）\n"
            "# ignore_rules = []\n"
            "\n"
            "# 可选：自定义容差（留空则按每张图纸实际尺寸自动标定）\n"
            "# gap_tol = 25.0\n"
            "# snap_tol = 1.0\n"
            "\n"
            "# 可选：补充本团队的自定义图层关键词（不区分大小写）\n"
            '# extra_structural_layers = ["核心筒墙", "主梁"]\n'
            '# extra_demolition_layers = ["打拆线"]\n'
            '# extra_annotation_layers = ["索引符号"]\n'
        )
    return (
        "# dxf-doctor project configuration (auto-discovered upward from target drawings)\n"
        f"# Active preset: {chosen} - {spec.description_en}\n"
        "# Available presets: architecture | interior | mechanical | cnc | strict\n\n"
        f'preset = "{chosen}"\n'
        'lang = "en"  # "en" | "zh" | "auto"\n'
        f"strict = {'true' if spec.strict else 'false'}\n"
        "\n"
        '# Optional: skip specific rule codes (e.g. ignore_rules = ["DXF008", "DXF009"])\n'
        "# ignore_rules = []\n"
        "\n"
        "# Optional: override scale-adaptive tolerances (leave commented for automatic calibration)\n"
        "# gap_tol = 25.0\n"
        "# snap_tol = 1.0\n"
        "\n"
        "# Optional: extend layer keyword hints for your CAD standard (case-insensitive)\n"
        '# extra_structural_layers = ["CORE_SHEAR", "MAIN_BEAM"]\n'
        '# extra_demolition_layers = ["REMOVE_WALL"]\n'
        '# extra_annotation_layers = ["CALLOUT"]\n'
    )
