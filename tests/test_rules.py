"""Comprehensive unit tests for all 9 DXF diagnostic rules (positive + false-positive guards)."""

from __future__ import annotations

import ezdxf
import pytest
from ezdxf.enums import TextEntityAlignment

from dxf_doctor.checker import diagnose_document
from dxf_doctor.models import CheckConfig, Severity


def _new_doc():
    doc = ezdxf.new("R2010")
    doc.layers.add("WALLS", color=7)
    doc.layers.add("TEXT", color=2)
    doc.layers.add("DOOR", color=3)
    return doc


def test_clean_closed_room_has_zero_issues():
    doc = _new_doc()
    msp = doc.modelspace()
    # Closed 5000x4000 room with clean interior text and a 900 mm doorway + swing arc
    msp.add_line((0, 0), (2000, 0), dxfattribs={"layer": "WALLS"})
    msp.add_line((2900, 0), (5000, 0), dxfattribs={"layer": "WALLS"})
    msp.add_line((5000, 0), (5000, 4000), dxfattribs={"layer": "WALLS"})
    msp.add_line((5000, 4000), (0, 4000), dxfattribs={"layer": "WALLS"})
    msp.add_line((0, 4000), (0, 0), dxfattribs={"layer": "WALLS"})
    msp.add_line((2000, 0), (2000, 900), dxfattribs={"layer": "DOOR"})
    msp.add_arc((2000, 0), radius=900, start_angle=0, end_angle=90, dxfattribs={"layer": "DOOR"})
    msp.add_text("OFFICE", height=220, dxfattribs={"layer": "TEXT"}).set_placement(
        (2500, 2200), align=TextEntityAlignment.MIDDLE_CENTER
    )

    rep = diagnose_document(doc, config=CheckConfig(strict=True))
    assert rep.passed is True
    assert rep.score == 100
    assert rep.issues == []


def test_dxf001_zero_length_and_degenerate_entities():
    doc = _new_doc()
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (100, 0), (100, 100), (0, 100)], close=True, dxfattribs={"layer": "WALLS"})
    msp.add_line((50, 50), (50, 50), dxfattribs={"layer": "WALLS"})
    msp.add_circle((20, 20), radius=0.0, dxfattribs={"layer": "WALLS"})
    msp.add_lwpolyline([(10, 10), (10, 10)], close=False, dxfattribs={"layer": "WALLS"})

    rep = diagnose_document(doc)
    codes = [i.rule for i in rep.issues]
    assert codes.count("DXF001") == 3
    assert rep.passed is False


def test_dxf002_same_and_cross_layer_duplicates():
    doc = _new_doc()
    msp = doc.modelspace()
    msp.add_line((0, 0), (1000, 0), dxfattribs={"layer": "WALLS"})
    # Reversed same-layer duplicate -> ERROR, autofixable
    msp.add_line((1000, 0), (0, 0), dxfattribs={"layer": "WALLS"})
    # Cross-layer duplicate -> WARNING, not autofixable
    msp.add_line((0, 0), (1000, 0), dxfattribs={"layer": "DOOR"})
    # Duplicate circle
    msp.add_circle((500, 500), radius=50, dxfattribs={"layer": "WALLS"})
    msp.add_circle((500, 500), radius=50, dxfattribs={"layer": "WALLS"})

    rep = diagnose_document(doc)
    dxf002 = [i for i in rep.issues if i.rule == "DXF002"]
    assert len(dxf002) == 3
    same_layer = [i for i in dxf002 if i.details["same_layer"]]
    cross_layer = [i for i in dxf002 if not i.details["same_layer"]]
    assert len(same_layer) == 2
    assert all(i.severity == Severity.ERROR and i.autofixable for i in same_layer)
    assert len(cross_layer) == 1
    assert cross_layer[0].severity == Severity.WARNING and not cross_layer[0].autofixable


def test_dxf003_collinear_overlap_ignores_touching_end_to_end():
    doc = _new_doc()
    msp = doc.modelspace()
    # End-to-end touching segments (Room A + Room B shared alignment) -> VALID, no overlap
    msp.add_line((0, 2000), (3000, 2000), dxfattribs={"layer": "WALLS"})
    msp.add_line((3000, 2000), (6000, 2000), dxfattribs={"layer": "WALLS"})
    # Truly overlapping collinear segments on bottom wall -> FLAGGED
    msp.add_line((0, 0), (6000, 0), dxfattribs={"layer": "WALLS"})
    msp.add_line((1000, 0), (4000, 0), dxfattribs={"layer": "WALLS"})

    rep = diagnose_document(doc)
    dxf003 = [i for i in rep.issues if i.rule == "DXF003"]
    assert len(dxf003) == 1
    assert dxf003[0].details["overlap_length"] == pytest.approx(3000.0, abs=1.0)


@pytest.mark.parametrize("scale", [0.001, 1.0, 1000.0])
def test_dxf004_scale_adaptive_corner_gap(scale: float):
    """Corner gap of 0.15% of drawing size is caught automatically at meters, mm, or km scale."""
    doc = _new_doc()
    msp = doc.modelspace()
    w, h = 10.0 * scale, 6.0 * scale
    gap = 0.015 * scale  # 0.15% of width -> well inside adaptive gap_tol (~0.3% of diag)
    msp.add_line((0, 0), (w, 0), dxfattribs={"layer": "WALLS"})
    msp.add_line((w, 0), (w, h - gap), dxfattribs={"layer": "WALLS"})
    msp.add_line((0, h), (w - gap, h), dxfattribs={"layer": "WALLS"})
    msp.add_line((0, h), (0, 0), dxfattribs={"layer": "WALLS"})

    rep = diagnose_document(doc)
    dxf004 = [i for i in rep.issues if i.rule == "DXF004"]
    assert len(dxf004) == 1
    assert dxf004[0].details["kind"] == "corner_micro_gap"


