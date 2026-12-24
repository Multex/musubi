"""Update checks shared by the desktop apps: the feed, version compare and saved state.

Stdlib and core only, so the Windows build can reuse it without GTK or OS imports.
"""
import http.client
import json
import logging
import os
import sys
import time
import urllib.parse
import urllib.request
from typing import NamedTuple

import core

log = logging.getLogger('musubi')
if not log.handlers:
    log.addHandler(logging.NullHandler())

UPDATES_URL = 'https://musubi.ruginit.com/updates.json'
RELEASES_URL = 'https://github.com/Multex/musubi/releases/latest'
# Kept apart from config.json so it never races with gui.py's remember_mic() or the load_config() assertions.
STATE_FILE = core.CONFIG_DIR / 'musubi' / 'update.json'
CHECK_INTERVAL = 24 * 60 * 60
FETCH_TIMEOUT = 6
# A feed this small has no excuse to be bigger, so a huge body means something else answered.
MAX_RESPONSE_BYTES = 64 * 1024
# Only http on this machine is allowed, so a test feed can't be a remote downgrade attack.
LOCAL_FEED_HOSTS = ('127.0.0.1', 'localhost', '::1')
WHATS_NEW = (
    "The phone app now says that Windows can't use its mic yet, and keeps it off. Before, the mic looked live there.",
    'This needs Musubi 0.12.2 on the phone too.',
) if sys.platform == 'win32' else (
    "Your earbuds' play/pause, next and previous buttons now control your PC while its sound plays on the phone.",
    'This needs Musubi 0.12.0 on the phone too.',
    'Fixed Musubi sometimes not cleaning up when it closes.',
)


class Release(NamedTuple):
    version: str
    url: str
    notes: tuple


def current_channel(platform=sys.platform):
    """The feed key for this OS; Windows reuses this module later."""
    return 'windows' if platform == 'win32' else 'linux'


def parse_version(text):
    """Return comparable (core, prerelease) from 'v0.11.0-beta.1', or None if it isn't one.

    core is a tuple of ints. prerelease is None for a stable release, else segments where
    numeric ones are (0, int) and text ones (1, str), so numbers sort before words.
    """
    if not isinstance(text, str):
        return None
    value = text.strip()
    if value[:1] in ('v', 'V'):
        value = value[1:]
    core_text, separator, pre_text = value.partition('-')
    parts = core_text.split('.')
    # Musubi versions carry at least major.minor, so a bare '1' is junk, not a version.
    if len(parts) < 2 or not all(part.isascii() and part.isdigit() for part in parts):
        return None
    if separator and not pre_text:
        return None  # A dangling '-' means the prerelease was cut off.
    if not pre_text:
        return tuple(int(part) for part in parts), None
    segments = []
    for part in pre_text.split('.'):
        if part.isascii() and part.isdigit():
            segments.append((0, int(part)))
        elif part and all(c.isalnum() or c == '-' for c in part):
            segments.append((1, part))
        else:
            return None
    return tuple(int(part) for part in parts), tuple(segments)


def is_newer(candidate, current):
    """True if candidate is a release newer than current; broken versions are never newer."""
    parsed = parse_version(candidate), parse_version(current)
    if None in parsed:
        return False
    (candidate_core, candidate_pre), (current_core, current_pre) = parsed
    # Zero pad so 0.11 beats 0.10.9 and 0.11 is just 0.11.0.
    size = max(len(candidate_core), len(current_core))
    candidate_core += (0,) * (size - len(candidate_core))
    current_core += (0,) * (size - len(current_core))
    if candidate_core != current_core:
        return candidate_core > current_core
    # A stable release beats a prerelease of the same core.
    if candidate_pre is None or current_pre is None:
        return current_pre is not None
    return candidate_pre > current_pre


def safe_download_url(url):
    """Only an https link from the feed is worth opening; anything else falls back to the releases page."""
    if isinstance(url, str):
        stripped = url.strip()
        try:
            parts = urllib.parse.urlsplit(stripped)
        except ValueError:
            return RELEASES_URL
        if parts.scheme == 'https' and parts.hostname and parts.username is None and parts.password is None:
            return stripped
    return RELEASES_URL


def _is_allowed_feed_url(value, allow_local_http=True):
    """Allow https with a host, and local http only when requested."""
    if not isinstance(value, str):
        return False
    try:
        parts = urllib.parse.urlsplit(value)
    except ValueError:
        return False
    if parts.username is not None or parts.password is not None:
        return False
    host = parts.hostname or ''
    if parts.scheme == 'https' and host:
        return True
    return allow_local_http and parts.scheme == 'http' and host.lower() in LOCAL_FEED_HOSTS


def resolve_feed_url(env=None):
    """Read MUSUBI_UPDATES_URL for tests, but only trust http on this same machine."""
    value = (os.environ if env is None else env).get('MUSUBI_UPDATES_URL', '')
    value = value.strip() if isinstance(value, str) else ''
    return value if _is_allowed_feed_url(value) else UPDATES_URL


