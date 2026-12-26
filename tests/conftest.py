"""Shared test setup: tests never read the real macOS Keychain (the Keychain tests re-enable it against a fake), and the server's
background jobs run only when a test calls them."""
import pytest

from icloud_mcp import keepalive


@pytest.fixture(autouse=True)
def _no_real_keychain(monkeypatch):
    monkeypatch.setenv("ICLOUD_KEYCHAIN", "false")


@pytest.fixture(autouse=True)
def _no_background_jobs(monkeypatch):
    monkeypatch.setattr(keepalive.TICKER, "_run", lambda: None)
