from __future__ import annotations

import os
import plistlib
import subprocess
import sys

import pytest
from typer.testing import CliRunner

from ticker_watch import autostart, daemon
from ticker_watch.cli import app


class FakeLaunchd:
    """Stands in for launchctl and for the daemon it starts."""

    def __init__(self) -> None:
        self.loaded = False
        self.calls: list[str] = []
        self.refuse = ""

    def __call__(self, verb: str, *args: str) -> subprocess.CompletedProcess[str]:
        code = 0
        if verb == "print":
            code = 0 if self.loaded else 113
        else:
            self.calls.append(verb)
            if verb == "bootout":
                self.loaded = False
                daemon.remove_pid_file()
            elif self.refuse:
                code = 5
            else:
                self.loaded = True
                daemon.write_pid(os.getpid())
        return subprocess.CompletedProcess(args, code, stdout="", stderr=self.refuse if code == 5 else "")


@pytest.fixture()
def launchd(monkeypatch: pytest.MonkeyPatch, tmp_path) -> FakeLaunchd:
    monkeypatch.setenv("TICKER_WATCH_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("TICKER_WATCH_CACHE_DIR", str(tmp_path / "cache"))
    fake = FakeLaunchd()
    monkeypatch.setattr(autostart, "is_supported", lambda: True)
    monkeypatch.setattr(autostart, "_launchctl", fake)
    monkeypatch.setattr(daemon, "AUTOSTART_WAIT_SECONDS", 0.3)
    # The fake daemon is this test process: count it as one, and never signal it.
    monkeypatch.setattr(daemon, "is_daemon_process", lambda pid: pid == os.getpid())
    monkeypatch.setattr(daemon.os, "kill", lambda pid, sig: pytest.fail("must go through launchctl"))
    return fake


def run(*args: str):
    return CliRunner().invoke(app, ["daemon", *args])


def test_install_writes_a_launch_agent_and_starts_it(launchd, tmp_path) -> None:
    result = run("install")

    assert result.exit_code == 0
    assert launchd.calls == ["bootstrap"]
    agent = plistlib.loads(autostart.plist_path().read_bytes())
    assert agent["ProgramArguments"] == [sys.executable, "-m", "ticker_watch.cli", "daemon", "run"]
    assert agent["RunAtLoad"] and agent["KeepAlive"]
    assert agent["EnvironmentVariables"] == {
        "TICKER_WATCH_CONFIG_DIR": str(tmp_path / "config"),
        "TICKER_WATCH_CACHE_DIR": str(tmp_path / "cache"),
    }
    assert "login=on" in run("status").output


def test_stop_and_start_go_through_launchd(launchd) -> None:
    run("install")
    launchd.calls.clear()

    assert "Stopped" in run("stop").output
    assert launchd.calls == ["bootout"]
    assert autostart.is_installed()
    assert "Started" in run("start").output
    assert "Started" in run("restart").output
    assert launchd.calls == ["bootout", "bootstrap", "bootout", "bootstrap"]


def test_uninstall_leaves_a_running_daemon_running(launchd, monkeypatch) -> None:
    run("install")
    started: list[bool] = []
    monkeypatch.setattr(daemon, "start_daemon", lambda: (started.append(autostart.is_installed()), (42, True))[1])

    result = run("uninstall")

    assert "still running, pid=42" in result.output
    # Started the plain way: the agent was gone by then.
    assert started == [False]
    assert not autostart.plist_path().exists()
    assert run("uninstall").exit_code == 1


def test_a_refused_install_leaves_nothing_behind(launchd) -> None:
    launchd.refuse = "Bootstrap failed: 5: Input/output error"

    result = run("install")

    assert result.exit_code == 1
    assert "Bootstrap failed: 5" in result.output
    assert not autostart.plist_path().exists()


def test_an_agent_for_another_cache_directory_is_left_alone(launchd, monkeypatch, tmp_path) -> None:
    run("install")
    launchd.calls.clear()
    monkeypatch.setenv("TICKER_WATCH_CACHE_DIR", str(tmp_path / "scratch"))

    assert not autostart.is_installed()
    assert "was not running" in run("stop").output
    assert run("uninstall").exit_code == 1
    assert launchd.calls == []


def test_install_is_refused_off_macos(monkeypatch) -> None:
    monkeypatch.setattr(autostart, "is_supported", lambda: False)

    result = run("install")

    assert result.exit_code == 1
    assert "only supported on macOS" in result.output


def test_daemon_run_records_its_pid_unless_another_daemon_has(launchd, monkeypatch) -> None:
    daemon.claim_pid_file()
    assert daemon.read_pid() == os.getpid()

    daemon.write_pid(999_999)
    monkeypatch.setattr(daemon, "is_daemon_process", lambda pid: True)
    daemon.claim_pid_file()
    assert daemon.read_pid() == 999_999
