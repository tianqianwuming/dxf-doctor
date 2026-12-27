"""Bilingual (English / Simplified Chinese) localization for dxf-doctor diagnostics, fixes, CLI, and renderer."""

from __future__ import annotations

import locale
import os
import sys
from typing import Any

from dxf_doctor.models import FixAction, Issue, Severity

_DXF_TYPE_ZH: dict[str, str] = {
    "LINE": "直线",
    "LWPOLYLINE": "多段线",
    "POLYLINE": "多段线",
    "CIRCLE": "圆",
    "ARC": "圆弧",
    "ELLIPSE": "椭圆",
    "SPLINE": "样条曲线",
    "TEXT": "单行文字",
    "MTEXT": "多行文字",
    "INSERT": "图块",
    "DIMENSION": "尺寸标注",
    "HATCH": "填充",
    "XLINE": "构造线",
    "RAY": "射线",
    "LEADER": "引线",
    "MULTILEADER": "多重引线",
    "ACAD_PROXY_ENTITY": "代理实体",
}


def resolve_lang(lang: str | None = None) -> str:
    """Resolve language choice ('en', 'zh', 'auto', or env DXF_DOCTOR_LANG) to 'en' or 'zh'."""
    raw = (lang or "").strip().lower()
    if not raw:
        raw = os.environ.get("DXF_DOCTOR_LANG", "en").strip().lower()
    if raw in ("zh", "zh-cn", "zh_cn", "cn", "chinese"):
        return "zh"
    if raw in ("en", "en-us", "en_us", "english"):
        return "en"
    if raw == "auto":
        env_lang = os.environ.get("DXF_DOCTOR_LANG", "").strip().lower()
        if env_lang in ("zh", "zh-cn", "zh_cn", "cn"):
            return "zh"
        if env_lang in ("en", "en-us", "en_us"):
            return "en"
        if sys.platform == "win32":
            try:
                import ctypes

                lcid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
                if (lcid & 0xFF) == 0x04:  # Primary language ID for Chinese
                    return "zh"
            except Exception:
                pass
        loc = (locale.getlocale()[0] or "").lower()
        if loc.startswith("zh") or "chinese" in loc:
            return "zh"
    return "en"


def _dt_zh(dxftype: str) -> str:
    return _DXF_TYPE_ZH.get(dxftype.upper(), dxftype)


def _fmt_num(val: float) -> str:
    """Format CAD dimensions cleanly without scientific notation (e.g. 2450 instead of 2.45e+03)."""
    av = abs(val)
    if av == 0.0:
        return "0"
    if av >= 100.0:
        s = f"{val:.1f}"
    elif av >= 1.0:
        s = f"{val:.2f}"
    elif av >= 0.01:
        s = f"{val:.3f}"
    else:
        return f"{val:.4g}"
    return s.rstrip("0").rstrip(".")


def _fmt_furn_zh(name: str) -> str:
    if name.startswith(("A$C", "*U")):
        return f"匿名图块 ({name})"
    return f"'{name}'"


def severity_label(sev: Severity, lang: str) -> str:
    if resolve_lang(lang) == "zh":
        if sev == Severity.ERROR:
            return "错误"
        if sev == Severity.WARNING:
            return "警告"
        return "提示"
    return sev.value.upper()


