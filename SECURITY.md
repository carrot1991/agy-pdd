# Security Policy

## Execution Boundary & Privacy Guarantees

`agy-pdd` is designed as a **local-only, zero-dependency** Antigravity plugin:

- **Zero external packages**: All runtime scripts (`scripts/*.py`) use only the Python 3.10+ standard library.
- **No telemetry or external beacons**: The plugin does not send code, diffs, prompts, or metrics to any third-party server. All workflow artifacts stay under `.handoff/` in the user's local workspace or Antigravity's local app data directory.
- **Built-in secret & dirty-file guards**:
  - Phase 3.5 runs deterministic local secret scanning before handing diffs to reviewers.
  - Phase 6 auto-closeout isolates pre-existing dirty files (`git_baseline`) and blocks staging sensitive files (`.env`, private keys, credentials).
  - `handoff_stop_guard.py` is read-only with respect to repository files and only inspects local `.handoff/<task-id>/state.json`.
- **Non-invasive**: Never patches Antigravity binaries or bypasses built-in safety policies.

## Supported Versions

Security fixes are provided on the latest minor release on the `main` branch.

| Version | Supported |
|---|---|
| `2.2.x` | Yes |
| `< 2.2.0` | Please upgrade to the latest release |

## Reporting a Vulnerability

If you discover a security vulnerability (for example, command injection in local gate execution, path traversal in handoff state management, or unintended secret exposure):

1. **Please do not open a public GitHub Issue** containing exploit details.
2. Report privately via [GitHub Private Vulnerability Reporting](https://github.com/carrot1991/agy-pdd/security/advisories/new).
3. Include a minimal reproduction, affected file(s), and expected vs. actual behavior.

We aim to acknowledge reports within **72 hours** and ship a verified fix as quickly as possible.
