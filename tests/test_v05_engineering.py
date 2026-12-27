"""Unit tests for v0.5.0 engineering drafting rules (DXF014-DXF017) and wild-drawing fixes."""

from __future__ import annotations

import warnings
from pathlib import Path

import ezdxf
from ezdxf.enums import TextEntityAlignment

from dxf_doctor.checker import diagnose_document
from dxf_doctor.fixer import fix_document
from dxf_doctor.geometry import extract_text_geometry
from dxf_doctor.models import CheckConfig, Severity
from dxf_doctor.renderer import render_diagnostics


def test_mtext_formatting_codes_stripped_and_no_inflated_collision():
    doc = ezdxf.new("R2010")
    doc.layers.add("WALLS")
    doc.layers.add("TEXT")
    msp = doc.modelspace()
    # Closed room 4000 x 3000; place formatted MTEXT with long control codes right near center
    msp.add_lwpolyline([(0, 0), (4000, 0), (4000, 3000), (0, 3000)], close=True, dxfattribs={"layer": "WALLS"})
    mt = msp.add_mtext(
        r"{\fArchquik.shx|c0;\A1;\H0.750000x;6'-10\P%%c50 %%p0.1 %%d90}",
        dxfattribs={"layer": "TEXT", "char_height": 180, "attachment_point": 5},
    )
    mt.set_location((2000, 1500))

    tg = extract_text_geometry(mt, doc=doc)
    assert tg is not None
    assert "\\A1;" not in tg.content
    assert "Archquik" not in tg.content
    assert "Ø50 ±0.1 °90" in tg.content

    # Must NOT balloon width into colliding with the walls 2000 units away!
    rep = diagnose_document(doc, config=CheckConfig(strict=True))
    assert rep.passed is True
    assert rep.issues == []


def test_hidden_and_frozen_layers_are_skipped_by_default():
    doc = ezdxf.new("R2010")
    doc.layers.add("WALLS")
    ly_off = doc.layers.add("OLD_REF_OFF")
    ly_off.off()
    ly_frz = doc.layers.add("OLD_REF_FROZEN")
    ly_frz.freeze()

    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (4000, 0), (4000, 3000), (0, 3000)], close=True, dxfattribs={"layer": "WALLS"})
    # Put zero-length and duplicate garbage on hidden/frozen layers -> must be ignored by default
    msp.add_line((500, 500), (500, 500), dxfattribs={"layer": "OLD_REF_OFF"})
    msp.add_line((0, 0), (4000, 0), dxfattribs={"layer": "OLD_REF_FROZEN"})
    msp.add_line((0, 0), (4000, 0), dxfattribs={"layer": "OLD_REF_FROZEN"})

    rep_default = diagnose_document(doc, config=CheckConfig(strict=True))
    assert rep_default.passed is True
    assert rep_default.issues == []

    # Opt-in include_hidden_layers=True still audits them
    rep_all = diagnose_document(doc, config=CheckConfig(include_hidden_layers=True))
    assert any(i.rule == "DXF001" for i in rep_all.issues)
    assert any(i.rule == "DXF002" for i in rep_all.issues)


def test_centerline_and_dashed_linetypes_not_trimmed_by_dxf005():
    doc = ezdxf.new("R2010")
    doc.linetypes.add("CENTER", pattern=[1.25, 0.75, -0.25, 0.25, -0.25])
    doc.linetypes.add("DASHED", pattern=[0.75, 0.5, -0.25])
    doc.layers.add("PART")
    doc.layers.add("CL_CUSTOM", linetype="CENTER")
    msp = doc.modelspace()

    # 100x60 mechanical plate on PART layer
    msp.add_line((0, 0), (100, 0), dxfattribs={"layer": "PART"})
    msp.add_line((100, 0), (100, 60), dxfattribs={"layer": "PART"})
    msp.add_line((100, 60), (0, 60), dxfattribs={"layer": "PART"})
    msp.add_line((0, 60), (0, 0), dxfattribs={"layer": "PART"})
    # Centerline on layer PART with explicit CENTER linetype extending 4 mm past both edges -> VALID!
    msp.add_line((-4, 30), (104, 30), dxfattribs={"layer": "PART", "linetype": "CENTER"})
    # Dashed projection line on PART layer with slight stub -> VALID!
    msp.add_line((50, -3), (50, 63), dxfattribs={"layer": "PART", "linetype": "DASHED"})

    rep = diagnose_document(doc, config=CheckConfig(strict=True))
    assert rep.passed is True
    assert rep.issues == []


def test_parallel_stair_treads_do_not_trigger_dxf004_corner_gap():
    doc = ezdxf.new("R2010")
    doc.layers.add("ARCH_STRUCT")
    msp = doc.modelspace()
    # Outer building 10000 x 8000 (gap_tol ~ 64 mm) + parallel treads spaced 30 mm apart
    msp.add_lwpolyline([(0, 0), (10000, 0), (10000, 8000), (0, 8000)], close=True, dxfattribs={"layer": "ARCH_STRUCT"})
    for k in range(6):
        y = 1000.0 + k * 30.0
        msp.add_line((2000, y), (3500, y), dxfattribs={"layer": "ARCH_STRUCT"})

    rep = diagnose_document(doc, config=CheckConfig(strict=True))
    assert not any(i.rule == "DXF004" for i in rep.issues)


