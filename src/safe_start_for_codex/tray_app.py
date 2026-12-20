"""Windowed tray entrypoint for packaged Safe Start builds."""

from __future__ import annotations

import os
import sys
import traceback
from datetime import datetime
from pathlib import Path

main = None


def _load_main():
    global main
    if main is not None:
        return main
    if __package__:
        from .cli import main as cli_main
    else:
        package_dir = Path(__file__).resolve().parent
        for candidate in (package_dir.parent, package_dir):
            path = str(candidate)
            if path not in sys.path:
                sys.path.insert(0, path)

        from safe_start_for_codex.cli import main as cli_main
    main = cli_main
    return cli_main


def _default_startup_log_dir() -> Path:
    codex_root = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    return codex_root / "automation-safe-start" / "logs"


def _log_startup_error(message: str) -> None:
    env_dir = os.environ.get("SAFE_START_LOG_DIR")
    log_root = Path(env_dir) if env_dir else _default_startup_log_dir()
    try:
        log_root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        (log_root / f"startup-error-{stamp}.txt").write_text(message, encoding="utf-8")
    except OSError:
        pass

def run() -> int:
    try:
        if sys.argv[1:] == ["--diagnose"]:
            import json
            from safe_start_for_codex import cli

            processes = cli.windows_processes()
            if not processes:
                raise RuntimeError("Process snapshot unavailable")
            roles = [cli.process_type(p) for p in cli.find_codex_processes_by_executable(processes)]
            log_dir = Path(os.environ.get("SAFE_START_LOG_DIR") or cli.state_dir())
            log_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            with (log_dir / f"diagnose-{stamp}.json").open("x", encoding="utf-8") as log:
                json.dump({"native": cli.native_profile(), "roles": roles,
                           "automations": len(cli.load_automations())}, log)
            return 0
        code = int(_load_main()(["tray"]))
    except BaseException:  # noqa: BLE001 - windowed EXEs need a visible breadcrumb.
        _log_startup_error(traceback.format_exc())
        return 1
    if code:
        _log_startup_error(f"Safe Start tray command exited with code {code}.")
    return code


if __name__ == "__main__":
    raise SystemExit(run())
