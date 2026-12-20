---
name: safe-start-for-codex
description: Inspect, configure, simulate, gate, and restore local Codex Desktop automations via deterministic CLI and JSON interfaces without startup surges.
version: 1.1.6
---

# Safe Start for Codex — Product Skill (`SKILL.md`)

## 1. Capability Index & Supported Version

- **Package & Version:** `safe-start-for-codex` `1.1.6` (MIT License, pure Python `>=3.11` standard-library core)
- **Canonical Entrypoints:** `safe-start-for-codex` CLI, `python -m safe_start_for_codex`, `START.bat` (Windows launcher), and localhost Web Dashboard (`127.0.0.1:8765`)
- **Machine Discovery:** [`llms.txt`](llms.txt) (canonical index) and [`llm.txt`](llm.txt) (compatibility pointer)

| Actor | Supported Workflows |
|:---|:---|
| **Human Operator** | Launch Codex Desktop through `START.bat`, `safe-start-for-codex start`, or `safe-start-for-codex tray`; monitor live release progress on `http://127.0.0.1:8765/`. |
| **LLM / Coding Agent (Read-Only Diagnostics)** | Query gating snapshots (`status --json`), inspect configuration (`config-show`), evaluate missed rare schedules (`catchup-plan --json`), preview restores (`restore-latest --dry-run --json`), and audit companion process health (`zombie-killer-report --json`). |
| **LLM on Behalf of User (Mutating Actions)** | Create atomic manual backups (`backup --json`), initialize gate config (`config-init --json`), restore tool-paused automations (`restore-latest --json`), or simulate startup pacing (`dry-run`). |

### Explicit Non-Goals & Boundaries
- **Never Force-Runs Automations (`INV-CATCH-05`):** Catch-up planning only prioritizes eligible schedules into the initial unpause batch; it never triggers Codex's manual "Run now" action or reads prompt bodies from SQLite.
- **Strict User-Mode Non-Elevation (`INV-SEC-02`):** Runs exclusively as `RunAsInvoker`; never requests UAC/admin privileges.
- **100% Local-First & Zero-Egress (`INV-LOCAL-01`):** Performs zero outbound HTTP/telemetry requests; dashboard requests with non-loopback `Host` headers are rejected with HTTP `403` (DNS-rebinding guard).
- **Selective Restoration (`INV-RESTORE-04`):** Only automations paused by Safe Start (`tool_paused: true`) are restored; user-paused (`PAUSED`) and `DISABLED` automations remain untouched.

---

## 2. Prerequisites & Configuration (Zero Embedded Credentials)

- **Environment Variables (Optional):**
  - `CODEX_HOME`: Overrides `~/.codex` (automations read from `$CODEX_HOME/automations/*/automation.toml`; snapshots and logs stored under `$CODEX_HOME/automation-safe-start/`).
  - `SAFE_START_LOG_DIR`: Overrides tray startup error log directory (`$CODEX_HOME/automation-safe-start/logs`).
- **Installation:**
  ```powershell
  python -m pip install -e .
  # Optional Windows system-tray dependencies (Pillow + pystray):
  python -m pip install -e ".[tray]"
  ```
- **Configuration File (`$CODEX_HOME/automation-safe-start/config.json`):**
  Keys: `initial_release` (`3`), `interval_minutes` (`5`), `startup_delay_seconds` (`45`), `min_future_lead_minutes` (`2`), `launch` (`true`), `cleanup` (`true`), `catchup_enabled` (`false`), `catchup_lookback_days` (`30`), `catchup_max_per_start` (`1`), `catchup_min_period_hours` (`24`).

---

## 3. Deterministic Machine Invocations & JSON Schemas

