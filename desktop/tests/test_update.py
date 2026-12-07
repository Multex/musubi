#!/usr/bin/env python3
import http.client
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import paths  # noqa: F401
import update
from update import (RELEASES_URL, UPDATES_URL, Release, current_channel, dismiss_update, fetch_latest,
                    is_newer, load_state, parse_feed, parse_version, pending_whats_new, record_checked,
                    record_seen_version, resolve_feed_url, safe_download_url, save_state, set_auto_check,
                    should_auto_check, should_notify)

RELEASES = RELEASES_URL


def release(version='0.11.0', url='https://github.com/Multex/musubi/releases/tag/v0.11.0', notes=()):
    return Release(version, url, notes)


class ParseVersionTest(unittest.TestCase):
    def test_major_minor_patch_and_prefixes(self):
        self.assertEqual(parse_version('0.10.2'), ((0, 10, 2), None))
        self.assertEqual(parse_version('v0.11'), ((0, 11), None))
        self.assertEqual(parse_version(' V1.2.3 '), ((1, 2, 3), None))
        self.assertEqual(parse_version('0.10.1-win-beta.1'), ((0, 10, 1), ((1, 'win-beta'), (0, 1))))

    def test_malformed_versions_are_rejected(self):
        for bad in (None, 7, '', '   ', 'v', '0', 'a.b', '0..2', '0.10.-3', '0.10.x', '0.10.2-',
                    '0.10.2-beta..1', '0.10.2-beta!', '0.10.2 beta',
                    '1\u00b2.3', '0.10.2\u00b2'):
            with self.subTest(bad=bad):
                self.assertIsNone(parse_version(bad))


class IsNewerTest(unittest.TestCase):
    def test_numeric_ordering(self):
        self.assertTrue(is_newer('0.11.0', '0.10.2'))
        self.assertTrue(is_newer('0.10.10', '0.10.2'))
        self.assertTrue(is_newer('1.0', '0.99.99'))
        self.assertFalse(is_newer('0.10.2', '0.10.2'))
        self.assertFalse(is_newer('0.10.2', '0.11.0'))

    def test_zero_padding_makes_0_11_equal_0_11_0(self):
        self.assertFalse(is_newer('0.11', '0.11.0'))
        self.assertFalse(is_newer('0.11.0', '0.11'))
        self.assertTrue(is_newer('0.11.1', '0.11'))

    def test_v_prefixes_compare_as_versions(self):
        self.assertTrue(is_newer('v0.11.0', '0.10.2'))
        self.assertFalse(is_newer('v0.10.2', 'V0.10.2'))

    def test_stable_beats_prerelease_of_the_same_core(self):
        self.assertTrue(is_newer('0.11.0', '0.11.0-beta.1'))
        self.assertFalse(is_newer('0.11.0-beta.1', '0.11.0'))
        self.assertFalse(is_newer('0.11.0-rc.1', '0.11.0-rc.1'))

    def test_prerelease_segments(self):
        self.assertTrue(is_newer('0.11.0-beta.2', '0.11.0-beta.1'))
        self.assertTrue(is_newer('0.11.0-beta.1', '0.11.0-alpha.1'))
        # A longer prerelease beats its own prefix.
        self.assertTrue(is_newer('0.11.0-alpha.1', '0.11.0-alpha'))
        # Numbers sort before words, per semver.
        self.assertTrue(is_newer('0.11.0-2', '0.11.0-1'))
        self.assertTrue(is_newer('0.11.0-beta', '0.11.0-1'))
        self.assertTrue(is_newer('0.11.0-beta', '0.11.0-alpha'))

    def test_broken_versions_are_never_newer(self):
        self.assertFalse(is_newer('junk', '0.10.2'))
        self.assertFalse(is_newer('0.11.0', 'junk'))
        self.assertFalse(is_newer(None, '0.10.2'))