def format_issue_message_zh(issue: Issue) -> str:
    """Render a natural, accurate Simplified Chinese diagnostic message for any DXF001-DXF017 issue."""
    r = issue.rule
    d = issue.details
    ly = issue.layer

    if r == "DXF001":
        dt = _dt_zh(str(d.get("dxftype", "实体")))
        if "duplicate_vertices" in d:
            return f"图层 '{ly}' 的{dt}包含 {d['duplicate_vertices']} 个连续重复顶点"
        if "radius" in d:
            return f"图层 '{ly}' 上存在零半径退化{dt} (半径={float(d['radius']):.5g})"
        if "vertices" in d:
            return f"图层 '{ly}' 上存在退化{dt} (顶点数={d['vertices']}, 长度={float(d.get('length', 0)):.5g})"
        return f"图层 '{ly}' 上存在零长度{dt} (长度={float(d.get('length', 0)):.5g})"

    if r == "DXF002":
        dt_raw = str(d.get("dxftype", "ENTITY"))
        dt = _dt_zh(dt_raw)
        same = bool(d.get("same_layer", True))
        ref_h = issue.handles[0] if issue.handles else ""
        matched_ly = str(d.get("matched_layer", ""))
        if dt_raw == "INSERT":
            bname = d.get("block_name", "")
            if same:
                return f"图层 '{ly}' 上存在重复图块 '{bname}' (与 {ref_h} 重合)"
            return f"跨层重复图块 '{bname}'：'{ly}' 与 '{matched_ly}' 的 {ref_h} 重合"
        if dt_raw in ("TEXT", "MTEXT"):
            txt = str(d.get("text", ""))[:20]
            if same:
                return f"图层 '{ly}' 上存在重复文字 '{txt}' (与 {ref_h} 重合)"
            return f"跨层重复文字 '{txt}'：'{ly}' 与 '{matched_ly}' 的 {ref_h} 重合"
        if dt_raw in ("CIRCLE", "ARC") and "radius" in d:
            rad = _fmt_num(float(d["radius"]))
            if same:
                return f"图层 '{ly}' 上存在重复{dt} (半径={rad}，与 {ref_h} 重合)"
            return f"跨层重复{dt} (半径={rad})：'{ly}' 与 '{matched_ly}' 的 {ref_h} 重合"
        if dt_raw == "LWPOLYLINE" and "vertices" in d:
            vc = d["vertices"]
            if same:
                return f"图层 '{ly}' 上存在重复多段线 ({vc} 顶点，与 {ref_h} 重合)"
            return f"跨层重复多段线：'{ly}' 与 '{matched_ly}' 的 {ref_h} 重合"
        if same:
            return f"图层 '{ly}' 上存在重复{dt} (与 {ref_h} 重合)"
        return f"跨层重复{dt}：'{ly}' 与 '{matched_ly}' 的 {ref_h} 重合"

    if r == "DXF003":
        ov = float(d.get("overlap_length", 0.0))
        return f"图层 '{ly}' 上存在共线重叠直线 (重叠长度 {ov:.2f})"

    if r == "DXF004":
        kind = str(d.get("kind", ""))
        gap = float(d.get("gap", 0.0))
        if kind == "unflagged_closed_polyline":
            return f"图层 '{ly}' 上多段线首尾重合但未勾选闭合标志 (closed=False)"
        if kind == "open_polyline_gap":
            return f"图层 '{ly}' 上多段线存在微小开口 (缺口 {gap:.2f})"
        if kind == "corner_micro_gap":
            return f"图层 '{ly}' 上转角存在微小缺口 (缺口 {gap:.2f})"
        if kind == "t_junction_undershoot":
            return f"图层 '{ly}' 上 T 型连接欠伸未接上 (差 {gap:.2f})"
        return f"图层 '{ly}' 上轮廓存在开口缺口 ({gap:.2f})"

    if r == "DXF005":
        kind = str(d.get("kind", ""))
        if kind == "corner_overshoot":
            stub = float(d.get("stub_length", 0.0))
            return f"图层 '{ly}' 上转角存在过冲毛刺 (出头 {stub:.2f})"
        if kind == "isolated_micro_spur":
            ln = float(d.get("length", 0.0))
            return f"图层 '{ly}' 上存在孤立碎线头 (长度 {ln:.2f})"
        return f"图层 '{ly}' 上存在多余悬空毛刺"

    if r == "DXF006":
        preview = str(d.get("text", ""))
        cnt = int(d.get("colliding_count", 1))
        is_dim = bool(d.get("is_dimension", False))
        hits_struct = bool(d.get("hits_structure", True))
        lbl = "尺寸标注数字" if is_dim else "文字"
        target = "几何图元" if hits_struct else "家具图元"
        return f"{lbl} '{preview}' 与 {cnt} 个{target}碰撞压线"

    if r == "DXF007":
        ta = str(d.get("text_a", ""))
        tb = str(d.get("text_b", ""))
        pct = float(d.get("overlap_ratio", 0.0)) * 100.0
        return f"标签 '{ta}' 与 '{tb}' 互相重叠 (重叠率 {pct:.0f}%)"

    if r == "DXF008":
        dt = _dt_zh(str(d.get("dxftype", "图元")))
        if "distance_from_nearest_sheet" in d:
            dist_v = float(d["distance_from_nearest_sheet"])
            return f"图层 '{ly}' 上存在极远漂移{dt} (距最近图幅 {dist_v:.1f})"
        dist_v = float(d.get("distance_from_core", 0.0))
        return f"图层 '{ly}' 上存在极远漂移{dt} (距主图 {dist_v:.1f})"

    if r == "DXF009":
        cnt = int(d.get("entity_count", 0))
        return f"全部 {cnt} 个图元（几何与文字）都堆在默认 0 图层，建议分图层管理"

    if r == "DXF010":
        furn = _fmt_furn_zh(str(d.get("furniture", "家具")))
        wly = str(d.get("wall_layer", ""))
        pen = _fmt_num(float(d.get("penetration", 0.0)))
        return f"家具 {furn} 穿入图层 '{wly}' 的墙体 {pen}"

    if r == "DXF011":
        furn = _fmt_furn_zh(str(d.get("furniture", "家具")))
        rad = _fmt_num(float(d.get("door_radius", 0.0)))
        return f"门扇开启扇区 (半径={rad}) 与家具 {furn} 碰撞打架"

    if r == "DXF012":
        cnt = int(d.get("count", 1))
        zmin = float(d.get("z_min", 0.0))
        zmax = float(d.get("z_max", 0.0))
        z_txt = f"Z={_fmt_num(zmin)}" if abs(zmax - zmin) < 1e-4 else f"Z 在 [{_fmt_num(zmin)}, {_fmt_num(zmax)}]"
        if cnt == 1:
            dt = _dt_zh(str(d.get("dxftype", "图元")))
            return f"图层 '{ly}' 上存在非共面{dt} ({z_txt})"
        return f"图层 '{ly}' 上有 {cnt} 个非共面图元 ({z_txt})"

    if r == "DXF013":
        kind = str(d.get("kind", ""))
        if kind == "proxy_entity":
            cnt = int(d.get("count", 1))
            return f"图层 '{ly}' 上有 {cnt} 个代理实体 ACAD_PROXY_ENTITY（如天正对象），请导出 T3/标准 DXF 后完整核查"
        bname = str(d.get("block_name", ""))
        xpath = str(d.get("xref_path", ""))
        pnote = f" ({xpath})" if xpath else ""
        return f"存在未绑定外部参照 XREF '{bname}'{pnote}，请绑定或单独检查被参照文件"

    if r == "DXF014":
        ov_txt = str(d.get("override_text", ""))
        exp = float(d.get("expected_value", 0.0))
        return f"图层 '{ly}' 上尺寸标注被手工强改为 '{ov_txt}'，与实际几何长度 ({exp:.2f}) 不符"

    if r == "DXF015":
        kind = str(d.get("kind", ""))
        cnt = int(d.get("count", 1))
        dt = _dt_zh(str(d.get("dxftype", "图元")))
        if kind == "defpoints_geometry":
            if cnt == 1:
                return f"正式{dt}误放在不打印图层 'Defpoints'（出图将不可见）"
            return f"{cnt} 个正式图元误放在不打印图层 'Defpoints'（出图将不可见）"
        if kind == "non_plot_layer_geometry":
            if cnt == 1:
                return f"正式{dt}位于关闭打印的图层 '{ly}' (plot=0，出图将不可见)"
            return f"{cnt} 个正式图元位于关闭打印的图层 '{ly}' (plot=0，出图将不可见)"
        if kind == "printable_construction_line":
            return f"可打印图层 '{ly}' 上遗留了无限构造线 {dt}"
        return f"图层 '{ly}' 存在出图属性异常图元"

    if r == "DXF016":
        cross = int(d.get("crossings", 1))
        return f"图层 '{ly}' 上多段线自身相交打结 (共 {cross} 处交叉)"

    if r == "DXF017":
        kind = str(d.get("kind", ""))
        lname = str(d.get("layout", ""))
        if kind == "non_standard_viewport_scale":
            ratio = float(d.get("ratio", 1.0))
            sc_desc = f"1:{ratio:.2f}" if ratio >= 1.0 else f"{1.0 / max(ratio, 1e-9):.2f}:1"
            vh = issue.handles[0] if issue.handles else ""
            return f"布局 '{lname}' 的视口 {vh} 使用了非标准比例 {sc_desc}"
        cnt = int(d.get("count", 1))
        return f"布局 '{lname}' 中有 {cnt} 个活动视口未锁定（滚轮缩放易导致出图比例跑偏）"

    if r == "DXF018":
        kind = str(d.get("kind", ""))
        if kind == "demolition_on_structure":
            dly = str(d.get("demo_layer", ly))
            sly = str(d.get("structural_layer", ""))
            return f"严禁拆改：'{dly}' 层的拆除/开洞切入了受保护结构层 '{sly}'（承重墙/柱/烟道不可破坏）"
        if kind == "opening_pierces_structure":
            oly = str(d.get("opening_layer", ly))
            sly = str(d.get("structural_layer", ""))
            return f"严禁挖空：'{oly}' 层的门窗/洞口穿切了完整结构层 '{sly}'"
        if kind == "structural_segment_removed":
            sly = str(d.get("structural_layer", ly))
            ml = float(d.get("missing_length", 0.0))
            ol = float(d.get("original_length", 0.0))
            return f"严禁拆除/挖空：原结构层 '{sly}' 的构件被删改或挖空 (缺失 {ml:.1f} / 原长 {ol:.1f})"
        if kind == "origin_mismatch":
            return "原结构图与修改图坐标系不重合，请先对齐原点后再执行结构比对"
        if kind == "no_structural_layers":
            return "原图未检测到明确的承重墙/剪力墙/柱/烟道图层，可加 --all-walls 比对全部墙体层"
        return f"图层 '{ly}' 存在承重结构拆改冲突"

    if r == "DXF019":
        axis_zh = "水平" if d.get("axis") == "horizontal" else "竖直"
        skew = float(d.get("skew_deg", 0.0))
        drift = float(d.get("drift", 0.0))
        return f"图层 '{ly}' 上疑似画歪：近{axis_zh}线段倾斜了 {skew:.2f}° (偏移 {drift:.2f})"

    if r == "DXF020":
        kind = str(d.get("kind", ""))
        if kind == "mirrored_text":
            txt = str(d.get("text", ""))
            mode_map = {"backward": "水平镜像反字", "upside-down": "上下倒置", "backward+upside-down": "镜像且倒置"}
            m_zh = mode_map.get(str(d.get("mode", "")), "镜像反字")
            return f"图层 '{ly}' 上文字 '{txt}' 画反了 ({m_zh})"
        if kind == "flipped_mtext":
            txt = str(d.get("text", ""))
            return f"图层 '{ly}' 上多行文字 '{txt}' 发生三维翻转镜像（反字）"
        bname = str(d.get("block_name", ""))
        xs = float(d.get("xscale", 1.0))
        ys = float(d.get("yscale", 1.0))
        return f"图层 '{ly}' 上含文字图块 '{bname}' 被负缩放镜像画反 (xscale={xs:.2g}, yscale={ys:.2g})"

    if r == "DXF021":
        kind = str(d.get("kind", ""))
        if kind == "hole_overlap":
            r1 = float(d.get("r1", 0.0))
            r2 = float(d.get("r2", 0.0))
            return f"加工干涉：图层 '{ly}' 上两个非同心圆孔 (r={r1:.2f}, r={r2:.2f}) 互相切穿重叠"
        if kind == "thin_hole_web":
            web = float(d.get("web_thickness", 0.0))
            return f"薄壁风险：图层 '{ly}' 上相邻圆孔之间净壁厚仅 {web:.2f}，加工易撕裂"
        if kind == "hole_edge_breakout":
            rad = float(d.get("radius", 0.0))
            return f"孔破壁错误：图层 '{ly}' 上圆孔 (r={rad:.2f}) 切穿了零件轮廓边"
        return f"图层 '{ly}' 存在圆孔加工干涉或破壁缺陷"

    return issue.message


