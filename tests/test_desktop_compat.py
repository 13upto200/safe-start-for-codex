from safe_start_for_codex import cli
import pytest


@pytest.mark.parametrize("role", ["exec-server", "app-server", "unknown"])
def test_store_helpers_have_no_renderer_of_their_own(monkeypatch, tmp_path, role):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    path = r"C:\Program Files\WindowsApps\OpenAI.Codex_26.1215\app\resources\codex.exe"
    proc = cli.ProcessInfo(111, "codex.exe", path, f'"{path}" {role}', created_at="2025-01-01T00:00:00")
    monkeypatch.setattr(cli, "windows_processes", lambda: [proc])
    monkeypatch.setattr(cli, "codex_user_data_dir", lambda: tmp_path)
    assert cli.process_type(proc) != "main"
    monkeypatch.setattr(cli, "kill_process_tree", lambda pid: pytest.fail("unexpected termination"))
    lock = tmp_path / "lockfile"
    lock.touch()
    result = cli.cleanup_start_blockers(execute=True, run_id="test")
    assert not result.zombie_pids and not result.stale_lockfile and lock.exists()


def test_native_gate_never_pauses_or_cleans(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / ".codex-global-state.sqlite").touch()
    monkeypatch.setattr(cli, "windows_processes", lambda: [cli.ProcessInfo(222, "other.exe")])
    monkeypatch.setattr(cli, "cleanup_start_blockers", lambda **kw: pytest.fail("cleanup"))
    monkeypatch.setattr(cli, "launch_codex", lambda *args: pytest.fail("launch"))
    gate = cli.SafeStartGate(launch=False)
    gate.run()
    assert gate.completed and not gate.tool_paused
    with pytest.raises(OSError):
        cli.set_status(tmp_path / "automation.toml", "PAUSED")
    assert not (tmp_path / "automation-safe-start" / "latest.json").exists()