def test_open_u_channel_panel_caps_do_not_trigger_dxf004_open_polyline():
    doc = ezdxf.new("R2010")
    doc.layers.add("PANELS")
    msp = doc.modelspace()
    # Large building outline (diag ~ 10000 -> gap_tol ~ 50)
    msp.add_lwpolyline([(0, 0), (8000, 0), (8000, 6000), (0, 6000)], close=True, dxfattribs={"layer": "PANELS"})
    # Small 2x3 U-shaped panel end cap connected to panel side lines -> must NOT trigger DXF004!
    msp.add_lwpolyline([(1002, 1000), (1000, 1000), (1000, 1003), (1002, 1003)], close=False, dxfattribs={"layer": "PANELS"})
    msp.add_line((1002, 1000), (1060, 1000), dxfattribs={"layer": "PANELS"})
    msp.add_line((1002, 1003), (1060, 1003), dxfattribs={"layer": "PANELS"})
    # Standalone 48x3 open U-channel (missing 4th side is perpendicular to both long edges) -> must NOT trigger!
    msp.add_lwpolyline([(2000, 2000), (2048, 2000), (2048, 2003), (2000, 2003)], close=False, dxfattribs={"layer": "PANELS"})

    rep = diagnose_document(doc, config=CheckConfig(strict=True))
    assert not any(i.rule == "DXF004" for i in rep.issues)


def test_dxf002_duplicate_lwpolyline_detected_and_autofixed():
    doc = ezdxf.new("R2010")
    doc.layers.add("WALLS")
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (3000, 0), (3000, 2000), (0, 2000)], close=True, dxfattribs={"layer": "WALLS"})
    # Duplicate closed polyline starting from a different vertex and reversed winding!
    msp.add_lwpolyline([(3000, 2000), (3000, 0), (0, 0), (0, 2000)], close=True, dxfattribs={"layer": "WALLS"})

    rep = fix_document(doc, config=CheckConfig(strict=True))
    assert any(i.rule == "DXF002" and i.details["dxftype"] == "LWPOLYLINE" for i in rep.before.issues)
    assert rep.after.passed is True
    assert len(list(msp.query("LWPOLYLINE"))) == 1


def test_dxf006_respects_mtext_bg_mask_and_titleblock_frame_cells():
    doc = ezdxf.new("R2010")
    doc.layers.add("WALLS")
    doc.layers.add("TITLE")
    msp = doc.modelspace()
    msp.add_line((0, 0), (4000, 0), dxfattribs={"layer": "WALLS"})
    # MTEXT sitting right across wall with intentional background mask (bg_fill=1) -> 0 FP!
    mt = msp.add_mtext("MASKED", dxfattribs={"layer": "WALLS", "char_height": 200, "attachment_point": 5, "bg_fill": 1})
    mt.set_location((2000, 0))
    # Tight titleblock cell on TITLE layer with TITLE text -> 0 FP!
    msp.add_lwpolyline([(0, -600), (4000, -600), (4000, -200), (0, -200)], close=True, dxfattribs={"layer": "TITLE"})
    msp.add_text("DRAWING NO. A-101 REV 02", height=250, dxfattribs={"layer": "TITLE"}).set_placement(
        (2000, -400), align=TextEntityAlignment.MIDDLE_CENTER
    )

    rep = diagnose_document(doc)
    assert not any(i.rule == "DXF006" for i in rep.issues)


def test_dxf014_hardcoded_fake_dimension_override():
    doc = ezdxf.new("R2010")
    doc.layers.add("WALLS")
    doc.layers.add("DIM")
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (4000, 0), (4000, 3000), (0, 3000)], close=True, dxfattribs={"layer": "WALLS"})

    # 1. Valid prefix/suffix using <> -> must NOT trigger DXF014
    d_ok = msp.add_linear_dim(
        base=(2000, 3600), p1=(0, 3000), p2=(4000, 3000), text="<> mm TYP", dxfattribs={"layer": "DIM"}
    )
    d_ok.render()

    # 2. Valid non-numeric text override "EQ" -> must NOT trigger DXF014
    d_eq = msp.add_linear_dim(
        base=(-600, 1500), p1=(0, 0), p2=(0, 3000), angle=90, text="EQ", dxfattribs={"layer": "DIM"}
    )
    d_eq.render()

    # 3. Valid scaled dim using dimlfac=2.0 where actual=4000 and override=8000 -> must NOT trigger
    d_scaled = msp.add_linear_dim(
        base=(2000, 4200),
        p1=(0, 3000),
        p2=(4000, 3000),
        text="8000",
        override={"dimlfac": 2.0},
        dxfattribs={"layer": "DIM"},
    )
    d_scaled.render()

    # 4. FAKE dimension: true geometry is 4000, drafter typed hardcoded "4500" -> ERROR!
    d_fake = msp.add_linear_dim(
        base=(2000, -600), p1=(0, 0), p2=(4000, 0), text="4500", dxfattribs={"layer": "DIM"}
    )
    d_fake.render()

    rep = diagnose_document(doc)
    dxf014 = [i for i in rep.issues if i.rule == "DXF014"]
    assert len(dxf014) == 1
    assert dxf014[0].severity == Severity.ERROR
    assert dxf014[0].details["override_value"] == 4500.0
    assert dxf014[0].details["actual_measurement"] == 4000.0


