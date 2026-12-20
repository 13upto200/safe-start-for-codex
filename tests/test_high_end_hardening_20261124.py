from __future__ import annotations

import http.client
import json
import os
import sqlite3
import threading
import time
import tomllib
from datetime import datetime, timezone
from pathlib import Path

import pytest

import safe_start_for_codex
from safe_start_for_codex import cli, tray_app, zombie_killer_integration
from safe_start_for_codex.dashboard import create_dashboard_server, get_dashboard_data


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_atomic_write_text_concurrent_thread_safety(tmp_path: Path) -> None:
    target = tmp_path / "latest.json"
    errors: list[BaseException] = []
    barrier = threading.Barrier(12)

    def worker(worker_id: int) -> None:
        try:
            barrier.wait(timeout=5.0)
            for idx in range(15):
                payload = json.dumps({"worker": worker_id, "seq": idx})
                cli._atomic_write_text(target, payload)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)

    assert not errors, f"Concurrent _atomic_write_text failed: {errors!r}"
    parsed = json.loads(target.read_text(encoding="utf-8"))
    assert "worker" in parsed and "seq" in parsed
    leftovers = [p.name for p in tmp_path.iterdir() if p != target]
    assert leftovers == [], f"Unexpected temp leftovers: {leftovers}"


def test_atomic_write_text_rejects_directory_and_cleans_up_temp_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dir_target = tmp_path / "as_dir"
    dir_target.mkdir()
    with pytest.raises(OSError):
        cli._atomic_write_text(dir_target, "invalid")
    assert [p.name for p in tmp_path.iterdir() if p != dir_target] == []

    file_target = tmp_path / "config.json"

    def fail_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        raise OSError("simulated replace failure")

    monkeypatch.setattr(cli.os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated replace failure"):
        cli._atomic_write_text(file_target, '{"ok": true}')

    leftovers = [p.name for p in tmp_path.iterdir() if p != dir_target]
    assert leftovers == [], f"Temp file leaked on replace error: {leftovers}"


def test_atomic_write_text_rejects_symlink_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_file = tmp_path / "real.txt"
    real_file.write_text("protected", encoding="utf-8")
    link_file = tmp_path / "link.txt"
    try:
        link_file.symlink_to(real_file)
    except OSError:
        orig_is_symlink = Path.is_symlink
        monkeypatch.setattr(
            Path,
            "is_symlink",
            lambda self: True if self == link_file else orig_is_symlink(self),
        )

    with pytest.raises(OSError):
        cli._atomic_write_text(link_file, "clobbered")
    assert real_file.read_text(encoding="utf-8") == "protected"


def test_write_watch_pid_file_uses_atomic_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Path] = []
    real_atomic = cli._atomic_write_text

    def spy_atomic(path: Path, text: str, *, newline: str | None = None) -> None:
        calls.append(path)
        real_atomic(path, text, newline=newline)

    monkeypatch.setattr(zombie_killer_integration, "_atomic_write_text", spy_atomic, raising=False)
    monkeypatch.setattr(cli, "_atomic_write_text", spy_atomic)

    zombie_killer_integration._write_watch_pid_file(tmp_path, 4242, 1700000000.5)
    assert calls == [tmp_path / "watch.pid"]
    assert zombie_killer_integration._read_watch_pid_file(tmp_path) == (4242, 1700000000.5)


