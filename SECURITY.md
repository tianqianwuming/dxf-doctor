# Security Policy

## Supported Versions

Only the latest minor release (`1.0.x`) receives security updates.

## Reporting a Vulnerability

If you discover a security issue (for example, an HTML/XSS escaping bypass in generated reports, path traversal, or unsafe command invocation in the optional DWG adapter), please **do not** open a public issue with exploit details.

Instead, report it privately via GitHub Security Advisories on this repository with:
- A concise description of the issue and affected version.
- Minimal reproduction steps (sanitize any proprietary CAD drawings before sharing).

## Local CAD File Privacy

- `dxf-doctor` runs **100% locally** and makes zero network requests during `check`, `fix`, `render`, `markup`, `sheets`, `diff`, `batch`, or MCP operations.
- Generated `.html` review studios are fully self-contained offline files with zero external CDN or telemetry calls.
- `dxf-doctor markup` strictly refuses to overwrite the source drawing.
