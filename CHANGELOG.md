# Changelog

All notable changes to `dxf-doctor` are documented in this file.

## [1.0.0] - 2026-12-27

First stable release of `dxf-doctor` (`DXF001`–`DXF021`, offline HTML5 Canvas Studio, CAD markup layers, safe autofixer, multi-sheet & directory batch audits, CI SARIF/PR Markdown, pre-commit hooks, and 11-tool MCP server).

### Added
- **Legacy DXF R12 (`AC1009`) Markup Compatibility (`cad_markup.py`)**: automatically falls back to R12-compatible `TEXT` labels and 4-`LINE` frames (skipping R2000-only `plot=0`) so legacy laser/CNC and archive R12 drawings never raise `DXFVersionError`.
- **Multi-File CLI & Pre-Commit Support (`cli.py`, `.pre-commit-hooks.yaml`)**: `dxf-doctor check` and `dxf-doctor sheets` now accept multiple file paths in one invocation (merging SARIF/Markdown and exit codes) so multi-file `pre-commit` commits work cleanly.
- **Crash-Safe Atomic DXF Writes & ODA `.dwg` Write-Back (`dwg.py`)**: `save_cad_document` writes `.dxf` via a same-directory temp file + `os.replace` so interrupted in-place fixes never corrupt the source drawing; `convert_dxf_to_dwg` now also supports the free ODA File Converter.
- **Release Hardening & Packaging (`pyproject.toml`, `.github/workflows/ci.yml`)**: PEP 639 `license = "MIT"` + `license-files = ["LICENSE"]`, explicit `sdist` whitelist, stricter `ruff` lint (`C4`, `PIE`), isolated `mcp 1.x` compatibility CI job, and isolated `uvx --from dist/*.whl` wheel smoke test.

### Fixed
- **Deep & Cyclic Block Expansion (`geometry.py`)**: increased `iter_expanded_insert` depth limit from `4` to `8` and added explicit ancestor cycle tracking to short-circuit self-referencing block definitions immediately.
- **Empty Parse Error Messages (`cli.py`, `batch.py`)**: truncated/corrupt DXF files raising empty `ezdxf` exceptions now emit a clear `<ErrorType>: failed to parse CAD file` message instead of a blank `Error:`.
- **HTML Title Escaping (`html_viewer.py`)**: switched `<title>` interpolation to `html.escape(..., quote=True)` with dedicated XSS regression coverage.

## [0.9.0] - 2026-12-27

### Added
- **HTML5 Canvas Studio Pro (`html_viewer.py`)**:
  - **Real CAD Layer Manager (`L` key)** with per-layer visibility checkboxes, search filter, All/None toggles, and one-click **Solo** layer isolation (hidden layers are skipped by OSNAP too).
  - **One-Click CAD Text Toggle (`T` key)** to inspect clean vector linework on text-heavy sheets.
  - **3-State Review Triage Checklist (`C` Confirmed / `I` Dismissed / `U` Reopen)** with progress bar, `localStorage` persistence per drawing, auto-advance in open-only filter mode, and **Triage column** included in exported UTF-8-BOM Excel CSV checklists.
  - **Dynamic Physical Scale Bar** adapting smoothly to mm/m/in zoom levels, **clickable emerald After-stage fix markers** with inspector details, and `?` keyboard shortcut reference modal.
- **Self-Documenting CLI & Project Scaffolding (`cli.py`, `catalog.py`)**:
  - `dxf-doctor rules [--preset ...] [--lang zh|en] [--json]` — inspect all `DXF001`–`DXF021` rules and discipline presets from a single source of truth (`catalog.py`).
  - `dxf-doctor init [--preset ...] [--lang zh|en]` — scaffold a commented `.dxf-doctor.toml` starter config without overwriting existing files unless `--force` is passed.
  - `dxf-doctor env` — inspect Python/package versions, local DWG converter backend (AutoCAD / ODA), and auto-discovered project config.
- **MCP Server Alignment (`mcp_server.py`)**:
  - All MCP diagnostic/fix/render/diff tools now auto-discover `.dxf-doctor.toml` and accept `preset` (`architecture`, `interior`, `mechanical`, `cnc`, `strict`).
  - Added 11th MCP tool `list_rules` so AI agents can query active rules and presets directly.
- **Block Text Rendering (`rules.py`, `geometry.py`, `renderer.py`)**:
  - Extracts read-only `INSERT` block texts and visible `ATTRIB` titleblock attributes (`SceneIndex.block_texts`) for crisp PNG & HTML Studio rendering without triggering false-positive text collision rules.
- **Open-Source Community & CI Hooks**: added `.pre-commit-hooks.yaml`, `SECURITY.md`, and `.github/ISSUE_TEMPLATE/`.

### Fixed
- **Non-UTF-8 Terminal Crash (`cli.py`, `i18n.py`)**: added safe stdio error fallback (`reconfigure(errors="replace")`) and pure-ASCII English CLI separators so `LANG=C` / ASCII CI containers and CP1252/GBK Windows consoles never crash with `UnicodeEncodeError`.
- **`sheets --fix` Export Flags (`cli.py`)**: `--html-out`, `--sarif`, and `--markup` now work properly when combined with `dxf-doctor sheets --fix`.
- **HTML Studio Edge Cases (`html_viewer.py`)**:
  - Added `execCommand("copy")` + `window.prompt` fallback so copying AutoCAD `_ZOOM C` commands works reliably when opening local `file://` HTML files.
  - Multi-sheet pill bar now updates counts and traffic-light dots live when toggling **Before ↔ After** (`Space`).
  - Replaced hardcoded `1e4` zoom cap with drawing-relative dynamic zoom bounds so meter/inch drawings zoom smoothly down to sub-millimeter gaps.
