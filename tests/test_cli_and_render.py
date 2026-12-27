"""End-to-end tests for CLI commands, exit codes, and PNG/SVG visual rendering."""

from __future__ import annotations

import json
from pathlib import Path

from dxf_doctor.cli import main
from dxf_doctor.demo import write_demo_dxf


def test_cli_check_fix_render_end_to_end(tmp_path: Path, capsys):
    broken = write_demo_dxf(tmp_path / "plan.dxf", scenario="floorplan")
    fixed = tmp_path / "plan_fixed.dxf"
    diag_png = tmp_path / "plan_diag.png"
    cmp_svg = tmp_path / "plan_compare.svg"
    report_json = tmp_path / "report.json"

    # 1. check broken -> exit 1, valid JSON
    rc = main(["check", str(broken), "--json", "--report-out", str(report_json)])
    assert rc == 1
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload["passed"] is False
    assert payload["counts"]["total"] == 8
    assert report_json.exists()

    # 2. fix + SVG comparison -> exit 0
    rc = main(
        [
            "fix",
            str(broken),
            "-o",
            str(fixed),
            "--compare-image",
            str(cmp_svg),
            "--theme",
            "light",
            "--strict",
            "--json",
        ]
    )
    assert rc == 0
    fix_payload = json.loads(capsys.readouterr().out)
    assert fix_payload["passed_after"] is True
    assert fix_payload["score_after"] == 100
    assert fixed.exists()
    assert cmp_svg.exists() and cmp_svg.stat().st_size > 2000

    # 3. check fixed -> exit 0
    rc = main(["check", str(fixed), "--strict"])
    assert rc == 0
    capsys.readouterr()

    # 4. render single diagnostic PNG -> exit 1 on broken file, creates valid PNG
    rc = main(["render", str(broken), "-o", str(diag_png), "--theme", "blueprint", "--dpi", "120"])
    assert rc == 1
    assert diag_png.exists()
    assert diag_png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    capsys.readouterr()

    # 5. missing file -> exit 2
    rc = main(["check", str(tmp_path / "does_not_exist.dxf")])
    assert rc == 2


def test_cli_demo_command(tmp_path: Path, capsys):
    rc = main(["demo", "-o", str(tmp_path / "demos"), "--scenario", "all", "--dpi", "100", "--json"])
    assert rc == 0
    items = json.loads(capsys.readouterr().out)
    assert len(items) == 3
    by_sc = {item["scenario"]: item for item in items}
    for sc in ("floorplan", "bracket"):
        assert by_sc[sc]["score_after"] == 100
        assert by_sc[sc]["issues_after"] == 0
        assert Path(by_sc[sc]["compare_image"]).exists()
    assert by_sc["interior"]["actions"] >= 1
    assert Path(by_sc["interior"]["compare_image"]).exists()
