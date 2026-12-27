# Contributing to dxf-doctor

Contributions are welcome! Here is how to set up a local development environment and add new rules or autofix passes cleanly.

## Setup

```bash
uv sync --extra dev
uv run ruff check src tests
uv run pytest -v
```

## Adding a New Rule (`DXF0xx`)

1. Implement a standalone pure function `check_<name>(scene: SceneIndex, config: CheckConfig) -> list[Issue]` in `src/dxf_doctor/rules.py` and register it in `ALL_RULE_CHECKS`.
2. Respect `config.is_rule_enabled("DXF0xx")` and derive tolerances from `scene.scale` so the rule stays scale-invariant across millimeters, meters, and inches.
3. Add both **positive tests** (the defect is caught) and **negative / false-positive guard tests** (clean architectural/mechanical drawings do not trigger) in `tests/test_rules.py`.
4. If the defect can be repaired deterministically without inventing ambiguous geometry, add a conservative autofix pass in `src/dxf_doctor/fixer.py` and verify **idempotency** in `tests/test_fixer.py` (running `fix_document` twice yields zero actions on the second pass).
5. Document the rule in `README.md` and `README.zh-CN.md`.