class UrlTest(unittest.TestCase):
    def test_https_urls_pass_through(self):
        good = 'https://github.com/Multex/musubi/releases/tag/v0.11.0'
        self.assertEqual(safe_download_url(good), good)
        self.assertEqual(safe_download_url(f'  {good} '), good)

    def test_everything_else_falls_back_to_the_releases_page(self):
        for bad in (None, '', 'http://github.com/Multex/musubi', 'ftp://example.com/x', 'javascript:alert(1)',
                    'https:///no-host', 'https://[::1', 'https://user@/x', 'https://:443/x', 'https://@/x',
                    'https://github.com@evil.com/x', 'https://user:pass@example.com/x'):
            with self.subTest(bad=bad):
                self.assertEqual(safe_download_url(bad), RELEASES)

    def test_feed_override_accepts_https_anywhere(self):
        self.assertEqual(resolve_feed_url({'MUSUBI_UPDATES_URL': 'https://example.com/feed.json'}),
                         'https://example.com/feed.json')
        self.assertEqual(resolve_feed_url({'MUSUBI_UPDATES_URL': 'https://example.com'}), 'https://example.com')
        self.assertEqual(resolve_feed_url({'MUSUBI_UPDATES_URL': 'https:///no-host'}), UPDATES_URL)

    def test_feed_override_accepts_local_http_only(self):
        for host in ('127.0.0.1:8000', 'localhost:9000', '[::1]:7000'):
            url = f'http://{host}/updates.json'
            with self.subTest(url=url):
                self.assertEqual(resolve_feed_url({'MUSUBI_UPDATES_URL': url}), url)
        for remote in ('http://example.com/feed.json', 'http://10.0.0.5:8000/updates.json', 'ftp://x/y',
                       'not a url', 'http://[::1', ''):
            with self.subTest(remote=remote):
                self.assertEqual(resolve_feed_url({'MUSUBI_UPDATES_URL': remote}), UPDATES_URL)

    def test_feed_override_rejects_userinfo(self):
        for bad in ('https://github.com@evil.com/x', 'https://user:pass@example.com/x',
                    'http://user@127.0.0.1:8000/updates.json'):
            with self.subTest(bad=bad):
                self.assertEqual(resolve_feed_url({'MUSUBI_UPDATES_URL': bad}), UPDATES_URL)

    def test_no_override_means_the_public_feed(self):
        with mock.patch.dict(update.os.environ, {'MUSUBI_UPDATES_URL': 'https://example.com/x'}):
            self.assertEqual(resolve_feed_url({}), UPDATES_URL)
            self.assertEqual(resolve_feed_url(None), 'https://example.com/x')
        with mock.patch.dict(update.os.environ, clear=True):
            self.assertEqual(resolve_feed_url(None), UPDATES_URL)


class ParseFeedTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.real_feed = Path(paths.DESKTOP.parent / 'docs' / 'updates.json').read_text()

    def test_the_real_feed_parses_for_every_channel(self):
        linux = parse_feed(self.real_feed, 'linux')
        android = parse_feed(self.real_feed, 'android')
        for entry in (linux, android):
            self.assertIsNotNone(parse_version(entry.version))
            self.assertFalse(entry.version.startswith('v'))
            self.assertTrue(entry.url.startswith('https://github.com/'))
            self.assertTrue(1 <= len(entry.notes) <= 8)
        windows = parse_feed(self.real_feed, 'windows')
        self.assertIsNotNone(parse_version(windows.version))
        self.assertTrue(windows.url.startswith('https://github.com/'))
        # The play channel carries no url, so it gets the safe releases page.
        play = parse_feed(self.real_feed, 'play')
        self.assertIsNotNone(parse_version(play.version))
        self.assertEqual(play.url, RELEASES)
        self.assertEqual(play.notes, linux.notes)

    def test_a_v_prefix_and_notes_list_in_the_entry_win(self):
        feed = json.dumps({'linux': {'version': ' v0.11.0 ', 'url': 'https://x.y/z', 'notes': [' First ', '']}})
        self.assertEqual(parse_feed(feed, 'linux'), release('0.11.0', 'https://x.y/z', ('First',)))

    def test_root_notes_fall_back_and_strings_split_on_newlines(self):
        feed = json.dumps({'linux': {'version': '0.11.0'}, 'notes': 'one\ntwo\n\nthree'})
        self.assertEqual(parse_feed(feed, 'linux').notes, ('one', 'two', 'three'))

    def test_notes_are_capped_at_8_lines_of_200_chars(self):
        feed = json.dumps({'linux': {'version': '0.11.0', 'notes': ['x' * 300] + [f'n{i}' for i in range(10)]}})
        notes = parse_feed(feed, 'linux').notes
        self.assertEqual(len(notes), 8)
        self.assertEqual(notes[0], 'x' * 200)
        self.assertEqual(notes[1:], tuple(f'n{i}' for i in range(7)))

    def test_broken_feeds_raise_valueerror(self):
        for feed, channel in (('{ not json', 'linux'), ('[1, 2]', 'linux'), ('{}', 'linux'),
                              ('{"linux": "x"}', 'linux'), ('{"linux": {}}', 'linux'),
                              ('{"linux": {"version": "junk"}}', 'linux'),
                              ('{"linux": {"version": 4}}', 'linux'), ('{"play": {"version": "1.0"}}', 'linux')):
            with self.subTest(feed=feed):
                with self.assertRaises(ValueError):
                    parse_feed(feed, channel)


