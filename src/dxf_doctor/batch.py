"""Recursive directory / batch CAD auditing with standalone Portfolio HTML dashboard and CI exports."""

from __future__ import annotations

import html as html_lib
import json
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dxf_doctor.checker import diagnose
from dxf_doctor.dwg import detect_dwg_backend
from dxf_doctor.html_viewer import export_html_report
from dxf_doctor.i18n import resolve_lang
from dxf_doctor.models import CheckConfig, DiagnosticReport, RenderFilter
from dxf_doctor.sarif import reports_to_sarif

_SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules", ".pytest_cache", ".ruff_cache"}


@dataclass
class BatchFileResult:
    """Single file audit entry inside a BatchReport."""

    file_path: str
    rel_path: str
    report: DiagnosticReport | None = None
    error: str | None = None
    elapsed_seconds: float = 0.0
    html_rel_path: str | None = None

    @property
    def passed(self) -> bool:
        return self.error is None and self.report is not None and self.report.passed

    @property
    def score(self) -> int:
        return self.report.score if self.report is not None else 0

    @property
    def issue_count(self) -> int:
        return len(self.report.issues) if self.report is not None else 0

    @property
    def manual_count(self) -> int:
        if self.report is None:
            return 0
        return sum(1 for i in self.report.issues if not i.autofixable)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "file_path": self.file_path,
            "rel_path": self.rel_path,
            "passed": self.passed,
            "score": self.score,
            "elapsed_seconds": round(self.elapsed_seconds, 3),
        }
        if self.error is not None:
            out["error"] = self.error
        if self.html_rel_path is not None:
            out["html_report"] = self.html_rel_path
        if self.report is not None:
            out["counts"] = {
                "total": len(self.report.issues),
                "errors": self.report.error_count,
                "warnings": self.report.warning_count,
                "info": self.report.info_count,
                "autofixable": self.report.autofixable_count,
                "manual": self.manual_count,
            }
            out["entity_count"] = self.report.summary.entity_count
            out["top_rules"] = dict(Counter(i.rule for i in self.report.issues).most_common(5))
        return out


@dataclass
class BatchReport:
    """Aggregated quality gate summary across a folder or set of CAD drawings."""

    root_path: str
    files: list[BatchFileResult] = field(default_factory=list)
    elapsed_seconds: float = 0.0
    dashboard_html: str | None = None
    skipped_dwg_count: int = 0

    @property
    def total_files(self) -> int:
        return len(self.files)

    @property
    def passed_files(self) -> int:
        return sum(1 for f in self.files if f.passed)

    @property
    def failed_files(self) -> int:
        return sum(1 for f in self.files if f.error is None and not f.passed)

    @property
    def error_files(self) -> int:
        return sum(1 for f in self.files if f.error is not None)

    @property
    def total_issues(self) -> int:
        return sum(f.issue_count for f in self.files)

    @property
    def manual_issues(self) -> int:
        return sum(f.manual_count for f in self.files)

    @property
    def average_score(self) -> int:
        valid = [f.score for f in self.files if f.report is not None]
        return round(sum(valid) / len(valid)) if valid else 100

    @property
    def passed(self) -> bool:
        return self.total_files > 0 and all(f.passed for f in self.files)

    def rule_totals(self) -> dict[str, int]:
        cnt: Counter[str] = Counter()
        for f in self.files:
            if f.report is not None:
                cnt.update(i.rule for i in f.report.issues)
        return dict(cnt.most_common())

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "root_path": self.root_path,
            "passed": self.passed,
            "average_score": self.average_score,
            "total_files": self.total_files,
            "passed_files": self.passed_files,
            "failed_files": self.failed_files,
            "error_files": self.error_files,
            "total_issues": self.total_issues,
            "manual_issues": self.manual_issues,
            "rule_totals": self.rule_totals(),
            "elapsed_seconds": round(self.elapsed_seconds, 3),
            "skipped_dwg_count": self.skipped_dwg_count,
            "files": [f.to_dict() for f in self.files],
        }
        if self.dashboard_html is not None:
            out["dashboard_html"] = self.dashboard_html
        return out

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)


