"""Never use the developer's real SMART REUSE database during tests."""
import pytest


@pytest.fixture(autouse=True)
def isolated_reuse_history(tmp_path, monkeypatch):
    monkeypatch.setenv("LNZARD_HISTORY_DB", str(tmp_path / "reuse.sqlite3"))
