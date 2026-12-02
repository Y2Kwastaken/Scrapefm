"""Desktop integration (Qt-free): the launcher entry, its icon and the "Start at login" entry.

Paths follow the XDG base directories:

* launcher: ``$XDG_DATA_HOME/applications/lastfm-scrape.desktop`` (default ``~/.local/share``); its
  name matches the app's ``setDesktopFileName``, so the desktop finds the app's name and icon;
* icon: ``$XDG_DATA_HOME/icons/hicolor/scalable/apps/lastfm-scrape.svg``;
* autostart: ``$XDG_CONFIG_HOME/autostart/lastfm-scrape.desktop`` (default ``~/.config``). It
  exists only while "Start at login" is on; nothing else in that directory is touched.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

APP_ID = "lastfm-scrape"            # desktop file name, icon name and window class
ICON = Path(__file__).resolve().parent / "icons" / f"{APP_ID}.svg"

# Characters that make an Exec argument need double quotes (Desktop Entry spec, "The Exec key").
_RESERVED = set(" \t\n\"'\\><~|&;$*?#()`")


# --------------------------------------------------------------------------- paths

def _xdg_dir(variable: str, default: str) -> Path:
    value = os.environ.get(variable, "")
    return Path(value) if os.path.isabs(value) else Path.home() / default    # relative: invalid, ignored


def data_home() -> Path:
    return _xdg_dir("XDG_DATA_HOME", ".local/share")


def config_home() -> Path:
    return _xdg_dir("XDG_CONFIG_HOME", ".config")


def desktop_file_path() -> Path:
    return data_home() / "applications" / f"{APP_ID}.desktop"


def icon_path() -> Path:
    return data_home() / "icons" / "hicolor" / "scalable" / "apps" / f"{APP_ID}.svg"


def autostart_path() -> Path:
    return config_home() / "autostart" / f"{APP_ID}.desktop"


# --------------------------------------------------------------------------- the entry

def app_command() -> list[str]:
    """How to start the app: this environment's ``lastfm-scrape`` script next to ``sys.executable``
    (not resolved: a venv's python is a symlink to the system one), else ``python -m``."""
    python = Path(sys.executable).absolute()
    script = python.parent / "lastfm-scrape"
    if script.is_file() and os.access(script, os.X_OK):
        return [str(script), "app"]
    return [str(python), "-m", "lastfm_scraper.cli", "app"]


def exec_arg(arg: str) -> str:
    """One Exec argument, quoted and escaped as the Desktop Entry spec wants."""
    if "\n" in arg or "\r" in arg:
        raise ValueError(f"can't put a line break into a desktop entry: {arg!r}")
    arg = arg.replace("%", "%%")                            # field codes
    if any(c in _RESERVED for c in arg):
        arg = '"' + "".join("\\" + c if c in '"`$\\' else c for c in arg) + '"'
    return arg.replace("\\", "\\\\")                        # the string type's own escape


def desktop_entry(autostart: bool = False) -> str:
    """The launcher entry; ``autostart``: the login entry (starts in the tray)."""
    argv = app_command() + (["--hidden"] if autostart else [])
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Name=Last.fm Scrape",
        "Comment=Collect a Last.fm profile's listening history",
        "Exec=" + " ".join(exec_arg(a) for a in argv),
        f"Icon={APP_ID}",
        "Terminal=false",
        "Categories=AudioVideo;Audio;",
        f"StartupWMClass={APP_ID}",
    ]
    if autostart:
        lines.append("X-GNOME-Autostart-enabled=true")
    return "\n".join(lines) + "\n"


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _remove(path: Path) -> bool:
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


# --------------------------------------------------------------------------- launcher

def install_desktop(refresh: bool = True) -> list[Path]:
    """Write the launcher entry and the icon; returns the paths written."""
    written = [desktop_file_path(), icon_path()]
    _write(written[0], desktop_entry().encode())
    _write(written[1], ICON.read_bytes())
    if refresh:
        refresh_caches()
    return written


def uninstall_desktop(refresh: bool = True) -> list[Path]:
    """Remove the launcher entry and the icon; returns the paths that existed."""
    removed = [p for p in (desktop_file_path(), icon_path()) if _remove(p)]
    if refresh and removed:
        refresh_caches()
    return removed


def refresh_caches() -> None:
    """Best effort: refresh the desktop-entry database, and the icon cache if one exists already
    (gtk-update-icon-cache would otherwise create a cache that other installers may not refresh)."""
    hicolor = data_home() / "icons" / "hicolor"
    commands = [["update-desktop-database", "-q", str(data_home() / "applications")]]
    if (hicolor / "icon-theme.cache").exists():
        commands.append(["gtk-update-icon-cache", "-q", "-t", "-f", str(hicolor)])
    for cmd in commands:
        if shutil.which(cmd[0]) is None:
            continue
        try:
            subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=30, check=False)
        except (OSError, subprocess.SubprocessError):
            pass


# --------------------------------------------------------------------------- autostart

def autostart_enabled() -> bool:
    return autostart_path().is_file()


def set_autostart(enabled: bool) -> None:
    """Write or remove the autostart entry (only that file)."""
    if enabled:
        _write(autostart_path(), desktop_entry(autostart=True).encode())
    else:
        _remove(autostart_path())
