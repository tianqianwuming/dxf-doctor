"""Tests for v0.2 block expansion (INSERT), curves (ELLIPSE/SPLINE), Chinese layers, DXF010, and DXF011."""

from __future__ import annotations

from pathlib import Path

import ezdxf
from ezdxf.enums import TextEntityAlignment

from dxf_doctor.checker import diagnose_document
from dxf_doctor.demo import build_interior_demo
from dxf_doctor.fixer import fix_document
from dxf_doctor.models import CheckConfig
from dxf_doctor.renderer import render_comparison


def test_insert_duplicate_removal_and_layer_inheritance():
    doc = ezdxf.new("R2010")
    doc.layers.add("墙体")
    doc.layers.add("家具")
    blk = doc.blocks.new("SOFA")
    # Sub-entities on layer '0' must inherit parent INSERT layer '家具'
    blk.add_lwpolyline([(0, 0), (1800, 0), (1800, 800), (0, 800)], close=True)
    blk.add_spline([(200, 100), (900, 260), (1600, 100)])

    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (6000, 0), (6000, 4500), (0, 4500)], close=True, dxfattribs={"layer": "墙体"})
    msp.add_blockref("SOFA", (1000, 500), dxfattribs={"layer": "家具"})
    # Duplicate block at exact same placement -> DXF002 ERROR, autofixable
    msp.add_blockref("SOFA", (1000, 500), dxfattribs={"layer": "家具"})

    rep = fix_document(doc, config=CheckConfig(strict=True))
    assert len(rep.before.issues) == 1
    assert rep.before.issues[0].rule == "DXF002"
    assert rep.before.issues[0].details["block_name"] == "SOFA"
    assert rep.after.passed is True
    assert rep.after.score == 100
    assert len(list(doc.modelspace().query("INSERT"))) == 1


def test_dxf010_furniture_wall_clipping_and_flush_no_false_positive():
    doc = ezdxf.new("R2010")
    doc.layers.add("墙体")
    doc.layers.add("家具")
    blk = doc.blocks.new("CABINET")
    blk.add_lwpolyline([(0, 0), (600, 0), (600, 1800), (0, 1800)], close=True)

    msp = doc.modelspace()
    msp.add_line((0, 0), (6000, 0), dxfattribs={"layer": "墙体"})
    msp.add_line((6000, 0), (6000, 4500), dxfattribs={"layer": "墙体"})
    msp.add_line((6000, 4500), (0, 4500), dxfattribs={"layer": "墙体"})
    msp.add_line((0, 4500), (0, 0), dxfattribs={"layer": "墙体"})

    # Flush against left wall x=0 -> VALID (0 penetration)
    msp.add_blockref("CABINET", (0, 1200), dxfattribs={"layer": "家具"})
    # Pushed 120 mm THROUGH right wall x=6000 -> DXF010!
    msp.add_blockref("CABINET", (5520, 1200), dxfattribs={"layer": "家具"})

    rep = diagnose_document(doc)
    dxf010 = [i for i in rep.issues if i.rule == "DXF010"]
    assert len(dxf010) == 1
    assert dxf010[0].details["furniture"] == "CABINET"
    assert dxf010[0].details["penetration"] >= 100.0


def test_dxf011_door_swing_interference_and_clear_furniture_guard():
    doc = ezdxf.new("R2010")
    doc.layers.add("墙体")
    doc.layers.add("门窗")
    doc.layers.add("家具")

    # Door as an INSERT block (testing expanded block_arcs!)
    door_blk = doc.blocks.new("DOOR_900")
    door_blk.add_line((0, 0), (900, 0))
    door_blk.add_arc((0, 0), radius=900, start_angle=0, end_angle=90)

    stool_blk = doc.blocks.new("STOOL")
    stool_blk.add_circle((0, 0), radius=180)

    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (5000, 0), (5000, 4000), (0, 4000)], close=True, dxfattribs={"layer": "墙体"})
    # Door swinging into room from (0, 1000), R=900, 0..90 deg (x in 0..900, y in 1000..1900)
    msp.add_blockref("DOOR_900", (0, 1000), dxfattribs={"layer": "门窗"})
    # Stool cleanly outside door swing (x=1300) -> NO false positive
    msp.add_blockref("STOOL", (1300, 1400), dxfattribs={"layer": "家具"})
    # Stool blocking the door swing (x=500, y=1450) -> DXF011!
    msp.add_blockref("STOOL", (500, 1450), dxfattribs={"layer": "家具"})

    rep = diagnose_document(doc)
    dxf011 = [i for i in rep.issues if i.rule == "DXF011"]
    assert len(dxf011) == 1
    assert dxf011[0].details["furniture"] == "STOOL"


def test_text_colliding_with_insert_furniture_block_is_detected_and_nudged():
    doc = ezdxf.new("R2010")
    doc.layers.add("墙体")
    doc.layers.add("家具")
    doc.layers.add("文字")
    tbl = doc.blocks.new("OVAL_TABLE")
    tbl.add_ellipse((0, 0), major_axis=(700, 0), ratio=0.6)

    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (5000, 0), (5000, 4000), (0, 4000)], close=True, dxfattribs={"layer": "墙体"})
    msp.add_blockref("OVAL_TABLE", (2500, 2000), dxfattribs={"layer": "家具"})
    # Label colliding right across the ellipse rim of the oval table block
    msp.add_text("餐厅", height=220, dxfattribs={"layer": "文字"}).set_placement(
        (2500, 2400), align=TextEntityAlignment.MIDDLE_CENTER
    )

    rep = fix_document(doc, config=CheckConfig(strict=True))
    assert any(i.rule == "DXF006" for i in rep.before.issues)
    assert rep.after.passed is True
    assert rep.after.score == 100


def test_interior_demo_end_to_end(tmp_path: Path):
    doc = build_interior_demo()
    broken = tmp_path / "interior_broken.dxf"
    fixed = tmp_path / "interior_fixed.dxf"
    img = tmp_path / "interior_compare.png"
    doc.saveas(str(broken))

    rep = fix_document(doc, input_path=str(broken), output_path=str(fixed), config=CheckConfig(strict=True))
    doc.saveas(str(fixed))
    rules_before = {i.rule for i in rep.before.issues}
    assert {"DXF002", "DXF010", "DXF011"} <= rules_before
    # Duplicate chair block removed; wall-clipping & door-clash intentionally remain as non-destructive warnings
    assert not any(i.rule == "DXF002" for i in rep.after.issues)
    assert {i.rule for i in rep.after.issues} == {"DXF010", "DXF011"}

    out = render_comparison(broken, fixed, rep, img, dpi=120)
    assert out.exists() and out.stat().st_size > 5000
