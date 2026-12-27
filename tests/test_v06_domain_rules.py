"""Unit tests for v0.6.0 domain rules (DXF018-DXF021) and dual-drawing structural diff."""

from __future__ import annotations

import math
from pathlib import Path

import ezdxf
from ezdxf.enums import TextEntityAlignment

from dxf_doctor.checker import diagnose_document
from dxf_doctor.cli import main as cli_main
from dxf_doctor.mcp_server import tool_diff_structural_dxf
from dxf_doctor.models import CheckConfig, Severity
from dxf_doctor.structural_diff import compare_structural_documents


def test_dxf018_demolition_and_opening_on_load_bearing_wall_vs_safe_partition():
    doc = ezdxf.new("R2010")
    doc.layers.add("承重墙")
    doc.layers.add("烟道")
    doc.layers.add("隔墙")
    doc.layers.add("拆除")
    doc.layers.add("门")
    msp = doc.modelspace()

    # Load-bearing shear wall along y=0 (x=0..4000), flue box at (3400..3800, 2400..2800), light partition along x=2000
    msp.add_line((0, 0), (4000, 0), dxfattribs={"layer": "承重墙"})
    msp.add_lwpolyline(
        [(3400, 2400), (3800, 2400), (3800, 2800), (3400, 2800)],
        close=True,
        dxfattribs={"layer": "烟道"},
    )
    # Pre-existing doorway gap in a second shear wall (valid door placement -> must NOT false-positive!)
    msp.add_line((0, 3000), (1000, 3000), dxfattribs={"layer": "承重墙"})
    msp.add_line((1900, 3000), (4000, 3000), dxfattribs={"layer": "承重墙"})
    msp.add_line((1000, 3000), (1000, 2100), dxfattribs={"layer": "门"})  # valid jamb at wall endpoint

    # Light partition wall being demolished -> ALLOWED (0 DXF018!)
    msp.add_line((2000, 500), (2000, 2500), dxfattribs={"layer": "隔墙"})
    msp.add_line((1950, 1200), (2050, 1200), dxfattribs={"layer": "拆除"})

    rep_clean = diagnose_document(doc, config=CheckConfig(lang="zh"))
    assert not any(i.rule == "DXF018" for i in rep_clean.issues)

    # Now add ILLEGAL demolition cutting the shear wall AND a box cutting into the flue!
    msp.add_lwpolyline(
        [(800, -100), (1600, -100), (1600, 100), (800, 100)],
        close=True,
        dxfattribs={"layer": "拆除"},
    )
    msp.add_line((3500, 2600), (3700, 2600), dxfattribs={"layer": "拆除"})  # inside flue

    rep_bad = diagnose_document(doc, config=CheckConfig(lang="zh"))
    dxf018 = [i for i in rep_bad.issues if i.rule == "DXF018"]
    assert len(dxf018) == 2
    assert all(i.severity == Severity.ERROR for i in dxf018)
    assert all("严禁" in i.message for i in dxf018)


