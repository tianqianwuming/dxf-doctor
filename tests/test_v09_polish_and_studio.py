"""Tests for v0.9.0 polish: catalog, rules/init/env CLI, ASCII safety, MCP config, block texts, and HTML Studio Pro."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import ezdxf

from dxf_doctor import (
    RULE_CATALOG,
    __version__,
    diagnose_directory,
    export_html_report,
    fix_file,
    list_rules_catalog,
    load_check_config,
    render_toml_template,
    report_to_sarif,
)
from dxf_doctor.checker import diagnose_document
from dxf_doctor.cli import main as cli_main
from dxf_doctor.demo import write_demo_dxf
from dxf_doctor.mcp_server import create_server, tool_check_dxf, tool_list_rules
from dxf_doctor.models import CheckConfig
from dxf_doctor.rules import ALL_RULE_CHECKS, build_scene_index
from dxf_doctor.sarif import RULE_DESCRIPTIONS


def test_catalog_matches_all_rules_and_templates_parse(tmp_path: Path) -> None:
    assert len(RULE_CATALOG) == len(ALL_RULE_CHECKS) == 21
    assert set(RULE_DESCRIPTIONS.keys()) == {r.code for r in RULE_CATALOG}

    cat_zh = list_rules_catalog(preset="cnc", lang="zh")
    assert cat_zh["rule_count"] == 21
    by_code = {r["code"]: r for r in cat_zh["rules"]}
    assert by_code["DXF004"]["enabled"] is True
    assert by_code["DXF011"]["enabled"] is False  # door swing skipped in cnc preset

    for lang in ("en", "zh"):
        txt = render_toml_template(preset="interior", lang=lang)
        parsed = tomllib.loads(txt)
        assert parsed["preset"] == "interior"
        assert parsed["lang"] == lang
        cfg_file = tmp_path / f".dxf-doctor-{lang}.toml"
        cfg_file.write_text(txt, encoding="utf-8")
        cfg = load_check_config(config_path=cfg_file)
        assert cfg.lang == lang
        assert "DXF009" in cfg.ignore_rules


def test_cli_rules_init_env_and_safe_overwrite(tmp_path: Path, capsys) -> None:
    rc_rules = cli_main(["rules", "--preset", "mechanical", "--lang", "zh", "--json"])
    assert rc_rules == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["preset"] == "mechanical"
    assert len(payload["rules"]) == 21

    cfg_path = tmp_path / ".dxf-doctor.toml"
    rc_init = cli_main(["init", "--preset", "interior", "--lang", "zh", "-o", str(cfg_path), "--json"])
    assert rc_init == 0
    out_init = json.loads(capsys.readouterr().out)
    assert out_init["written"] is True
    assert cfg_path.is_file()

    # Second init without --force must refuse to overwrite
    rc_refuse = cli_main(["init", "-o", str(cfg_path), "--json"])
    assert rc_refuse == 2
    out_refuse = json.loads(capsys.readouterr().out)
    assert out_refuse["written"] is False

    # With --force it overwrites cleanly
    rc_force = cli_main(["init", "--preset", "cnc", "-o", str(cfg_path), "--force", "--json"])
    assert rc_force == 0
    capsys.readouterr()
    assert 'preset = "cnc"' in cfg_path.read_text(encoding="utf-8")

    # env discovers the generated config
    rc_env = cli_main(["env", "--path", str(tmp_path), "--json"])
    assert rc_env == 0
    env_data = json.loads(capsys.readouterr().out)
    assert env_data["dxf_doctor"] == __version__
    assert Path(env_data["discovered_config"]).resolve() == cfg_path.resolve()


def test_cli_does_not_crash_in_ascii_stdout_subprocess(tmp_path: Path) -> None:
    src = write_demo_dxf(tmp_path / "ascii_test.dxf", scenario="floorplan")
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "ascii"
    proc = subprocess.run(
        [sys.executable, "-m", "dxf_doctor.cli", "check", str(src), "--lang", "en"],
        capture_output=True,
        text=True,
        encoding="ascii",
        errors="replace",
        env=env,
        check=False,
    )
    # Exit code 1 = drawing failed lint gate cleanly (NOT 2 = crash)
    assert proc.returncode == 1
    assert "DXF Doctor" in proc.stdout
    assert "UnicodeEncodeError" not in proc.stderr

    proc_zh = subprocess.run(
        [sys.executable, "-m", "dxf_doctor.cli", "check", str(src), "--lang", "zh"],
        capture_output=True,
        text=True,
        encoding="ascii",
        errors="replace",
        env=env,
        check=False,
    )
    assert proc_zh.returncode == 1
    assert "UnicodeEncodeError" not in proc_zh.stderr


def test_sheets_fix_honors_html_out_sarif_and_markup(tmp_path: Path) -> None:
    doc = ezdxf.new("R2018")
    msp = doc.modelspace()
    doc.layers.add("FRAME")
    doc.layers.add("A-WALL")
    for idx, ox in enumerate((0.0, 20000.0), start=1):
        msp.add_lwpolyline(
            [(ox, 0), (ox + 8000, 0), (ox + 8000, 6000), (ox, 6000)],
            close=True,
            dxfattribs={"layer": "FRAME"},
        )
        msp.add_lwpolyline(
            [(ox + 500, 500), (ox + 4500, 500), (ox + 4500, 3500), (ox + 500, 3500)],
            close=True,
            dxfattribs={"layer": "A-WALL"},
        )
        msp.add_line((ox + 500, 2000), (ox + 4500, 2000), dxfattribs={"layer": "A-WALL"})
        msp.add_line((ox + 2500, 500), (ox + 2500, 3500), dxfattribs={"layer": "A-WALL"})
        msp.add_text(f"PLAN {idx}", dxfattribs={"layer": "A-ANNO", "height": 180, "insert": (ox + 800, 800)})
        # Add zero-length entity on sheet 1 so --fix produces actions
        if idx == 1:
            msp.add_line((ox + 1000, 1000), (ox + 1000, 1000), dxfattribs={"layer": "A-WALL"})
        # Add fake dimension on sheet 2 so post-fix still has a manual issue for markup/sarif
        if idx == 2:
            d = msp.add_linear_dim(
                base=(ox + 2500, 3900),
                p1=(ox + 500, 3500),
                p2=(ox + 4500, 3500),
                dxfattribs={"layer": "A-DIM"},
            )
            d.dimension.dxf.text = "9999"
            d.render()

    src = tmp_path / "two_sheets.dxf"
    doc.saveas(str(src))
    fixed = tmp_path / "two_sheets_fixed.dxf"
    html_out = tmp_path / "compare_only.html"
    sarif_out = tmp_path / "after.sarif"
    markup_out = tmp_path / "after_review.dxf"

    rc = cli_main(
        [
            "sheets",
            str(src),
            "--fix",
            "-o",
            str(fixed),
            "--html-out",
            str(html_out),
            "--sarif",
            str(sarif_out),
            "--markup",
            str(markup_out),
        ]
    )
    assert rc == 1  # sheet 2 still has manual DXF014
    assert fixed.is_file()
    assert html_out.is_file()
    assert sarif_out.is_file()
    assert markup_out.is_file()

    sarif_data = json.loads(sarif_out.read_text(encoding="utf-8"))
    assert sarif_data["runs"][0]["tool"]["driver"]["version"] == __version__
    assert any(r["ruleId"] == "DXF014" for r in sarif_data["runs"][0]["results"])

    html_txt = html_out.read_text(encoding="utf-8")
    data_str = html_txt.split('<script id="dxf-data" type="application/json">', 1)[1].split("</script>", 1)[0]
    payload = json.loads(data_str)
    assert payload["after"] is not None
    assert len(payload["after"]["sheets"]) == 2
    # Sheet 1 should be clean after autofix
    s1_after = next(s for s in payload["after"]["sheets"] if s["id"] == "S01")
    assert s1_after["errors"] == 0


def test_mcp_auto_discovers_toml_preset_and_registers_list_rules(tmp_path: Path) -> None:
    (tmp_path / ".dxf-doctor.toml").write_text('preset = "cnc"\nlang = "zh"\n', encoding="utf-8")
    src = write_demo_dxf(tmp_path / "interior.dxf", scenario="interior")

    # Even without passing preset/lang explicitly, MCP tool picks up .dxf-doctor.toml
    res = tool_check_dxf(str(src))
    rules_hit = {i["rule"] for i in res["issues"]}
    assert "DXF011" not in rules_hit  # cnc preset skips interior door-swing rule
    if res["issues"]:
        # Verify Chinese message localization applied from .dxf-doctor.toml
        assert any(ord(ch) > 127 for ch in res["issues"][0]["message"])

    cat = tool_list_rules(preset="interior", lang="en")
    assert cat["rule_count"] == 21

    srv = create_server()
    assert srv is not None


def test_block_texts_and_attribs_render_without_dxf006_false_positives(tmp_path: Path) -> None:
    doc = ezdxf.new("R2018")
    msp = doc.modelspace()
    doc.layers.add("TITLEBLK")
    doc.layers.add("A-WALL")

    # Build a titleblock block containing both static TEXT and ATTDEF
    blk = doc.blocks.new(name="TB_A3")
    blk.add_lwpolyline([(0, 0), (1000, 0), (1000, 400), (0, 400)], close=True, dxfattribs={"layer": "TITLEBLK"})
    blk.add_line((0, 200), (1000, 200), dxfattribs={"layer": "TITLEBLK"})
    blk.add_text("PROJECT TITLE", dxfattribs={"layer": "TITLEBLK", "height": 60, "insert": (50, 240)})
    blk.add_attdef("SHEET_NO", insert=(50, 60), dxfattribs={"layer": "TITLEBLK", "height": 55})

    ins = msp.add_blockref("TB_A3", (0, 0), dxfattribs={"layer": "TITLEBLK"})
    ins.add_attrib("SHEET_NO", "A-101", insert=(50, 60), dxfattribs={"layer": "TITLEBLK", "height": 55})
    # Clean room box beside it
    msp.add_lwpolyline([(2000, 0), (6000, 0), (6000, 4000), (2000, 4000)], close=True, dxfattribs={"layer": "A-WALL"})

    dxf_path = tmp_path / "with_titleblock.dxf"
    doc.saveas(str(dxf_path))

    cfg = CheckConfig()
    scene = build_scene_index(doc, cfg)
    bt_contents = {t.content for t in scene.block_texts}
    assert "PROJECT TITLE" in bt_contents
    assert "A-101" in bt_contents
    # Block-internal texts must not pollute scene.texts or trigger DXF006
    rep = diagnose_document(doc, file_path=str(dxf_path), config=cfg)
    assert not any(i.rule == "DXF006" for i in rep.issues)

    # HTML Studio must serialize layer groups, block texts, and triage/layer UI controls
    html_p = export_html_report(dxf_path, tmp_path / "studio.html", report=rep, config=cfg)
    html_txt = html_p.read_text(encoding="utf-8")
    assert 'id="layerDrawer"' in html_txt
    assert 'id="btnTexts"' in html_txt
    assert 'id="triageChips"' in html_txt
    assert 'id="scaleBarBox"' in html_txt
    assert "copyTextSafe" in html_txt
    assert "viewScaleBounds" in html_txt
    data_str = html_txt.split('<script id="dxf-data" type="application/json">', 1)[1].split("</script>", 1)[0]
    payload = json.loads(data_str)
    layer_names = {ly["name"] for ly in payload["scene"]["layers"]}
    assert {"TITLEBLK", "A-WALL"}.issubset(layer_names)
    text_vals = {row[4] for row in payload["scene"]["texts"]}
    assert "PROJECT TITLE" in text_vals
    assert "A-101" in text_vals

    # Dynamic SARIF version matches package __version__
    sarif = report_to_sarif(rep)
    assert sarif["runs"][0]["tool"]["driver"]["version"] == __version__


def test_batch_reports_skipped_dwg_files_cleanly(tmp_path: Path, capsys) -> None:
    (tmp_path / "sample.dwg").write_bytes(b"AC1032dummy")
    batch = diagnose_directory(tmp_path, include_dwg=False)
    assert batch.total_files == 0
    assert batch.skipped_dwg_count == 1
    assert batch.passed is False

    rc = cli_main(["batch", str(tmp_path), "--lang", "zh"])
    assert rc == 1
    out = capsys.readouterr().out
    assert "--include-dwg" in out


def test_html_studio_before_after_exports_action_details(tmp_path: Path) -> None:
    src = write_demo_dxf(tmp_path / "fp.dxf", scenario="floorplan")
    fixed = tmp_path / "fp_fixed.dxf"
    frep = fix_file(src, fixed, config=CheckConfig(strict=True, lang="zh"))
    html_p = export_html_report(src, tmp_path / "compare.html", fix_report=frep, config=CheckConfig(lang="zh"))
    txt = html_p.read_text(encoding="utf-8")
    data_str = txt.split('<script id="dxf-data" type="application/json">', 1)[1].split("</script>", 1)[0]
    payload = json.loads(data_str)
    assert payload["after"] is not None
    assert len(payload["after"]["actions"]) >= 4
    assert len(payload["scene"]["segGroups"]) >= 1
    assert all("key" in iss for iss in payload["issues"])


def test_html_studio_escapes_xss_payloads_in_filename_and_text(tmp_path: Path) -> None:
    doc = ezdxf.new("R2018")
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (4000, 0), (4000, 3000), (0, 3000)], close=True, dxfattribs={"layer": "A-WALL"})
    msp.add_text(
        "</script><script>alert(1)</script>",
        dxfattribs={"layer": "A-WALL", "height": 180, "insert": (800, 0)},
    )
    msp.add_mtext(
        '<img src=x onerror="alert(2)"> & "quoted"',
        dxfattribs={"layer": "A-WALL", "char_height": 180, "insert": (800, 20)},
    )
    src = tmp_path / "plan & 'evil'.dxf"
    doc.saveas(str(src))

    html_p = export_html_report(src, tmp_path / "safe.html", config=CheckConfig(lang="en"))
    txt = html_p.read_text(encoding="utf-8")
    # Title must be HTML-escaped and inline JSON must not contain raw </script> or <img tags
    assert "<title>DXF Doctor Studio — plan &amp; &#x27;evil&#x27;.dxf</title>" in txt
    data_str = txt.split('<script id="dxf-data" type="application/json">', 1)[1].split("</script>", 1)[0]
    assert "</script>" not in data_str
    assert "<img" not in data_str
    parsed = json.loads(data_str)
    assert any("</script>" in row[4] for row in parsed["scene"]["texts"])


def test_cli_check_and_sheets_accept_multiple_files_for_precommit(tmp_path: Path, capsys) -> None:
    broken = write_demo_dxf(tmp_path / "a_broken.dxf", scenario="floorplan")
    fixed = tmp_path / "b_fixed.dxf"
    fix_file(broken, fixed, config=CheckConfig(strict=True))
    sarif_p = tmp_path / "multi.sarif"

    # Passing both a clean and broken DXF (exact pre-commit multi-file invocation)
    rc_fail = cli_main(["check", str(fixed), str(broken), "--sarif", str(sarif_p), "--json"])
    assert rc_fail == 1
    out = json.loads(capsys.readouterr().out)
    assert isinstance(out, list) and len(out) == 2
    assert out[0]["passed"] is True
    assert out[1]["passed"] is False
    sarif_data = json.loads(sarif_p.read_text(encoding="utf-8"))
    assert len(sarif_data["runs"][0]["results"]) > 0

    # Two clean files -> exit 0
    fixed2 = tmp_path / "c_fixed.dxf"
    fixed2.write_bytes(fixed.read_bytes())
    rc_ok = cli_main(["check", str(fixed), str(fixed2), "--strict"])
    assert rc_ok == 0
    capsys.readouterr()

    # Multi-file sheets check mode also works cleanly
    rc_sheets = cli_main(["sheets", str(fixed), str(fixed2), "--json"])
    assert rc_sheets == 0
    sheets_out = json.loads(capsys.readouterr().out)
    assert isinstance(sheets_out, list) and len(sheets_out) == 2


