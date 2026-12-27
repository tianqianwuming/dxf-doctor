"""Tests for dxf-doctor MCP server and tool entrypoints."""

from __future__ import annotations

from pathlib import Path

from dxf_doctor.mcp_server import (
    create_server,
    tool_check_dxf,
    tool_fix_dxf,
    tool_generate_demo_dxf,
    tool_render_dxf_diagnostics,
)


def test_mcp_server_instantiates():
    server = create_server()
    assert server is not None


def test_mcp_tool_workflow(tmp_path: Path):
    gen = tool_generate_demo_dxf(str(tmp_path), scenario="bracket")
    dxf_path = gen["dxf_path"]
    assert Path(dxf_path).exists()

    diag = tool_check_dxf(dxf_path, strict=True)
    assert diag["passed"] is False
    assert diag["counts"]["total"] == 6

    diag_img = tmp_path / "diag.png"
    rendered = tool_render_dxf_diagnostics(dxf_path, str(diag_img), dpi=100)
    assert Path(rendered["image_path"]).exists()
    assert rendered["issue_count"] == 6

    fixed_path = tmp_path / "bracket_fixed.dxf"
    cmp_img = tmp_path / "bracket_compare.png"
    fixed = tool_fix_dxf(
        dxf_path,
        output_path=str(fixed_path),
        compare_image_path=str(cmp_img),
        strict=True,
    )
    assert fixed["passed_after"] is True
    assert fixed["score_after"] == 100
    assert fixed["issues_after"] == 0
    assert Path(fixed["compare_image_path"]).exists()
