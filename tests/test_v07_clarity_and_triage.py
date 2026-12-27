"""Tests for v0.7.0 visual clarity: priority sorting, clustering, hotspots, HTML viewer, and CAD markup."""

from __future__ import annotations

import json
import re
from pathlib import Path

import ezdxf
import pytest

from dxf_doctor.cad_markup import export_marked_cad
from dxf_doctor.checker import diagnose
from dxf_doctor.cli import main as cli_main
from dxf_doctor.html_viewer import export_html_report
from dxf_doctor.mcp_server import (
    tool_export_html_report,
    tool_export_marked_cad,
    tool_render_dxf_diagnostics,
)
from dxf_doctor.models import CheckConfig, Issue, RenderFilter, Severity, filter_issues
from dxf_doctor.renderer import (
    _cluster_issues_for_overlay,
    detect_hotspots,
    render_diagnostics,
    render_hotspot_crops,
    render_sheet_diagnostics,
)
from dxf_doctor.sheets import diagnose_sheets


def _build_crowded_multi_cluster_dxf(path: Path) -> Path:
    """Create a DXF with 4 distinct spatial clusters, high-risk DXF014 + many DXF002 duplicates."""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    for name in ("WALL", "DIM", "FURN", "TEXT"):
        doc.layers.add(name)

    # Outer frame
    msp.add_lwpolyline([(0, 0), (20000, 0), (20000, 14000), (0, 14000)], close=True, dxfattribs={"layer": "WALL"})

    # Four distinct cabinets/clusters far apart
    centers = [(3500, 3500), (15500, 3500), (3500, 10500), (15500, 10500)]
    for idx, (cx, cy) in enumerate(centers):
        msp.add_lwpolyline(
            [(cx - 1200, cy - 900), (cx + 1200, cy - 900), (cx + 1200, cy + 900), (cx - 1200, cy + 900)],
            close=True,
            dxfattribs={"layer": "WALL"},
        )
        # Stacked duplicates (autofixable mechanical clutter)
        for k in range(6):
            y_off = cy - 500 + k * 160
            msp.add_line((cx - 800, y_off), (cx + 800, y_off), dxfattribs={"layer": "FURN"})
            msp.add_line((cx - 800, y_off), (cx + 800, y_off), dxfattribs={"layer": "FURN"})
        # Hardcoded fake dimension (high-risk manual ERROR: DXF014)
        dim = msp.add_linear_dim(
            base=(cx, cy + 1200),
            p1=(cx - 1200, cy + 900),
            p2=(cx + 1200, cy + 900),
            override={"dimtxt": 140},
            dxfattribs={"layer": "DIM"},
        )
        dim.dimension.dxf.text = str(1800 + idx * 100)  # True length is 2400!
        dim.render()

    # Add adversarial XSS-like text to test HTML escaping
    msp.add_text("</script><img src=x onerror=alert(1)>", dxfattribs={"layer": "TEXT", "height": 120}).set_placement((10000, 7000))

    doc.saveas(str(path))
    return path


def _build_two_sheet_dxf(path: Path) -> Path:
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    for name in ("FRAME", "WALL", "DIM"):
        doc.layers.add(name)

    for s_idx, ox in enumerate((0, 16000)):
        msp.add_lwpolyline(
            [(ox, 0), (ox + 12000, 0), (ox + 12000, 8000), (ox, 8000)],
            close=True,
            dxfattribs={"layer": "FRAME"},
        )
        # Complete interior room lines so frame detector recognizes a populated sheet (>= 4 entities)
        msp.add_line((ox + 1000, 1000), (ox + 5000, 1000), dxfattribs={"layer": "WALL"})
        msp.add_line((ox + 5000, 1000), (ox + 5000, 5000), dxfattribs={"layer": "WALL"})
        msp.add_line((ox + 5000, 5000), (ox + 1000, 5000), dxfattribs={"layer": "WALL"})
        msp.add_line((ox + 1000, 5000), (ox + 1000, 1000), dxfattribs={"layer": "WALL"})
        msp.add_line((ox + 1000, 1000), (ox + 5000, 1000), dxfattribs={"layer": "WALL"})  # DXF002 duplicate
        if s_idx == 1:
            dim = msp.add_linear_dim(
                base=(ox + 3000, 2600),
                p1=(ox + 1000, 1800),
                p2=(ox + 5000, 1800),
                override={"dimtxt": 140},
                dxfattribs={"layer": "DIM"},
            )
            dim.dimension.dxf.text = "2500"  # Real is 4000 -> DXF014
            dim.render()
    doc.saveas(str(path))
    return path


