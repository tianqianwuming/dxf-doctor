"""SARIF 2.1.0 and GitHub PR Markdown exporters for CI/CD CAD quality gates."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from dxf_doctor.catalog import RULE_BY_CODE
from dxf_doctor.i18n import resolve_lang
from dxf_doctor.models import DiagnosticReport, Issue, MultiSheetReport, Severity

RULE_DESCRIPTIONS: dict[str, tuple[str, str]] = {
    code: (meta.slug, meta.summary_en) for code, meta in RULE_BY_CODE.items()
}


def _default_version() -> str:
    from dxf_doctor import __version__

    return __version__


def _sarif_level(sev: Severity) -> str:
    if sev == Severity.ERROR:
        return "error"
    if sev == Severity.WARNING:
        return "warning"
    return "note"


def _to_uri(file_path: str, base_dir: Path | None) -> str:
    p = Path(file_path)
    if base_dir is not None:
        try:
            return p.resolve().relative_to(base_dir.resolve()).as_posix()
        except Exception:
            pass
    return p.as_posix()


def _issue_to_sarif_result(iss: Issue, uri: str) -> dict[str, Any]:
    loc_str = f"({iss.location[0]:.1f}, {iss.location[1]:.1f})"
    sheet_tag = f"[{iss.sheet_id}] " if iss.sheet_id else ""
    return {
        "ruleId": iss.rule,
        "level": _sarif_level(iss.severity),
        "message": {
            "text": f"{sheet_tag}{iss.message} [layer={iss.layer} @{loc_str}]",
        },
        "locations": [
            {
                "physicalLocation": {
                    "artifactLocation": {"uri": uri},
                    "region": {"startLine": 1, "startColumn": 1},
                }
            }
        ],
        "properties": {
            "layer": iss.layer,
            "location": [round(iss.location[0], 4), round(iss.location[1], 4)],
            "handles": list(iss.handles),
            "autofixable": iss.autofixable,
            "sheet_id": iss.sheet_id,
        },
    }


def _build_rules_descriptor(rule_ids: set[str]) -> list[dict[str, Any]]:
    rules: list[dict[str, Any]] = []
    for rid in sorted(rule_ids):
        slug, desc = RULE_DESCRIPTIONS.get(rid, (rid.lower(), f"dxf-doctor rule {rid}"))
        rules.append(
            {
                "id": rid,
                "name": slug,
                "shortDescription": {"text": desc},
            }
        )
    return rules


def reports_to_sarif(
    reports: list[DiagnosticReport],
    *,
    base_dir: Path | None = None,
    version: str | None = None,
) -> dict[str, Any]:
    """Convert one or more DiagnosticReport objects into a valid SARIF 2.1.0 document."""
    ver = version or _default_version()
    results: list[dict[str, Any]] = []
    used_rules: set[str] = set()
    for rep in reports:
        uri = _to_uri(rep.file_path, base_dir)
        for iss in rep.issues:
            used_rules.add(iss.rule)
            results.append(_issue_to_sarif_result(iss, uri))

    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "dxf-doctor",
                        "version": ver,
                        "informationUri": "https://github.com/tianqianwuming/dxf-doctor",
                        "rules": _build_rules_descriptor(used_rules),
                    }
                },
                "results": results,
            }
        ],
    }


def report_to_sarif(
    report: DiagnosticReport,
    *,
    base_dir: Path | None = None,
    version: str | None = None,
) -> dict[str, Any]:
    """Convert a single DiagnosticReport into a SARIF 2.1.0 dict."""
    return reports_to_sarif([report], base_dir=base_dir, version=version)


def multi_report_to_sarif(
    multi_report: MultiSheetReport,
    *,
    base_dir: Path | None = None,
    version: str | None = None,
) -> dict[str, Any]:
    """Convert a MultiSheetReport into a SARIF 2.1.0 dict."""
    ver = version or _default_version()
    uri = _to_uri(multi_report.file_path, base_dir)
    results: list[dict[str, Any]] = []
    used_rules: set[str] = set()
    for sh in multi_report.sheets:
        for iss in sh.issues:
            used_rules.add(iss.rule)
            results.append(_issue_to_sarif_result(iss, uri))
    for iss in multi_report.global_issues:
        used_rules.add(iss.rule)
        results.append(_issue_to_sarif_result(iss, uri))
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "dxf-doctor",
                        "version": ver,
                        "informationUri": "https://github.com/tianqianwuming/dxf-doctor",
                        "rules": _build_rules_descriptor(used_rules),
                    }
                },
                "results": results,
            }
        ],
    }


def report_to_markdown(report: DiagnosticReport, *, lang: str = "en", max_rows: int = 20) -> str:
    """Format a single DiagnosticReport as a clean GitHub PR / Step Summary Markdown report."""
    zh = resolve_lang(lang) == "zh"
    status = ("通过" if report.passed else "未通过") if zh else ("PASS" if report.passed else "FAIL")
    name = Path(report.file_path).name
    manual_cnt = sum(1 for i in report.issues if not i.autofixable)
    lines = [
        f"## DXF Doctor — `{name}` ({status} · {report.score}/100)",
        "",
    ]
    if zh:
        lines.append(
            f"- 图元数: `{report.summary.entity_count}` | 图层数: `{len(report.summary.layers)}` "
            f"| 总问题: `{len(report.issues)}`（错误 `{report.error_count}` / 警告 `{report.warning_count}` / 需人工 `{manual_cnt}`）"
        )
    else:
        lines.append(
            f"- Entities: `{report.summary.entity_count}` | Layers: `{len(report.summary.layers)}` "
            f"| Issues: `{len(report.issues)}` (errors `{report.error_count}` / warnings `{report.warning_count}` / manual `{manual_cnt}`)"
        )
    if not report.issues:
        lines.extend(["", "未发现几何或制图缺陷。" if zh else "No geometric or drafting defects detected."])
        return "\n".join(lines) + "\n"

    rc = Counter(i.rule for i in report.issues)
    top_rules = ", ".join(f"`{k}`×{v}" for k, v in rc.most_common(6))
    lines.append(f"- {'主要规则' if zh else 'Top rules'}: {top_rules}")
    lines.append("")
    if zh:
        lines.extend(["| # | 规则 | 级别 | 图层 | 处理 | 说明 |", "| :---: | :---: | :---: | :--- | :---: | :--- |"])
    else:
        lines.extend(["| # | Rule | Severity | Layer | Fix | Message |", "| :---: | :---: | :---: | :--- | :---: | :--- |"])

    for iss in report.issues[:max_rows]:
        fix_lbl = ("可自动修" if iss.autofixable else "需人工") if zh else ("autofix" if iss.autofixable else "manual")
        msg = iss.message.replace("|", "\\|")
        ly = iss.layer.replace("|", "\\|")
        lines.append(f"| #{iss.id} | `{iss.rule}` | `{iss.severity.value}` | `{ly}` | {fix_lbl} | {msg} |")
    if len(report.issues) > max_rows:
        rem = len(report.issues) - max_rows
        lines.append("")
        lines.append(f"_… 其余 {rem} 项见完整报告_" if zh else f"_… and {rem} more issue(s) in full report_")
    return "\n".join(lines) + "\n"