def _slugify(rel: str, idx: int) -> str:
    stem = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff-]+", "_", rel).strip("_")
    return f"{idx:03d}_{stem[:60]}"


def discover_cad_files(
    target: str | Path,
    *,
    include_dwg: bool = False,
    recursive: bool = True,
) -> tuple[Path, list[Path]]:
    """Collect .dxf (and optionally .dwg) files from a directory or single path."""
    p = Path(target).resolve()
    if p.is_file():
        return p.parent, [p]
    if not p.is_dir():
        raise FileNotFoundError(str(target))

    allowed = {".dxf"}
    if include_dwg and detect_dwg_backend() is not None:
        allowed.add(".dwg")

    it = p.rglob("*") if recursive else p.glob("*")
    found: list[Path] = []
    for cand in it:
        if not cand.is_file():
            continue
        if any(part in _SKIP_DIRS for part in cand.relative_to(p).parts[:-1]):
            continue
        if cand.suffix.lower() in allowed:
            found.append(cand)
    found.sort()
    return p, found


def batch_to_markdown(batch: BatchReport, *, lang: str = "en") -> str:
    """Format a BatchReport as a crisp GitHub PR / Actions Step Summary Markdown table."""
    zh = resolve_lang(lang) == "zh"
    status = ("通过" if batch.passed else "未通过") if zh else ("PASS" if batch.passed else "FAIL")
    title = (
        f"## DXF Doctor 批量图纸体检报告 ({status} · 平均 {batch.average_score}/100)"
        if zh
        else f"## DXF Doctor Batch Audit ({status} · Avg {batch.average_score}/100)"
    )
    lines = [title, ""]
    if zh:
        lines.append(
            f"- 扫描图纸: `{batch.total_files}` 份（通过 `{batch.passed_files}` / 未通过 `{batch.failed_files}` / 读取异常 `{batch.error_files}`）"
            f" | 总问题: `{batch.total_issues}`（需人工 `{batch.manual_issues}`）| 耗时 `{batch.elapsed_seconds:.2f}s`"
        )
    else:
        lines.append(
            f"- Drawings: `{batch.total_files}` (passed `{batch.passed_files}` / failed `{batch.failed_files}` / errors `{batch.error_files}`)"
            f" | Total issues: `{batch.total_issues}` (manual `{batch.manual_issues}`) | `{batch.elapsed_seconds:.2f}s`"
        )
    rt = batch.rule_totals()
    if rt:
        top_str = ", ".join(f"`{k}`×{v}" for k, v in list(rt.items())[:8])
        lines.append(f"- {'高频规则' if zh else 'Top rules'}: {top_str}")
    lines.append("")
    if zh:
        lines.extend(["| 图纸 | 状态 | 评分 | 错误 | 警告 | 需人工 | 重点规则 |", "| :--- | :---: | :---: | :---: | :---: | :---: | :--- |"])
    else:
        lines.extend(["| Drawing | Status | Score | Errors | Warnings | Manual | Top Rules |", "| :--- | :---: | :---: | :---: | :---: | :---: | :--- |"])

    for f in batch.files:
        name = f.rel_path.replace("|", "\\|")
        if f.error is not None:
            st = "读取失败" if zh else "ERROR"
            lines.append(f"| `{name}` | {st} | — | — | — | — | `{f.error[:60]}` |")
            continue
        assert f.report is not None
        st = ("通过" if f.passed else "未通过") if zh else ("PASS" if f.passed else "FAIL")
        top_r = ", ".join(f"`{k}`×{v}" for k, v in Counter(i.rule for i in f.report.issues).most_common(3)) or "—"
        lines.append(
            f"| `{name}` | {st} | {f.score}/100 | {f.report.error_count} | {f.report.warning_count} | {f.manual_count} | {top_r} |"
        )
    return "\n".join(lines) + "\n"