def test_priority_sorting_surfaces_high_risk_manual_defects_first(tmp_path: Path) -> None:
    dxf = _build_crowded_multi_cluster_dxf(tmp_path / "crowded.dxf")
    rep = diagnose(dxf, config=CheckConfig(lang="zh"))
    assert len(rep.issues) >= 28
    # First 4 issues MUST be the 4 DXF014 fake dimensions, NOT the 24 DXF002 duplicates!
    top_rules = [i.rule for i in rep.issues[:4]]
    assert top_rules == ["DXF014", "DXF014", "DXF014", "DXF014"]
    assert all(not i.autofixable for i in rep.issues[:4])


def test_render_filter_and_spatial_clustering_cap_pins(tmp_path: Path) -> None:
    dxf = _build_crowded_multi_cluster_dxf(tmp_path / "crowded.dxf")
    rep = diagnose(dxf)

    rf_manual = RenderFilter.from_options(manual_only=True)
    manual_issues = filter_issues(rep.issues, rf_manual)
    assert all(not i.autofixable for i in manual_issues)
    assert len(manual_issues) < len(rep.issues)
    assert any(i.rule == "DXF014" for i in manual_issues)

    rf_only_14 = RenderFilter.from_options(rules=["DXF014"])
    only_14 = filter_issues(rep.issues, rf_only_14)
    assert len(only_14) == 4
    assert all(i.rule == "DXF014" for i in only_14)

    clusters, bg = _cluster_issues_for_overlay(rep.issues, (0, 0, 20000, 14000), max_pins=8, cluster=True)
    assert len(clusters) <= 8
    assert sum(len(c.members) for c in clusters) + len(bg) == len(rep.issues)
    # Highest priority DXF014 must lead the top clusters
    assert sum(1 for c in clusters if c.primary.rule == "DXF014") == 4


def test_hotspot_detection_and_2x2_crop_rendering(tmp_path: Path) -> None:
    dxf = _build_crowded_multi_cluster_dxf(tmp_path / "crowded.dxf")
    rep = diagnose(dxf, config=CheckConfig(lang="zh"))
    hotspots = detect_hotspots(rep.issues, (0, 0, 20000, 14000), max_crops=4)
    assert len(hotspots) == 4

    diag_png = render_diagnostics(
        dxf,
        tmp_path / "decluttered.png",
        report=rep,
        config=CheckConfig(lang="zh"),
        render_filter=RenderFilter.from_options(max_pins=10),
        dpi=110,
    )
    hs_png = render_hotspot_crops(
        dxf,
        tmp_path / "hotspots.png",
        report=rep,
        config=CheckConfig(lang="zh"),
        dpi=110,
    )
    assert diag_png.is_file() and diag_png.stat().st_size > 10_000
    assert hs_png.is_file() and hs_png.stat().st_size > 10_000


def test_offline_html_viewer_single_and_multisheet_and_xss_safe(tmp_path: Path) -> None:
    dxf = _build_crowded_multi_cluster_dxf(tmp_path / "crowded.dxf")
    html_path = export_html_report(
        dxf,
        tmp_path / "report.html",
        config=CheckConfig(lang="zh"),
        render_filter=RenderFilter.from_options(manual_only=True),
    )
    raw = html_path.read_text(encoding="utf-8")
    # Zero external CDN links
    assert "http://" not in raw and "https://" not in raw
    # Script tag breakout neutralized
    assert "</script><img" not in raw
    assert "\\u003c/script\\u003e" in raw

    m = re.search(r'<script id="dxf-data" type="application/json">(.*?)</script>', raw, re.DOTALL)
    assert m is not None
    data = json.loads(m.group(1))
    assert data["lang"] == "zh"
    assert data["defaultMode"] == "focus"
    assert data["initialFilter"]["manualOnly"] is True
    assert len(data["issues"]) >= 28

    # Multi-sheet HTML viewer
    ms_dxf = _build_two_sheet_dxf(tmp_path / "two_sheets.dxf")
    mrep = diagnose_sheets(ms_dxf, config=CheckConfig(lang="zh"))
    ms_html = export_html_report(ms_dxf, tmp_path / "ms_report.html", multi_report=mrep, config=CheckConfig(lang="zh"))
    ms_raw = ms_html.read_text(encoding="utf-8")
    m2 = re.search(r'<script id="dxf-data" type="application/json">(.*?)</script>', ms_raw, re.DOTALL)
    assert m2 is not None
    ms_data = json.loads(m2.group(1))
    assert len(ms_data["sheets"]) == 2


