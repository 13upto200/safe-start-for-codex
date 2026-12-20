import threading

import pytest


@pytest.fixture(autouse=True)
def temporary_codex_home(tmp_path_factory, monkeypatch):
    """Tests must not touch the real ~/.codex: latest.json there restores a user's paused automations."""
    home = tmp_path_factory.mktemp("codex-home")
    monkeypatch.setenv("CODEX_HOME", str(home))
    yield home
    # The tray waits only 2 s for its worker. On a busy machine the worker outlives the test and would
    # write to the real folder once the variable is gone.
    for thread in threading.enumerate():
        if thread.name.startswith("safe-start-for-codex-"):
            thread.join(timeout=60)
