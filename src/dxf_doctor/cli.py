"""Command-line interface for dxf-doctor."""

from __future__ import annotations

import argparse
import contextlib
import importlib.metadata
import json
import os
import platform
import sys
from pathlib import Path

from dxf_doctor import __version__
from dxf_doctor.batch import (
    BatchReport,
    batch_to_markdown,
    batch_to_sarif,
    diagnose_directory,
)
from dxf_doctor.cad_markup import export_marked_cad
from dxf_doctor.catalog import list_rules_catalog, render_toml_template
from dxf_doctor.checker import diagnose
from dxf_doctor.config import PRESET_NAMES, discover_config_file, load_check_config
from dxf_doctor.demo import write_demo_dxf
from dxf_doctor.dwg import detect_dwg_backend
from dxf_doctor.fixer import fix_file
from dxf_doctor.html_viewer import export_html_report
from dxf_doctor.i18n import resolve_lang, severity_label, ui_text
from dxf_doctor.models import (
    CheckConfig,
    DiagnosticReport,
    FixReport,
    MultiSheetFixReport,
    MultiSheetReport,
    RenderFilter,
)
from dxf_doctor.renderer import (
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
from dxf_doctor.sheets import diagnose_sheets, fix_sheets
from dxf_doctor.structural_diff import StructuralDiffReport, compare_structural_files


def _build_render_filter(args: argparse.Namespace) -> RenderFilter:
    raw_rules = getattr(args, "rules", None)
    rules = [r.strip().upper() for r in raw_rules.split(",") if r.strip()] if raw_rules else None
    return RenderFilter.from_options(
        min_severity=getattr(args, "min_severity", "info") or "info",
        rules=rules,
        manual_only=bool(getattr(args, "manual_only", False)),
        max_pins=int(getattr(args, "max_pins", 12)),
        cluster=not bool(getattr(args, "no_cluster", False)),
    )


def _build_config(args: argparse.Namespace, *, target_override: str | None = None) -> CheckConfig:
    ignore = {r.strip().upper() for r in args.ignore.split(",") if r.strip()} if getattr(args, "ignore", None) else set()
    only = (
        {r.strip().upper() for r in args.only.split(",") if r.strip()}
        if getattr(args, "only", None)
        else None
    )
    raw_file = getattr(args, "file", None)
    first_file = raw_file[0] if isinstance(raw_file, list) and raw_file else (raw_file if isinstance(raw_file, str) else None)
    target = target_override or first_file or getattr(args, "path", None) or getattr(args, "original", None)
    cli_lang = getattr(args, "lang", None)
    env_lang = os.environ.get("DXF_DOCTOR_LANG", "").strip()
    effective_lang = cli_lang or (env_lang if env_lang in ("en", "zh", "auto") else None)
    return load_check_config(
        target_path=target,
        config_path=getattr(args, "config", None),
        preset=getattr(args, "preset", None),
        strict=True if getattr(args, "strict", False) else None,
        gap_tol=getattr(args, "gap_tol", None),
        snap_tol=getattr(args, "snap_tol", None),
        ignore_rules=ignore or None,
        only_rules=only,
        lang=effective_lang,
    )


def _ensure_safe_stdio() -> None:
    """Prevent UnicodeEncodeError in minimal ASCII/CP1252/GBK terminals or CI pipes."""
    for stream in (sys.stdout, sys.stderr):
        enc = getattr(stream, "encoding", None) or "utf-8"
        try:
            "—·中文°".encode(enc)
        except Exception:
            reconf = getattr(stream, "reconfigure", None)
            if callable(reconf):
                with contextlib.suppress(Exception):
                    reconf(errors="replace")


def _print_report(report: DiagnosticReport, lang: str = "en") -> None:
    status = ui_text("pass" if report.passed else "fail", lang)
    print(f"DXF Doctor v{__version__} - {report.file_path}")
    print(
        ui_text(
            "cli_status_line",
            lang,
            status=status,
            score=report.score,
            ents=report.summary.entity_count,
            layers=len(report.summary.layers),
        )
    )
    if report.scale is not None:
        print(
            ui_text(
                "cli_scale_line",
                lang,
                w=report.scale.width,
                h=report.scale.height,
                unit=report.scale.unit_name,
                gap=report.scale.gap_tol,
                snap=report.scale.snap_tol,
            )
        )
    if not report.issues:
        print(ui_text("cli_no_issues", lang))
        return
    print(
        ui_text(
            "cli_issues_summary",
            lang,
            total=len(report.issues),
            err=report.error_count,
            warn=report.warning_count,
            info=report.info_count,
            fix=report.autofixable_count,
        )
    )
    for iss in report.issues:
        fix_tag = ui_text("cli_autofix_tag", lang) if iss.autofixable else ""
        sev_txt = severity_label(iss.severity, lang)
        print(
            f"  #{iss.id:<2} [{sev_txt:<7}] {iss.rule} "
            f"({iss.location[0]:.1f}, {iss.location[1]:.1f}): {iss.message}{fix_tag}"
        )


def _print_fix_report(rep: FixReport, lang: str = "en") -> None:
    status = ui_text("pass" if rep.after.passed else "fail", lang)
    print(ui_text("cli_fix_header", lang, src=rep.input_path, dst=rep.output_path))
    print(
        ui_text(
            "cli_fix_summary",
            lang,
            status=status,
            s1=rep.before.score,
            s2=rep.after.score,
            i1=len(rep.before.issues),
            i2=len(rep.after.issues),
            acts=len(rep.actions),
        )
    )
    for idx, act in enumerate(rep.actions, start=1):
        print(f"  {idx:>2}. [{act.rule}] {act.action}: {act.description}")
    if rep.after.issues:
        print(ui_text("cli_remaining", lang))
        for iss in rep.after.issues:
            sev_txt = severity_label(iss.severity, lang)
            print(f"  #{iss.id:<2} [{sev_txt:<7}] {iss.rule}: {iss.message}")


def _print_multi_report(rep: MultiSheetReport, lang: str = "en") -> None:
    status = ui_text("pass" if rep.passed else "fail", lang)
    print(ui_text("cli_multi_header", lang, ver=__version__, path=rep.file_path))
    print(
        ui_text(
            "cli_multi_summary",
            lang,
            status=status,
            score=rep.overall_score,
            p=rep.passed_sheets,
            n=rep.sheet_count,
            iss=rep.total_issues,
            ents=rep.summary.entity_count,
            sec=rep.elapsed_seconds,
        )
    )
    for sh in rep.sheets:
        st = ui_text("pass" if sh.passed else "fail", lang)
        sc_str = f"{sh.scale.width:.0f}x{sh.scale.height:.0f}" if sh.scale else "-"
        print(
            f"  {sh.sheet_id} [{st}] {sh.score:>3}/100 | "
            f"{sh.title:<20} | {sh.entity_count:>4} | {sc_str:<11} | "
            f"{len(sh.issues)}"
        )
        for iss in sh.issues:
            fix_tag = ui_text("cli_autofix_tag", lang) if iss.autofixable else ""
            sev_txt = severity_label(iss.severity, lang)
            print(f"       #{iss.id:<2} [{sev_txt:<7}] {iss.rule}: {iss.message}{fix_tag}")
    if rep.global_issues:
        print(ui_text("cli_global_issues", lang))
        for iss in rep.global_issues:
            sev_txt = severity_label(iss.severity, lang)
            print(f"  [GLOBAL] [{sev_txt:<7}] {iss.rule}: {iss.message}")


def _print_multi_fix_report(rep: MultiSheetFixReport, lang: str = "en") -> None:
    status = ui_text("pass" if rep.after.passed else "fail", lang)
    print(ui_text("cli_multi_fix_header", lang, src=rep.input_path, dst=rep.output_path))
    print(
        ui_text(
            "cli_multi_fix_summary",
            lang,
            status=status,
            s1=rep.before.overall_score,
            s2=rep.after.overall_score,
            p1=rep.before.passed_sheets,
            p2=rep.after.passed_sheets,
            n=rep.before.sheet_count,
            i1=rep.before.total_issues,
            i2=rep.after.total_issues,
            acts=len(rep.actions),
            sec=rep.elapsed_seconds,
        )
    )
    after_map = {s.sheet_id: s for s in rep.after.sheets}
    for sh_b in rep.before.sheets:
        sh_a = after_map.get(sh_b.sheet_id)
        if not sh_b.issues and (sh_a is None or not sh_a.issues):
            continue
        a_score = sh_a.score if sh_a else sh_b.score
        a_cnt = len(sh_a.issues) if sh_a else 0
        print(
            f"  {sh_b.sheet_id} ({sh_b.title}): "
            f"{sh_b.score} -> {a_score}/100 | {len(sh_b.issues)} -> {a_cnt}"
        )


def _print_diff_report(rep: StructuralDiffReport, lang: str = "en") -> None:
    status = ui_text("pass" if rep.passed else "fail", lang)
    print(ui_text("cli_diff_header", lang, orig=rep.original_path, mod=rep.modified_path))
    print(
        ui_text(
            "cli_diff_summary",
            lang,
            status=status,
            score=rep.score,
            chk=rep.checked_segments,
            ok=rep.intact_segments,
            bad=rep.compromised_segments,
        )
    )
    if not rep.issues:
        print(ui_text("cli_diff_clean", lang))
        return
    for iss in rep.issues:
        sev_txt = severity_label(iss.severity, lang)
        print(
            f"  #{iss.id:<2} [{sev_txt:<7}] {iss.rule} "
            f"({iss.location[0]:.1f}, {iss.location[1]:.1f}): {iss.message}"
        )


def _cmd_diff(args: argparse.Namespace) -> int:
    cfg = _build_config(args)
    rep = compare_structural_files(
        args.original,
        args.modified,
        config=cfg,
        check_all_walls=bool(args.all_walls),
    )
    img_out: Path | None = None
    if args.image:
        base_diag = diagnose(args.original, config=CheckConfig(include_hidden_layers=cfg.include_hidden_layers, lang=cfg.lang))
        base_diag.issues = list(rep.issues)
        base_diag.score = rep.score
        base_diag.passed = rep.passed
        img_out = render_diagnostics(
            args.original,
            args.image,
            report=base_diag,
            config=cfg,
            theme_name=args.theme,
            dpi=args.dpi,
        )
    if args.json:
        payload = rep.to_dict()
        if img_out is not None:
            payload["image"] = str(img_out)
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        _print_diff_report(rep, cfg.lang)
        if img_out is not None:
            print(ui_text("cli_diag_saved", cfg.lang, path=img_out))
    return 0 if rep.passed else 1


def _cmd_sheets(args: argparse.Namespace) -> int:
    files = list(args.file) if isinstance(args.file, list) else [str(args.file)]
    if len(files) > 1:
        if args.fix:
            raise ValueError("`dxf-doctor sheets --fix` accepts a single file at a time.")
        all_passed = True
        reports = []
        for idx, fpath in enumerate(files):
            cfg_i = _build_config(args, target_override=fpath)
            rep_i = diagnose_sheets(fpath, config=cfg_i)
            reports.append(rep_i)
            if not rep_i.passed:
                all_passed = False
            if not args.json:
                if idx > 0:
                    print("")
                _print_multi_report(rep_i, cfg_i.lang)
        if args.json:
            print(json.dumps([r.to_dict() for r in reports], indent=2, ensure_ascii=False))
        return 0 if all_passed else 1

    single_file = files[0]
    cfg = _build_config(args, target_override=single_file)
    rf = _build_render_filter(args)
    out_dir = Path(args.out_dir) if args.out_dir else None
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)

    if args.fix:
        fixed_dxf = args.output or (str(out_dir / f"{Path(single_file).stem}_fixed.dxf") if out_dir else None)
        rep = fix_sheets(single_file, output_path=fixed_dxf, config=cfg)
        overview_before: Path | None = None
        overview_after: Path | None = None
        slices: list[Path] = []
        html_out: Path | None = None
        markup_rep_fix = None
        sarif_out_fix: Path | None = None
        if out_dir is not None:
            overview_before = render_sheet_overview(
                rep.input_path,
                rep.before,
                out_dir / "overview_before.png",
                config=cfg,
                theme_name=args.theme,
                dpi=args.dpi,
            )
            overview_after = render_sheet_overview(
                rep.output_path,
                rep.after,
                out_dir / "overview_after.png",
                config=cfg,
                theme_name=args.theme,
                dpi=args.dpi,
            )
            slices = render_sheet_slices(
                rep.input_path,
                rep.output_path,
                rep,
                out_dir / "slices",
                config=cfg,
                render_filter=rf,
                theme_name=args.theme,
                dpi=args.dpi,
                only_affected=not args.all_sheets,
            )
            if args.html:
                html_out = export_html_report(
                    rep.input_path,
                    out_dir / "report_compare.html",
                    multi_report=rep.before,
                    after_path=rep.output_path,
                    fix_report=rep,
                    config=cfg,
                    render_filter=rf,
                    theme_name=args.theme,
                )
            (out_dir / "report.json").write_text(rep.to_json(), encoding="utf-8")

        if args.html_out and html_out is None:
            html_out = export_html_report(
                rep.input_path,
                args.html_out,
                multi_report=rep.before,
                after_path=rep.output_path,
                fix_report=rep,
                config=cfg,
                render_filter=rf,
                theme_name=args.theme,
            )
        if args.markup:
            markup_rep_fix = export_marked_cad(
                rep.output_path,
                args.markup,
                multi_report=rep.after,
                config=cfg,
                render_filter=rf,
            )
        if getattr(args, "sarif", None):
            sarif_out_fix = Path(args.sarif)
            sarif_out_fix.parent.mkdir(parents=True, exist_ok=True)
            sarif_out_fix.write_text(
                json.dumps(multi_report_to_sarif(rep.after, version=__version__), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )

        if args.json:
            payload = rep.to_dict()
            if out_dir is not None:
                payload["overview_before"] = str(overview_before)
                payload["overview_after"] = str(overview_after)
                payload["sheet_slices"] = [str(s) for s in slices]
            if html_out is not None:
                payload["html_report"] = str(html_out)
            if markup_rep_fix is not None:
                payload["markup"] = markup_rep_fix.to_dict()
            if sarif_out_fix is not None:
                payload["sarif"] = str(sarif_out_fix)
            print(json.dumps(payload, indent=2, ensure_ascii=False))
        else:
            _print_multi_fix_report(rep, cfg.lang)
            if out_dir is not None:
                print(ui_text("cli_overviews_saved", cfg.lang, b=overview_before, a=overview_after))
                print(ui_text("cli_slices_saved", cfg.lang, n=len(slices), dir=out_dir / "slices"))
            if html_out is not None:
                print(ui_text("cli_html_saved", cfg.lang, path=html_out))
            if markup_rep_fix is not None:
                print(
                    ui_text(
                        "cli_markup_saved",
                        cfg.lang,
                        path=markup_rep_fix.output_path,
                        count=markup_rep_fix.markup_count,
                        layers=len(markup_rep_fix.layers_created),
                    )
                )
            if sarif_out_fix is not None:
                print(ui_text("cli_sarif_saved", cfg.lang, path=sarif_out_fix))
        return 0 if rep.after.passed else 1

    rep_check = diagnose_sheets(single_file, config=cfg)
    overview_img: Path | None = None
    check_slices: list[Path] = []
    html_out_check: Path | None = None
    markup_rep = None

    if out_dir is not None:
        overview_img = render_sheet_overview(
            single_file,
            rep_check,
            out_dir / "overview.png",
            config=cfg,
            theme_name=args.theme,
            dpi=args.dpi,
        )
        if args.slices or args.hotspots:
            check_slices = render_sheet_diagnostics(
                single_file,
                rep_check,
                out_dir / "slices",
                config=cfg,
                render_filter=rf,
                theme_name=args.theme,
                dpi=args.dpi,
                only_affected=not args.all_sheets,
                include_hotspots=bool(args.hotspots),
            )
        if args.html:
            html_out_check = export_html_report(
                single_file,
                out_dir / "report.html",
                multi_report=rep_check,
                config=cfg,
                render_filter=rf,
                theme_name=args.theme,
            )
        (out_dir / "report.json").write_text(rep_check.to_json(), encoding="utf-8")
    elif args.html_out:
        html_out_check = export_html_report(
            single_file,
            args.html_out,
            multi_report=rep_check,
            config=cfg,
            render_filter=rf,
            theme_name=args.theme,
        )

    if args.markup:
        markup_rep = export_marked_cad(
            single_file,
            args.markup,
            multi_report=rep_check,
            config=cfg,
            render_filter=rf,
        )

    sarif_out: Path | None = None
    if getattr(args, "sarif", None):
        sarif_out = Path(args.sarif)
        sarif_out.parent.mkdir(parents=True, exist_ok=True)
        sarif_out.write_text(
            json.dumps(multi_report_to_sarif(rep_check, version=__version__), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    if args.json:
        payload = rep_check.to_dict()
        if overview_img is not None:
            payload["overview_image"] = str(overview_img)
        if check_slices:
            payload["sheet_slices"] = [str(s) for s in check_slices]
        if html_out_check is not None:
            payload["html_report"] = str(html_out_check)
        if markup_rep is not None:
            payload["markup"] = markup_rep.to_dict()
        if sarif_out is not None:
            payload["sarif"] = str(sarif_out)
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        _print_multi_report(rep_check, cfg.lang)
        if overview_img is not None:
            print(ui_text("cli_overview_saved", cfg.lang, path=overview_img))
        if check_slices:
            print(ui_text("cli_sheet_slices_check_saved", cfg.lang, n=len(check_slices), dir=(out_dir / "slices") if out_dir else "."))
        if html_out_check is not None:
            print(ui_text("cli_html_saved", cfg.lang, path=html_out_check))
        if markup_rep is not None:
            print(
                ui_text(
                    "cli_markup_saved",
                    cfg.lang,
                    path=markup_rep.output_path,
                    count=markup_rep.markup_count,
                    layers=len(markup_rep.layers_created),
                )
            )
        if sarif_out is not None:
            print(ui_text("cli_sarif_saved", cfg.lang, path=sarif_out))
    return 0 if rep_check.passed else 1


def _cmd_check(args: argparse.Namespace) -> int:
    files = list(args.file) if isinstance(args.file, list) else [str(args.file)]
    if len(files) == 1:
        cfg = _build_config(args, target_override=files[0])
        report = diagnose(files[0], config=cfg)
        if args.report_out:
            out_p = Path(args.report_out)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(report.to_json(), encoding="utf-8")
        if getattr(args, "sarif", None):
            sp = Path(args.sarif)
            sp.parent.mkdir(parents=True, exist_ok=True)
            sp.write_text(
                json.dumps(report_to_sarif(report, version=__version__), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        if getattr(args, "markdown", None):
            mp = Path(args.markdown)
            mp.parent.mkdir(parents=True, exist_ok=True)
            mp.write_text(report_to_markdown(report, lang=cfg.lang), encoding="utf-8")
        if args.json:
            print(report.to_json())
        else:
            _print_report(report, cfg.lang)
            if getattr(args, "sarif", None):
                print(ui_text("cli_sarif_saved", cfg.lang, path=args.sarif))
            if getattr(args, "markdown", None):
                print(ui_text("cli_markdown_saved", cfg.lang, path=args.markdown))
        return 0 if report.passed else 1

    # Multi-file mode (e.g. `dxf-doctor check a.dxf b.dxf` or pre-commit staged files)
    reports: list[DiagnosticReport] = []
    last_lang = "en"
    for idx, fpath in enumerate(files):
        cfg_i = _build_config(args, target_override=fpath)
        last_lang = cfg_i.lang
        rep_i = diagnose(fpath, config=cfg_i)
        reports.append(rep_i)
        if not args.json:
            if idx > 0:
                print("")
            _print_report(rep_i, cfg_i.lang)

    if args.report_out:
        out_p = Path(args.report_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps([r.to_dict() for r in reports], indent=2, ensure_ascii=False), encoding="utf-8")
    if getattr(args, "sarif", None):
        sp = Path(args.sarif)
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(
            json.dumps(reports_to_sarif(reports, version=__version__), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
    if getattr(args, "markdown", None):
        mp = Path(args.markdown)
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_text(
            "\n---\n\n".join(report_to_markdown(r, lang=last_lang) for r in reports),
            encoding="utf-8",
        )
    if args.json:
        print(json.dumps([r.to_dict() for r in reports], indent=2, ensure_ascii=False))
    else:
        if getattr(args, "sarif", None):
            print(ui_text("cli_sarif_saved", last_lang, path=args.sarif))
        if getattr(args, "markdown", None):
            print(ui_text("cli_markdown_saved", last_lang, path=args.markdown))
    return 0 if all(r.passed for r in reports) else 1


def _cmd_fix(args: argparse.Namespace) -> int:
    cfg = _build_config(args)
    rep = fix_file(args.file, output_path=args.output, config=cfg)
    if args.compare_image:
        render_comparison(
            rep.input_path,
            rep.output_path,
            rep,
            args.compare_image,
            config=cfg,
            theme_name=args.theme,
            dpi=args.dpi,
        )
    html_out: Path | None = None
    if getattr(args, "html", None):
        html_out = export_html_report(
            rep.input_path,
            args.html,
            report=rep.before,
            after_path=rep.output_path,
            fix_report=rep,
            config=cfg,
            theme_name=args.theme,
        )
    if args.json:
        payload = rep.to_dict()
        if html_out is not None:
            payload["html_report"] = str(html_out)
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        _print_fix_report(rep, cfg.lang)
        if args.compare_image:
            print(ui_text("cli_compare_saved", cfg.lang, path=args.compare_image))
        if html_out is not None:
            print(ui_text("cli_html_saved", cfg.lang, path=html_out))
    return 0 if rep.after.passed else 1


def _print_batch_report(batch: BatchReport, lang: str = "en") -> None:
    status = ui_text("pass" if batch.passed else "fail", lang)
    print(ui_text("cli_batch_header", lang, ver=__version__, root=batch.root_path))
    print(
        ui_text(
            "cli_batch_summary",
            lang,
            status=status,
            score=batch.average_score,
            p=batch.passed_files,
            n=batch.total_files,
            err=batch.error_files,
            iss=batch.total_issues,
            man=batch.manual_issues,
            sec=batch.elapsed_seconds,
        )
    )
    for f in batch.files:
        if f.error is not None:
            print(f"  [ERR ] {f.rel_path} - {f.error}")
            continue
        st = ui_text("pass" if f.passed else "fail", lang)
        assert f.report is not None
        print(
            f"  [{st:<4}] {f.score:>3}/100 | {f.rel_path} "
            f"(err={f.report.error_count}, warn={f.report.warning_count}, manual={f.manual_count})"
        )
    if batch.total_files == 0:
        print(ui_text("cli_batch_empty", lang))
    if batch.skipped_dwg_count > 0:
        print(ui_text("cli_batch_skipped_dwg", lang, n=batch.skipped_dwg_count))


def _cmd_batch(args: argparse.Namespace) -> int:
    cfg = _build_config(args)
    rf = _build_render_filter(args)
    batch = diagnose_directory(
        args.path,
        config=cfg,
        include_dwg=bool(args.include_dwg),
        recursive=not bool(args.no_recursive),
        out_dir=args.out_dir,
        export_html=bool(args.html),
        render_filter=rf,
        theme_name=args.theme,
    )
    sarif_out: Path | None = None
    if args.sarif:
        sarif_out = Path(args.sarif)
        sarif_out.parent.mkdir(parents=True, exist_ok=True)
        sarif_out.write_text(
            json.dumps(batch_to_sarif(batch, version=__version__), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
    md_out: Path | None = None
    if args.markdown:
        md_out = Path(args.markdown)
        md_out.parent.mkdir(parents=True, exist_ok=True)
        md_out.write_text(batch_to_markdown(batch, lang=cfg.lang), encoding="utf-8")

    if args.json:
        payload = batch.to_dict()
        if sarif_out is not None:
            payload["sarif"] = str(sarif_out)
        if md_out is not None:
            payload["markdown"] = str(md_out)
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        _print_batch_report(batch, cfg.lang)
        if batch.dashboard_html:
            print(ui_text("cli_batch_dashboard", cfg.lang, path=batch.dashboard_html))
        if sarif_out is not None:
            print(ui_text("cli_sarif_saved", cfg.lang, path=sarif_out))
        if md_out is not None:
            print(ui_text("cli_markdown_saved", cfg.lang, path=md_out))
    return 0 if batch.passed else 1


def _cmd_render(args: argparse.Namespace) -> int:
    cfg = _build_config(args)
    rf = _build_render_filter(args)
    report = diagnose(args.file, config=cfg)
    out_p = Path(args.output)
    is_html_primary = out_p.suffix.lower() in (".html", ".htm")

    if is_html_primary:
        out = export_html_report(
            args.file,
            out_p,
            report=report,
            config=cfg,
            render_filter=rf,
            theme_name=args.theme,
        )
    else:
        out = render_diagnostics(
            args.file,
            out_p,
            report=report,
            config=cfg,
            render_filter=rf,
            theme_name=args.theme,
            dpi=args.dpi,
        )

    html_extra: Path | None = None
    if args.html and not is_html_primary:
        html_extra = export_html_report(
            args.file,
            args.html,
            report=report,
            config=cfg,
            render_filter=rf,
            theme_name=args.theme,
        )

    hotspots_out: Path | None = None
    if args.hotspots:
        hotspots_out = render_hotspot_crops(
            args.file,
            args.hotspots,
            report=report,
            config=cfg,
            render_filter=rf,
            theme_name=args.theme,
            dpi=args.dpi,
        )

    if args.json:
        payload: dict[str, object] = {
            "html" if is_html_primary else "image": str(out),
            "report": report.to_dict(),
        }
        if html_extra is not None:
            payload["html"] = str(html_extra)
        if hotspots_out is not None:
            payload["hotspots"] = str(hotspots_out)
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        _print_report(report, cfg.lang)
        print(ui_text("cli_html_saved" if is_html_primary else "cli_diag_saved", cfg.lang, path=out))
        if html_extra is not None:
            print(ui_text("cli_html_saved", cfg.lang, path=html_extra))
        if hotspots_out is not None:
            print(ui_text("cli_hotspots_saved", cfg.lang, path=hotspots_out))
    return 0 if report.passed else 1


def _cmd_markup(args: argparse.Namespace) -> int:
    cfg = _build_config(args)
    rf = _build_render_filter(args)
    if args.sheets:
        mrep = diagnose_sheets(args.file, config=cfg)
        mres = export_marked_cad(
            args.file,
            args.output,
            multi_report=mrep,
            config=cfg,
            render_filter=rf,
            max_markups=args.max_markups,
        )
        passed = mrep.passed
    else:
        rep = diagnose(args.file, config=cfg)
        mres = export_marked_cad(
            args.file,
            args.output,
            report=rep,
            config=cfg,
            render_filter=rf,
            max_markups=args.max_markups,
        )
        passed = rep.passed

    if args.json:
        print(mres.to_json())
    else:
        print(
            ui_text(
                "cli_markup_saved",
                cfg.lang,
                path=mres.output_path,
                count=mres.markup_count,
                layers=len(mres.layers_created),
            )
        )
    return 0 if passed else 1


def _cmd_rules(args: argparse.Namespace) -> int:
    lang = resolve_lang(getattr(args, "lang", None))
    data = list_rules_catalog(preset=getattr(args, "preset", None), lang=lang)
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0

    zh = lang == "zh"
    header = (
        f"DXF Doctor v{__version__} 规则与行业预设目录"
        if zh
        else f"DXF Doctor v{__version__} - Rule & Preset Catalog"
    )
    if data["preset"]:
        header += f" [preset={data['preset']}]"
    print(header)
    print("")
    for r in data["rules"]:
        mark = "ON " if r["enabled"] else "OFF"
        fix_map = (
            {"yes": "自动修", "partial": "部分修", "no": "人工  "}
            if zh
            else {"yes": "autofix", "partial": "partial", "no": "manual "}
        )
        print(f"  [{mark}] {r['code']} | {r['severity']:<7} | {fix_map[r['autofix']]} | {r['summary']}")
    print("")
    print("内置行业预设 (--preset):" if zh else "Built-in Presets (--preset):")
    for p in data["presets"]:
        strict_tag = ("严格" if zh else "strict") if p["strict"] else ("标准" if zh else "standard")
        print(f"  - {p['name']:<12} ({strict_tag}): {p['description']}")
    return 0


def _cmd_init(args: argparse.Namespace) -> int:
    lang = resolve_lang(getattr(args, "lang", None))
    out = Path(args.output)
    if out.exists() and not args.force:
        msg = ui_text("cli_init_exists", lang, path=out)
        if args.json:
            print(json.dumps({"written": False, "path": str(out), "error": msg}, indent=2, ensure_ascii=False))
        else:
            print(msg, file=sys.stderr)
        return 2
    content = render_toml_template(preset=args.preset, lang=lang)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(content, encoding="utf-8")
    if args.json:
        print(
            json.dumps(
                {"written": True, "path": str(out), "preset": args.preset, "lang": lang},
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        print(ui_text("cli_init_saved", lang, path=out, preset=args.preset))
    return 0


def _pkg_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _cmd_env(args: argparse.Namespace) -> int:
    lang = resolve_lang(getattr(args, "lang", None))
    zh = lang == "zh"
    backend = detect_dwg_backend()
    cfg_path = discover_config_file(args.path)
    info = {
        "dxf_doctor": __version__,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "default_lang": resolve_lang("auto"),
        "packages": {
            "ezdxf": _pkg_version("ezdxf"),
            "matplotlib": _pkg_version("matplotlib"),
            "numpy": _pkg_version("numpy"),
            "mcp": _pkg_version("mcp"),
        },
        "dwg_backend": (
            {"kind": backend.kind, "executable": str(backend.executable)}
            if backend is not None
            else None
        ),
        "discovered_config": str(cfg_path) if cfg_path is not None else None,
    }
    if args.json:
        print(json.dumps(info, indent=2, ensure_ascii=False))
        return 0

    print(f"DXF Doctor v{__version__} {'运行环境自检' if zh else 'Environment Check'}")
    print(f"  Python    : {info['python']} ({info['platform']})")
    pkgs = info["packages"]
    print(
        f"  Packages  : ezdxf={pkgs['ezdxf'] or '-'}, matplotlib={pkgs['matplotlib'] or '-'}, "
        f"numpy={pkgs['numpy'] or '-'}, mcp={pkgs['mcp'] or ('未安装' if zh else 'not installed')}"
    )
    if backend is not None:
        print(f"  DWG Bridge: {backend.kind} ({backend.executable})")
    else:
        print(
            "  DWG Bridge: "
            + (
                "未检测到 AutoCAD / ODA（.dxf 原生可用；如需直读 .dwg 请安装 AutoCAD 或免费 ODA File Converter）"
                if zh
                else "not found (.dxf works natively; install AutoCAD or free ODA File Converter for .dwg)"
            )
        )
    print(
        f"  Config    : {cfg_path}"
        if cfg_path is not None
        else f"  Config    : {'未发现 .dxf-doctor.toml（可运行 dxf-doctor init 生成）' if zh else 'none discovered (run `dxf-doctor init` to create .dxf-doctor.toml)'}"
    )
    print(f"  Auto Lang : {info['default_lang']}")
    return 0


def _cmd_demo(args: argparse.Namespace) -> int:
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    scenarios = ["floorplan", "bracket", "interior"] if args.scenario == "all" else [args.scenario]
    cfg = CheckConfig(strict=True, lang=resolve_lang(getattr(args, "lang", None)))
    results = []

    for sc in scenarios:
        broken_dxf = write_demo_dxf(out_dir / f"{sc}_broken.dxf", scenario=sc)
        fixed_dxf = out_dir / f"{sc}_fixed.dxf"
        compare_png = out_dir / f"{sc}_compare.png"
        rep = fix_file(broken_dxf, output_path=fixed_dxf, config=cfg)
        render_comparison(
            broken_dxf,
            fixed_dxf,
            rep,
            compare_png,
            config=cfg,
            theme_name=args.theme,
            dpi=args.dpi,
        )
        results.append(
            {
                "scenario": sc,
                "broken_dxf": str(broken_dxf),
                "fixed_dxf": str(fixed_dxf),
                "compare_image": str(compare_png),
                "score_before": rep.before.score,
                "score_after": rep.after.score,
                "issues_before": len(rep.before.issues),
                "issues_after": len(rep.after.issues),
                "actions": len(rep.actions),
            }
        )
        if not args.json:
            print(
                f"[demo:{sc}] Score {rep.before.score} -> {rep.after.score}/100 | "
                f"Issues {len(rep.before.issues)} -> {len(rep.after.issues)} | "
                f"Image: {compare_png}"
            )

    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dxf-doctor",
        description="Lint, interactively review, and safely autofix 2D DXF/DWG drawings.",
    )
    parser.add_argument("-V", "--version", action="version", version=f"dxf-doctor {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    default_lang = os.environ.get("DXF_DOCTOR_LANG", "en")

    def _add_common_rule_flags(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--preset",
            choices=PRESET_NAMES,
            default=None,
            help=f"Built-in domain preset ({', '.join(PRESET_NAMES)}).",
        )
        p.add_argument(
            "--config",
            type=str,
            default=None,
            help="Explicit path to .dxf-doctor.toml or pyproject.toml (auto-discovered if omitted).",
        )
        p.add_argument("--strict", action="store_true", help="Fail gate on warnings as well as errors.")
        p.add_argument("--gap-tol", type=float, default=None, help="Override open-contour gap tolerance (drawing units).")
        p.add_argument("--snap-tol", type=float, default=None, help="Override endpoint snap tolerance (drawing units).")
        p.add_argument("--ignore", type=str, default=None, help="Comma-separated rule codes to skip (e.g. DXF008,DXF009).")
        p.add_argument("--only", type=str, default=None, help="Comma-separated rule codes to run exclusively.")
        p.add_argument(
            "--lang",
            choices=("en", "zh", "auto"),
            default=None,
            help="Output language for diagnostic messages and rendered sheets (en, zh, auto; env DXF_DOCTOR_LANG).",
        )
        p.add_argument("--json", action="store_true", help="Output structured JSON.")

    p_check = sub.add_parser("check", help="Diagnose geometric and drafting defects in one or more DXF/DWG files.")
    p_check.add_argument("file", nargs="+", help="Path(s) to input .dxf or .dwg file(s).")
    p_check.add_argument("--report-out", type=str, default=None, help="Optional JSON report output file.")
    p_check.add_argument("--sarif", type=str, default=None, help="Optional SARIF 2.1.0 output file for GitHub Code Scanning / VS Code.")
    p_check.add_argument("--markdown", type=str, default=None, help="Optional GitHub PR Markdown summary output file.")
    _add_common_rule_flags(p_check)
    p_check.set_defaults(func=_cmd_check)

    p_fix = sub.add_parser("fix", help="Apply safe deterministic autofixes and re-check the DXF/DWG file.")
    p_fix.add_argument("file", help="Path to input .dxf or .dwg file.")
    p_fix.add_argument("-o", "--output", type=str, default=None, help="Output path for fixed .dxf or .dwg.")
    p_fix.add_argument("--compare-image", type=str, default=None, help="Optional path to save before/after PNG or SVG.")
    p_fix.add_argument("--html", type=str, default=None, help="Optional interactive Before/After HTML Studio report (press Space to flip).")
    p_fix.add_argument("--theme", choices=("blueprint", "light"), default="blueprint", help="Visual theme for comparison image.")
    p_fix.add_argument("--dpi", type=int, default=180, help="DPI for raster output images.")
    _add_common_rule_flags(p_fix)
    p_fix.set_defaults(func=_cmd_fix)

    def _add_render_filter_flags(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--min-severity",
            choices=("error", "warning", "info"),
            default="info",
            help="Only highlight/export issues at or above this severity.",
        )
        p.add_argument(
            "--rules",
            type=str,
            default=None,
            help="Comma-separated rule codes to highlight/export (e.g. DXF014,DXF019).",
        )
        p.add_argument(
            "--manual-only",
            action="store_true",
            help="Hide autofixable clutter and focus only on issues requiring manual engineering review.",
        )
        p.add_argument(
            "--max-pins",
            type=int,
            default=12,
            help="Max numbered priority pins drawn on static PNG/SVG (default 12; 0 = unlimited).",
        )
        p.add_argument(
            "--no-cluster",
            action="store_true",
            help="Disable spatial pin clustering on static PNG/SVG overlays.",
        )

    p_render = sub.add_parser("render", help="Render an annotated diagnostic PNG/SVG or offline interactive HTML viewer.")
    p_render.add_argument("file", help="Path to input .dxf or .dwg file.")
    p_render.add_argument("-o", "--output", required=True, help="Output path (.png, .svg, or .html).")
    p_render.add_argument("--html", type=str, default=None, help="Also export an offline interactive HTML diagnostic report.")
    p_render.add_argument("--hotspots", type=str, default=None, help="Also render a 2x2 zoomed hotspot detail crop PNG.")
    p_render.add_argument("--theme", choices=("blueprint", "light"), default="blueprint", help="Visual theme.")
    p_render.add_argument("--dpi", type=int, default=180, help="DPI for raster output images.")
    _add_render_filter_flags(p_render)
    _add_common_rule_flags(p_render)
    p_render.set_defaults(func=_cmd_render)

    p_markup = sub.add_parser(
        "markup",
        help="Write a non-destructive CAD review copy with per-rule non-printing (_DXF_DOCTOR_*) markup layers.",
    )
    p_markup.add_argument("file", help="Path to input .dxf or .dwg file (never modified).")
    p_markup.add_argument("-o", "--output", required=True, help="Separate output review path (.dxf or .dwg).")
    p_markup.add_argument("--sheets", action="store_true", help="Diagnose using multi-sheet mode so markups scale per sheet.")
    p_markup.add_argument("--max-markups", type=int, default=500, help="Max markup circles written to CAD copy (default 500; 0 = unlimited).")
    _add_render_filter_flags(p_markup)
    _add_common_rule_flags(p_markup)
    p_markup.set_defaults(func=_cmd_markup)

    p_demo = sub.add_parser("demo", help="Generate synthetic broken DXFs, autofix them, and render comparison images.")
    p_demo.add_argument("-o", "--output-dir", default="demo_out", help="Output directory for generated demo files.")
    p_demo.add_argument("--scenario", choices=("floorplan", "bracket", "interior", "all"), default="all", help="Synthetic scenario to run.")
    p_demo.add_argument("--theme", choices=("blueprint", "light"), default="blueprint", help="Visual theme.")
    p_demo.add_argument("--dpi", type=int, default=180, help="DPI for raster output images.")
    p_demo.add_argument(
        "--lang",
        choices=("en", "zh", "auto"),
        default=default_lang if default_lang in ("en", "zh", "auto") else "en",
        help="Output language (en, zh, auto).",
    )
    p_demo.add_argument("--json", action="store_true", help="Output JSON summary.")
    p_demo.set_defaults(func=_cmd_demo)

    p_sheets = sub.add_parser(
        "sheets",
        help="Auto-detect and check/fix multi-sheet DXF modelspaces (e.g. 20+ drawings in one file).",
    )
    p_sheets.add_argument("file", nargs="+", help="Path(s) to multi-sheet .dxf or .dwg file(s) (--fix expects a single file).")
    p_sheets.add_argument("--fix", action="store_true", help="Autofix all detected sheets and write unified fixed .dxf.")
    p_sheets.add_argument("-o", "--output", type=str, default=None, help="Output path for fixed multi-sheet .dxf (with --fix).")
    p_sheets.add_argument("--out-dir", type=str, default=None, help="Directory for overview dashboard, zoomed slices, HTML report, and report.json.")
    p_sheets.add_argument("--slices", action="store_true", help="In check mode, also render zoomed per-sheet diagnostic PNGs into --out-dir/slices.")
    p_sheets.add_argument("--hotspots", action="store_true", help="In check mode, also render 2x2 hotspot detail crops for crowded sheets.")
    p_sheets.add_argument("--html", action="store_true", help="Write an offline interactive HTML report into --out-dir.")
    p_sheets.add_argument("--html-out", type=str, default=None, help="Write standalone multi-sheet interactive HTML report to this path.")
    p_sheets.add_argument("--markup", type=str, default=None, help="Write a non-destructive CAD review copy with non-printing markup layers.")
    p_sheets.add_argument("--sarif", type=str, default=None, help="Optional SARIF 2.1.0 output file for CI code scanning.")
    p_sheets.add_argument("--all-sheets", action="store_true", help="Render zoomed slices for every sheet, not just defective ones.")
    p_sheets.add_argument("--theme", choices=("blueprint", "light"), default="blueprint", help="Visual theme.")
    p_sheets.add_argument("--dpi", type=int, default=160, help="DPI for raster outputs.")
    _add_render_filter_flags(p_sheets)
    _add_common_rule_flags(p_sheets)
    p_sheets.set_defaults(func=_cmd_sheets)

    p_batch = sub.add_parser(
        "batch",
        help="Recursively audit a project directory of DXF/DWG files with Portfolio HTML, SARIF, and PR Markdown outputs.",
    )
    p_batch.add_argument("path", help="Directory (or single CAD file) to scan.")
    p_batch.add_argument("--include-dwg", action="store_true", help="Also scan native .dwg files when AutoCAD/ODA is installed.")
    p_batch.add_argument("--no-recursive", action="store_true", help="Scan only the top-level directory.")
    p_batch.add_argument("--out-dir", type=str, default=None, help="Directory for batch_report.json and optional Portfolio HTML site.")
    p_batch.add_argument("--html", action="store_true", help="Build offline Portfolio HTML dashboard (index.html) + per-file Canvas viewers inside --out-dir.")
    p_batch.add_argument("--sarif", type=str, default=None, help="Write combined SARIF 2.1.0 artifact for GitHub Code Scanning / VS Code.")
    p_batch.add_argument("--markdown", type=str, default=None, help="Write GitHub PR / Step Summary Markdown report table.")
    p_batch.add_argument("--theme", choices=("blueprint", "light"), default="blueprint", help="Visual theme for per-file HTML viewers.")
    _add_render_filter_flags(p_batch)
    _add_common_rule_flags(p_batch)
    p_batch.set_defaults(func=_cmd_batch)

    p_diff = sub.add_parser(
        "diff",
        help="Compare original structural plan vs modified plan to catch removed/cut load-bearing walls.",
    )
    p_diff.add_argument("original", help="Path to original structural DXF/DWG drawing.")
    p_diff.add_argument("modified", help="Path to modified/renovation DXF/DWG drawing.")
    p_diff.add_argument("--all-walls", action="store_true", help="Check all wall layers instead of only load-bearing/shear/column/flue layers.")
    p_diff.add_argument("--image", type=str, default=None, help="Optional PNG/SVG path highlighting removed/cut structural segments.")
    p_diff.add_argument("--theme", choices=("blueprint", "light"), default="blueprint", help="Visual theme.")
    p_diff.add_argument("--dpi", type=int, default=180, help="DPI for raster output images.")
    _add_common_rule_flags(p_diff)
    p_diff.set_defaults(func=_cmd_diff)

    p_rules = sub.add_parser(
        "rules",
        help="List all DXF001-DXF021 rules and built-in discipline presets.",
    )
    p_rules.add_argument("--preset", choices=PRESET_NAMES, default=None, help="Show ON/OFF status for a specific preset.")
    p_rules.add_argument("--lang", choices=("en", "zh", "auto"), default=None, help="Output language.")
    p_rules.add_argument("--json", action="store_true", help="Output structured JSON.")
    p_rules.set_defaults(func=_cmd_rules)

    p_init = sub.add_parser(
        "init",
        help="Generate a commented .dxf-doctor.toml starter config in the current project.",
    )
    p_init.add_argument("--preset", choices=PRESET_NAMES, default="architecture", help="Starter discipline preset.")
    p_init.add_argument("-o", "--output", default=".dxf-doctor.toml", help="Destination TOML path (default .dxf-doctor.toml).")
    p_init.add_argument("--force", action="store_true", help="Overwrite an existing config file.")
    p_init.add_argument("--lang", choices=("en", "zh", "auto"), default=None, help="Comment/default language inside generated config.")
    p_init.add_argument("--json", action="store_true", help="Output structured JSON.")
    p_init.set_defaults(func=_cmd_init)

    p_env = sub.add_parser(
        "env",
        help="Inspect Python packages, local DWG converter backend (AutoCAD/ODA), and discovered config.",
    )
    p_env.add_argument("--path", default=".", help="Directory to search upward for .dxf-doctor.toml.")
    p_env.add_argument("--lang", choices=("en", "zh", "auto"), default=None, help="Output language.")
    p_env.add_argument("--json", action="store_true", help="Output structured JSON.")
    p_env.set_defaults(func=_cmd_env)

    return parser


def main(argv: list[str] | None = None) -> int:
    _ensure_safe_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except FileNotFoundError as exc:
        print(f"Error: file not found: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        detail = str(exc).strip() or f"{type(exc).__name__}: failed to process CAD file"
        print(f"Error: {detail}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