def test_cad_markup_nonplot_layers_and_overwrite_guard(tmp_path: Path) -> None:
    dxf = _build_crowded_multi_cluster_dxf(tmp_path / "crowded.dxf")
    # Must refuse to overwrite source drawing
    with pytest.raises(ValueError, match="overwrite"):
        export_marked_cad(dxf, dxf)

    review_dxf = tmp_path / "crowded_review.dxf"
    mres = export_marked_cad(
        dxf,
        review_dxf,
        config=CheckConfig(lang="zh"),
        render_filter=RenderFilter.from_options(manual_only=True),
    )
    assert review_dxf.is_file()
    assert mres.markup_count >= 4
    assert "_DXF_DOCTOR_DXF014" in mres.layers_created
    assert "_DXF_DOCTOR_DXF002" not in mres.layers_created  # autofixable duplicates excluded

    out_doc = ezdxf.readfile(str(review_dxf))
    ly = out_doc.layers.get("_DXF_DOCTOR_DXF014")
    assert ly.dxf.plot == 0  # Strictly non-printing!
    assert ly.dxf.color == 1  # AutoCAD Red for ERROR
    circles = [e for e in out_doc.modelspace() if e.dxftype() == "CIRCLE" and e.dxf.layer == "_DXF_DOCTOR_DXF014"]
    mtexts = [e for e in out_doc.modelspace() if e.dxftype() == "MTEXT" and e.dxf.layer == "_DXF_DOCTOR_DXF014"]
    assert len(circles) == 4
    assert len(mtexts) == 4


def test_sheet_diagnostics_cli_and_mcp_wrappers(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ms_dxf = _build_two_sheet_dxf(tmp_path / "two_sheets.dxf")
    mrep = diagnose_sheets(ms_dxf, config=CheckConfig(lang="zh"))
    slices = render_sheet_diagnostics(
        ms_dxf,
        mrep,
        tmp_path / "check_slices",
        config=CheckConfig(lang="zh"),
        dpi=100,
    )
    assert len(slices) == 2

    # CLI: render directly to .html + --hotspots + --manual-only
    rc = cli_main(
        [
            "render",
            str(ms_dxf),
            "-o",
            str(tmp_path / "cli_out.png"),
            "--html",
            str(tmp_path / "cli_out.html"),
            "--hotspots",
            str(tmp_path / "cli_hotspots.png"),
            "--manual-only",
            "--lang",
            "zh",
            "--dpi",
            "100",
            "--json",
        ]
    )
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert Path(payload["image"]).is_file()
    assert Path(payload["html"]).is_file()
    assert Path(payload["hotspots"]).is_file()

    # CLI: markup subcommand
    rc2 = cli_main(
        [
            "markup",
            str(ms_dxf),
            "-o",
            str(tmp_path / "cli_review.dxf"),
            "--sheets",
            "--manual-only",
            "--lang",
            "zh",
            "--json",
        ]
    )
    assert rc2 == 1
    m_payload = json.loads(capsys.readouterr().out)
    assert Path(m_payload["output_path"]).is_file()
    assert "_DXF_DOCTOR_DXF014" in m_payload["layers_created"]

    # MCP wrappers
    r1 = tool_render_dxf_diagnostics(
        str(ms_dxf),
        str(tmp_path / "mcp_diag.png"),
        manual_only=True,
        hotspots_path=str(tmp_path / "mcp_hs.png"),
        dpi=100,
        lang="zh",
    )
    assert Path(r1["image_path"]).is_file()
    assert Path(r1["hotspots_path"]).is_file()

    r2 = tool_export_html_report(str(ms_dxf), str(tmp_path / "mcp.html"), multi_sheet=True, lang="zh")
    assert Path(r2["html_path"]).is_file()
    assert r2["sheet_count"] == 2

    r3 = tool_export_marked_cad(str(ms_dxf), str(tmp_path / "mcp_review.dxf"), multi_sheet=True, manual_only=True, lang="zh")
    assert Path(r3["output_path"]).is_file()
    assert r3["markup_count"] >= 1


def test_filter_issues_severity_threshold() -> None:
    issues = [
        Issue(1, "DXF014", "dim", Severity.ERROR, "e", (0, 0), autofixable=False),
        Issue(2, "DXF019", "skew", Severity.WARNING, "w", (1, 1), autofixable=False),
        Issue(3, "DXF009", "l0", Severity.INFO, "i", (2, 2), autofixable=False),
    ]
    assert len(filter_issues(issues, RenderFilter.from_options(min_severity="error"))) == 1
    assert len(filter_issues(issues, RenderFilter.from_options(min_severity="warning"))) == 2
    assert len(filter_issues(issues, RenderFilter.from_options(min_severity="info"))) == 3
