"""Tests for v0.3 multi-sheet detection, mixed-scale per-sheet calibration, spatial speed, and slicing."""

from __future__ import annotations

import json
from pathlib import Path

import ezdxf
from ezdxf.enums import TextEntityAlignment

from dxf_doctor.cli import main
from dxf_doctor.mcp_server import tool_check_sheets_dxf, tool_fix_sheets_dxf
from dxf_doctor.models import CheckConfig
from dxf_doctor.sheets import detect_sheets, diagnose_sheets_document, fix_sheets_document


def _add_room_sheet(
    msp,
    ox: float,
    oy: float,
    w: float,
    h: float,
    title: str,
    *,
    with_frame: bool = False,
    seed_gap: bool = False,
    seed_dup: bool = False,
) -> None:
    if with_frame:
        msp.add_lwpolyline(
            [
                (ox - w * 0.12, oy - h * 0.18),
                (ox + w * 1.12, oy - h * 0.18),
                (ox + w * 1.12, oy + h * 1.14),
                (ox - w * 0.12, oy + h * 1.14),
            ],
            close=True,
            dxfattribs={"layer": "图框"},
        )
    gap = w * 0.002 if seed_gap else 0.0
    msp.add_line((ox, oy), (ox + w, oy), dxfattribs={"layer": "墙体"})
    msp.add_line((ox + w, oy), (ox + w, oy + h - gap), dxfattribs={"layer": "墙体"})
    msp.add_line((ox, oy + h), (ox + w - gap, oy + h), dxfattribs={"layer": "墙体"})
    msp.add_line((ox, oy + h), (ox, oy), dxfattribs={"layer": "墙体"})
    # Interior partition + furniture rectangle
    msp.add_line((ox + w * 0.5, oy), (ox + w * 0.5, oy + h), dxfattribs={"layer": "墙体"})
    if seed_dup:
        msp.add_line((ox + w * 0.5, oy + h), (ox + w * 0.5, oy), dxfattribs={"layer": "墙体"})
    msp.add_lwpolyline(
        [
            (ox + w * 0.1, oy + h * 0.1),
            (ox + w * 0.35, oy + h * 0.1),
            (ox + w * 0.35, oy + h * 0.35),
            (ox + w * 0.1, oy + h * 0.35),
        ],
        close=True,
        dxfattribs={"layer": "家具"},
    )
    msp.add_text(title, height=h * 0.045, dxfattribs={"layer": "标注文字"}).set_placement(
        (ox + w * 0.5, oy - h * 0.08), align=TextEntityAlignment.MIDDLE_CENTER
    )


def test_detect_sheets_mixed_scale_with_title_frames():
    """20 sheets in one modelspace (18 large 1:100 plans + 2 small 1:10 details) keep independent scales."""
    doc = ezdxf.new("R2010")
    for ly in ("图框", "墙体", "家具", "标注文字"):
        doc.layers.add(ly)
    msp = doc.modelspace()

    # Build 5x4 = 20 sheets
    for idx in range(20):
        row = idx // 5
        col = idx % 5
        ox = col * 18000.0
        oy = (3 - row) * 14000.0
        if idx in (18, 19):
            # Small 1:10 detail drawings (1200 x 900 mm) in bottom-right slots!
            _add_room_sheet(
                msp,
                ox,
                oy,
                1200.0,
                900.0,
                f"节点大样 {idx + 1}",
                with_frame=True,
                seed_gap=(idx == 19),
            )
        else:
            _add_room_sheet(
                msp,
                ox,
                oy,
                10000.0,
                7500.0,
                f"平面布置 {idx + 1}",
                with_frame=True,
                seed_gap=(idx in (2, 7)),
                seed_dup=(idx == 11),
            )

    sheets, unassigned, _ = detect_sheets(doc)
    assert len(sheets) == 20
    assert unassigned == []
    assert all(s.detection_mode == "frame" for s in sheets)

    rep = diagnose_sheets_document(doc, config=CheckConfig(strict=True))
    assert rep.sheet_count == 20
    assert rep.passed_sheets == 16
    assert rep.failed_sheets == 4
    # Verify small 1:10 detail sheet S20 (2.4 mm gap!) was caught using its OWN small gap_tol (~8 mm),
    # while large 1:100 plan S03 (20 mm gap!) used its OWN large gap_tol (~75 mm)!
    by_id = {s.sheet_id: s for s in rep.sheets}
    assert by_id["S20"].scale is not None and by_id["S20"].scale.gap_tol < 20.0
    assert by_id["S03"].scale is not None and by_id["S03"].scale.gap_tol > 40.0
    assert [i.rule for i in by_id["S20"].issues] == ["DXF004"]
    assert [i.rule for i in by_id["S03"].issues] == ["DXF004"]
    assert [i.rule for i in by_id["S08"].issues] == ["DXF004"]
    assert [i.rule for i in by_id["S12"].issues] == ["DXF002"]
    assert rep.elapsed_seconds < 5.0

    fix_rep = fix_sheets_document(doc, config=CheckConfig(strict=True))
    assert fix_rep.after.passed is True
    assert fix_rep.after.passed_sheets == 20
    assert fix_rep.after.overall_score == 100
    assert len(fix_rep.actions) == 4


