"""Tests for v0.4 pro features: DIMENSION clashes, DXF012 Z-flatten, DXF013 XREF/proxy, Paper Space layouts."""

from __future__ import annotations

import ezdxf
import pytest

from dxf_doctor.checker import diagnose_document
from dxf_doctor.dwg import is_dwg_path
from dxf_doctor.fixer import fix_document
from dxf_doctor.models import CheckConfig
from dxf_doctor.sheets import diagnose_sheets_document


def test_dimension_clean_vs_colliding_wall_and_overlapping_dims():
    doc = ezdxf.new("R2010")
    doc.layers.add("WALLS")
    doc.layers.add("DIM")
    msp = doc.modelspace()

    # Room 4000 x 3000
    msp.add_line((0, 0), (4000, 0), dxfattribs={"layer": "WALLS"})
    msp.add_line((4000, 0), (4000, 3000), dxfattribs={"layer": "WALLS"})
    msp.add_line((4000, 3000), (0, 3000), dxfattribs={"layer": "WALLS"})
    msp.add_line((0, 3000), (0, 0), dxfattribs={"layer": "WALLS"})

    # 1. Clean dimension sitting well above top wall -> must NOT trigger DXF006!
    d_clean = msp.add_linear_dim(
        base=(2000, 3600),
        p1=(0, 3000),
        p2=(4000, 3000),
        override={"dimtxt": 180, "dimasz": 80},
        dxfattribs={"layer": "DIM"},
    )
    d_clean.render()

    rep_clean = diagnose_document(doc, config=CheckConfig(strict=True))
    assert rep_clean.passed is True
    assert rep_clean.issues == []

    # 2. Bad dimension whose number sits right on top of the bottom wall y=0 -> DXF006!
    d_wall = msp.add_linear_dim(
        base=(2000, -40),
        p1=(0, 0),
        p2=(4000, 0),
        override={"dimtxt": 200, "dimasz": 80},
        dxfattribs={"layer": "DIM"},
    )
    d_wall.render()

    # 3. Second dimension overlapping the clean top dimension text -> DXF007!
    d_overlap = msp.add_linear_dim(
        base=(2050, 3620),
        p1=(100, 3000),
        p2=(3900, 3000),
        override={"dimtxt": 180, "dimasz": 80},
        dxfattribs={"layer": "DIM"},
    )
    d_overlap.render()

    rep_bad = diagnose_document(doc)
    dxf006 = [i for i in rep_bad.issues if i.rule == "DXF006"]
    dxf007 = [i for i in rep_bad.issues if i.rule == "DXF007"]
    assert len(dxf006) == 1
    assert dxf006[0].details["is_dimension"] is True
    assert dxf006[0].autofixable is False
    assert len(dxf007) == 1
    assert dxf007[0].autofixable is False


def test_dxf012_non_coplanar_z_detects_and_flattens_25d_dirty_drawing():
    doc = ezdxf.new("R2010")
    doc.layers.add("WALLS")
    msp = doc.modelspace()
    msp.add_line((0, 0, 0), (4000, 0, 0), dxfattribs={"layer": "WALLS"})
    msp.add_line((4000, 0, 150.0), (4000, 3000, 150.0), dxfattribs={"layer": "WALLS"})
    msp.add_line((4000, 3000, 0.004), (0, 3000, 0.004), dxfattribs={"layer": "WALLS"})
    msp.add_line((0, 3000, 0), (0, 0, 0), dxfattribs={"layer": "WALLS"})
    pl = msp.add_lwpolyline([(500, 500), (1500, 500), (1500, 1500), (500, 1500)], close=True, dxfattribs={"layer": "WALLS"})
    pl.dxf.elevation = 25.5

    rep = fix_document(doc, config=CheckConfig(strict=True))
    dxf012 = [i for i in rep.before.issues if i.rule == "DXF012"]
    assert len(dxf012) == 3
    assert rep.after.passed is True
    assert rep.after.score == 100
    # Confirm all Z elevations flattened to 0.0
    for ent in msp.query("LINE"):
        assert ent.dxf.start.z == pytest.approx(0.0)
        assert ent.dxf.end.z == pytest.approx(0.0)
    assert pl.dxf.elevation == pytest.approx(0.0)


def test_dxf012_skips_genuine_3d_models():
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    # True 3D wireframe box with vertical Z columns -> must NOT trigger DXF012!
    msp.add_line((0, 0, 0), (1000, 0, 0))
    msp.add_line((0, 0, 0), (0, 0, 3000))  # pure vertical 3D column
    msp.add_line((0, 0, 3000), (1000, 0, 3000))

    rep = diagnose_document(doc)
    assert not any(i.rule == "DXF012" for i in rep.issues)


def test_dxf013_unbound_xref_detection():
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (4000, 0), (4000, 3000), (0, 3000)], close=True)
    # Create an XREF block definition (DXF flag bit 4 = XREF)
    xblk = doc.blocks.new("ARCH_BASE_XREF")
    xblk.block.dxf.flags = 4
    xblk.block.dxf.xref_path = "arch_base.dwg"
    msp.add_blockref("ARCH_BASE_XREF", (0, 0))

    rep = diagnose_document(doc)
    dxf013 = [i for i in rep.issues if i.rule == "DXF013"]
    assert len(dxf013) == 1
    assert dxf013[0].details["kind"] == "unbound_xref"
    assert dxf013[0].details["block_name"] == "ARCH_BASE_XREF"


def test_paperspace_layout_sheets_are_detected_and_audited():
    doc = ezdxf.new("R2010")
    doc.layers.add("WALLS")
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (5000, 0), (5000, 4000), (0, 4000)], close=True, dxfattribs={"layer": "WALLS"})

    # Populate a Paper Space layout with drafted titleblock & a duplicate line error
    psp = doc.layouts.new("A-101 Plan")
    psp.add_lwpolyline([(0, 0), (420, 0), (420, 297), (0, 297)], close=True, dxfattribs={"layer": "WALLS"})
    psp.add_line((10, 10), (410, 10), dxfattribs={"layer": "WALLS"})
    psp.add_line((410, 10), (10, 10), dxfattribs={"layer": "WALLS"})  # duplicate!
    psp.add_line((10, 10), (10, 287), dxfattribs={"layer": "WALLS"})
    psp.add_line((410, 10), (410, 287), dxfattribs={"layer": "WALLS"})

    rep = diagnose_sheets_document(doc, config=CheckConfig(strict=True))
    assert rep.sheet_count == 2  # Model + Layout "A-101 Plan"
    layout_sheets = [s for s in rep.sheets if s.detection_mode == "layout"]
    assert len(layout_sheets) == 1
    assert layout_sheets[0].title == "[Layout] A-101 Plan"
    assert any(i.rule == "DXF002" for i in layout_sheets[0].issues)
    assert is_dwg_path("sample.DWG") is True
    assert is_dwg_path("sample.dxf") is False