def batch_to_sarif(batch: BatchReport, *, version: str | None = None) -> dict[str, Any]:
    """Export all successful file reports in a BatchReport as a single SARIF 2.1.0 artifact."""
    reps = [f.report for f in batch.files if f.report is not None]
    return reports_to_sarif(reps, base_dir=Path(batch.root_path), version=version)


def export_batch_dashboard_html(
    batch: BatchReport,
    output_path: str | Path,
    *,
    lang: str = "en",
) -> Path:
    """Write a standalone offline Portfolio HTML dashboard linking to each file's interactive report."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    zh = resolve_lang(lang) == "zh"

    rows_html: list[str] = []
    for f in batch.files:
        rel_esc = html_lib.escape(f.rel_path)
        if f.error is not None:
            err_esc = html_lib.escape(f.error[:120])
            rows_html.append(
                f'<tr data-status="fail"><td><strong>{rel_esc}</strong></td>'
                f'<td><span class="badge err">{"读取异常" if zh else "ERROR"}</span></td>'
                f'<td colspan="5" style="color:var(--err)">{err_esc}</td><td>—</td></tr>'
            )
            continue
        assert f.report is not None
        st_cls = "ok" if f.passed else "err"
        st_txt = ("通过" if f.passed else "未通过") if zh else ("PASS" if f.passed else "FAIL")
        rules_str = ", ".join(f"{k}×{v}" for k, v in Counter(i.rule for i in f.report.issues).most_common(3)) or "—"
        if f.html_rel_path:
            link_cell = f'<a class="open-btn" href="{html_lib.escape(f.html_rel_path)}">{"打开交互体检" if zh else "Open Studio"} &rarr;</a>'
        else:
            link_cell = "—"
        rows_html.append(
            f'<tr data-status="{"pass" if f.passed else "fail"}">'
            f"<td><strong>{rel_esc}</strong><div class=\"sub\">{f.report.summary.entity_count} ents · {f.elapsed_seconds:.2f}s</div></td>"
            f'<td><span class="badge {st_cls}">{st_txt}</span></td>'
            f'<td><strong>{f.score}</strong>/100</td>'
            f'<td style="color:var(--err)">{f.report.error_count}</td>'
            f'<td style="color:var(--warn)">{f.report.warning_count}</td>'
            f'<td><strong>{f.manual_count}</strong></td>'
            f'<td class="mono">{html_lib.escape(rules_str)}</td>'
            f"<td>{link_cell}</td></tr>"
        )

    rule_totals = batch.rule_totals()
    max_rc = max(rule_totals.values(), default=1)
    bars_html: list[str] = []
    for rule, cnt in list(rule_totals.items())[:10]:
        pct = max(4, round((cnt / max_rc) * 100))
        bars_html.append(
            f'<div class="bar-row"><span class="mono">{html_lib.escape(rule)}</span>'
            f'<div class="bar-track"><div class="bar-fill" style="width:{pct}%"></div></div>'
            f'<span class="mono">{cnt}</span></div>'
        )
    if not bars_html:
        bars_html.append(f'<div style="color:var(--ok)">{"全部图纸零缺陷！" if zh else "Zero defects across all drawings!"}</div>')

    page_title = "DXF Doctor — 项目批量图纸体检总览" if zh else "DXF Doctor — Batch CAD Portfolio Audit"
    status_badge = (
        f'<span class="badge {"ok" if batch.passed else "err"}">'
        f'{"全部通过" if (zh and batch.passed) else ("存在未通过" if zh else ("ALL PASS" if batch.passed else "FAILURES"))}'
        f"</span>"
    )
    html_content = f"""<!DOCTYPE html>
