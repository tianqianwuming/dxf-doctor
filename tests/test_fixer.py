"""Unit and idempotency tests for the deterministic DXF autofixer."""

from __future__ import annotations

import ezdxf
import pytest

from dxf_doctor.demo import build_bracket_demo, build_floorplan_demo
from dxf_doctor.fixer import fix_document
from dxf_doctor.models import CheckConfig


def test_floorplan_demo_autofixes_to_perfect_score_and_is_idempotent():
    doc = build_floorplan_demo()
    cfg = CheckConfig(strict=True)

    rep1 = fix_document(doc, config=cfg)
    assert rep1.before.passed is False
    assert len(rep1.before.issues) == 8
    assert rep1.after.passed is True
    assert rep1.after.score == 100
    assert len(rep1.after.issues) == 0
    assert len(rep1.actions) == 8

    # Idempotency check: re-running autofix on already-fixed drawing makes 0 changes
    rep2 = fix_document(doc, config=cfg)
    assert rep2.before.score == 100
    assert rep2.after.score == 100
    assert rep2.actions == []


def test_bracket_demo_autofixes_to_perfect_score_and_is_idempotent():
    doc = build_bracket_demo()
    cfg = CheckConfig(strict=True)

    rep1 = fix_document(doc, config=cfg)
    assert rep1.before.passed is False
    assert len(rep1.before.issues) == 6
    assert rep1.after.passed is True
    assert rep1.after.score == 100
    assert len(rep1.after.issues) == 0
    assert len(rep1.actions) == 6

    rep2 = fix_document(doc, config=cfg)
    assert rep2.actions == []
    assert rep2.after.score == 100


def test_orthogonal_corner_snap_restores_exact_90_degree_vertex():
    doc = ezdxf.new("R2010")
    doc.layers.add("WALLS")
    msp = doc.modelspace()
    msp.add_line((0, 0), (1000, 0), dxfattribs={"layer": "WALLS"})
    msp.add_line((1000, 0), (1000, 996), dxfattribs={"layer": "WALLS"})  # 4 units short
    msp.add_line((0, 1000), (995, 1000), dxfattribs={"layer": "WALLS"})  # 5 units short
    msp.add_line((0, 1000), (0, 0), dxfattribs={"layer": "WALLS"})

    rep = fix_document(doc, config=CheckConfig(strict=True))
    assert rep.after.passed is True
    assert rep.after.score == 100
    # Verify exact intersection corner (1000, 1000) was restored, not slanted midpoint
    endpoints = []
    for ent in doc.modelspace().query("LINE"):
        endpoints.append((round(ent.dxf.start.x, 3), round(ent.dxf.start.y, 3)))
        endpoints.append((round(ent.dxf.end.x, 3), round(ent.dxf.end.y, 3)))
    assert endpoints.count((1000.0, 1000.0)) == 2


def test_collinear_chain_merges_three_overlapping_segments():
    doc = ezdxf.new("R2010")
    doc.layers.add("WALLS")
    msp = doc.modelspace()
    msp.add_line((0, 0), (400, 0), dxfattribs={"layer": "WALLS"})
    msp.add_line((200, 0), (700, 0), dxfattribs={"layer": "WALLS"})
    msp.add_line((600, 0), (1000, 0), dxfattribs={"layer": "WALLS"})

    rep = fix_document(doc, config=CheckConfig(strict=True))
    assert rep.after.passed is True
    lines = list(doc.modelspace().query("LINE"))
    assert len(lines) == 1
    xs = sorted([lines[0].dxf.start.x, lines[0].dxf.end.x])
    assert xs == pytest.approx([0.0, 1000.0], abs=1e-3)