def format_action_description_zh(action: FixAction) -> str:
    """Render a natural Simplified Chinese description for an applied autofix action."""
    a = action.action
    d = action.details
    ly = action.layer
    h0 = action.handles[0] if action.handles else ""

    if a == "clean_duplicate_vertices":
        cnt = int(d.get("removed_vertices", 1))
        return f"已清除多段线 {h0} 中 {cnt} 个连续重复顶点"
    if a == "delete_zero_length":
        dt = _dt_zh(str(d.get("dxftype", "图元")))
        return f"已删除图层 '{ly}' 上的零长度退化{dt} {h0}"
    if a == "remove_duplicate":
        dt = _dt_zh(str(d.get("dxftype", "图元")))
        dup_h = str(d.get("duplicate_handle", h0))
        return f"已删除图层 '{ly}' 上的重复{dt} {dup_h}"
    if a == "merge_collinear":
        cnt = int(d.get("merged_count", 2))
        ln = float(d.get("merged_length", 0.0))
        return f"已将图层 '{ly}' 上 {cnt} 条共线重叠直线合并为 {h0} (总长={ln:.2f})"
    if a == "close_polyline":
        gap = float(d.get("gap", 0.0))
        return f"已闭合图层 '{ly}' 上的多段线 {h0} (原缺口={gap:.2f})"
    if a == "snap_corner_gap":
        gap = float(d.get("gap", 0.0))
        tx, ty = action.location
        return f"已将转角微缺口 ({gap:.2f}) 精准拉齐至交点 ({tx:.1f}, {ty:.1f})"
    if a == "extend_to_junction":
        gap = float(d.get("gap", 0.0))
        return f"已将直线 {h0} 延伸 {gap:.2f} 接齐 T 型交点"
    if a == "trim_overshoot":
        stub = float(d.get("stub_length", 0.0))
        return f"已裁切直线 {h0} 超出交点的过冲毛刺 ({stub:.2f})"
    if a == "prune_micro_spur":
        ln = float(d.get("length", 0.0))
        return f"已清除孤立碎线头 {h0} (长度={ln:.2f})"
    if a == "nudge_text":
        preview = str(d.get("text", ""))
        dx = float(d.get("dx", 0.0))
        dy = float(d.get("dy", 0.0))
        return f"已平移文字 '{preview}' ({dx:+.1f}, {dy:+.1f}) 避让碰撞"
    if a == "flatten_z":
        cnt = int(d.get("flattened_count", 1))
        return f"已将图层 '{ly}' 上 {cnt} 个非共面图元拍平至 Z=0"
    return action.description


