"""End-to-end real-world application scenario simulations across 6 CAD industries."""

from __future__ import annotations

import json
import re
from pathlib import Path

import ezdxf

from dxf_doctor.batch import batch_to_markdown, batch_to_sarif, diagnose_directory
from dxf_doctor.cad_markup import export_marked_cad
from dxf_doctor.checker import diagnose
from dxf_doctor.config import load_check_config
from dxf_doctor.fixer import fix_file
from dxf_doctor.html_viewer import export_html_report
from dxf_doctor.mcp_server import tool_check_dxf, tool_fix_dxf, tool_generate_demo_dxf
from dxf_doctor.models import CheckConfig
from dxf_doctor.sheets import diagnose_sheets
from dxf_doctor.structural_diff import compare_structural_files


def test_scenario_1_cnc_laser_cutting_gate_and_idempotent_autofix(tmp_path: Path) -> None:
    """Scenario 1: CNC steel plate (mm) with contour gap, double cut, dirty Z, hole clash, mirrored etch, skew."""
    dxf_path = tmp_path / "cnc_mounting_plate.dxf"
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4  # millimeters
    msp = doc.modelspace()
    for ly in ("OUTLINE", "HOLES", "ETCH"):
        doc.layers.add(ly)

    # Outer 220x140 plate with 0.45mm corner micro-gap (DXF004) + double laser cut pass (DXF002)
    msp.add_line((0, 0), (220, 0), dxfattribs={"layer": "OUTLINE"})
    msp.add_line((0, 0), (220, 0), dxfattribs={"layer": "OUTLINE"})  # duplicate laser pass!
    msp.add_line((220, 0), (220, 140), dxfattribs={"layer": "OUTLINE"})
    msp.add_line((220, 140), (0.45, 140), dxfattribs={"layer": "OUTLINE"})  # micro-gap!
    msp.add_line((0, 139.6), (0, 0), dxfattribs={"layer": "OUTLINE"})

    # Valid concentric M10 counterbore + bolt hole (MUST NOT trigger DXF021)
    msp.add_circle((40, 100), radius=5.5, dxfattribs={"layer": "HOLES"})
    msp.add_circle((40, 100), radius=9.5, dxfattribs={"layer": "HOLES"})

    # Two overlapping non-concentric drill holes (DXF021 error!)
    msp.add_circle((140, 90), radius=8.0, dxfattribs={"layer": "HOLES"})
    msp.add_circle((150, 90), radius=8.0, dxfattribs={"layer": "HOLES"})

    # Dirty 2.5D Z=2.5 hole (DXF012 autofixable!)
    msp.add_circle((40, 40, 2.5), radius=5.0, dxfattribs={"layer": "HOLES"})

    # Skewed datum edge by ~0.35 deg (DXF019 manual!)
    msp.add_line((80, 35), (170, 35.55), dxfattribs={"layer": "OUTLINE"})

    # Mirrored laser-etched part code (DXF020 manual!)
    t = msp.add_text("PART-8842", dxfattribs={"layer": "ETCH", "height": 5.0, "text_generation_flag": 2})
    t.set_placement((90, 62))
    doc.saveas(str(dxf_path))

    cfg = load_check_config(preset="cnc", lang="zh")
    rep = diagnose(dxf_path, config=cfg)
    rules_found = {i.rule for i in rep.issues}
    assert {"DXF002", "DXF004", "DXF012", "DXF019", "DXF020", "DXF021"}.issubset(rules_found)
    # Valid concentric counterbore at (40, 100) must NOT be flagged
    dxf021_locs = [i.location for i in rep.issues if i.rule == "DXF021"]
    assert all(abs(x - 40.0) > 20.0 for x, _ in dxf021_locs)

    # Autofix cleans mechanical geometry (duplicate, gap, Z=2.5) while keeping manual DFM issues flagged
    fixed_path = tmp_path / "cnc_mounting_plate_fixed.dxf"
    frep = fix_file(dxf_path, output_path=fixed_path, config=cfg)
    after_rules = {i.rule for i in frep.after.issues}
    assert "DXF002" not in after_rules
    assert "DXF004" not in after_rules
    assert "DXF012" not in after_rules
    assert {"DXF019", "DXF020", "DXF021"}.issubset(after_rules)

    # Idempotency: second fix pass performs 0 actions
    frep2 = fix_file(fixed_path, output_path=tmp_path / "cnc_pass2.dxf", config=cfg)
    assert len(frep2.actions) == 0