def test_toml_multiline_prompt_and_subtable_do_not_corrupt_set_status(tmp_path: Path) -> None:
    original_prompt = (
        'Inspect service state:\n'
        'id = "prompt-inner-id"\n'
        'status = "ok"\n'
        'updated_at = 42\n'
    )
    toml_content = (
        "# top-level header comment\n"
        f'prompt = """\n{original_prompt}"""\n'
        'id = "real-root-job"\n'
        'name = "Root Automation"\n'
        'status = "ACTIVE" # root-comment\n'
        'rrule = "FREQ=DAILY;BYHOUR=8;BYMINUTE=30"\n'
        "created_at = 1700000000000\n"
        "updated_at = 1700000005000\n"
        "\n"
        "[metadata]\n"
        'status = "SUBTABLE_ONLY"\n'
        "updated_at = 99\n"
    )
    toml_path = tmp_path / "automation.toml"
    toml_path.write_text(toml_content, encoding="utf-8")

    assert cli.quoted_value(toml_content, "id") == "real-root-job"
    assert cli.quoted_value(toml_content, "status") == "ACTIVE"
    assert cli.int_value(toml_content, "updated_at") == 1700000005000

    changed = cli.set_status(toml_path, "PAUSED")
    assert changed is True

    updated_raw = toml_path.read_text(encoding="utf-8")
    parsed = tomllib.loads(updated_raw)
    assert parsed["prompt"] == original_prompt
    assert parsed["id"] == "real-root-job"
    assert parsed["status"] == "PAUSED"
    assert parsed["updated_at"] > 1700000005000
    assert parsed["metadata"]["status"] == "SUBTABLE_ONLY"
    assert parsed["metadata"]["updated_at"] == 99
    assert "# top-level header comment" in updated_raw


def test_toml_single_quoted_multiline_and_crlf_preservation(tmp_path: Path) -> None:
    raw = (
        "prompt = '''\r\n"
        "status = 'FAKE'\r\n"
        "updated_at = 7\r\n"
        "'''\r\n"
        "  status = 'ACTIVE' # inline\r\n"
        "  updated_at = 1000\r\n"
    )
    toml_path = tmp_path / "automation.toml"
    toml_path.write_bytes(raw.encode("utf-8"))

    assert cli.quoted_value(raw, "status") == "ACTIVE"
    assert cli.int_value(raw, "updated_at") == 1000
    assert cli.set_status(toml_path, "PAUSED") is True

    after_bytes = toml_path.read_bytes()
    assert b"\r\n" in after_bytes
    parsed = tomllib.loads(after_bytes.decode("utf-8"))
    assert "status = 'FAKE'" in parsed["prompt"]
    assert parsed["status"] == "PAUSED"
    assert parsed["updated_at"] > 1000


def test_tray_startup_error_log_uses_codex_home_when_env_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_codex_home = tmp_path / "custom_codex_home"
    monkeypatch.setenv("CODEX_HOME", str(fake_codex_home))
    monkeypatch.delenv("SAFE_START_LOG_DIR", raising=False)

    tray_app._log_startup_error("simulated startup failure")

    expected_dir = fake_codex_home / "automation-safe-start" / "logs"
    logs = list(expected_dir.glob("startup-error-*.txt"))
    assert len(logs) == 1
    assert "simulated startup failure" in logs[0].read_text(encoding="utf-8")


def test_rrule_out_of_range_directives_fail_closed_without_crash() -> None:
    now = datetime(2026, 11, 24, 8, 0, tzinfo=timezone.utc)
    later = datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)

    invalid_rules = [
        "FREQ=DAILY;BYHOUR=25;BYMINUTE=0",
        "FREQ=DAILY;BYHOUR=-1;BYMINUTE=0",
        "FREQ=DAILY;BYHOUR=10;BYMINUTE=60",
        "FREQ=HOURLY;BYMINUTE=99",
        "FREQ=MINUTELY;BYMINUTE=61",
        "FREQ=MONTHLY;BYMONTH=13;BYMONTHDAY=1;BYHOUR=9;BYMINUTE=0",
        "FREQ=MONTHLY;BYMONTH=0;BYMONTHDAY=1;BYHOUR=9;BYMINUTE=0",
        "FREQ=MONTHLY;BYMONTHDAY=0;BYHOUR=9;BYMINUTE=0",
        "FREQ=MONTHLY;BYMONTHDAY=32;BYHOUR=9;BYMINUTE=0",
        "FREQ=MONTHLY;BYMONTHDAY=-32;BYHOUR=9;BYMINUTE=0",
        "FREQ=YEARLY;BYMONTH=99;BYMONTHDAY=1;BYHOUR=9;BYMINUTE=0",
    ]
    for rule in invalid_rules:
        assert cli.rrule_next_after(rule, now) is None, f"Expected None for {rule}"
        assert cli.rrule_occurrences_between(rule, now, later) == [], f"Expected [] for {rule}"

    mixed = "FREQ=DAILY;BYHOUR=25,9;BYMINUTE=60,15"
    nxt = cli.rrule_next_after(mixed, now)
    assert nxt == datetime(2026, 11, 24, 9, 15, tzinfo=timezone.utc)

    first = cli.parse_rrule("FREQ=WEEKLY;BYDAY=MO,FR;INTERVAL=2")
    assert isinstance(first["BYDAY"], list)
    first["BYDAY"].append("SU")
    second = cli.parse_rrule("FREQ=WEEKLY;BYDAY=MO,FR;INTERVAL=2")
    assert second["BYDAY"] == ["MO", "FR"]