def test_dxf018_structural_diff_catches_removed_load_bearing_wall_and_allows_partition_removal(tmp_path: Path, capsys):
    # Original structure plan
    orig = ezdxf.new("R2010")
    for ly in ("承重墙", "结构柱", "隔墙"):
        orig.layers.add(ly)
    omsp = orig.modelspace()
    omsp.add_line((0, 0), (6000, 0), dxfattribs={"layer": "承重墙"})
    omsp.add_line((6000, 0), (6000, 4000), dxfattribs={"layer": "承重墙"})
    omsp.add_line((6000, 4000), (0, 4000), dxfattribs={"layer": "承重墙"})
    omsp.add_line((0, 4000), (0, 0), dxfattribs={"layer": "承重墙"})
    omsp.add_lwpolyline([(2800, 1800), (3200, 1800), (3200, 2200), (2800, 2200)], close=True, dxfattribs={"layer": "结构柱"})
    omsp.add_line((3000, 0), (3000, 1800), dxfattribs={"layer": "隔墙"})  # light partition

    # Modified plan: light partition removed (OK!), column kept (OK!), BUT 1200mm doorway cut out of top 承重墙 (ERROR!)
    mod = ezdxf.new("R2010")
    for ly in ("承重墙", "结构柱"):
        mod.layers.add(ly)
    mmsp = mod.modelspace()
    mmsp.add_line((0, 0), (6000, 0), dxfattribs={"layer": "承重墙"})
    mmsp.add_line((6000, 0), (6000, 4000), dxfattribs={"layer": "承重墙"})
    mmsp.add_line((0, 4000), (2000, 4000), dxfattribs={"layer": "承重墙"})
    mmsp.add_line((3200, 4000), (6000, 4000), dxfattribs={"layer": "承重墙"})  # 1200 mm illegally cut out!
    mmsp.add_line((0, 4000), (0, 0), dxfattribs={"layer": "承重墙"})
    mmsp.add_lwpolyline([(2800, 1800), (3200, 1800), (3200, 2200), (2800, 2200)], close=True, dxfattribs={"layer": "结构柱"})

    rep = compare_structural_documents(orig, mod, config=CheckConfig(lang="zh"))
    assert rep.passed is False
    assert rep.compromised_segments == 1
    assert len(rep.issues) == 1
    assert rep.issues[0].rule == "DXF018"
    assert "严禁拆除/挖空" in rep.issues[0].message

    # End-to-end CLI diff --image + MCP diff_structural_dxf
    p_orig = tmp_path / "orig.dxf"
    p_mod = tmp_path / "mod.dxf"
    p_img = tmp_path / "diff_zh.png"
    orig.saveas(p_orig)
    mod.saveas(p_mod)

    rc = cli_main(["diff", str(p_orig), str(p_mod), "--image", str(p_img), "--lang", "zh"])
    assert rc == 1
    out = capsys.readouterr().out
    assert "承重结构安全比对" in out
    assert p_img.exists() and p_img.stat().st_size > 5000

    mcp_res = tool_diff_structural_dxf(str(p_orig), str(p_mod), lang="zh")
    assert mcp_res["passed"] is False
    assert mcp_res["compromised_segments"] == 1


def test_dxf018_structural_diff_origin_mismatch_guard():
    orig = ezdxf.new("R2010")
    orig.layers.add("承重墙")
    orig.modelspace().add_lwpolyline([(0, 0), (4000, 0), (4000, 3000), (0, 3000)], close=True, dxfattribs={"layer": "承重墙"})

    mod = ezdxf.new("R2010")
    mod.layers.add("承重墙")
    # Shifted 50,000 units away -> origin mismatch warning, NOT 4 fake deleted-wall errors
    mod.modelspace().add_lwpolyline([(50000, 50000), (54000, 50000), (54000, 53000), (50000, 53000)], close=True, dxfattribs={"layer": "承重墙"})

    rep = compare_structural_documents(orig, mod, config=CheckConfig(lang="zh"))
    assert len(rep.issues) == 1
    assert rep.issues[0].details["kind"] == "origin_mismatch"


def test_dxf019_near_orthogonal_skew_with_slope_and_rotated_wing_guards():
    doc = ezdxf.new("R2010")
    doc.layers.add("PART")
    doc.layers.add("屋面坡度")
    msp = doc.modelspace()

    # Clean orthogonal rectangle + 45-deg chamfer + 0.6-deg roof slope on slope layer -> 0 DXF019
    msp.add_line((0, 0), (1000, 0), dxfattribs={"layer": "PART"})
    msp.add_line((1000, 0), (1000, 600), dxfattribs={"layer": "PART"})
    msp.add_line((1000, 600), (900, 700), dxfattribs={"layer": "PART"})  # 45 deg chamfer
    msp.add_line((0, 800), (1000, 810.5), dxfattribs={"layer": "屋面坡度"})  # 0.6 deg intentional slope

    # One accidentally crooked horizontal line skewed by 0.45 deg (drift ~ 7.85 units) -> FLAGGED!
    msp.add_line((0, 700), (900, 707.1), dxfattribs={"layer": "PART"})

    rep = diagnose_document(doc, config=CheckConfig(lang="zh"))
    dxf019 = [i for i in rep.issues if i.rule == "DXF019"]
    assert len(dxf019) == 1
    assert "画歪" in dxf019[0].message

    # Rotated building wing: 5 parallel walls all tilted at exact 0.7 deg -> intentionally rotated, 0 DXF019!
    doc_rot = ezdxf.new("R2010")
    doc_rot.layers.add("WALLS")
    rmsp = doc_rot.modelspace()
    ang = math.radians(0.7)
    for k in range(5):
        y0 = k * 1000.0
        rmsp.add_line((0, y0), (4000 * math.cos(ang), y0 + 4000 * math.sin(ang)), dxfattribs={"layer": "WALLS"})
    rep_rot = diagnose_document(doc_rot)
    assert not any(i.rule == "DXF019" for i in rep_rot.issues)


