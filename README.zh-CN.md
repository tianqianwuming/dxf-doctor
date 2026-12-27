# dxf-doctor

二维 DXF/DWG 图纸质检、离线交互式审图台与保守自动修复工具 — 纯离线运行，原生中英双语。

[English README](README.md) · [更新日志](CHANGELOG.md) · [贡献指南](CONTRIBUTING.md) · [安全说明](SECURITY.md)

[![CI](https://github.com/tianqianwuming/dxf-doctor/actions/workflows/ci.yml/badge.svg)](https://github.com/tianqianwuming/dxf-doctor/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-10B981)](LICENSE)
[![规则: DXF001–DXF021](https://img.shields.io/badge/%E8%A7%84%E5%88%99-DXF001--DXF021-F43F5E)](#体检规则清单dxf001--dxf021)
[![MCP: 11 工具](https://img.shields.io/badge/MCP-11%20%E5%B7%A5%E5%85%B7-8B5CF6)](#接入-mcpai-自主修图闭环)

![建筑平面图修复前后对比](assets/floorplan_compare.png)

```bash
git clone https://github.com/tianqianwuming/dxf-doctor
cd dxf-doctor
uv tool install .
dxf-doctor demo -o demo_out
```

- **单文件离线 HTML5 Canvas 审图台（`--html`）**：免联网、零 CDN，支持 CAD 图层开关与孤立查看（`L`）、文字开关（`T`）、三态审图复核闭环（`C`/`I`/`U`，自动存浏览器并可导出审图 CSV）、OSNAP 测距尺（`M`）与同视口「修复前 ↔ 修复后」空格瞬切（`Space`）。
- **21 条确定性校验规则（`DXF001`–`DXF021`），其中 8 条支持保守自动修复（部分规则为部分修复）**：毫米/米/英寸自适应容差，支持 `INSERT` 嵌套图块（含标题栏 `ATTRIB`）、`MLINE` 双线墙、`DIMENSION` 假尺寸与 `DIMLFAC`、`HATCH`/`WIPEOUT`/`LEADER`/`ELLIPSE`/`SPLINE`、Paper Space 视口及多图合一施工图。
- **不打印 CAD 批注层导出（`dxf-doctor markup`）**：绝不修改原图，另存 `*_review.dxf/.dwg` 复核副本，按规则写入 `plot=0`（不打印）的 `_DXF_DOCTOR_*` 彩色图层，方便直接在 AutoCAD 里开关图层改图。
- **CLI、Python 库、pre-commit、SARIF 2.1.0、PR Markdown 与 11 工具 MCP Server**：支持 `.dxf-doctor.toml` 自动发现（`dxf-doctor init`）及 5 大行业预设（`architecture` / `interior` / `mechanical` / `cnc` / `strict`）。
- **`.dxf` 纯 Python 零授权运行**：直接读写原生 `.dwg` 需本机装有 AutoCAD Core Console 或免费 ODA File Converter。

---

## 效果预览

### 1. 离线交互式 HTML5 Canvas 审图台（`--html`）

拖放滚轮自由缩放、开关 CAD 图层或文字（`L` / `T`）、一键勾选「仅看需人工处理」屏蔽可自动修杂项、按 `M` 拉尺测距核实假标注、按 `C`/`I`/`U` 逐条复核导出审图单，或按 `Space` 在同一视口瞬切修复前后：

![离线交互式 HTML5 Canvas 审图台](assets/html_studio_demo.png)

### 2. 自动 2×2 热区局部放大特写（`--hotspots`）

大图框里塞了多张立面/大样、传统标圈全糊在一起时，自动按空间热区拆成 4 格放大特写，尺寸数字与缺口清晰可见：

![2x2 热区局部放大特写](assets/hotspots_demo.png)

### 3. 双图承重结构安全比对（`dxf-doctor diff`）

原结构图 vs 拆改方案图自动比对，抓出被拆除、挖空的承重剪力墙与结构柱，正常拆除的非承重隔墙与完好烟道不误报：

![双图承重结构安全比对](assets/structural_diff_demo.png)

### 4. 机械加工件（`140 × 90 mm`）与满家具家装（图块 / 开门碰撞）

![机械安装板修复前后对比](assets/bracket_compare.png)

![满家具家装布置图检测与修复对比](assets/interior_compare.png)

### 5. 多图合一施工图总览看板（`dxf-doctor sheets`）

单模型空间多张混排图纸 + Paper Space 布局页自动分图、每页独立尺度体检，输出红绿灯总览看板与单页切片：

![多图合一施工图红绿灯总览看板](assets/multisheet_overview.png)

<details>
<summary>预览：适合打印的浅色主题（light）</summary>

![浅色打印主题体检图](assets/floorplan_light.png)

</details>

---

## 安装与常用命令

### 安装

```bash
# 使用 uv 全局安装 CLI（推荐）
git clone https://github.com/tianqianwuming/dxf-doctor
cd dxf-doctor
uv tool install .

# 同时安装 MCP Server 可选依赖
uv tool install ".[mcp]"

# 本地开发环境（pytest + ruff + mcp）
uv sync --extra dev
```

### 常用命令

以下命令均为单行写法，Windows PowerShell、bash、zsh 均可直接复制执行：

```bash
# 1. 运行内置演示（自动生成样例图、修复并导出对比图）
dxf-doctor demo -o demo_out

# 2. 单图体检（支持五大行业预设、中文输出、SARIF 与 PR Markdown）
dxf-doctor check drawing.dwg --preset interior --lang zh
dxf-doctor check part.dxf --preset cnc --sarif results.sarif --markdown summary.md --lang zh

# 3. 一键自动修复 + 静态对比 PNG + 交互式前后切换 HTML 审图台（按 Space 瞬切）
dxf-doctor fix drawing.dxf -o drawing_fixed.dxf --compare-image compare.png --html compare.html --lang zh

# 4. 降噪体检图 + 2×2 热区放大特写 + 离线交互式 HTML 审图台
dxf-doctor render crowded.dwg -o diag.png --manual-only --hotspots hotspots.png --html studio.html --lang zh

# 5. 多图合一施工图（总览看板 + 单页放大/热区切片 + 交互式 HTML，或 --fix 统一修复）
dxf-doctor sheets 全套施工图.dwg --out-dir reports --slices --hotspots --html --manual-only --lang zh
dxf-doctor sheets 全套施工图.dxf --fix --out-dir reports --html --strict --lang zh

# 6. 另存带不打印批注层的复核图（绝不动原文件，_DXF_DOCTOR_* 图层均设 plot=0）
dxf-doctor markup drawing.dwg -o drawing_review.dwg --sheets --manual-only --lang zh

# 7. 双图承重结构安全比对（原结构图 vs 拆改方案图）
dxf-doctor diff 原始结构图.dxf 拆改方案图.dxf --image diff.png --lang zh

# 8. 整个项目目录批量巡检 -> Portfolio 总览 HTML + 各图交互页 + SARIF + Markdown
dxf-doctor batch ./施工图目录 --out-dir ./audit_site --html --sarif audit.sarif --markdown summary.md --preset architecture --lang zh

# 9. 查看规则目录、一键生成项目配置文件、检查本机 DWG 后端与环境
dxf-doctor rules --preset interior --lang zh
dxf-doctor init --preset interior --lang zh
dxf-doctor env --lang zh
```

## 项目配置文件（`.dxf-doctor.toml`）与行业预设

运行 `dxf-doctor init --preset interior --lang zh` 即可生成带中文注释的项目配置，CLI 与 MCP 工具都会自动识别：

```toml
preset = "interior"          # architecture | interior | mechanical | cnc | strict
lang = "zh"                  # zh | en | auto
strict = false
ignore_rules = ["DXF008"]
extra_structural_layers = ["核心筒墙", "主梁"]
```

---

## 体检规则清单（`DXF001` – `DXF021`）

| 编号 | 规则名 | 级别 | 自动修复 | 检测内容 |
| :--- | :--- | :---: | :---: | :--- |
| `DXF001` | `zero-length-entity` | `error` | 支持 | 零长度直线、零半径圆/圆弧、退化多段线、连续重复顶点 |
| `DXF002` | `duplicate-entity` | `error` / `warning` | 同层支持 | 完全或近似重合的直线（含反向）、多段线、圆、圆弧、文本以及同名同位 `INSERT` 图块 |
| `DXF003` | `collinear-overlap` | `warning` | 支持 | 同层共线局部/完全重叠线段（正常首尾相接不误报） |
| `DXF004` | `open-contour-gap` | `error` | 支持 | 未闭合多段线微小缺口、墙角微缺口（还原精确交点）、T 型欠伸（自动跳过虚线/中心线、平行踏步与 U 形端盖） |
| `DXF005` | `dangling-spur` | `warning` | 支持 | 墙体转角过冲毛刺、完全孤立的微小碎线头（自动保护中心线/点画线出头） |
| `DXF006` | `text-geometry-collision` | `warning` | 普通文本支持 | 文字及 `DIMENSION` 标注数字与墙体（含 `MLINE` 双线墙）/图块/家具碰撞（尊重 MTEXT 遮罩、`WIPEOUT`、图框标题栏与轴网/填充层） |
| `DXF007` | `text-overlap` | `warning` | 普通文本支持 | 文字标签或 `DIMENSION` 尺寸标注互相重叠打架 |
| `DXF008` | `spatial-outlier` | `warning` | 诊断提示 | 远离主图区域的漂移孤立图元（导致全图缩放失真） |
| `DXF009` | `single-layer-dump` | `info` | 诊断提示 | 复杂图纸把所有几何和文字堆在默认 `0` 图层 |
| `DXF010` | `furniture-wall-overlap` | `warning` | 诊断提示 | 家具/洁具图块或轮廓严格穿墙（正常紧贴墙面摆放不误报） |
| `DXF011` | `door-swing-interference` | `warning` | 诊断提示 | 门扇开启扇区（独立圆弧或门图块）与家具/洁具碰撞打架 |
| `DXF012` | `non-coplanar-z` | `warning` | 支持 | 2.5D 非共面 Z 轴脏数据检测与安全拍平 `Z=0`（真 3D 模型自动跳过） |
| `DXF013` | `external-or-proxy-dependency` | `warning` | 诊断提示 | 检测天正等自定义代理实体（`ACAD_PROXY_ENTITY`）与未绑定外部参照（`XREF`） |
| `DXF014` | `dimension-text-override` | `error` | 诊断提示 | 假尺寸检测：手工强改 `DIMENSION` 标注数值且与真实几何矛盾（放行合法 `<>`、`EQ` 及 `DIMLFAC`） |
| `DXF015` | `non-plot-or-construction-entity` | `warning` | 诊断提示 | 误放在 `Defpoints` 或关打印（`plot=0`）层的正式构件，以及留在可打印层的 `XLINE`/`RAY` |
| `DXF016` | `self-intersecting-polyline` | `error` | 诊断提示 | 自身交叉打结的多段线轮廓（避免算量、填充、BIM 翻模或 CNC 报错） |
| `DXF017` | `layout-viewport-hygiene` | `warning` / `info` | 诊断提示 | Paper Space 活动视口使用非标准缩放比例（如 `1:91.59`）或未锁定 |
| `DXF018` | `structural-demolition-conflict` | `error` | 诊断提示 | 承重结构红线：拆除/开洞层或门窗切入承重墙/剪力墙（含 `MLINE`）/结构柱/烟道管井（另支持 `dxf-doctor diff` 双图比对） |
| `DXF019` | `near-orthogonal-skew` | `warning` | 诊断提示 | 画歪检测：近水平/竖直线段倾斜 `0.05°–1.0°`（自动放行坡度/屋面/地形层与整栋斜翼） |
| `DXF020` | `mirrored-text-or-block` | `warning` | 诊断提示 | 画反检测：镜像反字/上下倒置文字及负缩放倒置的含文字图块 |
| `DXF021` | `hole-interference-or-thin-wall` | `error` / `warning` | 诊断提示 | 基础加工 DFM：非同心圆孔切穿、孔间薄壁易撕裂及圆孔切破零件轮廓边 |

### 诚实的 2D CAD 能力边界

`dxf-doctor` 定位为**确定性 2D 几何与制图规范门禁**，不替代 3D 有限元或 CAM 仿真：
- **`.dxf` 与 `.dwg` 依赖说明**：处理 `.dxf` 文件时 **纯 Python 零授权运行**；直接读写原生 `.dwg` 需要本机装有 AutoCAD Core Console（`accoreconsole.exe`）或免费 **ODA File Converter**（运行 `dxf-doctor env --lang zh` 可一键检测本机后端）。
- 对完全不分图层且未提供原结构参考图的单张纯线稿，无法凭空臆断哪堵墙是承重墙（需规范分图层或使用 `dxf-doctor diff` 传入原结构图）。
- 不校验三维第一视角/第三视角正投影关系、结构受力计算或三维刀路碰撞。
- 未分解的天正等第三方自定义代理对象会通过 `DXF013` 明确提醒导出标准 T3/DXF，绝不静默漏报。

---

## 接入 MCP（AI 自主修图闭环）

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

提供 **11 个工具**：`list_rules`、`check_dxf`、`fix_dxf`（支持输出交互式对比 HTML）、`render_dxf_diagnostics`（支持降噪筛选与热区特写）、`export_html_report`、`export_marked_cad`、`check_sheets_dxf`、`fix_sheets_dxf`、`diff_structural_dxf`、`check_batch_dxf`、`generate_demo_dxf`（兼容 `mcp` 1.x 与 2.x，全部自动读取 `.dxf-doctor.toml` 并支持 `preset` 与 `lang="zh"`）。

## 本地开发与测试

```bash
uv sync --extra dev
uv run ruff check src tests
uv run pytest -v
```

## 开源协议

MIT，详见 [LICENSE](LICENSE)。