def test_dashboard_custom_state_dir_does_not_leak_host_codex_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host_home = tmp_path / "host_codex"
    host_job = host_home / "automations" / "host-secret-job"
    host_job.mkdir(parents=True)
    (host_job / "automation.toml").write_text(
        'id = "host-secret-job"\nstatus = "ACTIVE"\nrrule = "FREQ=DAILY;BYHOUR=9;BYMINUTE=0"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("CODEX_HOME", str(host_home))

    isolated_root = tmp_path / "isolated_env"
    isolated_state = isolated_root / "automation-safe-start"
    isolated_state.mkdir(parents=True)

    empty_data = get_dashboard_data(state_dir_path=isolated_state)
    ids = [item.get("id") for item in empty_data["items"]]
    assert "host-secret-job" not in ids
    assert empty_data["counts"]["total"] == 0

    scoped_job = isolated_root / "automations" / "scoped-job"
    scoped_job.mkdir(parents=True)
    (scoped_job / "automation.toml").write_text(
        'id = "scoped-job"\nstatus = "ACTIVE"\nrrule = "FREQ=DAILY;BYHOUR=10;BYMINUTE=0"\n',
        encoding="utf-8",
    )
    (isolated_state / "config.json").write_text(
        json.dumps({"initial_release": 9}),
        encoding="utf-8",
    )

    scoped_data = get_dashboard_data(state_dir_path=isolated_state)
    assert [item.get("id") for item in scoped_data["items"]] == ["scoped-job"]
    assert scoped_data["config"]["settings"]["initial_release"] == 9


def test_dashboard_rejects_dns_rebinding_and_shuts_down_fast(tmp_path: Path) -> None:
    server = create_dashboard_server(host="127.0.0.1", port=0, state_dir_path=tmp_path)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
        conn.putrequest("GET", "/api/status", skip_host=True)
        conn.putheader("Host", f"evil-rebind.example:{port}")
        conn.endheaders()
        resp = conn.getresponse()
        body = resp.read().decode("utf-8")
        headers = {k.lower(): v for k, v in resp.getheaders()}
        conn.close()

        assert resp.status == 403, f"Expected 403 on DNS rebinding Host, got {resp.status}: {body}"
        assert headers.get("x-content-type-options") == "nosniff"

        ok_conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
        ok_conn.request("GET", "/api/status", headers={"Host": f"localhost:{port}"})
        ok_resp = ok_conn.getresponse()
        ok_resp.read()
        ok_conn.close()
        assert ok_resp.status == 200
    finally:
        t0 = time.perf_counter()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)
        elapsed = time.perf_counter() - t0

    assert elapsed < 0.25, f"DashboardServer.shutdown() took {elapsed:.3f}s (expected < 0.25s)"


