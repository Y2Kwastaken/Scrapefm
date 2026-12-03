"""Desktop integration (Qt-free): launcher entry and icon, autostart entry, `app --install-desktop`,
and the "browser profile in use" check. Every test writes under ``tmp_path`` only (HOME and the
XDG dirs point there); the real ``~/.local/share`` and ``~/.config`` are checked to be untouched."""

import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from lastfm_scraper import cli
from lastfm_scraper.collector import Collector
from lastfm_scraper.collector.lock import CollectorLock
from lastfm_scraper.db import CollectionRun
from lastfm_scraper.desktop import integration
from lastfm_scraper.desktop.model import profile_lock_pid, snapshot

ENTRY_KEYS = {"Type": "Application", "Name": "Last.fm Scrape", "Icon": "lastfm-scrape", "Terminal": "false",
              "Categories": "AudioVideo;Audio;", "StartupWMClass": "lastfm-scrape"}


def stat_all(paths) -> dict[Path, tuple | None]:
    """(mtime, size) per path, or None if absent."""
    out = {}
    for path in paths:
        try:
            st = path.stat()
            out[path] = (st.st_mtime_ns, st.st_size)
        except FileNotFoundError:
            out[path] = None
    return out


@pytest.fixture
def xdg(tmp_path, monkeypatch):
    """HOME, XDG_DATA_HOME and XDG_CONFIG_HOME under tmp_path; afterwards the real targets are unchanged."""
    home = Path(os.path.expanduser("~"))                           # the real files these tests must not touch
    real = [home / ".local/share/applications/lastfm-scrape.desktop",
            home / ".local/share/icons/hicolor/scalable/apps/lastfm-scrape.svg",
            home / ".config/autostart/lastfm-scrape.desktop"]
    before = stat_all(real)
    dirs = {"HOME": tmp_path / "home", "XDG_DATA_HOME": tmp_path / "data", "XDG_CONFIG_HOME": tmp_path / "config"}
    for key, path in dirs.items():
        path.mkdir()
        monkeypatch.setenv(key, str(path))
    yield dirs
    assert stat_all(real) == before


def under(path: Path, root: Path) -> bool:
    return path.resolve().is_relative_to(root.resolve())


def parse_entry(text: str) -> dict[str, str]:
    lines = text.splitlines()
    assert lines[0] == "[Desktop Entry]"
    return dict(line.split("=", 1) for line in lines[1:] if line)