def test_scenario_2_renovation_structural_redline_with_mline_walls(tmp_path: Path) -> None:
    """Scenario 2: Apartment renovation comparing original MLINE shear walls vs illegal demolition + interior rules."""
    orig_p = tmp_path / "apartment_original.dxf"
    mod_p = tmp_path / "apartment_renovation.dxf"

    for is_mod, out_p in ((False, orig_p), (True, mod_p)):
        doc = ezdxf.new("R2010")
        doc.header["$INSUNITS"] = 4
        msp = doc.modelspace()
        for ly in ("承重墙", "烟道", "非承重隔墙", "家具", "门窗", "标注", "墙体"):
            doc.layers.add(ly)

        # Perimeter walls
        msp.add_lwpolyline([(0, 0), (11000, 0), (11000, 8500), (0, 8500)], close=True, dxfattribs={"layer": "承重墙"})

        # Interior load-bearing shear wall drawn with AutoCAD MLINE!
        if not is_mod:
            ml = msp.add_mline(dxfattribs={"layer": "承重墙"})
            ml.dxf.scale_factor = 240.0
            ml.extend([(5200, 0), (5200, 6200)])
        else:
            # Illegally cut a 2200mm opening through the MLINE load-bearing wall!
            ml1 = msp.add_mline(dxfattribs={"layer": "承重墙"})
            ml1.dxf.scale_factor = 240.0
            ml1.extend([(5200, 0), (5200, 1800)])
            ml2 = msp.add_mline(dxfattribs={"layer": "承重墙"})
            ml2.dxf.scale_factor = 240.0
            ml2.extend([(5200, 4000), (5200, 6200)])

        # Kitchen exhaust flue (illegally removed in renovation!)
        if not is_mod:
            msp.add_lwpolyline([(9600, 7200), (10500, 7200), (10500, 8100), (9600, 8100)], close=True, dxfattribs={"layer": "烟道"})

        # Non-load-bearing brick partition (legally removed -> MUST NOT trigger DXF018)
        if not is_mod:
            msp.add_line((0, 4200), (3800, 4200), dxfattribs={"layer": "非承重隔墙"})

        if is_mod:
            # Wardrobe strictly piercing bedroom wall (DXF010)
            msp.add_lwpolyline([(10600, 2000), (11300, 2000), (11300, 4200), (10600, 4200)], close=True, dxfattribs={"layer": "家具"})
            # Door swing colliding with vanity cabinet (DXF011)
            msp.add_arc(center=(2500, 1200), radius=900, start_angle=0, end_angle=90, dxfattribs={"layer": "门窗"})
            msp.add_lwpolyline([(2900, 1500), (3500, 1500), (3500, 2100), (2900, 2100)], close=True, dxfattribs={"layer": "家具"})
            # Hardcoded fake corridor dimension '1200' when real gap is 960 (DXF014)
            dim = msp.add_linear_dim(
                base=(1500, 7600),
                p1=(1000, 7200),
                p2=(1960, 7200),
                override={"dimtxt": 150},
                dxfattribs={"layer": "标注"},
            )
            dim.dimension.dxf.text = "1200"
            dim.render()

        doc.saveas(str(out_p))

    cfg = load_check_config(preset="interior", lang="zh")
    diff_rep = compare_structural_files(orig_p, mod_p, config=cfg)
    assert diff_rep.passed is False
    flagged_layers = {i.layer for i in diff_rep.issues if i.rule == "DXF018"}
    assert "承重墙" in flagged_layers
    assert "烟道" in flagged_layers
    assert "非承重隔墙" not in flagged_layers

    mod_rep = diagnose(mod_p, config=cfg)
    mod_rules = {i.rule for i in mod_rep.issues}
    assert {"DXF010", "DXF011", "DXF014"}.issubset(mod_rules)