def test_read_observed_runs_short_id_word_boundary_prevents_false_positive(tmp_path: Path) -> None:
    db_path = tmp_path / "state_5.sqlite"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE threads (id TEXT, title TEXT, created_at_ms INTEGER)")
    conn.executemany(
        "INSERT INTO threads (id, title, created_at_ms) VALUES (?, ?, ?)",
        [
            ("t1", "async-worker nightly maintenance", 1760000000000),
            ("t2", "capital allocation report", 1760000001000),
            ("t3", "sync :: completed cleanly", 1760000002000),
            ("t4", "weekly-sync-data run", 1760000003000),
        ],
    )
    conn.commit()
    conn.close()

    automations = [
        cli.Automation(
            id="sync",
            name="Sync",
            path=str(tmp_path / "sync" / "automation.toml"),
            original_status="ACTIVE",
            status="ACTIVE",
            kind="cron",
            rrule="FREQ=WEEKLY;BYDAY=MO;BYHOUR=9;BYMINUTE=0",
            created_at=None,
            updated_at=None,
        ),
        cli.Automation(
            id="api",
            name="API",
            path=str(tmp_path / "api" / "automation.toml"),
            original_status="ACTIVE",
            status="ACTIVE",
            kind="cron",
            rrule="FREQ=WEEKLY;BYDAY=TU;BYHOUR=9;BYMINUTE=0",
            created_at=None,
            updated_at=None,
        ),
        cli.Automation(
            id="weekly-sync",
            name="Weekly Sync",
            path=str(tmp_path / "weekly-sync" / "automation.toml"),
            original_status="ACTIVE",
            status="ACTIVE",
            kind="cron",
            rrule="FREQ=WEEKLY;BYDAY=WE;BYHOUR=9;BYMINUTE=0",
            created_at=None,
            updated_at=None,
        ),
    ]

    observed, _, _ = cli.read_observed_runs_from_state(automations, state_db=db_path)
    assert [r.thread_id for r in observed["api"]] == []
    assert [r.thread_id for r in observed["sync"]] == ["t3"]
    assert [r.thread_id for r in observed["weekly-sync"]] == ["t4"]


