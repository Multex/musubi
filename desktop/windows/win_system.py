"""What the Linux window reads from system.py, for Windows, where Musubi leaves the firewall alone."""
import subprocess
import sys
from pathlib import Path

import core
from core import PORT, load_config, save_config  # noqa: F401

try:
    import winreg
except ImportError:  # Linux, where the tests run.
    winreg = None

RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
RUN_VALUE = 'Musubi'
HUB_SCRIPT = Path(__file__).resolve().with_name('hub.py')


def read_network():
    return core.local_ip(), None


def firewall_status():
    return 'unknown', []


def blocked_sources(text):
    return set()


def covers(sources, network):
    return False


def open_port_command(network):
    return []


def startup_command():
    script = [] if getattr(sys, 'frozen', False) else [str(HUB_SCRIPT)]
    return subprocess.list2cmdline([sys.executable, *script, '--hidden'])


def autostart_enabled():
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as key:
            value, _ = winreg.QueryValueEx(key, RUN_VALUE)
    except OSError:
        return False
    return isinstance(value, str) and bool(value.strip())


def set_autostart(enabled):
    """Return an error message, or None if it worked."""
    if winreg is None:
        return 'Starting with Windows needs the Windows registry.'
    try:
        if enabled:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, startup_command())
        else:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, RUN_VALUE)
    except FileNotFoundError as ex:
        return str(ex) if enabled else None  # Nothing to delete means it is already off.
    except OSError as ex:
        return str(ex)
    return None