def test_scenario_3_ai_agent_mcp_self_healing_loop(tmp_path: Path) -> None:
    """Scenario 3: Autonomous AI CAD loop via MCP tools (generate -> check -> fix + HTML -> verify idempotency)."""
    gen = tool_generate_demo_dxf(str(tmp_path), scenario="floorplan")
    src = gen["dxf_path"]

    chk = tool_check_dxf(src, strict=True, lang="zh")
    assert chk["passed"] is False
    assert chk["score"] < 50

    fixed = str(tmp_path / "agent_healed.dxf")
    html_studio = str(tmp_path / "agent_compare.html")
    fx = tool_fix_dxf(src, output_path=fixed, html_compare_path=html_studio, strict=True, lang="zh")
    assert fx["passed_after"] is True
    assert fx["score_after"] == 100
    assert Path(html_studio).is_file()

    # Verify second pass is 100% idempotent
    fx2 = tool_fix_dxf(fixed, output_path=str(tmp_path / "agent_healed_pass2.dxf"), strict=True, lang="zh")
    assert fx2["fixed_actions"] == 0
    assert fx2["score_after"] == 100


def test_scenario_4_meters_and_imperial_inches_scale_invariance(tmp_path: Path) -> None:
    """Scenario 4: Scale-invariance on Meters (12x8.5m) & Inches (6x4in) including markup circles & HTML precision."""
    # 4A. European architectural plan in METERS ($INSUNITS=6)
    m_path = tmp_path / "house_meters.dxf"
    mdoc = ezdxf.new("R2010")
    mdoc.header["$INSUNITS"] = 6  # meters
    mmsp = mdoc.modelspace()
    mdoc.layers.add("WALL")
    mmsp.add_line((0.0, 0.0), (12.0, 0.0), dxfattribs={"layer": "WALL"})
    mmsp.add_line((12.0, 0.0), (12.0, 8.5), dxfattribs={"layer": "WALL"})
    mmsp.add_line((12.0, 8.5), (0.015, 8.5), dxfattribs={"layer": "WALL"})  # 15mm gap in meters!
    mmsp.add_line((0.0, 8.485), (0.0, 0.0), dxfattribs={"layer": "WALL"})
    mmsp.add_line((0.0, 0.0), (12.0, 0.0), dxfattribs={"layer": "WALL"})  # duplicate
    mdoc.saveas(str(m_path))

    m_rep = diagnose(m_path, config=CheckConfig(strict=True))
    assert m_rep.scale is not None and m_rep.scale.unit_name == "meters"
    assert {"DXF002", "DXF004"}.issubset({i.rule for i in m_rep.issues})

    # Verify markup circle radius is proportional to meters (~0.16m), NOT a giant 2.5m monster!
    m_review = tmp_path / "house_meters_review.dxf"
    export_marked_cad(m_path, m_review, report=m_rep)
    rdoc = ezdxf.readfile(str(m_review))
    markup_radii = [e.dxf.radius for e in rdoc.modelspace() if e.dxftype() == "CIRCLE" and e.dxf.layer.startswith("_DXF_DOCTOR_")]
    assert markup_radii and all(0.02 <= r <= 0.45 for r in markup_radii)

    # Verify HTML uses 4 decimal places & OSNAP helper for meter precision
    m_html = export_html_report(m_path, tmp_path / "house_meters.html", report=m_rep)
    raw_h = m_html.read_text(encoding="utf-8")
    assert "findOsnapPoint" in raw_h and "btnExportCsv" in raw_h
    m_json = json.loads(re.search(r'<script id="dxf-data" type="application/json">(.*?)</script>', raw_h, re.DOTALL).group(1))
    assert m_json["decimals"] == 4
    assert m_json["unitName"] == "meters"

    # Autofix meters drawing to 100/100
    m_fix = fix_file(m_path, output_path=tmp_path / "house_meters_fixed.dxf", config=CheckConfig(strict=True))
    assert m_fix.after.passed is True and m_fix.after.score == 100

    # 4B. US mechanical plate in INCHES ($INSUNITS=1)
    in_path = tmp_path / "flange_inches.dxf"
    idoc = ezdxf.new("R2010")
    idoc.header["$INSUNITS"] = 1  # inches
    imsp = idoc.modelspace()
    idoc.layers.add("OUTLINE")
    idoc.layers.add("HOLES")
    imsp.add_lwpolyline([(0, 0), (6.0, 0), (6.0, 4.0), (0, 4.0), (0.012, 0.0)], close=False, dxfattribs={"layer": "OUTLINE"})
    imsp.add_circle((1.0, 1.0), radius=0.25, dxfattribs={"layer": "HOLES"})
    imsp.add_circle((1.0, 1.0), radius=0.25, dxfattribs={"layer": "HOLES"})
    idoc.saveas(str(in_path))

    in_rep = diagnose(in_path, config=CheckConfig(strict=True))
    assert in_rep.scale is not None and in_rep.scale.unit_name == "inches"
    assert {"DXF002", "DXF004"}.issubset({i.rule for i in in_rep.issues})
    in_fix = fix_file(in_path, output_path=tmp_path / "flange_inches_fixed.dxf", config=CheckConfig(strict=True))
    assert in_fix.after.passed is True and in_fix.after.score == 100