- **Dynamic SARIF Version & Empty Batch Hint (`sarif.py`, `batch.py`)**: SARIF driver version now tracks `__version__` automatically, and `batch` explicitly reports skipped `.dwg` files when `--include-dwg` is omitted.

## [0.8.0] - 2026-12-27

### Added
- **AutoCAD `MLINE` double-wall parsing**: extracts `MLINE` virtual boundary segments in `geometry.py` & `rules.py` so double-line walls drawn with AutoCAD `ML` render faithfully and participate in text/furniture/structural checks.
- **Project Configuration & Domain Presets (`config.py`)**: auto-discovers `.dxf-doctor.toml` / `pyproject.toml [tool.dxf-doctor]` (zero extra dependencies via Python stdlib `tomllib`) and adds `--preset architecture | interior | mechanical | cnc | strict`.
- **Interactive HTML Studio Upgrades (`html_viewer.py`)**:
  - 2-point live CAD Distance Measurement Ruler (`M` key) with live `L`, `ΔX`, `ΔY` readout.
  - Smooth 60 FPS cubic ease-out camera fly-to animations when jumping to defects or sheets.
  - Live **Before ↔ After** toggle (`Space` key) at identical zoom/pan coordinates via `dxf-doctor fix --html` and `dxf-doctor sheets --fix --html`.
  - In-browser Chinese / English UI switcher (`中文 / EN`).
- **Batch Directory Auditing & CI Native Exports (`batch.py`, `sarif.py`)**:
  - `dxf-doctor batch <dir>` recursively scans `.dxf` / `.dwg` projects and builds a standalone offline Portfolio HTML dashboard (`index.html`) linking directly into each drawing's Canvas Studio.
  - Native **SARIF 2.1.0** (`--sarif`) for GitHub Code Scanning / VS Code SARIF Viewer and **GitHub PR Markdown** (`--markdown`) for `$GITHUB_STEP_SUMMARY`.
- **Packaging & CI**: PEP 561 `py.typed` marker, Ubuntu + Windows CI matrix, and wheel build smoke check.

## [0.7.0] - 2026-12-27

### Added
- **Engineering Risk Priority Ranking**: sorts high-risk manual defects (`DXF018`, `DXF014`, `DXF021`, `DXF011`, `DXF019`) ahead of autofixable mechanical clutter (`DXF001`–`DXF003`).
- **Static PNG Decluttering & 2×2 Hotspot Detail Crops**: spatial clustering (`+N` pills), configurable `--max-pins`, adaptive ring radius, low-priority micro-dots, `--manual-only` / `--min-severity` / `--rules` filtering, check-only `sheets --slices`, and automatic 2×2 zoomed hotspot grids (`--hotspots`).
- **Offline Interactive HTML5 Canvas Viewer**: single zero-dependency `.html` report with pan/zoom, Focus / Dynamic Cluster / All / Raw (`H`) modes, sheet switcher, rule/layer/severity filters, and one-click AutoCAD `_ZOOM C` copy.
- **Non-Destructive CAD Markup Layers (`dxf-doctor markup`)**: exports a separate review `.dxf`/`.dwg` copy with per-rule non-printing (`plot=0`) `_DXF_DOCTOR_*` layers; strictly refuses to overwrite input files.

## [0.6.0] - 2026-12-26

### Added
- **Domain & Manufacturability Rules (`DXF018`–`DXF021`)**: structural demolition redlines (`DXF018`), dual-drawing structural comparison (`dxf-doctor diff`), near-orthogonal skewed line detection (`DXF019`), mirrored text/block detection (`DXF020`), and basic 2D hole DFM checks (`DXF021`).
- **Full Bilingual i18n (`--lang en | zh | auto`, `DXF_DOCTOR_LANG`)** across diagnostics, autofixes, CLI, and rendered sheets.

## [0.5.0] - 2026-12-26

### Added
- **Engineering CAD Rules (`DXF014`–`DXF017`)**: hardcoded dimension override detection (`DXF014`), Defpoints/non-plot/XLINE hygiene (`DXF015`), self-intersecting polylines (`DXF016`), and Paper Space viewport scale/lock hygiene (`DXF017`).
- **Production Hardening**: hidden/frozen layer filtering, linetype-aware gap/spur checks, clean `MTEXT` formatting stripping, `WIPEOUT`/`HATCH`/`LEADER`/`MULTILEADER` support.

## [0.4.0] - 2026-12-26

### Added
- Transparent local `.dwg` support via AutoCAD Core Console or ODA File Converter.
- `DXF012` non-coplanar 2.5D Z detection & safe `Z=0` flattening, `DXF013` proxy/XREF detection, and Paper Space layout auditing.

## [0.1.0 – 0.3.0]

### Added
- Core scale-adaptive rules (`DXF001`–`DXF011`), conservative idempotent autofixer, blueprint/light visual diff renderer, nested `INSERT` block & furnished interior support, multi-sheet modelspace splitting (`dxf-doctor sheets`), and stdio MCP Server (`dxf-doctor-mcp`).