def test_cli_version_json_flags_and_parameter_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    codex_root = tmp_path / "codex_home"
    job_dir = codex_root / "automations" / "alpha"
    job_dir.mkdir(parents=True)
    (job_dir / "automation.toml").write_text(
        'id = "alpha"\nstatus = "ACTIVE"\nrrule = "FREQ=DAILY;BYHOUR=8;BYMINUTE=0"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("CODEX_HOME", str(codex_root))

    with pytest.raises(SystemExit) as ver_exc:
        cli.main(["--version"])
    assert ver_exc.value.code == 0
    assert safe_start_for_codex.__version__ in capsys.readouterr().out

    assert cli.main(["status", "--json"]) == 0
    status_payload = json.loads(capsys.readouterr().out)
    assert status_payload["snapshot_exists"] is False
    assert status_payload["current"]["active"] == 1

    cfg_path = codex_root / "automation-safe-start" / "config.json"
    assert cli.main(["config-init", "--config", str(cfg_path), "--json"]) == 0
    cfg_payload = json.loads(capsys.readouterr().out)
    assert cfg_payload["written"] is True

    assert cli.main(["backup", "--json"]) == 0
    backup_payload = json.loads(capsys.readouterr().out)
    assert Path(backup_payload["backup_dir"]).is_dir()

    with pytest.raises(SystemExit) as bad_port:
        cli.main(["dashboard", "--port", "70000"])
    assert bad_port.value.code != 0

    with pytest.raises(SystemExit) as bad_interval:
        cli.main(["zombie-killer-watch", "--interval", "0"])
    assert bad_interval.value.code != 0

    with pytest.raises(SystemExit) as bad_min_age:
        cli.main(["zombie-killer-watch", "--min-age", "-5"])
    assert bad_min_age.value.code != 0


def test_policy_p022_skill_md_and_llm_txt_contracts() -> None:
    skill_md = PROJECT_ROOT / "SKILL.md"
    llm_txt = PROJECT_ROOT / "llm.txt"
    llms_txt = PROJECT_ROOT / "llms.txt"

    assert skill_md.is_file() and skill_md.stat().st_size > 0
    assert llm_txt.is_file() and llm_txt.stat().st_size > 0

    skill_text = skill_md.read_text(encoding="utf-8")
    llm_text = llm_txt.read_text(encoding="utf-8")
    llms_text = llms_txt.read_text(encoding="utf-8")

    assert safe_start_for_codex.__version__ in skill_text
    assert "llms.txt" in skill_text
    assert "--json" in skill_text
    assert "INV-LOCAL-01" in skill_text
    assert "OneDrive" not in skill_text

    assert "llms.txt" in llm_text
    assert "SKILL.md" in llm_text
    assert "SKILL.md" in llms_text


def test_command_tray_joins_worker_thread_before_returning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse
    import sys
    import types

    codex_root = tmp_path / "tray_codex"
    auto_dir = codex_root / "automations" / "tray-job"
    auto_dir.mkdir(parents=True)
    (auto_dir / "automation.toml").write_text(
        'id = "tray-job"\nstatus = "ACTIVE"\nrrule = "FREQ=DAILY;BYHOUR=9;BYMINUTE=0"\n',
        encoding="utf-8",
    )
    state_path = codex_root / "automation-safe-start"
    state_path.mkdir(parents=True)
    (state_path / "config.json").write_text(
        json.dumps({"launch": True, "cleanup": False, "startup_delay_seconds": 30}),
        encoding="utf-8",
    )
    monkeypatch.setenv("CODEX_HOME", str(codex_root))
    monkeypatch.setattr(cli, "launch_codex", lambda *_a, **_kw: None)

    class FakeIcon:
        def __init__(self, *args: object, **kwargs: object) -> None:
            self.title = ""

        def run(self, setup: object = None) -> None:
            if callable(setup):
                setup(self)
            deadline = time.time() + 2.0
            while time.time() < deadline:
                if (state_path / "latest.json").exists():
                    break
                time.sleep(0.02)

        def notify(self, *args: object, **kwargs: object) -> None:
            return None

        def stop(self) -> None:
            return None

    fake_pystray = types.ModuleType("pystray")
    fake_pystray.Icon = FakeIcon  # type: ignore[attr-defined]
    fake_pystray.Menu = lambda *items: items  # type: ignore[attr-defined]
    fake_pystray.MenuItem = lambda *a, **kw: (a, kw)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pystray", fake_pystray)

    args = argparse.Namespace(
        config=None,
        initial_release=None,
        interval_minutes=None,
        startup_delay_seconds=None,
        min_future_lead_minutes=None,
        catchup_enabled=None,
        catchup_lookback_days=None,
        catchup_max_per_start=None,
        catchup_min_period_hours=None,
        dry_run=False,
        launch=None,
        cleanup=None,
    )
    assert cli.command_tray(args) == 0

    leaked = [
        t.name
        for t in threading.enumerate()
        if t.name in {"safe-start-for-codex-worker", "safe-start-for-codex-title"} and t.is_alive()
    ]
    assert leaked == [], f"Leaked tray threads after command_tray exit: {leaked}"
    latest = json.loads((state_path / "latest.json").read_text(encoding="utf-8"))
    assert latest["phase"] == "restored"


def test_toml_scanner_scales_fast_on_large_multiline_prompts(tmp_path: Path) -> None:
    big_prompt_line = "Analyze module metrics and check status = 'inner' across 50 endpoints.\n" * 300
    docs = [
        (
            f'id = "heavy-{idx:03d}"\n'
            f'name = "Heavy Automation {idx}"\n'
            f'prompt = """\n{big_prompt_line}"""\n'
            'status = "ACTIVE"\n'
            'rrule = "FREQ=DAILY;BYHOUR=9;BYMINUTE=0"\n'
            "created_at = 1700000000000\n"
            f"updated_at = {1700000005000 + idx}\n"
        )
        for idx in range(80)
    ]

    t0 = time.perf_counter()
    for idx, doc in enumerate(docs):
        assert cli.quoted_value(doc, "id") == f"heavy-{idx:03d}"
        assert cli.quoted_value(doc, "status") == "ACTIVE"
        assert cli.quoted_value(doc, "name") == f"Heavy Automation {idx}"
        assert cli.quoted_value(doc, "rrule") == "FREQ=DAILY;BYHOUR=9;BYMINUTE=0"
        assert cli.int_value(doc, "updated_at") == 1700000005000 + idx
    cpu_elapsed = time.perf_counter() - t0
    assert cpu_elapsed < 0.8, f"80 large multiline TOML parses took {cpu_elapsed:.3f}s (expected < 0.8s)"

    auto_root = tmp_path / "automations"
    for idx in range(8):
        job_dir = auto_root / f"heavy-{idx:03d}"
        job_dir.mkdir(parents=True)
        (job_dir / "automation.toml").write_text(docs[idx], encoding="utf-8")
    loaded = cli.load_automations(auto_root)
    assert len(loaded) == 8
    assert all(item.status == "ACTIVE" for item in loaded)


def test_set_status_inserts_missing_status_after_multiline_prompt_and_before_subtable(
    tmp_path: Path,
) -> None:
    prompt_body = "Line 1\nLine 2 with inner = 'value'\n"
    with_subtable = tmp_path / "with_subtable.toml"
    with_subtable.write_text(
        'id = "missing-status-sub"\n'
        "tags = [\n"
        '  ["nested-tag"]\n'
        "]\n"
        f'prompt = """\n{prompt_body}"""\n'
        "[metadata]\n"
        'status = "SUBTABLE_UNTOUCHED"\n',
        encoding="utf-8",
    )
    assert cli.set_status(with_subtable, "PAUSED") is True
    parsed_sub = tomllib.loads(with_subtable.read_text(encoding="utf-8"))
    assert parsed_sub["prompt"] == prompt_body
    assert parsed_sub["tags"] == [["nested-tag"]]
    assert parsed_sub["status"] == "PAUSED"
    assert parsed_sub["metadata"]["status"] == "SUBTABLE_UNTOUCHED"

    at_eof = tmp_path / "at_eof.toml"
    at_eof.write_text(
        'id = "missing-status-eof"\n'
        f'prompt = """\n{prompt_body}"""',
        encoding="utf-8",
    )
    assert cli.set_status(at_eof, "PAUSED") is True
    parsed_eof = tomllib.loads(at_eof.read_text(encoding="utf-8"))
    assert parsed_eof["prompt"] == prompt_body
    assert parsed_eof["status"] == "PAUSED"

    broken = tmp_path / "broken_unterminated.toml"
    broken_raw = 'id = "broken"\nprompt = """\nunterminated line\n'
    broken.write_text(broken_raw, encoding="utf-8")
    with pytest.raises(OSError, match="unterminated multiline string"):
        cli.set_status(broken, "PAUSED")
    assert broken.read_text(encoding="utf-8") == broken_raw


def test_command_tray_on_quit_during_pause_active_restores_all_paused_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse
    import sys
    import types

    codex_root = tmp_path / "quit_race_codex"
    for idx in range(3):
        job_dir = codex_root / "automations" / f"job-{idx}"
        job_dir.mkdir(parents=True)
        (job_dir / "automation.toml").write_text(
            f'id = "job-{idx}"\nstatus = "ACTIVE"\nrrule = "FREQ=DAILY;BYHOUR=9;BYMINUTE=0"\n',
            encoding="utf-8",
        )
    state_path = codex_root / "automation-safe-start"
    state_path.mkdir(parents=True)
    (state_path / "config.json").write_text(
        json.dumps({"launch": False, "cleanup": False}),
        encoding="utf-8",
    )
    monkeypatch.setenv("CODEX_HOME", str(codex_root))

    first_paused = threading.Event()
    proceed_pause = threading.Event()
    real_set_status = cli.set_status

    def slow_set_status(path: Path, status: str) -> bool:
        res = real_set_status(path, status)
        if status == "PAUSED" and not first_paused.is_set():
            first_paused.set()
            proceed_pause.wait(timeout=2.0)
        return res

    monkeypatch.setattr(cli, "set_status", slow_set_status)

    quit_callback_holder: list[object] = []

    def fake_menu_item(label: str, action: object, **kw: object) -> tuple[str, object]:
        if "Quit" in label:
            quit_callback_holder.append(action)
        return (label, action)

    class FakeIcon:
        def __init__(self, *args: object, **kwargs: object) -> None:
            self.title = ""

        def run(self, setup: object = None) -> None:
            if callable(setup):
                setup(self)
            first_paused.wait(timeout=2.0)
            assert quit_callback_holder, "Quit menu handler was not registered"
            quit_fn = quit_callback_holder[0]
            assert callable(quit_fn)
            quit_fn(self, None)
            proceed_pause.set()

        def notify(self, *args: object, **kwargs: object) -> None:
            return None

        def stop(self) -> None:
            return None

    fake_pystray = types.ModuleType("pystray")
    fake_pystray.Icon = FakeIcon  # type: ignore[attr-defined]
    fake_pystray.Menu = lambda *items: items  # type: ignore[attr-defined]
    fake_pystray.MenuItem = fake_menu_item  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pystray", fake_pystray)

    args = argparse.Namespace(
        config=None,
        initial_release=None,
        interval_minutes=None,
        startup_delay_seconds=None,
        min_future_lead_minutes=None,
        catchup_enabled=None,
        catchup_lookback_days=None,
        catchup_max_per_start=None,
        catchup_min_period_hours=None,
        dry_run=False,
        launch=None,
        cleanup=None,
    )
    assert cli.command_tray(args) == 0

    for idx in range(3):
        toml_text = (codex_root / "automations" / f"job-{idx}" / "automation.toml").read_text(encoding="utf-8")
        assert cli.quoted_value(toml_text, "status") == "ACTIVE"


def test_cli_json_error_contracts_and_port_suffix_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    codex_root = tmp_path / "err_codex"
    job_dir = codex_root / "automations" / "alpha"
    job_dir.mkdir(parents=True)
    auto_toml = job_dir / "automation.toml"
    auto_toml.write_text(
        'id = "alpha"\nstatus = "PAUSED"\nrrule = "FREQ=DAILY;BYHOUR=8;BYMINUTE=0"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("CODEX_HOME", str(codex_root))

    cfg_path = codex_root / "automation-safe-start" / "config.json"
    assert cli.main(["config-init", "--config", str(cfg_path), "--json"]) == 0
    capsys.readouterr()

    # Duplicate config-init without --force in --json mode must return 1 with JSON error object
    assert cli.main(["config-init", "--config", str(cfg_path), "--json"]) == 1
    dup_payload = json.loads(capsys.readouterr().out)
    assert dup_payload["status"] == "error"
    assert dup_payload["written"] is False
    assert "already exists" in dup_payload["error"]

    # restore-latest --json with OSError on set_status must return 1 and list errors
    latest_path = codex_root / "automation-safe-start" / "latest.json"
    latest_path.write_text(
        json.dumps(
            {
                "run_id": "err-run",
                "phase": "paused",
                "items": [
                    {
                        "id": "alpha",
                        "path": str(auto_toml),
                        "original_status": "ACTIVE",
                        "status": "PAUSED",
                        "tool_paused": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(cli, "set_status", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("disk write denied")))
    assert cli.main(["restore-latest", "--json"]) == 1
    restore_err = json.loads(capsys.readouterr().out)
    assert restore_err["status"] == "error"
    assert len(restore_err["errors"]) == 1
    assert "disk write denied" in restore_err["errors"][0]["error"]

    # Dashboard malformed port suffix guard
    server = create_dashboard_server(host="127.0.0.1", port=0, state_dir_path=tmp_path)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for bad_host in ("localhost:evil.example", "[::1]evil.example", "127.0.0.1:99999"):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
            conn.putrequest("GET", "/api/status", skip_host=True)
            conn.putheader("Host", bad_host)
            conn.endheaders()
            resp = conn.getresponse()
            resp.read()
            conn.close()
            assert resp.status == 403, f"Expected 403 for Host={bad_host!r}, got {resp.status}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)
