from safe_start_for_codex import cli


def test_state_goes_to_the_temporary_codex_home_by_default(temporary_codex_home):
    assert cli.state_dir() == temporary_codex_home / "automation-safe-start"