def feed_notes(entry, data):
    """Release notes as up to 8 lines of at most 200 chars, from the entry or the feed root."""
    raw = entry['notes'] if 'notes' in entry else data.get('notes')
    if isinstance(raw, (list, tuple)):
        lines = raw
    elif isinstance(raw, str):
        lines = raw.splitlines()
    else:
        lines = ()
    notes = []
    for line in lines:
        line = line.strip() if isinstance(line, str) else ''
        if line:
            notes.append(line[:200])
        if len(notes) == 8:
            break
    return tuple(notes)


def parse_feed(raw_text, channel):
    """Turn the feed's JSON into a Release for one channel, or raise ValueError."""
    try:
        data = json.loads(raw_text)
    except ValueError as ex:
        raise ValueError(f'Update feed is not valid JSON: {ex}') from None
    if not isinstance(data, dict):
        raise ValueError('Update feed is not a JSON object.')
    entry = data.get(channel)
    if not isinstance(entry, dict):
        raise ValueError(f"Update feed has no usable '{channel}' entry.")
    raw_version = entry.get('version')
    if not isinstance(raw_version, str) or parse_version(raw_version) is None:
        raise ValueError('Update feed has an invalid version.')
    version = raw_version.strip()
    if version[:1] in ('v', 'V'):
        version = version[1:]
    return Release(version, safe_download_url(entry.get('url')), feed_notes(entry, data))


def fetch_latest(channel=None, url=None, timeout=FETCH_TIMEOUT, opener=urllib.request.urlopen):
    """Ask the feed for this OS's newest release, or raise ValueError or OSError."""
    channel = channel or current_channel()
    request_url = url or resolve_feed_url()
    allow_local = not request_url.lower().startswith('https:')
    request = urllib.request.Request(request_url,
                                     headers={'User-Agent': f'Musubi/{core.VERSION}', 'Accept': 'application/json'})
    try:
        with opener(request, timeout=timeout) as response:
            final_url = response.geturl() if hasattr(response, 'geturl') else None
            if isinstance(final_url, str) and not _is_allowed_feed_url(final_url, allow_local_http=allow_local):
                raise OSError('Update feed redirected to an insecure address.')
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except http.client.HTTPException as ex:
        # A garbled reply isn't an OSError, and callers only expect OSError or ValueError.
        raise OSError(f'Update feed request failed: {ex!r}') from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError('Update feed is too large.')
    try:
        return parse_feed(raw.decode('utf-8'), channel)
    except UnicodeDecodeError as ex:
        raise ValueError('Update feed is not UTF-8.') from None


def load_state(path=STATE_FILE):
    """The saved check time and popups, with defaults for anything missing or broken."""
    state = {'last_check': 0.0, 'dismissed_version': None, 'last_seen_version': None, 'auto_check': True}
    try:
        stored = json.loads(path.read_text())
    except (OSError, ValueError):
        return state
    if isinstance(stored, dict):
        checked = stored.get('last_check')
        # The range also drops NaN and Infinity, which json accepts and which would stop checks forever.
        if type(checked) in (int, float) and 0 <= checked < 1e12:
            state['last_check'] = float(checked)
        for key in ('dismissed_version', 'last_seen_version'):
            if isinstance(stored.get(key), str):
                state[key] = stored[key]
        if isinstance(stored.get('auto_check'), bool):
            state['auto_check'] = stored['auto_check']
    return state


def save_state(state, path=STATE_FILE):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Per process, like core.save_config: a shared name could rename a half-written file.
    temporary = path.with_suffix(f'.{os.getpid()}.tmp')
    temporary.write_text(json.dumps(state))
    temporary.replace(path)


def should_auto_check(state, now=None):
    """One automatic check a day, so launching often doesn't hammer the feed."""
    if not state.get('auto_check', True):
        return False
    now = time.time() if now is None else now
    # A time in the future means the clock was wrong when it was saved, so check again.
    return not 0 <= now - state['last_check'] < CHECK_INTERVAL


def should_notify(release, current_version, state):
    """A new release pops up once; Later keeps that version quiet until the next one."""
    if not state.get('auto_check', True):
        return False
    return is_newer(release.version, current_version) and state['dismissed_version'] != release.version


def pending_whats_new(current_version, state, existing_install=False, notes=WHATS_NEW):
    """Show the What's new card when this launch first runs a version the user has already installed."""
    if not notes:
        return False
    seen = state['last_seen_version']
    if seen is None:
        # A brand-new install has nothing new to tell; an existing one that never saw a card does.
        return bool(existing_install)
    return is_newer(current_version, seen)


def _save(state, path):
    try:
        save_state(state, path)
    except OSError as ex:
        # A full disk must never crash the window over a saved check time.
        log.warning('could not save update state: %s', ex)
    return state


def record_checked(state, now=None, path=STATE_FILE):
    state['last_check'] = time.time() if now is None else now
    return _save(state, path)


def dismiss_update(state, version, path=STATE_FILE):
    state['dismissed_version'] = version
    return _save(state, path)


def record_seen_version(state, version, path=STATE_FILE):
    state['last_seen_version'] = version
    return _save(state, path)


def set_auto_check(state, enabled, path=STATE_FILE):
    state['auto_check'] = bool(enabled)
    return _save(state, path)