def test_detect_sheets_frameless_spatial_clustering():
    """Frameless 4-sheet grid separated by corridors is detected cleanly via spatial island clustering."""
    doc = ezdxf.new("R2010")
    for ly in ("墙体", "家具", "标注文字"):
        doc.layers.add(ly)
    msp = doc.modelspace()

    coords = [(0, 12000), (15000, 12000), (0, 0), (15000, 0)]
    for i, (ox, oy) in enumerate(coords):
        _add_room_sheet(
            msp,
            ox,
            oy,
            9000.0,
            6500.0,
            f"SHEET PLAN {i + 1}",
            with_frame=False,
            seed_dup=(i == 2),
        )

    sheets, _, _ = detect_sheets(doc)
    assert len(sheets) == 4
    assert all(s.detection_mode == "cluster" for s in sheets)

    rep = diagnose_sheets_document(doc, config=CheckConfig(strict=True))
    assert rep.passed_sheets == 3
    assert rep.failed_sheets == 1
    assert rep.sheets[2].sheet_id == "S03"
    assert [i.rule for i in rep.sheets[2].issues] == ["DXF002"]


def test_cli_and_mcp_sheets_workflow(tmp_path: Path, capsys):
    doc = ezdxf.new("R2010")
    for ly in ("图框", "墙体", "家具", "标注文字"):
        doc.layers.add(ly)
    msp = doc.modelspace()
    _add_room_sheet(msp, 0, 0, 8000, 6000, "平面图 A", with_frame=True, seed_gap=False)
    _add_room_sheet(msp, 15000, 0, 8000, 6000, "平面图 B", with_frame=True, seed_gap=True, seed_dup=True)

    src = tmp_path / "two_sheets.dxf"
    doc.saveas(str(src))
    out_dir = tmp_path / "sheet_out"

    # CLI check
    rc = main(["sheets", str(src), "--strict", "--json"])
    assert rc == 1
    chk = json.loads(capsys.readouterr().out)
    assert chk["sheet_count"] == 2
    assert chk["passed_sheets"] == 1

    # CLI fix + overview + slices
    rc = main(["sheets", str(src), "--fix", "--out-dir", str(out_dir), "--dpi", "100", "--strict", "--json"])
    assert rc == 0
    fx = json.loads(capsys.readouterr().out)
    assert fx["passed_after"] is True
    assert fx["passed_sheets_after"] == 2
    assert Path(fx["overview_before"]).exists()
    assert Path(fx["overview_after"]).exists()
    assert len(fx["sheet_slices"]) == 1  # Only S02 had issues!
    assert Path(fx["sheet_slices"][0]).name == "S02_compare.png"

    # MCP multi-sheet tools
    mcp_chk = tool_check_sheets_dxf(str(src), strict=True, overview_image_path=str(tmp_path / "mcp_ov.png"))
    assert mcp_chk["sheet_count"] == 2
    assert Path(mcp_chk["overview_image_path"]).exists()

    mcp_fix = tool_fix_sheets_dxf(
        str(src),
        output_path=str(tmp_path / "mcp_fixed.dxf"),
        out_dir=str(tmp_path / "mcp_out"),
        strict=True,
    )
    assert mcp_fix["passed_after"] is True
    assert len(mcp_fix["sheet_slices"]) == 1