def test_scenario_5_submission_plot_hygiene_wipeout_and_hidden_layers(tmp_path: Path) -> None:
    """Scenario 5: Submission gate catching Defpoints beam, printable XLINE, bad viewport, while respecting WIPEOUT & frozen layers."""
    dxf_path = tmp_path / "submission_gate.dxf"
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    doc.layers.add("WALL")
    doc.layers.add("ANNO")
    if "Defpoints" not in doc.layers:
        doc.layers.add("Defpoints")
    frozen = doc.layers.add("TEMP_SKETCH")
    frozen.freeze()

    # Clean outer walls
    msp.add_lwpolyline([(0, 0), (10000, 0), (10000, 8000), (0, 8000)], close=True, dxfattribs={"layer": "WALL"})
    # Official structural line mistakenly placed on Defpoints (DXF015!)
    msp.add_line((2000, 2000), (8000, 2000), dxfattribs={"layer": "Defpoints"})
    # Infinite construction line left on printable WALL layer (DXF015!)
    msp.add_xline((5000, 4000), (1, 0), dxfattribs={"layer": "WALL"})

    # Text over a wall line BUT protected by a WIPEOUT mask -> MUST NOT trigger DXF006!
    msp.add_line((1000, 5000), (9000, 5000), dxfattribs={"layer": "WALL"})
    msp.add_wipeout([(3800, 4700), (6200, 4700), (6200, 5300), (3800, 5300)], dxfattribs={"layer": "ANNO"})
    msp.add_text("MASKED TAG", dxfattribs={"layer": "ANNO", "height": 220}).set_placement((4200, 4900))

    # Garbage duplicates on FROZEN layer -> MUST be skipped by default!
    msp.add_line((500, 500), (1500, 500), dxfattribs={"layer": "TEMP_SKETCH"})
    msp.add_line((500, 500), (1500, 500), dxfattribs={"layer": "TEMP_SKETCH"})

    # Paper Space layout with one unlocked non-standard 1:73.4 viewport (DXF017!)
    layout = doc.layouts.get("Layout1")
    layout.add_viewport(center=(200, 150), size=(300, 200), view_center_point=(5000, 4000), view_height=14680, status=2)
    doc.saveas(str(dxf_path))

    rep = diagnose(dxf_path, config=CheckConfig(lang="zh"))
    rules = {i.rule for i in rep.issues}
    assert "DXF015" in rules
    assert "DXF017" in rules
    assert "DXF002" not in rules  # frozen TEMP_SKETCH ignored
    assert "DXF006" not in rules  # WIPEOUT-protected text ignored


