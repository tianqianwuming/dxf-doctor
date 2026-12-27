"""Project configuration discovery (.dxf-doctor.toml / pyproject.toml) and domain presets."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dxf_doctor.i18n import resolve_lang
from dxf_doctor.models import CheckConfig


@dataclass(frozen=True)
class PresetSpec:
    """Named domain rule preset tuned for a specific CAD discipline."""

    name: str
    description_en: str
    description_zh: str
    strict: bool = False
    ignore_rules: frozenset[str] = frozenset()
    only_rules: frozenset[str] | None = None
    include_hidden_layers: bool = False


PRESETS: dict[str, PresetSpec] = {
    "architecture": PresetSpec(
        name="architecture",
        description_en="Architectural floor plans, elevations, and construction sets (structural redlines & viewport hygiene).",
        description_zh="建筑施工图与平立剖面预设（重点检查承重红线、假标注、视口比例与轮廓闭合）。",
        strict=False,
        ignore_rules=frozenset({"DXF021"}),
    ),
    "interior": PresetSpec(
        name="interior",
        description_en="Interior design & fit-out sets (door swings, furniture-wall clashes, fake dims, and load-bearing walls).",
        description_zh="家装与室内施工图预设（重点检查开门碰撞、家具穿墙、假尺寸与承重墙拆改红线）。",
        strict=False,
        ignore_rules=frozenset({"DXF009", "DXF021"}),
    ),
    "mechanical": PresetSpec(
        name="mechanical",
        description_en="2D mechanical engineering parts (hole DFM, skew, mirrored engraving, self-intersections, fake dims).",
        description_zh="机械零件 2D 工程图预设（重点检查圆孔干涉/薄壁/破壁、画歪、反字、自相交与假标注，跳过家装规则）。",
        strict=True,
        ignore_rules=frozenset({"DXF010", "DXF011", "DXF018"}),
    ),
    "cnc": PresetSpec(
        name="cnc",
        description_en="Laser-cutting & CNC profile gate (strict watertight contours, zero duplicates, no self-intersections, hole DFM).",
        description_zh="CNC 与激光切割下料门禁预设（严格闭合轮廓、零重复线、禁自相交、圆孔薄壁与刻字防镜像）。",
        strict=True,
        only_rules=frozenset(
            {
                "DXF001",
                "DXF002",
                "DXF003",
                "DXF004",
                "DXF005",
                "DXF012",
                "DXF014",
                "DXF016",
                "DXF019",
                "DXF020",
                "DXF021",
            }
        ),
    ),
    "strict": PresetSpec(
        name="strict",
        description_en="All DXF001-DXF021 rules active with warnings treated as gate failures.",
        description_zh="全规则严苛模式（DXF001–DXF021 全部启用，警告同样视为未通过）。",
        strict=True,
    ),
}

PRESET_NAMES: tuple[str, ...] = tuple(PRESETS.keys())


def discover_config_file(start_path: str | Path | None = None) -> Path | None:
    """Walk upward from start_path looking for .dxf-doctor.toml, dxf-doctor.toml, or pyproject.toml."""
    base = Path(start_path).resolve() if start_path else Path.cwd().resolve()
    cur = base if base.is_dir() else base.parent

    for directory in (cur, *cur.parents):
        for name in (".dxf-doctor.toml", "dxf-doctor.toml"):
            cand = directory / name
            if cand.is_file():
                return cand
        pyproj = directory / "pyproject.toml"
        if pyproj.is_file():
            try:
                data = tomllib.loads(pyproj.read_text(encoding="utf-8"))
                if isinstance(data.get("tool"), dict) and "dxf-doctor" in data["tool"]:
                    return pyproj
            except Exception:
                continue
    return None


def _parse_toml_section(config_path: Path) -> dict[str, Any]:
    raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    if config_path.name == "pyproject.toml":
        tool = raw.get("tool", {})
        sec = tool.get("dxf-doctor", {}) if isinstance(tool, dict) else {}
        return dict(sec) if isinstance(sec, dict) else {}
    if isinstance(raw.get("dxf-doctor"), dict):
        return dict(raw["dxf-doctor"])
    return dict(raw) if isinstance(raw, dict) else {}


def _merge_tuple_hints(base: tuple[str, ...], extra: Any) -> tuple[str, ...]:
    if not extra or not isinstance(extra, list):
        return base
    merged = list(base)
    for item in extra:
        s = str(item).strip().upper()
        if s and s not in merged:
            merged.append(s)
    return tuple(merged)


def load_check_config(
    *,
    target_path: str | Path | None = None,
    config_path: str | Path | None = None,
    preset: str | None = None,
    strict: bool | None = None,
    gap_tol: float | None = None,
    snap_tol: float | None = None,
    ignore_rules: set[str] | None = None,
    only_rules: set[str] | None = None,
    include_hidden_layers: bool | None = None,
    lang: str | None = None,
) -> CheckConfig:
    """Build a CheckConfig by layering: defaults -> TOML file -> preset -> explicit CLI overrides."""
    cfg = CheckConfig()

    # 1. Load TOML config file (explicit or auto-discovered near target_path)
    toml_data: dict[str, Any] = {}
    resolved_cfg_path: Path | None = None
    if config_path is not None:
        resolved_cfg_path = Path(config_path)
        if not resolved_cfg_path.is_file():
            raise FileNotFoundError(str(resolved_cfg_path))
        toml_data = _parse_toml_section(resolved_cfg_path)
    else:
        resolved_cfg_path = discover_config_file(target_path)
        if resolved_cfg_path is not None:
            toml_data = _parse_toml_section(resolved_cfg_path)

    # 2. Apply preset (CLI preset overrides TOML preset)
    chosen_preset = (preset or str(toml_data.get("preset", ""))).strip().lower()
    if chosen_preset:
        if chosen_preset not in PRESETS:
            valid = ", ".join(PRESET_NAMES)
            raise ValueError(f"Unknown preset '{chosen_preset}'. Choose one of: {valid}")
        spec = PRESETS[chosen_preset]
        cfg.strict = spec.strict
        cfg.ignore_rules = set(spec.ignore_rules)
        cfg.only_rules = set(spec.only_rules) if spec.only_rules is not None else None
        cfg.include_hidden_layers = spec.include_hidden_layers

    # 3. Apply TOML overrides on top of preset
    if "strict" in toml_data:
        cfg.strict = bool(toml_data["strict"])
    if "gap_tol" in toml_data and toml_data["gap_tol"] is not None:
        cfg.gap_tol = float(toml_data["gap_tol"])
    if "snap_tol" in toml_data and toml_data["snap_tol"] is not None:
        cfg.snap_tol = float(toml_data["snap_tol"])
    if "include_hidden_layers" in toml_data:
        cfg.include_hidden_layers = bool(toml_data["include_hidden_layers"])
    if toml_data.get("lang"):
        cfg.lang = resolve_lang(str(toml_data["lang"]))
    if "ignore_rules" in toml_data and isinstance(toml_data["ignore_rules"], list):
        cfg.ignore_rules |= {str(r).strip().upper() for r in toml_data["ignore_rules"] if str(r).strip()}
    if "only_rules" in toml_data and isinstance(toml_data["only_rules"], list):
        cfg.only_rules = {str(r).strip().upper() for r in toml_data["only_rules"] if str(r).strip()}

    # Optional extra layer keywords in project TOML
    cfg.protected_structural_layer_hints = _merge_tuple_hints(
        cfg.protected_structural_layer_hints,
        toml_data.get("extra_structural_layers"),
    )
    cfg.demolition_layer_hints = _merge_tuple_hints(
        cfg.demolition_layer_hints,
        toml_data.get("extra_demolition_layers"),
    )
    cfg.annotation_layer_hints = _merge_tuple_hints(
        cfg.annotation_layer_hints,
        toml_data.get("extra_annotation_layers"),
    )

    # 4. Apply explicit CLI/caller overrides last (highest priority)
    if strict:
        cfg.strict = True
    if gap_tol is not None:
        cfg.gap_tol = gap_tol
    if snap_tol is not None:
        cfg.snap_tol = snap_tol
    if include_hidden_layers is not None:
        cfg.include_hidden_layers = include_hidden_layers
    if ignore_rules:
        cfg.ignore_rules |= {r.strip().upper() for r in ignore_rules if r.strip()}
    if only_rules is not None:
        cfg.only_rules = {r.strip().upper() for r in only_rules if r.strip()}
    if lang is not None:
        cfg.lang = resolve_lang(lang)

    return cfg