<html lang="{"zh-CN" if zh else "en"}">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<meta name="color-scheme" content="dark" />
<title>{html_lib.escape(page_title)}</title>
<style>
:root {{
  --bg: #090f1a; --panel: #0f172a; --card: #131f36; --border: #23324d;
  --text: #f1f5f9; --muted: #94a3b8; --accent: #38bdf8;
  --ok: #10b981; --err: #f43f5e; --warn: #f59e0b;
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0; padding: 28px 36px; background: var(--bg); color: var(--text);
  font-family: "Microsoft YaHei", "PingFang SC", system-ui, sans-serif; font-size: 13.5px;
}}
.wrap {{ max-width: 1240px; margin: 0 auto; }}
header {{ display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 22px; }}
h1 {{ margin: 0; font-size: 21px; letter-spacing: 0.3px; }}
h1 span {{ color: var(--accent); }}
.sub {{ font-size: 11.5px; color: var(--muted); margin-top: 2px; }}
.kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; margin-bottom: 20px; }}
.kpi {{ background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; }}
.kpi-val {{ font-size: 26px; font-weight: 800; margin-top: 4px; }}
.grid {{ display: grid; grid-template-columns: 1fr 310px; gap: 16px; align-items: start; }}
@media (max-width: 960px) {{ .grid {{ grid-template-columns: 1fr; }} }}
.card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 16px; }}
table {{ width: 100%; border-collapse: collapse; }}
th, td {{ text-align: left; padding: 10px 8px; border-bottom: 1px solid var(--border); }}
th {{ font-size: 11.5px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.4px; white-space: nowrap; }}
tr:hover td {{ background: rgba(56, 189, 248, 0.05); }}
.badge {{ display: inline-block; padding: 3px 9px; border-radius: 999px; font-weight: 700; font-size: 11.5px; white-space: nowrap; }}
.badge.ok {{ background: rgba(16,185,129,0.18); color: var(--ok); border: 1px solid rgba(16,185,129,0.4); }}
.badge.err {{ background: rgba(244,63,94,0.18); color: var(--err); border: 1px solid rgba(244,63,94,0.4); }}
.mono {{ font-family: ui-monospace, Consolas, monospace; font-size: 12px; }}
.open-btn {{
  display: inline-block; padding: 5px 10px; border-radius: 6px; text-decoration: none;
  background: rgba(56,189,248,0.14); color: var(--accent); border: 1px solid rgba(56,189,248,0.35);
  font-weight: 600; font-size: 12px; white-space: nowrap;
}}
.open-btn:hover {{ background: var(--accent); color: #090f1a; }}
.bar-row {{ display: grid; grid-template-columns: 62px 1fr 44px; align-items: center; gap: 8px; margin-bottom: 8px; }}
.bar-track {{ height: 9px; background: var(--card); border-radius: 99px; overflow: hidden; }}
.bar-fill {{ height: 100%; background: linear-gradient(90deg, var(--accent), var(--err)); border-radius: 99px; }}
.toolbar {{ display: flex; gap: 8px; margin-bottom: 12px; }}
.toolbar input {{
  flex: 1; background: var(--card); border: 1px solid var(--border); color: var(--text);
  border-radius: 7px; padding: 7px 10px; font-size: 13px;
}}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>DXF <span>DOCTOR</span> · {"项目批量图纸体检总览" if zh else "Batch CAD Portfolio Audit"}</h1>
      <div class="sub">{html_lib.escape(batch.root_path)} · {batch.elapsed_seconds:.2f}s</div>
    </div>
    {status_badge}
  </header>
  <section class="kpis">
    <div class="kpi"><div class="sub">{"平均健康分" if zh else "Avg Health Score"}</div><div class="kpi-val">{batch.average_score}/100</div></div>
    <div class="kpi"><div class="sub">{"通过 / 总图纸" if zh else "Passed / Total"}</div><div class="kpi-val" style="color:var(--ok)">{batch.passed_files} / {batch.total_files}</div></div>
    <div class="kpi"><div class="sub">{"问题总数" if zh else "Total Issues"}</div><div class="kpi-val" style="color:var(--warn)">{batch.total_issues}</div></div>
    <div class="kpi"><div class="sub">{"需人工复核" if zh else "Manual Review"}</div><div class="kpi-val" style="color:var(--err)">{batch.manual_issues}</div></div>
  </section>
  <div class="grid">
    <div class="card">
      <div class="toolbar"><input id="q" type="search" placeholder="{"按文件名筛选..." if zh else "Filter drawings by filename..."}" /></div>
      <table>
        <thead><tr>
          <th>{"图纸文件" if zh else "Drawing"}</th>
          <th>{"状态" if zh else "Status"}</th>
          <th>{"评分" if zh else "Score"}</th>
          <th>{"错误" if zh else "Err"}</th>
          <th>{"警告" if zh else "Warn"}</th>
          <th>{"人工" if zh else "Manual"}</th>
          <th>{"高频规则" if zh else "Top Rules"}</th>
          <th>{"交互审图" if zh else "Studio"}</th>
        </tr></thead>
        <tbody id="rows">{"".join(rows_html)}</tbody>
      </table>
    </div>
    <div class="card">
      <h3 style="margin:0 0 12px;font-size:14px">{"全项目规则分布 Top 10" if zh else "Top Rules Across Project"}</h3>
      {"".join(bars_html)}
    </div>
  </div>
</div>
<script>
document.getElementById("q").addEventListener("input", (e) => {{
  const term = e.target.value.trim().toLowerCase();
  for (const tr of document.querySelectorAll("#rows tr")) {{
    tr.style.display = !term || tr.textContent.toLowerCase().includes(term) ? "" : "none";
  }}
}});
</script>
</body>
</html>
"""
    out.write_text(html_content, encoding="utf-8")
    return out


def diagnose_directory(
    target: str | Path,
    *,
    config: CheckConfig | None = None,
    include_dwg: bool = False,
    recursive: bool = True,
    out_dir: str | Path | None = None,
    export_html: bool = False,
    render_filter: RenderFilter | None = None,
    theme_name: str = "blueprint",
) -> BatchReport:
    """Audit all CAD drawings under target directory and optionally build an offline HTML portfolio site."""
    t_all = time.perf_counter()
    cfg = config or CheckConfig()
    root, files = discover_cad_files(target, include_dwg=include_dwg, recursive=recursive)
    skipped_dwg_count = 0
    if not include_dwg and root.is_dir():
        it = root.rglob("*") if recursive else root.glob("*")
        for cand in it:
            if (
                cand.is_file()
                and cand.suffix.lower() == ".dwg"
                and not any(part in _SKIP_DIRS for part in cand.relative_to(root).parts[:-1])
            ):
                skipped_dwg_count += 1

    out_root = Path(out_dir) if out_dir else None
    if out_root is not None:
        out_root.mkdir(parents=True, exist_ok=True)
        if export_html:
            (out_root / "files").mkdir(parents=True, exist_ok=True)

    results: list[BatchFileResult] = []
    for idx, fpath in enumerate(files, start=1):
        rel = fpath.relative_to(root).as_posix()
        t0 = time.perf_counter()
        try:
            rep = diagnose(fpath, config=cfg)
            html_rel: str | None = None
            if out_root is not None and export_html:
                slug = _slugify(rel, idx)
                html_rel = f"files/{slug}.html"
                export_html_report(
                    fpath,
                    out_root / html_rel,
                    report=rep,
                    config=cfg,
                    render_filter=render_filter,
                    theme_name=theme_name,
                )
            results.append(
                BatchFileResult(
                    file_path=str(fpath),
                    rel_path=rel,
                    report=rep,
                    elapsed_seconds=time.perf_counter() - t0,
                    html_rel_path=html_rel,
                )
            )
        except Exception as exc:
            detail = str(exc).strip() or f"{type(exc).__name__}: failed to parse CAD file"
            results.append(
                BatchFileResult(
                    file_path=str(fpath),
                    rel_path=rel,
                    error=detail,
                    elapsed_seconds=time.perf_counter() - t0,
                )
            )

    batch = BatchReport(
        root_path=str(root),
        files=results,
        elapsed_seconds=time.perf_counter() - t_all,
        skipped_dwg_count=skipped_dwg_count,
    )
    if out_root is not None:
        (out_root / "batch_report.json").write_text(batch.to_json(), encoding="utf-8")
        if export_html:
            dash = export_batch_dashboard_html(batch, out_root / "index.html", lang=cfg.lang)
            batch.dashboard_html = str(dash)
    return batch