def test_scenario_6_enterprise_batch_ci_and_numeric_title_and_radius_formatting(tmp_path: Path) -> None:
    """Scenario 6: Multi-discipline directory batch CI + verify pure numeric sheet titles rejected & clean radius format."""
    proj = tmp_path / "enterprise_set"
    (proj / "01_Arch").mkdir(parents=True)
    (proj / "02_Mech").mkdir(parents=True)

    # Project TOML config
    (proj / ".dxf-doctor.toml").write_text('lang = "zh"\nignore_rules = ["DXF009"]\n', encoding="utf-8")

    # Arch sheet with numeric '500' dimension text and a large R=2450 duplicate arc (must NOT say 2.45e+03 or title='500')
    arch_p = proj / "01_Arch" / "floor_set.dxf"
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    for ly in ("FRAME", "WALL", "TEXT"):
        doc.layers.add(ly)
    for idx, ox in enumerate((0, 16000)):
        msp.add_lwpolyline([(ox, 0), (ox + 12000, 0), (ox + 12000, 8000), (ox, 8000)], close=True, dxfattribs={"layer": "FRAME"})
        msp.add_line((ox + 1000, 1000), (ox + 5000, 1000), dxfattribs={"layer": "WALL"})
        msp.add_line((ox + 5000, 1000), (ox + 5000, 5000), dxfattribs={"layer": "WALL"})
        msp.add_line((ox + 5000, 5000), (ox + 1000, 5000), dxfattribs={"layer": "WALL"})
        msp.add_line((ox + 1000, 5000), (ox + 1000, 1000), dxfattribs={"layer": "WALL"})
        # Pure numeric label '500' MUST be rejected as sheet title
        msp.add_text("500", dxfattribs={"layer": "TEXT", "height": 400}).set_placement((ox + 3000, 3000))
        if idx == 0:
            msp.add_arc((ox + 4000, 4000), radius=2450.0, start_angle=0, end_angle=90, dxfattribs={"layer": "WALL"})
            msp.add_arc((ox + 4000, 4000), radius=2450.0, start_angle=0, end_angle=90, dxfattribs={"layer": "WALL"})
        else:
            msp.add_text("二层平面布置图", dxfattribs={"layer": "TEXT", "height": 220}).set_placement((ox + 2000, 800))
    doc.saveas(str(arch_p))

    # Clean mechanical drawing
    mech_p = proj / "02_Mech" / "clean_plate.dxf"
    mdoc = ezdxf.new("R2010")
    mdoc.header["$INSUNITS"] = 4
    mdoc.layers.add("OUTLINE")
    mdoc.modelspace().add_lwpolyline([(0, 0), (100, 0), (100, 60), (0, 60)], close=True, dxfattribs={"layer": "OUTLINE"})
    mdoc.saveas(str(mech_p))

    # Verify multi-sheet titles & radius formatting
    cfg = load_check_config(target_path=arch_p)
    assert cfg.lang == "zh"
    mrep = diagnose_sheets(arch_p, config=cfg)
    assert len(mrep.sheets) == 2
    assert mrep.sheets[0].title != "500"
    assert mrep.sheets[1].title == "二层平面布置图"
    arc_msgs = [i.message for i in mrep.sheets[0].issues if i.rule == "DXF002"]
    assert arc_msgs and "2450" in arc_msgs[0] and "e+" not in arc_msgs[0]

    # Run full batch audit -> Portfolio HTML + SARIF + Markdown
    site_dir = tmp_path / "ci_site"
    batch = diagnose_directory(proj, config=cfg, out_dir=site_dir, export_html=True)
    assert batch.total_files == 2
    assert batch.passed_files == 1
    assert batch.failed_files == 1
    assert batch.dashboard_html is not None and Path(batch.dashboard_html).is_file()
    for f in batch.files:
        assert f.html_rel_path is not None
        assert (site_dir / f.html_rel_path).is_file()

    sarif = batch_to_sarif(batch, version="0.8.0")
    assert sarif["version"] == "2.1.0"
    assert any(r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "01_Arch/floor_set.dxf" for r in sarif["runs"][0]["results"])
    md = batch_to_markdown(batch, lang="zh")
    assert "01_Arch/floor_set.dxf" in md and "02_Mech/clean_plate.dxf" in md