def exec_argv(value: str) -> list[str]:
    """Undo the Desktop Entry escaping as the spec describes it: the string escapes first, then the
    Exec quoting (inside double quotes a backslash escapes " ` $ and itself), then %%."""
    chars, i = [], 0
    while i < len(value):
        if value[i] == "\\":
            chars.append({"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}[value[i + 1]])
            i += 2
        else:
            chars.append(value[i])
            i += 1
    args, arg, quoted, started, i = [], [], False, False, 0
    while i < len(chars):
        c = chars[i]
        if quoted and c == "\\":
            assert chars[i + 1] in '"`$\\', "a stray backslash inside quotes"
            arg.append(chars[i + 1])
            i += 1
        elif c == '"':
            quoted, started = not quoted, True
        elif c == " " and not quoted:
            if started:
                args.append("".join(arg))
            arg, started = [], False
        else:
            assert quoted or c not in integration._RESERVED, f"unquoted reserved character {c!r}"
            arg.append(c)
            started = True
        i += 1
    assert not quoted, "unbalanced quotes"
    if started:
        args.append("".join(arg))
    return [a.replace("%%", "%") for a in args]


def validate(path: Path) -> None:
    tool = shutil.which("desktop-file-validate")
    if tool is None:
        return
    out = subprocess.run([tool, str(path)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0 and "error" not in out.stdout.lower(), out.stdout + out.stderr


@pytest.fixture
def venv_with_spaces(tmp_path, monkeypatch):
    """A fake environment whose path needs quoting; ``sys.executable`` points into it."""
    bin_dir = tmp_path / "my venvs" / "it's 100% $HOME" / "bin"
    bin_dir.mkdir(parents=True)
    python = bin_dir / "python"
    python.write_text("")
    script = bin_dir / "lastfm-scrape"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(python))
    return bin_dir


# --------------------------------------------------------------------------- paths

def test_paths_follow_xdg_and_default_to_home(xdg, monkeypatch):
    assert integration.desktop_file_path() == xdg["XDG_DATA_HOME"] / "applications" / "lastfm-scrape.desktop"
    assert integration.icon_path() == xdg["XDG_DATA_HOME"] / "icons/hicolor/scalable/apps/lastfm-scrape.svg"
    assert integration.autostart_path() == xdg["XDG_CONFIG_HOME"] / "autostart" / "lastfm-scrape.desktop"
    for value in (None, "", "relative/dir"):                    # unset, empty or relative: the default
        for key in ("XDG_DATA_HOME", "XDG_CONFIG_HOME"):
            if value is None:
                monkeypatch.delenv(key)
            else:
                monkeypatch.setenv(key, value)
        home = xdg["HOME"]
        assert integration.desktop_file_path() == home / ".local/share/applications/lastfm-scrape.desktop"
        assert integration.autostart_path() == home / ".config/autostart/lastfm-scrape.desktop"


def test_icon_is_package_data_and_an_svg():
    assert integration.ICON.is_file()
    head = integration.ICON.read_text(encoding="utf-8")
    assert "<svg" in head and "#1C71D8" in head


# --------------------------------------------------------------------------- the entry

def test_entry_runs_this_environments_script(xdg):
    entry = parse_entry(integration.desktop_entry())
    assert {k: entry[k] for k in ENTRY_KEYS} == ENTRY_KEYS and "X-GNOME-Autostart-enabled" not in entry
    argv = exec_argv(entry["Exec"])
    script = Path(sys.executable).absolute().parent / "lastfm-scrape"
    assert argv == [str(script), "app"]                          # the checkout's .venv has the script
    assert Path(argv[0]).is_file() and os.access(argv[0], os.X_OK)


def test_entry_quotes_a_path_with_spaces(xdg, venv_with_spaces):
    for autostart, tail in ((False, ["app"]), (True, ["app", "--hidden"])):
        value = parse_entry(integration.desktop_entry(autostart))["Exec"]
        assert value.startswith('"') and "%%" in value
        argv = exec_argv(value)
        assert argv == [str(venv_with_spaces / "lastfm-scrape"), *tail]
        assert Path(argv[0]).is_file()


def test_entry_falls_back_to_python_m(xdg, venv_with_spaces):
    (venv_with_spaces / "lastfm-scrape").unlink()
    argv = exec_argv(parse_entry(integration.desktop_entry())["Exec"])
    assert argv == [str(venv_with_spaces / "python"), "-m", "lastfm_scraper.cli", "app"]


@pytest.mark.parametrize("arg, expected", [
    ("/plain/path", "/plain/path"),
    ("/a b", '"/a b"'),
    ('/q"uote', '"/q\\\\"uote"'),
    ("/back\\slash", '"/back\\\\\\\\slash"'),                     # four backslashes, as the spec says
    ("/100%", "/100%%"),
    ("/$x`y`", '"/\\\\$x\\\\`y\\\\`"'),
])
def test_exec_arg_escaping(arg, expected):
    assert integration.exec_arg(arg) == expected
    assert exec_argv(integration.exec_arg(arg)) == [arg]


def test_exec_arg_refuses_line_breaks():
    with pytest.raises(ValueError):
        integration.exec_arg("/a\nb")


# --------------------------------------------------------------------------- install / uninstall

def test_install_and_uninstall(xdg, tmp_path, venv_with_spaces):
    written = integration.install_desktop(refresh=False)
    assert written == [integration.desktop_file_path(), integration.icon_path()]
    assert all(under(p, tmp_path) and p.is_file() for p in written)
    assert written[1].read_bytes() == integration.ICON.read_bytes()
    validate(written[0])
    assert parse_entry(written[0].read_text())["Exec"].startswith('"')
    assert integration.install_desktop(refresh=False) == written    # again: overwritten, fine
    assert not integration.autostart_path().exists()                # installing never turns on autostart
    assert integration.uninstall_desktop(refresh=False) == written
    assert not any(p.exists() for p in written)
    assert integration.uninstall_desktop(refresh=False) == []


def test_refresh_caches_is_best_effort(xdg, monkeypatch):
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        raise OSError("boom")                                       # failures are ignored

    monkeypatch.setattr(integration.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(integration.subprocess, "run", run)
    integration.install_desktop()
    data = xdg["XDG_DATA_HOME"]
    assert calls == [["update-desktop-database", "-q", str(data / "applications")]]
    (data / "icons/hicolor/icon-theme.cache").write_bytes(b"")     # an existing icon cache is refreshed
    calls.clear()
    integration.uninstall_desktop()
    assert calls[1] == ["gtk-update-icon-cache", "-q", "-t", "-f", str(data / "icons/hicolor")]
    monkeypatch.setattr(integration.shutil, "which", lambda name: None)   # tools missing: nothing runs
    calls.clear()
    integration.install_desktop()
    assert calls == []


def test_cli_install_and_uninstall_print_and_need_no_qt(xdg, tmp_path):
    code = ("import sys; from lastfm_scraper import cli; rc = cli.main(sys.argv[1:]); "
            "sys.exit(rc + 10 * any(m.split('.')[0] == 'PySide6' for m in sys.modules))")
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    run = subprocess.run([sys.executable, "-c", code, "app", "--install-desktop"], capture_output=True,
                         text=True, timeout=60, env=env)
    assert run.returncode == 0, run.stderr
    assert run.stdout.splitlines() == [f"wrote {integration.desktop_file_path()}", f"wrote {integration.icon_path()}"]
    validate(integration.desktop_file_path())

    integration.set_autostart(True)
    run = subprocess.run([sys.executable, "-c", code, "app", "--uninstall-desktop"], capture_output=True,
                         text=True, timeout=60, env=env)
    assert run.returncode == 0, run.stderr
    assert run.stdout.splitlines() == [
        f"removed {integration.desktop_file_path()}", f"removed {integration.icon_path()}",
        f"note: Start at login is still on ({integration.autostart_path()}); turn it off in the app's menu"]
    assert integration.autostart_enabled()                           # uninstall leaves autostart alone
    integration.set_autostart(False)
    run = subprocess.run([sys.executable, "-c", code, "app", "--uninstall-desktop"], capture_output=True,
                         text=True, timeout=60, env=env)
    assert run.returncode == 0 and run.stdout.startswith("nothing to remove")


def test_cli_install_flags_are_exclusive(xdg, capsys):
    with pytest.raises(SystemExit):
        cli.main(["app", "--install-desktop", "--uninstall-desktop"])
    assert "not allowed with" in capsys.readouterr().err
    assert not integration.desktop_file_path().exists()


# --------------------------------------------------------------------------- autostart

def test_autostart_is_off_by_default_and_touches_only_its_file(xdg, tmp_path, venv_with_spaces):
    assert not integration.autostart_enabled()
    folder = integration.autostart_path().parent
    folder.mkdir(parents=True)
    other = folder / "someone-else.desktop"
    other.write_text("[Desktop Entry]\nName=Other\n")
    integration.set_autostart(True)
    assert integration.autostart_enabled()
    entry = parse_entry(integration.autostart_path().read_text())
    assert {k: entry[k] for k in ENTRY_KEYS} == ENTRY_KEYS and entry["X-GNOME-Autostart-enabled"] == "true"
    assert exec_argv(entry["Exec"]) == [str(venv_with_spaces / "lastfm-scrape"), "app", "--hidden"]
    validate(integration.autostart_path())
    assert sorted(p.name for p in folder.iterdir()) == ["lastfm-scrape.desktop", "someone-else.desktop"]
    integration.set_autostart(False)
    integration.set_autostart(False)                                 # already off: fine
    assert not integration.autostart_enabled()
    assert [p.name for p in folder.iterdir()] == ["someone-else.desktop"]
    assert other.read_text() == "[Desktop Entry]\nName=Other\n"
    assert not integration.desktop_file_path().exists()              # autostart doesn't install the launcher


# --------------------------------------------------------------------------- browser profile in use

def lock(profile: Path, target: str) -> None:
    profile.mkdir(parents=True, exist_ok=True)
    link = profile / "SingletonLock"
    link.unlink(missing_ok=True)
    link.symlink_to(target)


def dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def _state_is_zombie(pid: int) -> bool:
    with open(f"/proc/{pid}/stat") as f:
        return f.read().rpartition(")")[2].split()[0] == "Z"


def test_profile_lock_pid(tmp_path, monkeypatch):
    profile = tmp_path / "profile"
    assert profile_lock_pid(profile) is None                         # no profile yet
    profile.mkdir()
    assert profile_lock_pid(profile) is None                         # no lock: Chrome isn't running
    host = socket.gethostname()
    lock(profile, f"{host}-{os.getpid()}")
    assert profile_lock_pid(profile) == os.getpid()                  # this host, live PID
    lock(profile, f"{host}-{dead_pid()}")
    assert profile_lock_pid(profile) is None                         # left behind by a crash
    lock(profile, f"another-host-{os.getpid()}")
    assert profile_lock_pid(profile) is None                         # e.g. a profile on a shared disk
    for junk in ("garbage", f"{host}-", f"{host}-0", f"{host}--5", f"{host}-12x"):
        lock(profile, junk)
        assert profile_lock_pid(profile) is None, junk
    (profile / "SingletonLock").unlink()
    (profile / "SingletonLock").write_text("not a link")
    assert profile_lock_pid(profile) is None
    zombie = subprocess.Popen(["sleep", "60"])
    try:
        zombie.terminate()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not _state_is_zombie(zombie.pid):
            time.sleep(0.02)
        lock(profile, f"{host}-{zombie.pid}")
        assert profile_lock_pid(profile) is None                     # closed Chrome, not yet reaped
    finally:
        zombie.wait()
    monkeypatch.setattr(socket, "gethostname", lambda: "my-host-1")   # dashes in the host name
    lock(profile, f"my-host-1-{os.getpid()}")
    assert profile_lock_pid(profile) == os.getpid()


def test_profile_in_use_blocks_start_and_resume(session_factory, settings):
    run_id = Collector(session_factory, None, settings).create_run("alice", "full")
    with session_factory() as s:
        s.get(CollectionRun, run_id).status = "stopped"
        s.commit()
    snap = snapshot(session_factory, settings)
    assert not snap.profile_in_use and snap.can_start and snap.can_resume

    lock(settings.profile_dir, f"{socket.gethostname()}-{os.getpid()}")
    snap = snapshot(session_factory, settings)
    assert snap.profile_in_use and not snap.can_start and not snap.can_resume
    assert (snap.owner, snap.state, snap.resumable_run_id) == ("none", "paused", run_id)    # shown, not actionable

    other = CollectorLock(settings.collector_lock_file)              # someone collects: that is what shows
    assert other.acquire()
    try:
        snap = snapshot(session_factory, settings)
        assert snap.owner == "other" and not snap.profile_in_use
    finally:
        other.release()

    for target in (f"{socket.gethostname()}-{dead_pid()}", f"elsewhere-{os.getpid()}"):
        lock(settings.profile_dir, target)
        snap = snapshot(session_factory, settings)
        assert not snap.profile_in_use and snap.can_start and snap.can_resume, target