def test_dxf015_defpoints_non_plot_and_printable_xline():
    doc = ezdxf.new("R2010")
    doc.layers.add("WALLS")
    ly_noplot_wall = doc.layers.add("A-BEAM")
    ly_noplot_wall.dxf.plot = 0
    ly_temp = doc.layers.add("TEMP")
    ly_temp.dxf.plot = 0
    msp = doc.modelspace()

    # Legitimate POINT on Defpoints and TEMP guidelines -> 0 FP!
    msp.add_point((0, 0), dxfattribs={"layer": "Defpoints"})
    msp.add_line((0, 0), (1000, 0), dxfattribs={"layer": "TEMP"})
    # Bad 1: drafted LINE on Defpoints
    msp.add_line((0, 500), (2000, 500), dxfattribs={"layer": "Defpoints"})
    # Bad 2: drafted structural LINE on accidentally non-plot A-BEAM layer
    msp.add_line((0, 1000), (2000, 1000), dxfattribs={"layer": "A-BEAM"})
    # Bad 3: infinite XLINE left on printable WALLS layer
    msp.add_xline((0, 0), (1, 0), dxfattribs={"layer": "WALLS"})

    rep = diagnose_document(doc)
    dxf015 = [i for i in rep.issues if i.rule == "DXF015"]
    kinds = {i.details["kind"] for i in dxf015}
    assert kinds == {"defpoints_geometry", "non_plot_layer_geometry", "printable_construction_line"}


def test_dxf016_self_intersecting_polyline():
    doc = ezdxf.new("R2010")
    doc.layers.add("WALLS")
    msp = doc.modelspace()
    # Clean concave L-shape -> 0 FP
    msp.add_lwpolyline(
        [(0, 0), (2000, 0), (2000, 1000), (1000, 1000), (1000, 2000), (0, 2000)],
        close=True,
        dxfattribs={"layer": "WALLS"},
    )
    # Bowtie self-intersecting closed polyline -> ERROR!
    msp.add_lwpolyline(
        [(3000, 0), (5000, 2000), (5000, 0), (3000, 2000)],
        close=True,
        dxfattribs={"layer": "WALLS"},
    )

    rep = diagnose_document(doc)
    dxf016 = [i for i in rep.issues if i.rule == "DXF016"]
    assert len(dxf016) == 1
    assert dxf016[0].severity == Severity.ERROR


def test_dxf017_paperspace_viewport_lock_and_scale():
    doc = ezdxf.new("R2010")
    doc.layers.add("WALLS")
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (5000, 0), (5000, 4000), (0, 4000)], close=True, dxfattribs={"layer": "WALLS"})

    psp = doc.layouts.new("Sheet-A1")
    # Viewport 1: locked at clean 1:100 scale -> 0 issues
    vp_ok = psp.add_viewport(
        center=(150, 150),
        size=(100, 80),
        view_center_point=(2500, 2000),
        view_height=8000.0,  # 8000 / 80 = 100.0 -> 1:100
        status=2,
    )
    vp_ok.dxf.id = 2
    vp_ok.dxf.flags = int(vp_ok.dxf.flags) | 0x4000

    # Viewport 2: unlocked AND bizarre scale 1:73.42 -> INFO (unlocked) + WARNING (non-standard scale)
    vp_bad = psp.add_viewport(
        center=(300, 150),
        size=(100, 100),
        view_center_point=(2500, 2000),
        view_height=7342.0,
        status=3,
    )
    vp_bad.dxf.id = 3
    vp_bad.dxf.flags = int(vp_bad.dxf.flags) & ~0x4000

    rep = diagnose_document(doc)
    dxf017 = [i for i in rep.issues if i.rule == "DXF017"]
    kinds = {i.details["kind"] for i in dxf017}
    assert kinds == {"unlocked_viewport", "non_standard_viewport_scale"}


def test_renderer_handles_dollar_xref_layers_without_glyph_warnings(tmp_path: Path):
    doc = ezdxf.new("R2010")
    doc.layers.add("xref-Site$0$A-WALL")
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (2000, 0), (2000, 1500), (0, 1500)], close=True, dxfattribs={"layer": "xref-Site$0$A-WALL"})
    dxf_path = tmp_path / "xref_layer.dxf"
    png_path = tmp_path / "xref_layer.png"
    doc.saveas(dxf_path)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        render_diagnostics(dxf_path, png_path)

    assert png_path.exists() and png_path.stat().st_size > 2000
    glyph_warns = [w for w in caught if "Glyph 10003" in str(w.message)]
    assert glyph_warns == []
