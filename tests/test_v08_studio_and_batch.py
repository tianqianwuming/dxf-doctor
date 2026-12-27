"""Tests for v0.8.0: MLINE parsing, TOML/presets, Before/After HTML Studio, batch audit, and SARIF/Markdown."""

from __future__ import annotations

import json
import re
from pathlib import Path

import ezdxf
import pytest

from dxf_doctor.batch import batch_to_markdown, batch_to_sarif, diagnose_directory
from dxf_doctor.checker import diagnose
from dxf_doctor.cli import main as cli_main
from dxf_doctor.config import PRESET_NAMES, discover_config_file, load_check_config
from dxf_doctor.demo import write_demo_dxf
from dxf_doctor.fixer import fix_file
from dxf_doctor.geometry import extract_mline_segments
from dxf_doctor.html_viewer import export_html_report
from dxf_doctor.mcp_server import tool_check_batch_dxf, tool_fix_dxf
from dxf_doctor.models import CheckConfig
from dxf_doctor.rules import build_scene_index
from dxf_doctor.sarif import report_to_markdown, report_to_sarif


def _build_mline_wall_dxf(path: Path) -> Path:
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    doc.layers.add("承重墙")
    doc.layers.add("拆除")
    doc.layers.add("ANNO")

    # Outer clean boundary for stable scale
    msp.add_lwpolyline([(0, 0), (10000, 0), (10000, 8000), (0, 8000)], close=True, dxfattribs={"layer": "ANNO"})
    # Double-line load-bearing wall built with AutoCAD MLINE
    ml = msp.add_mline(dxfattribs={"layer": "承重墙"})
    ml.dxf.scale_factor = 240.0
    ml.extend([(1000, 4000), (9000, 4000)])
    # Demolition cut crossing the MLINE load-bearing wall -> must trigger DXF018!
    msp.add_line((4500, 3000), (4500, 5000), dxfattribs={"layer": "拆除"})
    doc.saveas(str(path))
    return path


def test_mline_extraction_and_structural_demolition_detection(tmp_path: Path) -> None:
    dxf = _build_mline_wall_dxf(tmp_path / "mline_wall.dxf")
    doc = ezdxf.readfile(str(dxf))
    mlines = [e for e in doc.modelspace() if e.dxftype() == "MLINE"]
    assert len(mlines) == 1
    segs = extract_mline_segments(mlines[0])
    assert len(segs) >= 2

    scene = build_scene_index(doc, CheckConfig())
    mline_edges = [s for s in scene.all_segments if s.source_type == "MLINE_EDGE"]
    assert len(mline_edges) >= 2

    rep = diagnose(dxf, config=CheckConfig(lang="zh"))
    assert any(i.rule == "DXF018" for i in rep.issues)


def test_presets_and_toml_config_discovery_and_precedence(tmp_path: Path) -> None:
    assert "cnc" in PRESET_NAMES and "interior" in PRESET_NAMES

    cfg_cnc = load_check_config(preset="cnc")
    assert cfg_cnc.strict is True
    assert cfg_cnc.is_rule_enabled("DXF021") is True
    assert cfg_cnc.is_rule_enabled("DXF011") is False

    # Write .dxf-doctor.toml inside project root, test upward discovery from nested dir
    sub = tmp_path / "drawings" / "floor1"
    sub.mkdir(parents=True)
    toml_file = tmp_path / ".dxf-doctor.toml"
    toml_file.write_text(
        'preset = "interior"\n'
        'lang = "zh"\n'
        'ignore_rules = ["DXF008"]\n'
        'extra_structural_layers = ["CUSTOM_CORE_WALL"]\n',
        encoding="utf-8",
    )
    found = discover_config_file(sub / "plan.dxf")
    assert found == toml_file

    loaded = load_check_config(target_path=sub / "plan.dxf")
    assert loaded.lang == "zh"
    assert loaded.is_rule_enabled("DXF008") is False
    assert loaded.is_rule_enabled("DXF021") is False  # inherited from interior preset
    assert loaded.is_protected_structural_layer("CUSTOM_CORE_WALL") is True

    # Explicit CLI override beats TOML
    overridden = load_check_config(target_path=sub / "plan.dxf", preset="strict", lang="en")
    assert overridden.lang == "en"
    assert overridden.strict is True

    with pytest.raises(ValueError, match="Unknown preset"):
        load_check_config(preset="nonexistent_preset")


def test_interactive_before_after_html_studio_and_ruler(tmp_path: Path) -> None:
    broken = write_demo_dxf(tmp_path / "fp_broken.dxf", scenario="floorplan")
    fixed = tmp_path / "fp_fixed.dxf"
    cfg = CheckConfig(strict=True, lang="zh")
    frep = fix_file(broken, output_path=fixed, config=cfg)

    html_p = export_html_report(
        broken,
        tmp_path / "fp_compare.html",
        report=frep.before,
        after_path=fixed,
        fix_report=frep,
        config=cfg,
    )
    raw = html_p.read_text(encoding="utf-8")
    assert "http://" not in raw and "https://" not in raw
    assert "btnRuler" in raw and "btnBefore" in raw and "btnAfter" in raw and "langBtn" in raw

    m = re.search(r'<script id="dxf-data" type="application/json">(.*?)</script>', raw, re.DOTALL)
    assert m is not None
    data = json.loads(m.group(1))
    assert data["after"] is not None
    assert data["after"]["score"] == 100
    assert data["after"]["passed"] is True
    assert len(data["after"]["actions"]) == len(frep.actions)