def localize_issues(issues: list[Issue], lang: str) -> None:
    """Translate issue messages in-place when resolved lang == 'zh'."""
    if resolve_lang(lang) != "zh":
        return
    for iss in issues:
        iss.message = format_issue_message_zh(iss)


def localize_actions(actions: list[FixAction], lang: str) -> None:
    """Translate autofix action descriptions in-place when resolved lang == 'zh'."""
    if resolve_lang(lang) != "zh":
        return
    for act in actions:
        act.description = format_action_description_zh(act)


_UI_STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "pass": "PASS",
        "fail": "FAIL",
        "score": "Score",
        "err_short": "err",
        "warn_short": "warn",
        "no_defects_banner": "[OK]  No geometric or drafting defects detected. Drawing passed all active rules.",
        "more_issues": "... and {rem} more issue(s) (run with --json for full report)",
        "more_defects": "... and {rem} more defect(s) (see JSON report)",
        "more_actions": "... and {rem} more autofix action(s)",
        "before_title": "BEFORE  ·  {status}  ({score}/100  |  {count} issues)",
        "after_title": "AFTER AUTOFIX  ·  {status}  ({score}/100  |  {count} remaining)",
        "compare_header": "DXF DOCTOR  ·  BEFORE vs AFTER AUTOFIX ({name})",
        "compare_badge": "  Score {s1} -> {s2}/100  ·  {n} autofixes applied  ",
        "diag_badge": "  {status}  ·  Score {score}/100  ·  {err} err / {warn} warn  ",
        "detected_defects": "DETECTED DEFECTS",
        "applied_autofixes": "APPLIED AUTOFIXES",
        "sheet_detected_defects": "{sid} DETECTED DEFECTS",
        "sheet_applied_autofixes": "{sid} APPLIED AUTOFIXES",
        "no_autofix_needed": "No autofix actions required.",
        "overview_header": "DXF DOCTOR  ·  MULTI-SHEET OVERVIEW ({name})",
        "overview_badge": "  {passed}/{total} Sheets PASS  ·  Avg Score {score}/100  ·  {issues} issues  ·  {sec:.2f}s  ",
        "sheet_matrix": "SHEET MATRIX ({sheets} detected · {ents} entities · {outliers} global outlier(s))",
        "cli_status_line": "Status: {status} | Score: {score}/100 | Entities: {ents} | Layers: {layers}",
        "cli_scale_line": "Scale: {w:.2f} x {h:.2f} ({unit}) | gap_tol={gap:.3g}, snap_tol={snap:.3g}",
        "cli_no_issues": "No geometric or drafting issues detected.",
        "cli_issues_summary": "Issues: {total} total ({err} errors, {warn} warnings, {info} info; {fix} autofixable)",
        "cli_autofix_tag": " [autofix]",
        "cli_fix_header": "DXF Doctor Autofix - {src} -> {dst}",
        "cli_fix_summary": "Result: {status} | Score: {s1} -> {s2}/100 | Issues: {i1} -> {i2} | Actions: {acts}",
        "cli_remaining": "Remaining issues:",
        "cli_compare_saved": "Comparison image saved: {path}",
        "cli_diag_saved": "Diagnostic image saved: {path}",
        "cli_multi_header": "DXF Doctor v{ver} Multi-Sheet - {path}",
        "cli_multi_summary": "Status: {status} | Avg Score: {score}/100 | Sheets: {p}/{n} passed | Issues: {iss} | Entities: {ents} | Time: {sec:.2f}s",
        "cli_global_issues": "Global issues:",
        "cli_multi_fix_header": "DXF Doctor Multi-Sheet Autofix - {src} -> {dst}",
        "cli_multi_fix_summary": "Result: {status} | Avg Score: {s1} -> {s2}/100 | Passed Sheets: {p1} -> {p2}/{n} | Issues: {i1} -> {i2} | Actions: {acts} | Time: {sec:.2f}s",
        "cli_overview_saved": "Overview dashboard saved: {path}",
        "cli_overviews_saved": "Overview dashboards: {b} & {a}",
        "cli_slices_saved": "Zoomed sheet slices: {n} PNG(s) in {dir}",
        "cli_diff_header": "DXF Doctor Structural Diff - {orig} vs {mod}",
        "cli_diff_summary": "Result: {status} | Score: {score}/100 | Checked: {chk} | Intact: {ok} | Compromised: {bad}",
        "cli_diff_clean": "All protected structural elements remain intact.",
        "declutter_note": "Showing top {pins} priority pin(s) (absorbed +{absorbed} clustered; {dots} lower-priority shown as subtle dots) — use --manual-only or --html for full triage",
        "filtered_note": "Filtered view: {shown}/{total} issue(s) matched ({criteria})",
        "filtered_clean_banner": "[OK]  0 issues match the current filter ({total} total defect(s) hidden by filter).",
        "hotspot_header": "DXF DOCTOR  ·  HOTSPOT DETAIL CROPS ({name})",
        "hotspot_badge": "  Top {k} Hotspot(s)  ·  {shown}/{total} issue(s) zoomed  ",
        "hotspot_panel_title": "Hotspot #{idx}  ·  {count} issue(s)  (top: {rules})",
        "sheet_zoom_header": "DXF DOCTOR  ·  {sid}: {title}  ({name})",
        "cli_html_saved": "Interactive HTML diagnostic report saved: {path}",
        "cli_hotspots_saved": "Hotspot zoom crops saved: {path}",
        "cli_markup_saved": "Marked CAD review copy saved: {path} ({count} markups on {layers} non-plot layer(s))",
        "cli_sheet_slices_check_saved": "Zoomed sheet diagnostic PNGs: {n} file(s) in {dir}",
        "cli_sarif_saved": "SARIF 2.1.0 report saved: {path}",
        "cli_markdown_saved": "Markdown summary saved: {path}",
        "cli_batch_header": "DXF Doctor v{ver} Batch Audit - {root}",
        "cli_batch_summary": "Status: {status} | Avg Score: {score}/100 | Drawings: {p}/{n} passed ({err} read errors) | Issues: {iss} ({man} manual) | Time: {sec:.2f}s",
        "cli_batch_dashboard": "Portfolio HTML dashboard saved: {path}",
        "cli_batch_empty": "No CAD files matched in target directory.",
        "cli_batch_skipped_dwg": "Note: {n} .dwg file(s) skipped (pass --include-dwg with local AutoCAD/ODA to include them).",
        "cli_init_saved": "Project config written: {path} (preset={preset})",
        "cli_init_exists": "Refusing to overwrite existing config '{path}'; pass --force to replace it.",
    },
    "zh": {
        "pass": "通过",
        "fail": "未通过",
        "score": "评分",
        "err_short": "错误",
        "warn_short": "警告",
        "no_defects_banner": "[通过]  未发现几何或制图缺陷，图纸通过全部已启用规则。",
        "more_issues": "... 其余 {rem} 项问题请加 --json 查看完整报告",
        "more_defects": "... 其余 {rem} 项缺陷请查看 JSON 报告",
        "more_actions": "... 其余 {rem} 项自动修复记录",
        "before_title": "修复前  ·  {status}  ({score}/100  |  {count} 项问题)",
        "after_title": "自动修复后  ·  {status}  ({score}/100  |  剩余 {count} 项)",
        "compare_header": "DXF DOCTOR  ·  修复前后对比 ({name})",
        "compare_badge": "  评分 {s1} -> {s2}/100  ·  已执行 {n} 项自动修复  ",
        "diag_badge": "  {status}  ·  评分 {score}/100  ·  {err} 错误 / {warn} 警告  ",
        "detected_defects": "检测到的缺陷",
        "applied_autofixes": "已执行的自动修复",
        "sheet_detected_defects": "{sid} 检测到的缺陷",
        "sheet_applied_autofixes": "{sid} 已执行的自动修复",
        "no_autofix_needed": "无需自动修复。",
        "overview_header": "DXF DOCTOR  ·  多图体检总览看板 ({name})",
        "overview_badge": "  已通过 {passed}/{total} 张  ·  平均分 {score}/100  ·  {issues} 项问题  ·  {sec:.2f}s  ",
        "sheet_matrix": "图纸状态矩阵（共识别 {sheets} 张 · {ents} 个图元 · {outliers} 处全局漂移）",
        "cli_status_line": "状态: {status} | 评分: {score}/100 | 图元数: {ents} | 图层数: {layers}",
        "cli_scale_line": "范围: {w:.2f} x {h:.2f} ({unit}) | 缺口容差={gap:.3g}, 吸附容差={snap:.3g}",
        "cli_no_issues": "未发现几何或制图缺陷。",
        "cli_issues_summary": "问题总计: {total} 项（{err} 错误，{warn} 警告，{info} 提示；其中 {fix} 项可自动修复）",
        "cli_autofix_tag": " [可自动修复]",
        "cli_fix_header": "DXF Doctor 自动修复 — {src} -> {dst}",
        "cli_fix_summary": "结果: {status} | 评分: {s1} -> {s2}/100 | 问题数: {i1} -> {i2} | 修复动作: {acts}",
        "cli_remaining": "剩余需人工确认的问题:",
        "cli_compare_saved": "修复前后对比图已保存: {path}",
        "cli_diag_saved": "体检标注图已保存: {path}",
        "cli_multi_header": "DXF Doctor v{ver} 多图体检 — {path}",
        "cli_multi_summary": "状态: {status} | 平均分: {score}/100 | 通过页数: {p}/{n} | 总问题: {iss} | 图元数: {ents} | 耗时: {sec:.2f}s",
        "cli_global_issues": "全局异常:",
        "cli_multi_fix_header": "DXF Doctor 多图自动修复 — {src} -> {dst}",
        "cli_multi_fix_summary": "结果: {status} | 平均分: {s1} -> {s2}/100 | 通过页数: {p1} -> {p2}/{n} | 问题数: {i1} -> {i2} | 修复动作: {acts} | 耗时: {sec:.2f}s",
        "cli_overview_saved": "总览看板已保存: {path}",
        "cli_overviews_saved": "修复前后总览看板: {b} & {a}",
        "cli_slices_saved": "问题页高清对比切片: 共 {n} 张，位于 {dir}",
        "cli_diff_header": "DXF Doctor 承重结构安全比对 — {orig} vs {mod}",
        "cli_diff_summary": "结果: {status} | 评分: {score}/100 | 核查结构边: {chk} | 完好: {ok} | 被拆改/挖空: {bad}",
        "cli_diff_clean": "全部受保护承重墙、结构柱与烟道管井均完好无损。",
        "declutter_note": "已聚焦前 {pins} 处高优标号（聚合相邻 +{absorbed} 处，其余 {dots} 处以淡点标示）· 可用 --manual-only 或交互式 HTML 逐项排查",
        "filtered_note": "已筛选视图：显示 {shown}/{total} 项（条件：{criteria}）",
        "filtered_clean_banner": "[通过]  当前筛选条件下无匹配问题（其余 {total} 项已按条件过滤）。",
        "hotspot_header": "DXF DOCTOR  ·  高频缺陷局部放大特写 ({name})",
        "hotspot_badge": "  前 {k} 处热区放大  ·  覆盖 {shown}/{total} 项问题  ",
        "hotspot_panel_title": "热区 #{idx}  ·  {count} 项问题（重点：{rules}）",
        "sheet_zoom_header": "DXF DOCTOR  ·  单页放大体检 {sid}: {title}  ({name})",
        "cli_html_saved": "离线交互式 HTML 体检报告已保存: {path}",
        "cli_hotspots_saved": "热区局部放大特写图已保存: {path}",
        "cli_markup_saved": "带不打印批注层的复核图已保存: {path}（写入 {count} 处标注，共 {layers} 个不打印图层）",
        "cli_sheet_slices_check_saved": "单页放大体检图: 共 {n} 张，位于 {dir}",
        "cli_sarif_saved": "SARIF 2.1.0 报告已保存: {path}",
        "cli_markdown_saved": "PR Markdown 汇总表已保存: {path}",
        "cli_batch_header": "DXF Doctor v{ver} 批量图纸体检 — {root}",
        "cli_batch_summary": "结果: {status} | 平均分: {score}/100 | 通过图纸: {p}/{n}（读取异常 {err}）| 总问题: {iss}（需人工 {man}）| 耗时: {sec:.2f}s",
        "cli_batch_dashboard": "项目批量交互式 HTML 总览看板已保存: {path}",
        "cli_batch_empty": "目标目录下未发现可检查的 CAD 图纸文件。",
        "cli_batch_skipped_dwg": "提示：检测到 {n} 个 .dwg 文件未纳入扫描（若本机已安装 AutoCAD 或 ODA，请加 --include-dwg）。",
        "cli_init_saved": "已生成项目配置文件: {path}（预设={preset}）",
        "cli_init_exists": "配置文件 '{path}' 已存在，已安全跳过；如需覆盖请显式传入 --force。",
    },
}


def ui_text(key: str, lang: str, **kwargs: Any) -> str:
    """Format a localized UI/CLI string for 'en' or 'zh'."""
    resolved = resolve_lang(lang)
    tmpl = _UI_STRINGS.get(resolved, _UI_STRINGS["en"]).get(key, _UI_STRINGS["en"].get(key, key))
    return tmpl.format(**kwargs) if kwargs else tmpl