class FetchLatestTest(unittest.TestCase):
    def feed_opener(self, payload):
        opener = mock.MagicMock()
        opener.return_value.__enter__.return_value.read.return_value = payload
        return opener

    def test_a_good_feed_returns_a_release(self):
        payload = json.dumps({'linux': {'version': '0.11.0', 'url': 'https://x.y/z', 'notes': ['hi']}}).encode()
        result = fetch_latest(url='https://feed/x.json', opener=self.feed_opener(payload))
        self.assertEqual(result, release('0.11.0', 'https://x.y/z', ('hi',)))

    def test_the_request_carries_a_user_agent(self):
        payload = json.dumps({'linux': {'version': '0.11.0'}}).encode()
        opener = self.feed_opener(payload)
        fetch_latest(opener=opener)
        request = opener.call_args.args[0]
        self.assertEqual(request.get_header('User-agent'), f'Musubi/{update.core.VERSION}')
        self.assertEqual(request.get_header('Accept'), 'application/json')
        self.assertEqual(opener.call_args.kwargs['timeout'], update.FETCH_TIMEOUT)

    def test_an_oversized_feed_is_rejected(self):
        opener = self.feed_opener(b'x' * (update.MAX_RESPONSE_BYTES + 1))
        with self.assertRaises(ValueError):
            fetch_latest(opener=opener)
        # Exactly the cap still parses (and fails later as JSON, which is fine, it read the cap).
        opener = self.feed_opener(b' ' * update.MAX_RESPONSE_BYTES)
        with self.assertRaises(ValueError):
            fetch_latest(opener=opener)

    def test_network_and_encoding_errors_propagate(self):
        opener = mock.Mock(side_effect=OSError('no route'))
        with self.assertRaises(OSError):
            fetch_latest(opener=opener)
        opener = mock.Mock(side_effect=http.client.BadStatusLine('junk'))
        with self.assertRaises(OSError):
            fetch_latest(opener=opener)
        opener = self.feed_opener(b'\xff\xfe\xfd')
        with self.assertRaises(ValueError):
            fetch_latest(opener=opener)

    def test_insecure_redirects_are_rejected(self):
        payload = json.dumps({'linux': {'version': '0.11.0', 'url': 'https://x.y/z', 'notes': ['hi']}}).encode()
        for start_url, target_url in (('https://feed/x.json', 'http://evil.com/x.json'),
                                      ('https://feed/x.json', 'http://127.0.0.1:8000/x.json'),
                                      ('http://127.0.0.1:8000/x.json', 'http://evil.com/x.json')):
            with self.subTest(start=start_url, target=target_url):
                opener = self.feed_opener(payload)
                opener.return_value.__enter__.return_value.geturl.return_value = target_url
                with self.assertRaises(OSError):
                    fetch_latest(url=start_url, opener=opener)
                opener.return_value.__enter__.return_value.read.assert_not_called()
        opener = self.feed_opener(payload)
        opener.return_value.__enter__.return_value.geturl.return_value = 'https://mirror.example/x.json'
        self.assertEqual(fetch_latest(url='https://feed/x.json', opener=opener),
                         release('0.11.0', 'https://x.y/z', ('hi',)))


class StateTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'musubi' / 'update.json'

    def defaults(self):
        return {'last_check': 0.0, 'dismissed_version': None, 'last_seen_version': None, 'auto_check': True}

    def test_missing_or_broken_files_give_defaults(self):
        self.assertEqual(load_state(self.path), self.defaults())
        self.path.parent.mkdir(parents=True)
        self.path.write_text('{ not json')
        self.assertEqual(load_state(self.path), self.defaults())
        self.path.write_text('[1, 2]')
        self.assertEqual(load_state(self.path), self.defaults())
        self.assertEqual(load_state(self.path), load_state(self.path))

    def test_invalid_field_types_fall_back_per_field(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps({'last_check': 'soon', 'dismissed_version': 9,
                                         'last_seen_version': '0.10.1', 'auto_check': 'false'}))
        state = load_state(self.path)
        self.assertEqual(state, {'last_check': 0.0, 'dismissed_version': None, 'last_seen_version': '0.10.1',
                                 'auto_check': True})
        for bad in (0, 1, None, 'false', []):
            with self.subTest(auto_check=bad):
                self.path.write_text(json.dumps({'auto_check': bad}))
                self.assertTrue(load_state(self.path)['auto_check'])

    def test_an_impossible_check_time_never_stops_checks(self):
        self.path.parent.mkdir(parents=True)
        for bad in ('true', 'NaN', 'Infinity', '-5', '1' + '0' * 400):
            with self.subTest(bad=bad[:12]):
                self.path.write_text(f'{{"last_check": {bad}}}')
                self.assertEqual(load_state(self.path)['last_check'], 0.0)
        self.assertTrue(should_auto_check({'last_check': 5000.0}, now=1000.0))

    def test_round_trip(self):
        state = {'last_check': 123.5, 'dismissed_version': '0.11.0', 'last_seen_version': '0.10.2',
                 'auto_check': False}
        save_state(state, self.path)
        self.assertEqual(load_state(self.path), state)
        # Per-process temp files are cleaned up by the rename.
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ['update.json'])

    def test_set_auto_check_round_trips_and_suppresses_auto_checks_and_popups(self):
        state = self.defaults()
        set_auto_check(state, False, self.path)
        self.assertFalse(state['auto_check'])
        self.assertFalse(load_state(self.path)['auto_check'])
        self.assertFalse(should_auto_check(state, now=update.CHECK_INTERVAL * 10))
        self.assertFalse(should_notify(release(), '0.10.2', state))
        set_auto_check(state, True, self.path)
        self.assertTrue(load_state(self.path)['auto_check'])
        self.assertTrue(should_auto_check(state, now=update.CHECK_INTERVAL * 10))
        self.assertTrue(should_notify(release(), '0.10.2', state))

    def test_the_24h_boundary(self):
        state = record_checked(self.defaults(), now=1000.0, path=self.path)
        self.assertFalse(should_auto_check(state, now=1000.0 + update.CHECK_INTERVAL - 1))
        self.assertTrue(should_auto_check(state, now=1000.0 + update.CHECK_INTERVAL))
        self.assertTrue(should_auto_check(self.defaults(), now=update.CHECK_INTERVAL))

    def test_notify_respects_dismissal(self):
        state = {'last_check': 0.0, 'dismissed_version': '0.11.0', 'last_seen_version': '0.10.2', 'auto_check': True}
        self.assertTrue(should_notify(release(), '0.10.2', self.defaults()))
        self.assertFalse(should_notify(release(), '0.10.2', state))
        self.assertFalse(should_notify(release('0.10.2'), '0.10.2', self.defaults()))

    def test_whats_new_for_a_brand_new_install_is_silent(self):
        state = self.defaults()
        self.assertFalse(pending_whats_new('0.10.2', state, existing_install=False))
        self.assertTrue(pending_whats_new('0.10.2', state, existing_install=True))

    def test_whats_new_after_a_version_bump_then_again(self):
        state = record_seen_version(self.defaults(), '0.10.1', self.path)
        self.assertTrue(pending_whats_new('0.10.2', state, existing_install=True))
        # Seen at this version now, so a relaunch shows nothing, and no notes means nothing either.
        state = record_seen_version(state, '0.10.2', self.path)
        self.assertFalse(pending_whats_new('0.10.2', state, existing_install=True))
        self.assertFalse(pending_whats_new('0.10.2', state, existing_install=True, notes=()))

    def test_disk_errors_are_swallowed_with_a_warning(self):
        state = self.defaults()
        with mock.patch.object(update, 'save_state', side_effect=OSError('disk full')), \
                self.assertLogs('musubi', 'WARNING') as logs:
            self.assertEqual(record_checked(state, now=5.0, path=self.path), state)
            self.assertEqual(dismiss_update(state, '0.11.0', self.path)['dismissed_version'], '0.11.0')
            self.assertEqual(record_seen_version(state, '0.10.2', self.path)['last_seen_version'], '0.10.2')
        self.assertEqual(len(logs.output), 3)
        # The in-memory state still moved on, so the UI stays right even when the disk does not.
        self.assertEqual(state['last_check'], 5.0)

    def test_channel_follows_the_platform(self):
        self.assertEqual(current_channel('win32'), 'windows')
        self.assertEqual(current_channel('linux'), 'linux')


if __name__ == '__main__':
    unittest.main()
