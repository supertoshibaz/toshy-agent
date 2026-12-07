"""Seed the Web Search browser setting from the installed private Chromium.

Installer-only helper. Standard library and :mod:`release_tools.layout` only,
so the installer never pulls in the application core (``core.paths`` / PySide6).
It reconciles ``browser.enabled`` / ``browser.path`` in
``<data_root>/runtime/web_search.json`` with the fact that a private Chromium
was (or was not) installed, without touching any other Web Search setting.
"""
import json
import os
import re
import uuid
from pathlib import Path

from . import layout

BROWSER_DIR_RE = re.compile(r'chromium-\d+(?:\.\d+){3}')
BINARY_NAMES = ('chrome-headless-shell.exe', 'chrome-headless-shell')  # windows, linux
DEFAULT_TIMEOUT = 30.0


def settings_path(root):
    return layout.data_root(root) / 'runtime' / 'web_search.json'


def browser_root(root, info=None):
    """``elements/browsers`` for the active layout (accounts for managed resources)."""
    if info and info.get('resources'):
        from .environments import resource_root
        return resource_root(root, info) / 'elements' / 'browsers'
    return layout.data_root(root, None) / 'elements' / 'browsers'


def browser_executable(browsers):
    """Path to the installed private Chromium executable, or ``None``."""
    browsers = Path(browsers)
    try:
        record = json.loads((browsers / 'installed.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    directory = record.get('directory')
    if not isinstance(directory, str) or not BROWSER_DIR_RE.fullmatch(directory):
        return None
    declaration = Path(browsers / directory)
    if declaration.is_symlink() or declaration.parent.is_symlink():
        return None
    for name in BINARY_NAMES:
        candidate = declaration / name
        if candidate.is_file() and not candidate.is_symlink() and (os.name == 'nt' or os.access(candidate, os.X_OK)):
            return candidate
    return None


def _inside(root, path):
    """True when *path* resolves inside the installation *root*."""
    try:
        return Path(path).resolve().is_relative_to(Path(root).resolve())
    except (OSError, ValueError):
        return False


def _read(path):
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return None  # Corrupt file: leave it untouched so proxy settings are not lost.
    return value if isinstance(value, dict) else None


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name('.web-search-' + uuid.uuid4().hex + '.tmp')
    try:
        fd = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def seed_browser(root, executable=None, *, enable=None):
    """Bring ``browser.enabled`` / ``browser.path`` in line with the install.

    ``executable=None`` means the private browser is not installed: for a fresh
    settings file that disables the browser and clears the path; for an existing
    file it only clears a path that points at a private Chromium inside the
    installation (a user-selected browser outside the installation is kept).

    ``enable=None`` preserves the user's enabled choice on existing settings; a
    fresh file defaults to enabled only when a browser was installed.
    """
    path = settings_path(root)
    value = _read(path)
    if value is None:
        return None  # Do not overwrite a corrupt settings file.
    fresh = not path.exists()
    browser = value.get('browser')
    browser = dict(browser) if isinstance(browser, dict) else {}
    current = browser.get('path')
    current = current.strip() if isinstance(current, str) else ''
    inside = bool(current) and _inside(Path(root), current)
    update_path = not current or inside

    if executable is not None:
        # Only overwrite the configured path when nothing usable is set yet, or
        # when it is a private Chromium inside the installation. An external
        # Chrome/Edge the user picked outside the installation is preserved.
        if update_path:
            browser['path'] = str(Path(executable))
        if fresh:
            browser['enabled'] = True if enable is None else bool(enable)
        # Existing settings keep the user's enabled choice.
    else:
        if fresh:
            browser['enabled'] = False
            browser['path'] = ''
        elif update_path:
            browser['path'] = ''  # Drop a stale reference to a private Chromium.

    browser.setdefault('timeout', DEFAULT_TIMEOUT)
    if not (isinstance(browser['timeout'], (int, float)) and 5 <= browser['timeout'] <= 120):
        browser['timeout'] = DEFAULT_TIMEOUT
    value.setdefault('version', 2)
    value['browser'] = browser
    _write(path, value)
    return browser