Delegate schedule arithmetic, snapshot inspection, and TOML state updates to the CLI instead of manually editing `automation.toml` files (multi-line `"""..."""` / `'''...'''` prompts and `[subtable]` sections are protected by Safe Start's root-table parser and crash-durable atomic writer).

### 3.1 Inspect Snapshot & Live Automation Counts (Read-Only)
```powershell
safe-start-for-codex status --json
```
Returns JSON (`exit 0` when readable, `exit 1` on corrupt snapshot or missing automations directory):
```json
{
  "snapshot_exists": true,
  "latest_path": ".../automation-safe-start/latest.json",
  "run_id": "20261124-080000",
  "phase": "released",
  "created_at": "2026-11-24T08:00:00+01:00",
  "tool_paused": 12,
  "released": 12,
  "current": { "active": 12, "paused": 4, "total": 16 }
}
```

### 3.2 Inspect Resolved Gate Configuration (Read-Only)
```powershell
safe-start-for-codex config-show
```
Emits JSON with `"path"`, `"exists"`, and `"settings"`.

### 3.3 Analyze Missed Rare Schedules Without Triggering Runs (Read-Only)
```powershell
safe-start-for-codex catchup-plan --json
```
Evaluates `MINUTELY`/`HOURLY`/`DAILY`/`WEEKLY`/`MONTHLY`/`YEARLY` RRULEs (including 31-day month-boundary lookbacks and ordinal `BYDAY` rules) against thread metadata in `$CODEX_HOME/state_5.sqlite` (`?mode=ro`).

### 3.4 Create Atomic Backup Before Manual Maintenance (Mutating, Non-Destructive)
```powershell
safe-start-for-codex backup --json
```
Copies `$CODEX_HOME/automations` (excluding `_archive`) to a collision-safe `$CODEX_HOME/automation-safe-start/manual-backup-<timestamp>` directory and returns `{"status": "ok", "backup_dir": "..."}`.

### 3.5 Preview or Execute Selective Restoration
```powershell
# Preview without modifying TOML files:
safe-start-for-codex restore-latest --dry-run --json

# Restore only automations paused by Safe Start:
safe-start-for-codex restore-latest --json
```

### 3.6 Simulate Full Startup Gating Plan (Read-Only Dry-Run)
```powershell
safe-start-for-codex dry-run --no-launch
```

### 3.7 Localhost REST API (When `dashboard` Is Running)
Start with `safe-start-for-codex dashboard --host 127.0.0.1 --port 8765` (`--port` validated in `0..65535`):
- `GET http://127.0.0.1:8765/api/status` — Full snapshot, counts, catch-up summary, and active config
- `GET http://127.0.0.1:8765/api/queue` — Tool-paused and released automation queue
- `GET http://127.0.0.1:8765/api/automations` — Merged snapshot + live automation inventory
- `GET http://127.0.0.1:8765/api/catchup` — Catch-up candidates and eligibility reasons
- `GET http://127.0.0.1:8765/api/config` — Active configuration and validation status

---

## 4. Exit Codes, Side Effects & Verification Protocol

| Exit Code | Meaning | Recommended Agent Action |
|:---|:---|:---|
| `0` | Command succeeded cleanly | Parse stdout JSON and verify expected state fields (`status`, `phase`, `restored`, `current`). |
| `1` | Operational / state error (missing `automations` dir, missing or corrupt `latest.json`, companion unavailable) | Inspect JSON `"error"` / `"current_error"` field; run `backup --json` before attempting manual recovery. |
| `2` | Invalid CLI flag, out-of-range `--port` / `--interval` / `--min-age`, or malformed `config.json` | Fix CLI arguments or validate `config.json` via `config-show`. |

### Post-Action Readback Checklist
1. Check `safe-start-for-codex --version` matches `1.1.6`.
2. After `restore-latest --json` or `start`, run `safe-start-for-codex status --json` and confirm `"tool_paused"` equals `"released"` (or `"phase": "restored"`) and `"current.active"` matches the expected active baseline.

---

## 5. Further Documentation
- Primary Guide (EN / DE): [`README.md`](README.md) | [`README_de.md`](README_de.md)
- Canonical LLM Overview: [`llms.txt`](llms.txt)
- Security & Runtime Invariants (`INV-LOCAL-01`..`INV-SLA-10`): [`SECURITY.md`](SECURITY.md)
- Technical Architecture & Upstream Proposal: [`docs/SOLUTION_CONCEPT.md`](docs/SOLUTION_CONCEPT.md) | [`docs/UPSTREAM_ISSUE_PROPOSAL.md`](docs/UPSTREAM_ISSUE_PROPOSAL.md)