def test_dxf020_mirrored_text_and_text_block_vs_plain_mirrored_door():
    doc = ezdxf.new("R2010")
    doc.layers.add("TEXT")
    doc.layers.add("DOOR")
    msp = doc.modelspace()

    # Plain geometry-only door block mirrored with xscale=-1 -> VALID, 0 DXF020!
    door_blk = doc.blocks.new("DOOR_SYM")
    door_blk.add_line((0, 0), (0, 900))
    door_blk.add_arc((0, 0), radius=900, start_angle=0, end_angle=90)
    msp.add_blockref("DOOR_SYM", (2000, 0), dxfattribs={"layer": "DOOR", "xscale": -1.0, "yscale": 1.0})

    # Text-bearing block mirrored with xscale=-1 -> FLAGGED DXF020!
    lbl_blk = doc.blocks.new("PART_STAMP")
    lbl_blk.add_lwpolyline([(0, 0), (400, 0), (400, 150), (0, 150)], close=True)
    lbl_blk.add_text("FRONT", height=50).set_placement((200, 75), align=TextEntityAlignment.MIDDLE_CENTER)
    msp.add_blockref("PART_STAMP", (1000, 1500), dxfattribs={"layer": "TEXT", "xscale": -1.0, "yscale": 1.0})

    # Horizontally backward TEXT (text_generation_flag=2) -> FLAGGED DXF020!
    msp.add_text("REV-A", height=80, dxfattribs={"layer": "TEXT", "text_generation_flag": 2}).set_placement((500, 500))

    rep = diagnose_document(doc, config=CheckConfig(lang="zh"))
    dxf020 = [i for i in rep.issues if i.rule == "DXF020"]
    assert len(dxf020) == 2
    kinds = {i.details["kind"] for i in dxf020}
    assert kinds == {"mirrored_text", "mirrored_text_block"}
    assert all("画反" in i.message for i in dxf020)


def test_dxf021_hole_overlap_thin_web_and_edge_breakout_vs_concentric_counterbore():
    doc = ezdxf.new("R2010")
    doc.layers.add("PART")
    msp = doc.modelspace()

    # 200x120 plate
    msp.add_lwpolyline([(0, 0), (200, 0), (200, 120), (0, 120)], close=True, dxfattribs={"layer": "PART"})

    # 1. Valid concentric counterbore (r=6 inside r=10 at exact same center) -> 0 DXF021!
    msp.add_circle((30, 60), radius=6.0, dxfattribs={"layer": "PART"})
    msp.add_circle((30, 60), radius=10.0, dxfattribs={"layer": "PART"})

    # 2. Overlapping non-concentric drill holes -> ERROR!
    msp.add_circle((90, 60), radius=10.0, dxfattribs={"layer": "PART"})
    msp.add_circle((104, 60), radius=10.0, dxfattribs={"layer": "PART"})

    # 3. Adjacent holes with paper-thin 0.5 mm web -> WARNING!
    msp.add_circle((140, 60), radius=10.0, dxfattribs={"layer": "PART"})
    msp.add_circle((160.5, 60), radius=10.0, dxfattribs={"layer": "PART"})

    # 4. Hole breaking through bottom plate edge y=0 -> ERROR!
    msp.add_circle((60, 4), radius=8.0, dxfattribs={"layer": "PART"})

    rep = diagnose_document(doc, config=CheckConfig(lang="zh"))
    dxf021 = [i for i in rep.issues if i.rule == "DXF021"]
    kinds = {i.details["kind"] for i in dxf021}
    assert kinds == {"hole_overlap", "thin_hole_web", "hole_edge_breakout"}
    assert any("互相切穿" in i.message for i in dxf021)
    assert any("薄壁" in i.message for i in dxf021)
    assert any("孔破壁" in i.message for i in dxf021)