def test_batch_directory_audit_portfolio_html_sarif_and_markdown(tmp_path: Path) -> None:
    proj = tmp_path / "project_cad"
    (proj / "arch").mkdir(parents=True)
    (proj / "mech").mkdir(parents=True)

    fp_broken = write_demo_dxf(proj / "arch" / "floorplan.dxf", scenario="floorplan")
    fix_file(fp_broken, output_path=proj / "arch" / "floorplan_clean.dxf", config=CheckConfig(strict=True))
    write_demo_dxf(proj / "mech" / "bracket.dxf", scenario="bracket")
    # Corrupt file must not crash batch audit
    (proj / "mech" / "broken_bytes.dxf").write_text("NOT A VALID DXF", encoding="utf-8")

    out_site = tmp_path / "portfolio_out"
    batch = diagnose_directory(
        proj,
        config=CheckConfig(strict=True, lang="zh"),
        out_dir=out_site,
        export_html=True,
    )
    assert batch.total_files == 4
    assert batch.passed_files == 1
    assert batch.failed_files == 2
    assert batch.error_files == 1
    assert batch.passed is False
    assert batch.dashboard_html is not None
    assert Path(batch.dashboard_html).is_file()
    assert (out_site / "batch_report.json").is_file()
    assert len(list((out_site / "files").glob("*.html"))) == 3

    # SARIF 2.1.0 validation
    sarif = batch_to_sarif(batch, version="0.8.0")
    assert sarif["version"] == "2.1.0"
    assert len(sarif["runs"]) == 1
    assert sarif["runs"][0]["tool"]["driver"]["name"] == "dxf-doctor"
    assert len(sarif["runs"][0]["results"]) == batch.total_issues

    # Single-file SARIF & Markdown
    single_rep = diagnose(fp_broken, config=CheckConfig(lang="zh"))
    s_sarif = report_to_sarif(single_rep)
    assert len(s_sarif["runs"][0]["results"]) == len(single_rep.issues)
    md_single = report_to_markdown(single_rep, lang="zh")
    assert "DXF Doctor" in md_single and "| #" in md_single
    md_batch = batch_to_markdown(batch, lang="zh")
    assert "批量图纸体检报告" in md_batch and "floorplan.dxf" in md_batch


def test_cli_v08_commands_and_mcp_batch(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    proj = tmp_path / "cli_proj"
    proj.mkdir()
    br = write_demo_dxf(proj / "bracket.dxf", scenario="bracket")

    # CLI check with --preset, --sarif, --markdown
    sarif_p = tmp_path / "br.sarif"
    md_p = tmp_path / "br.md"
    rc = cli_main(["check", str(br), "--preset", "cnc", "--sarif", str(sarif_p), "--markdown", str(md_p), "--lang", "zh"])
    assert rc == 1
    capsys.readouterr()
    assert sarif_p.is_file() and md_p.is_file()
    assert json.loads(sarif_p.read_text(encoding="utf-8"))["version"] == "2.1.0"

    # CLI fix with --html interactive Before/After studio
    html_cmp = tmp_path / "br_compare.html"
    rc2 = cli_main(["fix", str(br), "-o", str(tmp_path / "br_fixed.dxf"), "--html", str(html_cmp), "--strict", "--json"])
    assert rc2 == 0
    fix_payload = json.loads(capsys.readouterr().out)
    assert Path(fix_payload["html_report"]).is_file()

    # CLI batch
    rc3 = cli_main(
        [
            "batch",
            str(proj),
            "--out-dir",
            str(tmp_path / "batch_site"),
            "--html",
            "--sarif",
            str(tmp_path / "batch.sarif"),
            "--markdown",
            str(tmp_path / "batch.md"),
            "--preset",
            "mechanical",
            "--json",
        ]
    )
    assert rc3 == 1
    batch_payload = json.loads(capsys.readouterr().out)
    assert Path(batch_payload["dashboard_html"]).is_file()
    assert Path(batch_payload["sarif"]).is_file()
    assert Path(batch_payload["markdown"]).is_file()

    # MCP wrappers
    mcp_fix = tool_fix_dxf(str(br), output_path=str(tmp_path / "mcp_f.dxf"), html_compare_path=str(tmp_path / "mcp_cmp.html"))
    assert Path(mcp_fix["html_compare_path"]).is_file()
    mcp_batch = tool_check_batch_dxf(str(proj), preset="cnc", out_dir=str(tmp_path / "mcp_b"), export_html=True, lang="zh")
    assert mcp_batch["total_files"] == 1
    assert Path(mcp_batch["dashboard_html"]).is_file()
