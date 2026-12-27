"""Unit tests for EN/ZH bilingual diagnostics, autofix logs, CLI, MCP, and rendered images."""

from __future__ import annotations

from pathlib import Path

import ezdxf

from dxf_doctor.checker import diagnose_document
from dxf_doctor.cli import main as cli_main
from dxf_doctor.demo import build_floorplan_demo, build_interior_demo, write_demo_dxf
from dxf_doctor.fixer import fix_document
from dxf_doctor.i18n import format_issue_message_zh, resolve_lang
from dxf_doctor.mcp_server import tool_check_dxf
from dxf_doctor.models import CheckConfig, Issue, Severity
from dxf_doctor.renderer import render_comparison, render_diagnostics


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def test_resolve_lang_aliases_and_env(monkeypatch):
    assert resolve_lang("en") == "en"
    assert resolve_lang("zh") == "zh"
    assert resolve_lang("zh-CN") == "zh"
    assert resolve_lang("ZH_CN") == "zh"
    monkeypatch.setenv("DXF_DOCTOR_LANG", "zh")
    assert resolve_lang(None) == "zh"
    assert resolve_lang("auto") == "zh"
    assert resolve_lang("en") == "en"


def test_all_17_rules_translate_cleanly_to_zh():
    samples = [
        Issue(1, "DXF001", "zero-length-entity", Severity.ERROR, "Zero-length LINE", (0, 0), layer="WALL", details={"dxftype": "LINE", "length": 0}),
        Issue(2, "DXF002", "duplicate-entity", Severity.ERROR, "Duplicate LINE", (0, 0), handles=["A1", "A2"], layer="WALL", details={"dxftype": "LINE", "same_layer": True, "matched_layer": "WALL"}),
        Issue(3, "DXF003", "collinear-overlap", Severity.WARNING, "Collinear overlap", (0, 0), layer="WALL", details={"overlap_length": 12.5}),
        Issue(4, "DXF004", "open-contour-gap", Severity.ERROR, "Open corner micro-gap", (0, 0), layer="WALL", details={"kind": "corner_micro_gap", "gap": 3.5}),
        Issue(5, "DXF005", "dangling-spur", Severity.WARNING, "Corner overshoot", (0, 0), layer="WALL", details={"kind": "corner_overshoot", "stub_length": 5.0}),
        Issue(6, "DXF006", "text-geometry-collision", Severity.WARNING, "Text collides", (0, 0), layer="TEXT", details={"text": "客厅", "colliding_count": 2, "is_dimension": False, "hits_structure": True}),
        Issue(7, "DXF007", "text-overlap", Severity.WARNING, "Overlapping labels", (0, 0), layer="TEXT", details={"text_a": "卧室", "text_b": "12m2", "overlap_ratio": 0.45}),
        Issue(8, "DXF008", "spatial-outlier", Severity.WARNING, "Far outlier", (99999, 0), layer="0", details={"dxftype": "LINE", "distance_from_core": 99999.0}),
        Issue(9, "DXF009", "single-layer-dump", Severity.INFO, "All dumped on 0", (0, 0), layer="0", details={"entity_count": 42}),
        Issue(10, "DXF010", "furniture-wall-overlap", Severity.WARNING, "Furniture clips wall", (0, 0), layer="FURN", details={"furniture": "衣柜", "wall_layer": "墙体", "penetration": 120.0}),
        Issue(11, "DXF011", "door-swing-interference", Severity.WARNING, "Door collides", (0, 0), layer="DOOR", details={"furniture": "马桶", "door_radius": 850.0}),
        Issue(12, "DXF012", "non-coplanar-z", Severity.WARNING, "Non-coplanar LINE", (0, 0), layer="WALL", details={"dxftype": "LINE", "z_min": 0.004, "z_max": 150.0, "count": 1}),
        Issue(13, "DXF013", "external-or-proxy-dependency", Severity.WARNING, "Unbound XREF", (0, 0), layer="0", details={"kind": "unbound_xref", "block_name": "BASE", "xref_path": "base.dwg"}),
        Issue(14, "DXF014", "dimension-text-override", Severity.ERROR, "Hardcoded dim", (0, 0), layer="DIM", details={"override_text": "4500", "expected_value": 4000.0}),
        Issue(15, "DXF015", "non-plot-or-construction-entity", Severity.WARNING, "Defpoints", (0, 0), layer="Defpoints", details={"kind": "defpoints_geometry", "count": 1, "dxftype": "LINE"}),
        Issue(16, "DXF016", "self-intersecting-polyline", Severity.ERROR, "Self-intersecting", (0, 0), layer="WALL", details={"crossings": 2}),
        Issue(17, "DXF017", "layout-viewport-hygiene", Severity.WARNING, "Non-standard scale", (0, 0), handles=["B1"], layer="0", details={"kind": "non_standard_viewport_scale", "layout": "Layout1", "ratio": 10.64}),
    ]
    for iss in samples:
        zh = format_issue_message_zh(iss)
        assert _has_cjk(zh), f"{iss.rule} failed to translate: {zh}"
        assert zh != iss.message, f"{iss.rule} returned unchanged English: {zh}"


def test_floorplan_and_interior_diagnose_and_fix_in_zh():
    doc = build_floorplan_demo()
    rep = fix_document(doc, config=CheckConfig(strict=True, lang="zh"))
    assert rep.after.passed is True
    assert len(rep.before.issues) == 8
    assert all(_has_cjk(i.message) for i in rep.before.issues)
    assert all(_has_cjk(a.description) for a in rep.actions)

    # Interior drawing (DXF010 + DXF011)
    doc_int = build_interior_demo()
    rep_int = diagnose_document(doc_int, config=CheckConfig(lang="zh"))
    assert any(i.rule == "DXF010" and "穿入" in i.message for i in rep_int.issues)
    assert any(i.rule == "DXF011" and "门扇" in i.message for i in rep_int.issues)


def test_cli_mcp_and_renderer_zh_end_to_end(tmp_path: Path, capsys):
    dxf_path = write_demo_dxf(tmp_path / "demo_zh.dxf", scenario="floorplan")
    fixed_path = tmp_path / "demo_zh_fixed.dxf"
    diag_png = tmp_path / "diag_zh.png"
    cmp_png = tmp_path / "compare_zh.png"

    rc = cli_main(["check", str(dxf_path), "--lang", "zh"])
    assert rc == 1
    out = capsys.readouterr().out
    assert "未通过" in out
    assert "评分:" in out
    assert "问题总计:" in out

    # MCP zh check
    mcp_res = tool_check_dxf(str(dxf_path), lang="zh")
    assert all(_has_cjk(iss["message"]) for iss in mcp_res["issues"])

    # Render zh diagnostic and before/after comparison PNGs
    cfg_zh = CheckConfig(strict=True, lang="zh")
    rep_zh = fix_document(ezdxf.readfile(str(dxf_path)), config=cfg_zh)
    # Save fixed file via CLI fix --lang zh
    rc_fix = cli_main(["fix", str(dxf_path), "-o", str(fixed_path), "--compare-image", str(cmp_png), "--lang", "zh"])
    assert rc_fix == 0
    fix_out = capsys.readouterr().out
    assert "自动修复" in fix_out
    assert cmp_png.exists() and cmp_png.stat().st_size > 5000

    render_diagnostics(dxf_path, diag_png, config=cfg_zh)
    assert diag_png.exists() and diag_png.stat().st_size > 5000
    assert rep_zh.after.score == 100
    render_comparison(dxf_path, fixed_path, rep_zh, tmp_path / "cmp2_zh.png", config=cfg_zh)
