"""MCP Server exposing dxf-doctor tools for autonomous AI CAD self-checking loops.

Compatible with both mcp 2.x (MCPServer) and mcp 1.x (FastMCP).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from dxf_doctor.batch import diagnose_directory
from dxf_doctor.cad_markup import export_marked_cad
from dxf_doctor.catalog import list_rules_catalog
from dxf_doctor.checker import diagnose
from dxf_doctor.config import load_check_config
from dxf_doctor.demo import write_demo_dxf
from dxf_doctor.fixer import fix_file
from dxf_doctor.html_viewer import export_html_report
from dxf_doctor.models import CheckConfig, RenderFilter
from dxf_doctor.renderer import (
    render_comparison,
    render_diagnostics,
    render_hotspot_crops,
    render_sheet_overview,
    render_sheet_slices,
)
from dxf_doctor.sheets import diagnose_sheets, fix_sheets
from dxf_doctor.structural_diff import compare_structural_files

PresetLiteral = Literal["architecture", "interior", "mechanical", "cnc", "strict"]
LangLiteral = Literal["en", "zh", "auto"]


def _make_config(
    target_path: str | Path | None = None,
    *,
    preset: str | None = None,
    strict: bool = False,
    gap_tol: float | None = None,
    snap_tol: float | None = None,
    ignore_rules: list[str] | None = None,
    lang: str | None = None,
) -> CheckConfig:
    """Resolve CheckConfig with automatic .dxf-doctor.toml discovery + preset + explicit overrides."""
    return load_check_config(
        target_path=target_path,
        preset=preset,
        strict=True if strict else None,
        gap_tol=gap_tol,
        snap_tol=snap_tol,
        ignore_rules={r.upper() for r in ignore_rules} if ignore_rules else None,
        lang=lang,
    )


def tool_list_rules(
    preset: PresetLiteral | None = None,
    lang: LangLiteral = "en",
) -> dict[str, Any]:
    """Return the full DXF001-DXF021 rule catalog and built-in discipline presets."""
    return list_rules_catalog(preset=preset, lang=lang)


def tool_check_dxf(
    path: str,
    preset: PresetLiteral | None = None,
    strict: bool = False,
    gap_tol: float | None = None,
    snap_tol: float | None = None,
    ignore_rules: list[str] | None = None,
    lang: LangLiteral | None = None,
) -> dict[str, Any]:
    """Run deterministic geometry and drafting quality checks on a DXF/DWG file."""
    cfg = _make_config(
        target_path=path,
        preset=preset,
        strict=strict,
        gap_tol=gap_tol,
        snap_tol=snap_tol,
        ignore_rules=ignore_rules,
        lang=lang,
    )
    report = diagnose(path, config=cfg)
    return report.to_dict()


def tool_fix_dxf(
    path: str,
    output_path: str | None = None,
    compare_image_path: str | None = None,
    html_compare_path: str | None = None,
    theme: Literal["blueprint", "light"] = "blueprint",
    preset: PresetLiteral | None = None,
    strict: bool = False,
    gap_tol: float | None = None,
    lang: LangLiteral | None = None,
) -> dict[str, Any]:
    """Apply safe deterministic autofixes to a DXF/DWG file and return before/after scores."""
    cfg = _make_config(target_path=path, preset=preset, strict=strict, gap_tol=gap_tol, lang=lang)
    rep = fix_file(path, output_path=output_path, config=cfg)
    result = rep.to_dict()
    if compare_image_path:
        img = render_comparison(
            rep.input_path,
            rep.output_path,
            rep,
            compare_image_path,
            config=cfg,
            theme_name=theme,
        )
        result["compare_image_path"] = str(img)
    if html_compare_path:
        hp = export_html_report(
            rep.input_path,
            html_compare_path,
            report=rep.before,
            after_path=rep.output_path,
            fix_report=rep,
            config=cfg,
            theme_name=theme,
        )
        result["html_compare_path"] = str(hp)
    return result


def tool_render_dxf_diagnostics(
    path: str,
    output_path: str,
    theme: Literal["blueprint", "light"] = "blueprint",
    dpi: int = 180,
    preset: PresetLiteral | None = None,
    strict: bool = False,
    lang: LangLiteral | None = None,
    min_severity: Literal["error", "warning", "info"] = "info",
    rules: list[str] | None = None,
    manual_only: bool = False,
    max_pins: int = 12,
    cluster: bool = True,
    hotspots_path: str | None = None,
) -> dict[str, Any]:
    """Render a decluttered annotated PNG/SVG (and optional 2x2 hotspot crops) for visual review."""
    cfg = _make_config(target_path=path, preset=preset, strict=strict, lang=lang)
    rf = RenderFilter.from_options(
        min_severity=min_severity,
        rules=rules,
        manual_only=manual_only,
        max_pins=max_pins,
        cluster=cluster,
    )
    report = diagnose(path, config=cfg)
    img = render_diagnostics(
        path,
        output_path,
        report=report,
        config=cfg,
        render_filter=rf,
        theme_name=theme,
        dpi=dpi,
    )
    out: dict[str, Any] = {
        "image_path": str(img),
        "passed": report.passed,
        "score": report.score,
        "issue_count": len(report.issues),
    }
    if hotspots_path:
        hs = render_hotspot_crops(
            path,
            hotspots_path,
            report=report,
            config=cfg,
            render_filter=rf,
            theme_name=theme,
            dpi=dpi,
        )
        out["hotspots_path"] = str(hs)
    return out


def tool_export_html_report(
    path: str,
    output_path: str,
    multi_sheet: bool = False,
    theme: Literal["blueprint", "light"] = "blueprint",
    preset: PresetLiteral | None = None,
    strict: bool = False,
    lang: LangLiteral | None = None,
    manual_only: bool = False,
    min_severity: Literal["error", "warning", "info"] = "info",
    rules: list[str] | None = None,
) -> dict[str, Any]:
    """Export an offline interactive HTML5 Canvas diagnostic viewer for dense CAD drawings."""
    cfg = _make_config(target_path=path, preset=preset, strict=strict, lang=lang)
    rf = RenderFilter.from_options(
        min_severity=min_severity,
        rules=rules,
        manual_only=manual_only,
    )
    if multi_sheet:
        mrep = diagnose_sheets(path, config=cfg)
        html_p = export_html_report(path, output_path, multi_report=mrep, config=cfg, render_filter=rf, theme_name=theme)
        return {
            "html_path": str(html_p),
            "passed": mrep.passed,
            "score": mrep.overall_score,
            "sheet_count": mrep.sheet_count,
            "issue_count": mrep.total_issues,
        }
    rep = diagnose(path, config=cfg)
    html_p = export_html_report(path, output_path, report=rep, config=cfg, render_filter=rf, theme_name=theme)
    return {
        "html_path": str(html_p),
        "passed": rep.passed,
        "score": rep.score,
        "issue_count": len(rep.issues),
    }


def tool_export_marked_cad(
    path: str,
    output_path: str,
    multi_sheet: bool = False,
    preset: PresetLiteral | None = None,
    strict: bool = False,
    lang: LangLiteral | None = None,
    manual_only: bool = False,
    min_severity: Literal["error", "warning", "info"] = "info",
    rules: list[str] | None = None,
    max_markups: int = 500,
) -> dict[str, Any]:
    """Write a non-destructive CAD review copy with per-rule non-printing (_DXF_DOCTOR_*) layers."""
    cfg = _make_config(target_path=path, preset=preset, strict=strict, lang=lang)
    rf = RenderFilter.from_options(
        min_severity=min_severity,
        rules=rules,
        manual_only=manual_only,
    )
    if multi_sheet:
        mrep = diagnose_sheets(path, config=cfg)
        res = export_marked_cad(path, output_path, multi_report=mrep, config=cfg, render_filter=rf, max_markups=max_markups)
    else:
        rep = diagnose(path, config=cfg)
        res = export_marked_cad(path, output_path, report=rep, config=cfg, render_filter=rf, max_markups=max_markups)
    return res.to_dict()


def tool_generate_demo_dxf(
    output_dir: str,
    scenario: Literal["floorplan", "bracket", "interior"] = "floorplan",
) -> dict[str, Any]:
    """Generate a synthetic broken DXF fixture for testing or demonstration."""
    out = Path(output_dir) / f"{scenario}_broken.dxf"
    written = write_demo_dxf(out, scenario=scenario)
    return {"dxf_path": str(written), "scenario": scenario}


def tool_check_sheets_dxf(
    path: str,
    preset: PresetLiteral | None = None,
    strict: bool = False,
    overview_image_path: str | None = None,
    theme: Literal["blueprint", "light"] = "blueprint",
    lang: LangLiteral | None = None,
) -> dict[str, Any]:
    """Auto-detect all sheets in a multi-sheet DXF and diagnose each at its own scale."""
    cfg = _make_config(target_path=path, preset=preset, strict=strict, lang=lang)
    rep = diagnose_sheets(path, config=cfg)
    result = rep.to_dict()
    if overview_image_path:
        img = render_sheet_overview(path, rep, overview_image_path, config=cfg, theme_name=theme)
        result["overview_image_path"] = str(img)
    return result


def tool_fix_sheets_dxf(
    path: str,
    output_path: str | None = None,
    out_dir: str | None = None,
    preset: PresetLiteral | None = None,
    strict: bool = False,
    theme: Literal["blueprint", "light"] = "blueprint",
    lang: LangLiteral | None = None,
) -> dict[str, Any]:
    """Autofix all sheets in a multi-sheet DXF independently and optionally render dashboards/slices."""
    cfg = _make_config(target_path=path, preset=preset, strict=strict, lang=lang)
    rep = fix_sheets(path, output_path=output_path, config=cfg)
    result = rep.to_dict()
    if out_dir:
        od = Path(out_dir)
        od.mkdir(parents=True, exist_ok=True)
        ov_b = render_sheet_overview(rep.input_path, rep.before, od / "overview_before.png", config=cfg, theme_name=theme)
        ov_a = render_sheet_overview(rep.output_path, rep.after, od / "overview_after.png", config=cfg, theme_name=theme)
        slices = render_sheet_slices(rep.input_path, rep.output_path, rep, od / "slices", config=cfg, theme_name=theme)
        result["overview_before"] = str(ov_b)
        result["overview_after"] = str(ov_a)
        result["sheet_slices"] = [str(s) for s in slices]
    return result


def tool_diff_structural_dxf(
    original_path: str,
    modified_path: str,
    check_all_walls: bool = False,
    preset: PresetLiteral | None = None,
    strict: bool = False,
    lang: LangLiteral | None = None,
) -> dict[str, Any]:
    """Compare original structural drawing against modified plan to catch removed/cut load-bearing walls."""
    cfg = _make_config(target_path=original_path, preset=preset, strict=strict, lang=lang)
    rep = compare_structural_files(
        original_path,
        modified_path,
        config=cfg,
        check_all_walls=check_all_walls,
    )
    return rep.to_dict()


def tool_check_batch_dxf(
    directory: str,
    preset: PresetLiteral | None = None,
    include_dwg: bool = False,
    out_dir: str | None = None,
    export_html: bool = False,
    strict: bool = False,
    lang: LangLiteral | None = None,
) -> dict[str, Any]:
    """Recursively audit a folder of DXF/DWG drawings and optionally build an offline Portfolio HTML dashboard."""
    cfg = _make_config(target_path=directory, preset=preset, strict=strict, lang=lang)
    batch = diagnose_directory(
        directory,
        config=cfg,
        include_dwg=include_dwg,
        out_dir=out_dir,
        export_html=export_html,
    )
    return batch.to_dict()


def create_server() -> Any:
    """Create and configure the MCP server instance (supports mcp 2.x and 1.x)."""
    server_cls: Any = None
    try:
        from mcp.server.mcpserver import MCPServer

        server_cls = MCPServer
    except ImportError:
        try:
            from mcp.server.fastmcp import FastMCP

            server_cls = FastMCP
        except ImportError as exc:
            raise RuntimeError(
                "MCP support requires the optional 'mcp' dependency. "
                "Install with: pip install 'dxf-doctor[mcp]'"
            ) from exc

    server = server_cls(
        name="dxf-doctor",
        instructions=(
            "Deterministic CAD/DXF geometry linter, visual diagnostic renderer, and safe autofixer. "
            "Use list_rules to inspect rules/presets, check_dxf after generating a DXF, fix_dxf to safely "
            "repair geometric defects, and render_dxf_diagnostics or export_html_report for visual verification."
        ),
    )

    @server.tool(name="list_rules")
    def list_rules(
        preset: PresetLiteral | None = None,
        lang: LangLiteral = "en",
    ) -> str:
        """List all DXF001-DXF021 rules and built-in discipline presets (architecture/interior/mechanical/cnc/strict)."""
        return json.dumps(tool_list_rules(preset=preset, lang=lang), indent=2, ensure_ascii=False)

    @server.tool(name="check_dxf")
    def check_dxf(
        path: str,
        preset: PresetLiteral | None = None,
        strict: bool = False,
        gap_tol: float | None = None,
        snap_tol: float | None = None,
        ignore_rules: list[str] | None = None,
        lang: LangLiteral | None = None,
    ) -> str:
        """Diagnose geometric and drafting defects (DXF001-DXF021) in a DXF/DWG file (auto-loads .dxf-doctor.toml)."""
        return json.dumps(
            tool_check_dxf(
                path=path,
                preset=preset,
                strict=strict,
                gap_tol=gap_tol,
                snap_tol=snap_tol,
                ignore_rules=ignore_rules,
                lang=lang,
            ),
            indent=2,
            ensure_ascii=False,
        )

    @server.tool(name="fix_dxf")
    def fix_dxf(
        path: str,
        output_path: str | None = None,
        compare_image_path: str | None = None,
        html_compare_path: str | None = None,
        theme: Literal["blueprint", "light"] = "blueprint",
        preset: PresetLiteral | None = None,
        strict: bool = False,
        gap_tol: float | None = None,
        lang: LangLiteral | None = None,
    ) -> str:
        """Apply safe deterministic autofixes to a DXF/DWG file and optionally render a before/after PNG or interactive HTML."""
        return json.dumps(
            tool_fix_dxf(
                path=path,
                output_path=output_path,
                compare_image_path=compare_image_path,
                html_compare_path=html_compare_path,
                theme=theme,
                preset=preset,
                strict=strict,
                gap_tol=gap_tol,
                lang=lang,
            ),
            indent=2,
            ensure_ascii=False,
        )

    @server.tool(name="render_dxf_diagnostics")
    def render_dxf_diagnostics_tool(
        path: str,
        output_path: str,
        theme: Literal["blueprint", "light"] = "blueprint",
        dpi: int = 180,
        preset: PresetLiteral | None = None,
        strict: bool = False,
        lang: LangLiteral | None = None,
        min_severity: Literal["error", "warning", "info"] = "info",
        rules: list[str] | None = None,
        manual_only: bool = False,
        max_pins: int = 12,
        cluster: bool = True,
        hotspots_path: str | None = None,
    ) -> str:
        """Render a decluttered annotated PNG/SVG (and optional 2x2 hotspot crops) for dense DXF/DWG files."""
        return json.dumps(
            tool_render_dxf_diagnostics(
                path=path,
                output_path=output_path,
                theme=theme,
                dpi=dpi,
                preset=preset,
                strict=strict,
                lang=lang,
                min_severity=min_severity,
                rules=rules,
                manual_only=manual_only,
                max_pins=max_pins,
                cluster=cluster,
                hotspots_path=hotspots_path,
            ),
            indent=2,
            ensure_ascii=False,
        )

    @server.tool(name="export_html_report")
    def export_html_report_tool(
        path: str,
        output_path: str,
        multi_sheet: bool = False,
        theme: Literal["blueprint", "light"] = "blueprint",
        preset: PresetLiteral | None = None,
        strict: bool = False,
        lang: LangLiteral | None = None,
        manual_only: bool = False,
        min_severity: Literal["error", "warning", "info"] = "info",
        rules: list[str] | None = None,
    ) -> str:
        """Export a standalone offline interactive HTML5 Canvas diagnostic report with layer manager, triage, ruler, and focus mode."""
        return json.dumps(
            tool_export_html_report(
                path=path,
                output_path=output_path,
                multi_sheet=multi_sheet,
                theme=theme,
                preset=preset,
                strict=strict,
                lang=lang,
                manual_only=manual_only,
                min_severity=min_severity,
                rules=rules,
            ),
            indent=2,
            ensure_ascii=False,
        )

    @server.tool(name="export_marked_cad")
    def export_marked_cad_tool(
        path: str,
        output_path: str,
        multi_sheet: bool = False,
        preset: PresetLiteral | None = None,
        strict: bool = False,
        lang: LangLiteral | None = None,
        manual_only: bool = False,
        min_severity: Literal["error", "warning", "info"] = "info",
        rules: list[str] | None = None,
        max_markups: int = 500,
    ) -> str:
        """Write a non-destructive CAD review copy (.dxf/.dwg) with per-rule non-printing (_DXF_DOCTOR_*) markup layers."""
        return json.dumps(
            tool_export_marked_cad(
                path=path,
                output_path=output_path,
                multi_sheet=multi_sheet,
                preset=preset,
                strict=strict,
                lang=lang,
                manual_only=manual_only,
                min_severity=min_severity,
                rules=rules,
                max_markups=max_markups,
            ),
            indent=2,
            ensure_ascii=False,
        )

    @server.tool(name="generate_demo_dxf")
    def generate_demo_dxf(
        output_dir: str,
        scenario: Literal["floorplan", "bracket", "interior"] = "floorplan",
    ) -> str:
        """Generate a synthetic broken architectural or mechanical DXF fixture."""
        return json.dumps(
            tool_generate_demo_dxf(output_dir=output_dir, scenario=scenario),
            indent=2,
            ensure_ascii=False,
        )

    @server.tool(name="check_sheets_dxf")
    def check_sheets_dxf(
        path: str,
        preset: PresetLiteral | None = None,
        strict: bool = False,
        overview_image_path: str | None = None,
        theme: Literal["blueprint", "light"] = "blueprint",
        lang: LangLiteral | None = None,
    ) -> str:
        """Auto-detect multiple sheets inside one DXF modelspace and diagnose each independently."""
        return json.dumps(
            tool_check_sheets_dxf(
                path=path,
                preset=preset,
                strict=strict,
                overview_image_path=overview_image_path,
                theme=theme,
                lang=lang,
            ),
            indent=2,
            ensure_ascii=False,
        )

    @server.tool(name="fix_sheets_dxf")
    def fix_sheets_dxf(
        path: str,
        output_path: str | None = None,
        out_dir: str | None = None,
        preset: PresetLiteral | None = None,
        strict: bool = False,
        theme: Literal["blueprint", "light"] = "blueprint",
        lang: LangLiteral | None = None,
    ) -> str:
        """Autofix a multi-sheet DXF and optionally export traffic-light overviews + zoomed sheet slices."""
        return json.dumps(
            tool_fix_sheets_dxf(
                path=path,
                output_path=output_path,
                out_dir=out_dir,
                preset=preset,
                strict=strict,
                theme=theme,
                lang=lang,
            ),
            indent=2,
            ensure_ascii=False,
        )

    @server.tool(name="diff_structural_dxf")
    def diff_structural_dxf(
        original_path: str,
        modified_path: str,
        check_all_walls: bool = False,
        preset: PresetLiteral | None = None,
        strict: bool = False,
        lang: LangLiteral | None = None,
    ) -> str:
        """Compare an original structural plan against a modified plan to flag removed/cut load-bearing elements."""
        return json.dumps(
            tool_diff_structural_dxf(
                original_path=original_path,
                modified_path=modified_path,
                check_all_walls=check_all_walls,
                preset=preset,
                strict=strict,
                lang=lang,
            ),
            indent=2,
            ensure_ascii=False,
        )

    @server.tool(name="check_batch_dxf")
    def check_batch_dxf(
        directory: str,
        preset: PresetLiteral | None = None,
        include_dwg: bool = False,
        out_dir: str | None = None,
        export_html: bool = False,
        strict: bool = False,
        lang: LangLiteral | None = None,
    ) -> str:
        """Recursively audit a folder of DXF/DWG drawings and optionally build an offline Portfolio HTML dashboard."""
        return json.dumps(
            tool_check_batch_dxf(
                directory=directory,
                preset=preset,
                include_dwg=include_dwg,
                out_dir=out_dir,
                export_html=export_html,
                strict=strict,
                lang=lang,
            ),
            indent=2,
            ensure_ascii=False,
        )

    return server


def main() -> None:
    """Start the dxf-doctor MCP stdio server."""
    server = create_server()
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
