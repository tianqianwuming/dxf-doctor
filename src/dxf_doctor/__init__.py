"""dxf-doctor: Geometry linter, visual diff renderer, and safe autofixer for DXF files."""

from dxf_doctor.batch import (
    BatchFileResult,
    BatchReport,
    batch_to_markdown,
    batch_to_sarif,
    diagnose_directory,
    discover_cad_files,
    export_batch_dashboard_html,
)
from dxf_doctor.cad_markup import MarkupReport, export_marked_cad
from dxf_doctor.catalog import (
    RULE_BY_CODE,
    RULE_CATALOG,
    RuleMeta,
    list_rules_catalog,
    render_toml_template,
)
from dxf_doctor.checker import diagnose, diagnose_document
from dxf_doctor.config import (
    PRESET_NAMES,
    PRESETS,
    PresetSpec,
    discover_config_file,
    load_check_config,
)
from dxf_doctor.demo import (
    build_bracket_demo,
    build_floorplan_demo,
    build_interior_demo,
    write_demo_dxf,
)
from dxf_doctor.dwg import (
    DwgBackend,
    convert_dwg_to_dxf,
    detect_dwg_backend,
    load_cad_document,
)
from dxf_doctor.fixer import fix_document, fix_file
from dxf_doctor.html_viewer import export_html_report
from dxf_doctor.i18n import resolve_lang
from dxf_doctor.models import (
    CheckConfig,
    DiagnosticReport,
    DrawingSummary,
    FixAction,
    FixReport,
    Issue,
    MultiSheetFixReport,
    MultiSheetReport,
    RenderFilter,
    ScaleProfile,
    Severity,
    SheetReport,
    filter_issues,
    sort_issues_by_priority,
)
from dxf_doctor.renderer import (
    detect_hotspots,
    render_comparison,
    render_diagnostics,
    render_hotspot_crops,
    render_sheet_diagnostics,
    render_sheet_overview,
    render_sheet_slices,
)
from dxf_doctor.sarif import (
    multi_report_to_sarif,
    report_to_markdown,
    report_to_sarif,
    reports_to_sarif,
)
from dxf_doctor.sheets import (
    detect_paperspace_layouts,
    detect_sheets,
    diagnose_sheets,
    diagnose_sheets_document,
    fix_sheets,
    fix_sheets_document,
)
from dxf_doctor.structural_diff import (
    StructuralDiffReport,
    compare_structural_documents,
    compare_structural_files,
)

__version__ = "1.0.0"

__all__ = [
    "PRESETS",
    "PRESET_NAMES",
    "RULE_BY_CODE",
    "RULE_CATALOG",
    "BatchFileResult",
    "BatchReport",
    "CheckConfig",
    "DiagnosticReport",
    "DrawingSummary",
    "DwgBackend",
    "FixAction",
    "FixReport",
    "Issue",
    "MarkupReport",
    "MultiSheetFixReport",
    "MultiSheetReport",
    "PresetSpec",
    "RenderFilter",
    "RuleMeta",
    "ScaleProfile",
    "Severity",
    "SheetReport",
    "StructuralDiffReport",
    "__version__",
    "batch_to_markdown",
    "batch_to_sarif",
    "build_bracket_demo",
    "build_floorplan_demo",
    "build_interior_demo",
    "compare_structural_documents",
    "compare_structural_files",
    "convert_dwg_to_dxf",
    "detect_dwg_backend",
    "detect_hotspots",
    "detect_paperspace_layouts",
    "detect_sheets",
    "diagnose",
    "diagnose_directory",
    "diagnose_document",
    "diagnose_sheets",
    "diagnose_sheets_document",
    "discover_cad_files",
    "discover_config_file",
    "export_batch_dashboard_html",
    "export_html_report",
    "export_marked_cad",
    "filter_issues",
    "fix_document",
    "fix_file",
    "fix_sheets",
    "fix_sheets_document",
    "list_rules_catalog",
    "load_cad_document",
    "load_check_config",
    "multi_report_to_sarif",
    "render_comparison",
    "render_diagnostics",
    "render_hotspot_crops",
    "render_sheet_diagnostics",
    "render_sheet_overview",
    "render_sheet_slices",
    "render_toml_template",
    "report_to_markdown",
    "report_to_sarif",
    "reports_to_sarif",
    "resolve_lang",
    "sort_issues_by_priority",
    "write_demo_dxf",
]
