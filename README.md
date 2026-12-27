# dxf-doctor

Lint, interactively review, and safely autofix 2D DXF/DWG drawings — offline, bilingual (`en` / `zh`).

[简体中文说明](https://github.com/tianqianwuming/dxf-doctor/blob/v1.0.0/README.zh-CN.md) · [Changelog](https://github.com/tianqianwuming/dxf-doctor/blob/v1.0.0/CHANGELOG.md) · [Contributing](https://github.com/tianqianwuming/dxf-doctor/blob/v1.0.0/CONTRIBUTING.md) · [Security](https://github.com/tianqianwuming/dxf-doctor/blob/v1.0.0/SECURITY.md)

[![CI](https://github.com/tianqianwuming/dxf-doctor/actions/workflows/ci.yml/badge.svg)](https://github.com/tianqianwuming/dxf-doctor/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](https://github.com/tianqianwuming/dxf-doctor/blob/v1.0.0/pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-10B981)](https://github.com/tianqianwuming/dxf-doctor/blob/v1.0.0/LICENSE)
[![Rules: DXF001–DXF021](https://img.shields.io/badge/rules-DXF001--DXF021-F43F5E)](#rule-catalog-dxf001--dxf021)
[![MCP 1.x & 2.x](https://img.shields.io/badge/MCP-11%20Tools-8B5CF6)](#mcp-server-ai-self-check-loop)

![Floorplan Before vs After Comparison](https://raw.githubusercontent.com/tianqianwuming/dxf-doctor/v1.0.0/assets/floorplan_compare.png)

```bash
git clone https://github.com/tianqianwuming/dxf-doctor
cd dxf-doctor
uv tool install .
dxf-doctor demo -o demo_out
```

- **Offline single-file HTML5 Canvas studio (`--html`)** — zero CDN, CAD layer visibility & solo isolation (`L`), text toggle (`T`), 3-state review triage checklist (`C`/`I`/`U`) with Excel CSV export, OSNAP distance ruler (`M`), and same-viewport Before ↔ After toggle (`Space`).
- **21 deterministic rules (`DXF001`–`DXF021`), 8 with safe autofix (some partial)** — scale-adaptive across millimeters, meters, and inches; supports nested `INSERT` blocks (`ATTRIB` titleblocks), `MLINE` double-line walls, `DIMENSION` overrides + `DIMLFAC`, `HATCH`, `WIPEOUT`, `LEADER`/`MULTILEADER`, `ELLIPSE`/`SPLINE`, Paper Space `VIEWPORT`s, and multi-sheet sets.
- **Non-destructive CAD markup layers (`dxf-doctor markup`)** — writes a separate `*_review.dxf` / `*_review.dwg` copy with per-rule non-printing (`plot=0`) `_DXF_DOCTOR_*` layers (strictly refuses to overwrite the original file).
- **CLI, Python API, pre-commit, SARIF 2.1.0, PR Markdown, and 11-tool MCP server** — driven by `.dxf-doctor.toml` (`dxf-doctor init`) and 5 discipline presets (`architecture`, `interior`, `mechanical`, `cnc`, `strict`).
- **`.dxf` works pure-Python with zero CAD license** — reading and writing native `.dwg` requires local AutoCAD Core Console or the free ODA File Converter.

---

## Visual Tour

### 1. Offline Interactive CAD Review Studio (`--html`)

Zoom smoothly into dense drawings, toggle CAD layers or text (`L` / `T`), enable **Manual Review Only** to hide autofixable clutter, measure suspicious dimensions with the OSNAP ruler (`M`), triage issues (`C`/`I`/`U`), or press **`Space`** to flip **Before ↔ After** at the exact same viewport:

![Offline Interactive HTML5 Canvas Studio](https://raw.githubusercontent.com/tianqianwuming/dxf-doctor/v1.0.0/assets/html_studio_demo.png)

### 2. Automatic 2×2 Hotspot Detail Crops (`--hotspots`)

When a dense multi-elevation sheet has dozens of stacked issues inside a large titleblock, `dxf-doctor` clusters spatial hotspots and magnifies the top 4 zones into readable detail panels:

![2x2 Automatic Hotspot Detail Crops](https://raw.githubusercontent.com/tianqianwuming/dxf-doctor/v1.0.0/assets/hotspots_demo.png)

### 3. Structural Safety Diff (`dxf-doctor diff`)

Compare an original structural plan against a renovation drawing to catch removed or hollowed load-bearing shear walls, structural columns, and exhaust flues — while legally removed non-load-bearing partitions stay clean:

![Structural Safety Diff Catching Demolished Shear Wall and Column](https://raw.githubusercontent.com/tianqianwuming/dxf-doctor/v1.0.0/assets/structural_diff_demo.png)

### 4. Scale-Adaptive Mechanical (`140 × 90 mm`) & Furnished Interior (`INSERT` + Door Swings)

![CNC Bracket Before vs After Comparison](https://raw.githubusercontent.com/tianqianwuming/dxf-doctor/v1.0.0/assets/bracket_compare.png)

![Furnished Interior Plan Before vs After Comparison](https://raw.githubusercontent.com/tianqianwuming/dxf-doctor/v1.0.0/assets/interior_compare.png)

### 5. Multi-Sheet Construction Set Overview (`dxf-doctor sheets`)

Automatically splits Model Space titleblocks / spatial islands and Paper Space layouts, calibrates tolerances per sheet with a spatial hash grid, and exports a traffic-light overview + zoomed sheet slices:

![Multi-Sheet Traffic-Light Overview Dashboard](https://raw.githubusercontent.com/tianqianwuming/dxf-doctor/v1.0.0/assets/multisheet_overview.png)

<details>
<summary>Preview: Print-Friendly Light Theme Output</summary>

![Floorplan Light Theme Diagnostics](https://raw.githubusercontent.com/tianqianwuming/dxf-doctor/v1.0.0/assets/floorplan_light.png)

</details>

---

## Installation & Everyday CLI Workflows

### Install

```bash
# Install CLI globally with uv (recommended)
git clone https://github.com/tianqianwuming/dxf-doctor
cd dxf-doctor
uv tool install .

# Or install with optional MCP server support
uv tool install ".[mcp]"

# Local development environment (pytest + ruff + mcp)
uv sync --extra dev
```

### Common Commands

All commands below are single-line so they copy cleanly into Windows PowerShell, bash, and zsh:

```bash
# 1. Built-in demo (generates broken DXFs, autofixes them, renders comparisons)
dxf-doctor demo -o demo_out

# 2. Diagnose a DXF/DWG with domain presets, bilingual output, SARIF, and PR Markdown
dxf-doctor check drawing.dxf --preset architecture --lang zh
dxf-doctor check part.dxf --preset cnc --sarif results.sarif --markdown summary.md

# 3. Autofix and generate both a static PNG diff and an interactive Before/After HTML Studio
dxf-doctor fix drawing.dxf -o drawing_fixed.dxf --compare-image compare.png --html compare.html

# 4. Decluttered static PNG + 2x2 Hotspot Detail Crops + Offline Interactive HTML Studio
dxf-doctor render crowded.dwg -o diag.png --manual-only --hotspots hotspots.png --html studio.html --lang zh

# 5. Multi-sheet construction set (overview, zoomed slices, hotspots, HTML studio, or unified --fix)
dxf-doctor sheets construction_set.dwg --out-dir reports --slices --hotspots --html --manual-only --lang zh
dxf-doctor sheets construction_set.dxf --fix --out-dir reports --html --strict

# 6. Non-destructive CAD review copy with per-rule non-printing (_DXF_DOCTOR_*) layers
dxf-doctor markup drawing.dwg -o drawing_review.dwg --sheets --manual-only --lang zh

# 7. Dual-file structural redline comparison (original structure vs renovation plan)
dxf-doctor diff original_structure.dxf renovation_plan.dxf --image diff.png --lang zh

# 8. Batch-audit a project folder -> Portfolio HTML dashboard + SARIF + PR Markdown
dxf-doctor batch ./drawings --out-dir ./audit_site --html --sarif audit.sarif --markdown summary.md --preset interior --lang zh

# 9. Inspect rules/presets, scaffold project config, or check local DWG converter backend
dxf-doctor rules --preset cnc --lang zh
dxf-doctor init --preset interior --lang zh
dxf-doctor env
```

## Project Config (`.dxf-doctor.toml`), Presets & Pre-Commit

Run `dxf-doctor init --preset interior` or drop a `.dxf-doctor.toml` (or `[tool.dxf-doctor]` in `pyproject.toml`) in your repo root — both CLI and MCP tools discover it automatically:

```toml
preset = "interior"          # architecture | interior | mechanical | cnc | strict
lang = "zh"                  # en | zh | auto
strict = false
ignore_rules = ["DXF008"]
extra_structural_layers = ["CORE_SHEAR", "主梁"]
```

You can also enforce DXF checks on every commit via [pre-commit](https://pre-commit.com/) (`.pre-commit-hooks.yaml` included):

```yaml
repos:
  - repo: https://github.com/tianqianwuming/dxf-doctor
    rev: v1.0.0
    hooks:
      - id: dxf-doctor-check
        args: ["--preset", "cnc"]
```

---

## Rule Catalog (`DXF001` – `DXF021`)

| Code | Rule Slug | Severity | Autofix | What It Catches |
| :--- | :--- | :---: | :---: | :--- |
| `DXF001` | `zero-length-entity` | `error` | Yes | Zero-length `LINE`, zero-radius `CIRCLE`/`ARC`, degenerate `LWPOLYLINE`, consecutive duplicate vertices |
| `DXF002` | `duplicate-entity` | `error` / `warning` | Same-layer | Exact/near-exact duplicate `LINE` (forward or reversed), `LWPOLYLINE`, `CIRCLE`, `ARC`, `TEXT`/`MTEXT`, and `INSERT` blocks |
| `DXF003` | `collinear-overlap` | `warning` | Yes | Partially or fully overlapping collinear `LINE`s on the same layer (ignores clean end-to-end touches) |
| `DXF004` | `open-contour-gap` | `error` | Yes | Near-closed `LWPOLYLINE` micro-gaps, open corner gaps (snaps to exact intersection), T-junction undershoots (skips dashed/center linetypes, stair treads, U-caps) |
| `DXF005` | `dangling-spur` | `warning` | Yes | Corner overshoot stubs past junctions and isolated stray micro-line fragments (protects centerlines/dashed linetypes) |
| `DXF006` | `text-geometry-collision` | `warning` | TEXT/MTEXT | `TEXT`/`MTEXT` and `DIMENSION` text colliding with walls (`LINE`/`MLINE`), blocks, or furniture (respects `MTEXT` masks, `WIPEOUT`, titleblock cells, grid/hatch layers) |
| `DXF007` | `text-overlap` | `warning` | TEXT/MTEXT | Overlapping `TEXT`/`MTEXT` or `DIMENSION` labels (nudges colliding label to nearest open space) |
| `DXF008` | `spatial-outlier` | `warning` | — | Stray entities placed far outside the main drawing cluster that break Zoom Extents |
| `DXF009` | `single-layer-dump` | `info` | — | Complex drawings dumping all geometry and annotations onto default layer `0` |
| `DXF010` | `furniture-wall-overlap` | `warning` | — | Furniture/fixture blocks or outlines strictly piercing wall lines (valid flush placement is never flagged) |
| `DXF011` | `door-swing-interference` | `warning` | — | Architectural door swing sectors (standalone `ARC` or `INSERT` door blocks) colliding with furniture |
| `DXF012` | `non-coplanar-z` | `warning` | Yes | 2.5D dirty non-zero Z elevations (common in Revit/SketchUp exports) with safe `Z=0` flattening (true 3D models skipped) |
| `DXF013` | `external-or-proxy-dependency` | `warning` | — | Custom proxy entities (`ACAD_PROXY_ENTITY`, e.g. TArch) and unbound external references (`XREF`) |
| `DXF014` | `dimension-text-override` | `error` | — | Hardcoded numeric `DIMENSION` text overrides contradicting true CAD geometry (respects `<>`, `EQ`, and `DIMLFAC`) |
| `DXF015` | `non-plot-or-construction-entity` | `warning` | — | Drafted geometry placed on `Defpoints` or `plot=0` structural layers, plus printable `XLINE`/`RAY` |
| `DXF016` | `self-intersecting-polyline` | `error` | — | Self-intersecting `LWPOLYLINE`/`POLYLINE` contours that break area takeoffs, hatching, BIM extrusion, or CNC paths |
| `DXF017` | `layout-viewport-hygiene` | `warning` / `info` | — | Active Paper Space `VIEWPORT`s using non-standard zoom scales (e.g. `1:91.59`) or left unlocked |
| `DXF018` | `structural-demolition-conflict` | `error` | — | Demolition/cutout layers or openings encroaching on protected load-bearing/shear walls (`LINE`/`MLINE`), columns, flues, or shafts (plus `dxf-doctor diff`) |
| `DXF019` | `near-orthogonal-skew` | `warning` | — | Accidentally skewed near-horizontal/near-vertical lines (`0.05°–1.0°`), ignoring slope/roof/site layers and rotated wings |
| `DXF020` | `mirrored-text-or-block` | `warning` | — | Horizontally mirrored or upside-down `TEXT`/`MTEXT` and negatively-scaled text-bearing `INSERT` blocks |
| `DXF021` | `hole-interference-or-thin-wall` | `error` / `warning` | — | Basic 2D DFM: overlapping non-concentric drill holes, thin inter-hole webs, and holes breaking through part edges |

### Honest 2D CAD Scope Boundaries

`dxf-doctor` is a **deterministic 2D geometric & drafting gate**, not a 3D FEA/CAM solver:
- **`.dxf` vs `.dwg` dependencies**: `.dxf` reading, linting, autofixing, HTML Studio, and markup work **pure-Python with zero external CAD licenses**. Reading and writing native `.dwg` files requires a local converter (AutoCAD Core Console `accoreconsole.exe` or the free **ODA File Converter**; run `dxf-doctor env` to check what is detected).
- It cannot infer which unlayered walls are load-bearing without either explicit structural layer naming or an original reference drawing (`dxf-doctor diff`).
- It cannot verify 3D orthographic projection consistency (first-angle vs third-angle view reversals) or 3D CNC toolpath/structural load calculations.
- Custom third-party binary proxies (e.g. unexploded TArch objects) are flagged via `DXF013` rather than silently ignored.

---

## Python API

```python
from dxf_doctor import (
    diagnose,
    diagnose_directory,
    export_html_report,
    export_marked_cad,
    fix_file,
    load_check_config,
)

cfg = load_check_config(preset="interior", lang="en")
report = diagnose("floorplan.dxf", config=cfg)
fix_report = fix_file("floorplan.dxf", "floorplan_fixed.dxf", config=cfg)

# Interactive Before <-> After Canvas Studio (press Space to flip, M to measure)
export_html_report("floorplan.dxf", "studio.html", fix_report=fix_report, config=cfg)

# Non-destructive CAD copy with plot=0 _DXF_DOCTOR_* layers
export_marked_cad("floorplan.dxf", "floorplan_review.dxf", report=report, config=cfg)

# Batch-audit an entire project folder into an offline Portfolio HTML site
batch = diagnose_directory("./drawings", config=cfg, out_dir="./audit_site", export_html=True)
```

## MCP Server (AI Self-Check Loop)

`dxf-doctor` ships with a stdio MCP server (`dxf-doctor-mcp`) tested against both `mcp` 1.x and `mcp` 2.x, auto-discovering `.dxf-doctor.toml` and exposing **11 tools**:

- `list_rules` — list all `DXF001`–`DXF021` rules and built-in discipline presets (`en`/`zh`)
- `check_dxf` — run `DXF001`–`DXF021` with optional `preset` and return structured JSON diagnostics (`lang="en"|"zh"|"auto"`)
- `fix_dxf` — apply deterministic autofixes and optionally render a Before/After PNG or interactive HTML Studio
- `render_dxf_diagnostics` — render a decluttered PNG/SVG (priority clustering, `--manual-only`, and optional 2×2 hotspot crops)
- `export_html_report` — export an offline interactive HTML5 Canvas Studio (layer manager, triage, ruler, focus mode, filters)
- `export_marked_cad` — write a non-destructive `.dxf`/`.dwg` review copy with non-printing `_DXF_DOCTOR_*` layers
- `check_sheets_dxf` — auto-detect multiple sheets in one DXF/DWG and diagnose each independently
- `fix_sheets_dxf` — autofix a multi-sheet drawing and export traffic-light overviews + zoomed slices
- `diff_structural_dxf` — compare an original structural drawing against a modified plan (`DXF018`)
- `check_batch_dxf` — recursively audit a directory of CAD drawings with presets & Portfolio HTML dashboard
- `generate_demo_dxf` — generate synthetic test drawings (`floorplan`, `bracket`, or `interior`)

```json
{
  "mcpServers": {
    "dxf-doctor": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/dxf-doctor", "--extra", "mcp", "dxf-doctor-mcp"]
    }
  }
}
```

## Development

```bash
uv sync --extra dev
uv run ruff check src tests
uv run pytest -v
```

## License

MIT — see [LICENSE](https://github.com/tianqianwuming/dxf-doctor/blob/v1.0.0/LICENSE).