def test_dxf004_t_junction_undershoot_does_not_flag_parallel_double_wall():
    doc = _new_doc()
    msp = doc.modelspace()
    # Parallel double-line walls spaced 150 mm apart (should NOT trigger undershoot)
    msp.add_line((0, 0), (5000, 0), dxfattribs={"layer": "WALLS"})
    msp.add_line((0, 150), (5000, 150), dxfattribs={"layer": "WALLS"})
    msp.add_line((0, 0), (0, 4000), dxfattribs={"layer": "WALLS"})
    msp.add_line((5000, 0), (5000, 4000), dxfattribs={"layer": "WALLS"})
    msp.add_line((0, 4000), (5000, 4000), dxfattribs={"layer": "WALLS"})
    # Partition wall stopping 12 mm short of top wall -> FLAGGED
    msp.add_line((2500, 150), (2500, 3988), dxfattribs={"layer": "WALLS"})

    rep = diagnose_document(doc)
    dxf004 = [i for i in rep.issues if i.rule == "DXF004"]
    assert len(dxf004) == 1
    assert dxf004[0].details["kind"] == "t_junction_undershoot"


def test_dxf005_overshoot_and_isolated_spur():
    doc = _new_doc()
    msp = doc.modelspace()
    msp.add_line((0, 0), (4000, 0), dxfattribs={"layer": "WALLS"})
    msp.add_line((4000, 0), (4000, 3000), dxfattribs={"layer": "WALLS"})
    msp.add_line((0, 3000), (4000, 3000), dxfattribs={"layer": "WALLS"})
    # Left wall overshoots 25 units past y=3000
    msp.add_line((0, 0), (0, 3025), dxfattribs={"layer": "WALLS"})
    # Isolated tiny stray spur inside room
    msp.add_line((1500, 1500), (1515, 1505), dxfattribs={"layer": "WALLS"})

    rep = diagnose_document(doc)
    dxf005 = [i for i in rep.issues if i.rule == "DXF005"]
    kinds = {i.details["kind"] for i in dxf005}
    assert kinds == {"corner_overshoot", "isolated_micro_spur"}


def test_dxf006_and_dxf007_text_collisions_and_grid_bubble_no_false_positive():
    doc = _new_doc()
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (4000, 0), (4000, 3000), (0, 3000)], close=True, dxfattribs={"layer": "WALLS"})
    # Grid bubble circle cleanly enclosing text "A1" -> must NOT trigger DXF006!
    msp.add_circle((500, 2500), radius=300, dxfattribs={"layer": "WALLS"})
    msp.add_text("A1", height=160, dxfattribs={"layer": "TEXT"}).set_placement(
        (500, 2500), align=TextEntityAlignment.MIDDLE_CENTER
    )
    # Text crossing background GRID / CENTER / HATCH reference lines -> must NOT trigger DXF006!
    doc.layers.add("A-GRID", color=9)
    msp.add_line((2000, 0), (2000, 3000), dxfattribs={"layer": "A-GRID"})
    msp.add_text("ATRIUM", height=180, dxfattribs={"layer": "TEXT"}).set_placement(
        (2000, 2200), align=TextEntityAlignment.MIDDLE_CENTER
    )
    # Colliding label straddling right wall
    msp.add_text("HALLWAY", height=200, dxfattribs={"layer": "TEXT"}).set_placement(
        (3850, 1500), align=TextEntityAlignment.MIDDLE_CENTER
    )
    # Two overlapping labels
    msp.add_text("ROOM 1", height=200, dxfattribs={"layer": "TEXT"}).set_placement(
        (2000, 1200), align=TextEntityAlignment.MIDDLE_CENTER
    )
    msp.add_text("12.0 m2", height=180, dxfattribs={"layer": "TEXT"}).set_placement(
        (2050, 1170), align=TextEntityAlignment.MIDDLE_CENTER
    )

    rep = diagnose_document(doc)
    dxf006 = [i for i in rep.issues if i.rule == "DXF006"]
    dxf007 = [i for i in rep.issues if i.rule == "DXF007"]
    assert len(dxf006) == 1
    assert dxf006[0].details["text"] == "HALLWAY"
    assert len(dxf007) == 1


def test_dxf008_spatial_outlier_and_dxf009_single_layer_dump():
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    # 12 entities all dumped on layer "0" (10 lines + 2 texts) + 1 far spatial outlier
    for i in range(10):
        y = i * 100.0
        msp.add_line((0, y), (1000, y), dxfattribs={"layer": "0"})
    msp.add_text("TITLE", height=40, dxfattribs={"layer": "0"}).set_placement((500, 1150))
    msp.add_text("SUB", height=40, dxfattribs={"layer": "0"}).set_placement((500, -150))
    # Stray far outlier
    msp.add_line((90000, 90000), (90100, 90000), dxfattribs={"layer": "0"})

    rep = diagnose_document(doc)
    rules = {i.rule for i in rep.issues}
    assert "DXF008" in rules
    assert "DXF009" in rules
