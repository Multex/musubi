#!/usr/bin/env python3
import os
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import paths  # noqa: F401

try:
    import window
except (ImportError, ValueError):  # No GTK 4 here, like the Windows CI.
    window = None


@unittest.skipIf(window is None, 'needs GTK 4')
class MicStateTest(unittest.TestCase):
    def test_each_hello_state(self):
        self.assertEqual(window.mic_state(1, 'Pixel 8'), ('on', 'Live', 'Live as Musubi mic', 'From Pixel 8', 'Live'))
        self.assertEqual(window.mic_state(2, 'Pixel 8')[1:], (
            'Muted', 'Musubi mic sends silence', 'From Pixel 8', 'Muted, sending silence'))
        mode, short, _, status, _ = window.mic_state(3, 'Pixel 8')
        self.assertEqual((mode, short, status), ('paused', 'Paused on the phone', 'Paused on Pixel 8'))

    def test_off_and_not_told_yet_look_the_same(self):
        off = ('off', 'Off', 'Turn it on here or on the phone', 'Mic is off', 'Turn it on here or on the phone')
        self.assertEqual(window.mic_state(0, 'Pixel 8'), off)
        self.assertEqual(window.mic_state(None, 'Pixel 8'), off)


@unittest.skipIf(window is None, 'needs GTK 4')
class MultiPlayerWindowTest(unittest.TestCase):
    def test_player_slots_reads_multi_pad_and_legacy_statuses(self):
        self.assertEqual(
            window.player_slots({'controller': None, 'controllers': [None] * 4}, {'pad': False, 'pads': [False] * 4}),
            ((False, None),) * 4,
        )
        self.assertEqual(
            window.player_slots(
                {'controller': 'Xbox', 'controllers': ['Xbox', 'DualShock', None, None]},
                {'pad': True, 'pads': [True, True, False, False]},
            ),
            ((True, 'Xbox'), (True, 'DualShock'), (False, None), (False, None)),
        )
        self.assertEqual(
            window.player_slots(
                {'controller': None, 'controllers': [None, 'EasySMX', None, None]},
                {'pad': True, 'pads': [False, True, False, False]},
            ),
            ((False, None), (True, 'EasySMX'), (False, None), (False, None)),
        )
        self.assertEqual(
            window.player_slots({'controller': 'Xbox'}, {'pad': True}),
            ((True, 'Xbox'), (False, None), (False, None), (False, None)),
        )

    def test_overview_controllers_text_formats_zero_one_and_many_players(self):
        self.assertEqual(
            window.overview_controllers_text(((False, None),) * 4),
            (0, 'No controller yet', 'Turn one on that is paired with the phone'),
        )
        self.assertEqual(
            window.overview_controllers_text(((True, 'Xbox'), (False, None), (False, None), (False, None))),
            (1, 'Xbox', 'Games see Xbox 360 controller 1'),
        )
        self.assertEqual(
            window.overview_controllers_text(((False, None), (True, 'EasySMX'), (False, None), (False, None))),
            (1, 'EasySMX', 'Games see Xbox 360 controller 2'),
        )
        self.assertEqual(
            window.overview_controllers_text(((True, 'Xbox'), (True, 'EasySMX'), (False, None), (False, None))),
            (2, 'Xbox · EasySMX', 'Games see Xbox 360 controllers 1 and 2'),
        )
        self.assertEqual(
            window.overview_controllers_text(((True, 'Xbox'), (True, 'EasySMX'), (True, 'Pad 3'), (False, None))),
            (3, 'Xbox · EasySMX · Pad 3', 'Games see Xbox 360 controllers 1, 2 and 3'),
        )


@unittest.skipIf(window is None, 'needs GTK 4')
class HubPipeTest(unittest.TestCase):
    def test_corrupt_line_is_skipped_without_unhooking_the_watch(self):
        received = []
        stub = types.SimpleNamespace(partial=b'', on_event=received.append, quit=mock.Mock())
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        os.write(w, b'{cut{"event":"present"}\n{"event":"present"}\n')
        os.close(w)
        self.assertTrue(window.App.on_hub_output(stub, r, window.GLib.IOCondition.IN))
        stub.quit.assert_not_called()
        self.assertEqual(received, [{'event': 'present'}])


@unittest.skipIf(window is None, 'needs GTK 4')
class OpenLogsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / 'state' / 'musubi'
        self.app = types.SimpleNamespace(window=object(), log_dir=lambda: self.folder, _on_open_logs_done=mock.Mock(),
                                         _open_folder_fallback=mock.Mock())

    def test_log_dir_comes_from_the_system_module(self):
        with mock.patch.object(window, 'system', types.SimpleNamespace(LOG_DIR=self.folder)):
            self.assertEqual(window.App.log_dir(None), self.folder)
        with mock.patch.object(window, 'system', types.SimpleNamespace()):
            self.assertIsNone(window.App.log_dir(None))

    def test_the_folder_is_made_and_handed_to_the_file_launcher(self):
        with mock.patch.object(window.Gtk, 'FileLauncher', create=True) as launcher:
            window.App.open_logs(self.app)
        self.assertTrue(self.folder.is_dir())
        self.assertEqual(launcher.call_args.kwargs['file'].get_path(), str(self.folder))
        launcher.return_value.launch.assert_called_once_with(self.app.window, None, self.app._on_open_logs_done,
                                                             self.folder)
        self.app._open_folder_fallback.assert_not_called()

    def test_an_older_gtk_uses_the_fallback(self):
        with mock.patch.object(window, 'Gtk', types.SimpleNamespace()):
            window.App.open_logs(self.app)
        self.app._open_folder_fallback.assert_called_once_with(self.folder)

    @unittest.skipUnless(hasattr(getattr(window, 'Gtk', None), 'DialogError'), 'needs GTK 4.10')
    def test_a_launcher_error_falls_back_unless_dismissed(self):
        for code, calls in ((window.Gtk.DialogError.DISMISSED, 0), (window.Gtk.DialogError.FAILED, 1)):
            error = window.GLib.Error.new_literal(window.Gtk.DialogError.quark(), 'no', code)
            launcher = mock.Mock(launch_finish=mock.Mock(side_effect=error))
            self.app._open_folder_fallback.reset_mock()
            window.App._on_open_logs_done(self.app, launcher, object(), self.folder)
            self.assertEqual(self.app._open_folder_fallback.call_count, calls)

    def test_the_fallback_tries_the_default_app_then_xdg_open(self):
        with mock.patch.object(window, 'Gio') as gio, mock.patch.object(window.subprocess, 'Popen') as popen:
            gio.AppInfo.launch_default_for_uri.return_value = True
            window.App._open_folder_fallback(None, self.folder)
            gio.AppInfo.launch_default_for_uri.assert_called_once_with(self.folder.as_uri(), None)
            popen.assert_not_called()
            for failure in (False, window.GLib.Error('no handler')):
                gio.AppInfo.launch_default_for_uri.side_effect = [failure]
                popen.reset_mock()
                window.App._open_folder_fallback(None, self.folder)
                popen.assert_called_once_with(['xdg-open', str(self.folder)], stdin=subprocess.DEVNULL,
                                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def test_open_logs_skips_missing_or_uncreatable_folder_and_accepts_str(self):
        with mock.patch.object(window.Gtk, 'FileLauncher', create=True) as launcher:
            self.app.log_dir = lambda: None
            window.App.open_logs(self.app)
            launcher.assert_not_called()

            self.app.log_dir = lambda: str(self.folder)
            window.App.open_logs(self.app)
            self.assertEqual(launcher.call_args.kwargs['file'].get_path(), str(self.folder))
            launcher.return_value.launch.assert_called_once_with(self.app.window, None, self.app._on_open_logs_done,
                                                                 self.folder)

            launcher.reset_mock()
            with mock.patch.object(window.Path, 'mkdir', side_effect=OSError('read-only')), \
                    self.assertLogs('musubi', 'WARNING') as logs:
                window.App.open_logs(self.app)
            launcher.assert_not_called()
            self.assertEqual(len(logs.output), 1)
            self.app._open_folder_fallback.assert_not_called()


@unittest.skipUnless(window is not None and window.Gtk.init_check(), 'needs GTK 4 display')
class AboutBoxTest(unittest.TestCase):
    def labels(self, widget):
        if isinstance(widget, window.Gtk.Button) and isinstance(widget.get_child(), window.Gtk.Label):
            yield widget.get_child().get_label()
        child = widget.get_first_child()
        while child is not None:
            yield from self.labels(child)
            child = child.get_next_sibling()

    def widgets(self, widget):
        yield widget
        child = widget.get_first_child()
        while child is not None:
            yield from self.widgets(child)
            child = child.get_next_sibling()

    def settings_app(self):
        config = {'phones': {}, 'tray': True, 'sound_enabled': True, 'mic': False}
        with mock.patch.object(window.system, 'load_config', return_value=config):
            app = window.App()
            app.settings_panel = window.column()
            return app

    def refresh(self, app):
        with mock.patch.object(window.system, 'autostart_enabled', return_value=False), \
                mock.patch.object(window.system, 'firewall_status', return_value=('none', [])), \
                mock.patch.object(app, 'log_dir', return_value=Path('/logs')):
            app.refresh_settings()

    def check_buttons(self, app):
        return [widget for widget in self.widgets(app.settings_panel)
                if isinstance(widget, window.Gtk.Button) and isinstance(widget.get_child(), window.Gtk.Label)
                and widget.get_child().get_label() == 'Check for updates']

    def status_labels(self, app, message):
        return [widget for widget in self.widgets(app.settings_panel)
                if isinstance(widget, window.Gtk.Label) and widget.get_label() == message]

    def test_open_logs_shows_only_with_a_log_folder(self):
        config = {'phones': {}, 'tray': True, 'sound_enabled': True, 'mic': False}
        with mock.patch.object(window.system, 'load_config', return_value=config), \
                mock.patch.object(window.system, 'autostart_enabled', return_value=False), \
                mock.patch.object(window.system, 'firewall_status', return_value=('none', [])):
            app = window.App()
            app.settings_panel = window.column()
            for folder, shown in ((Path('/logs'), True), (None, False)):
                with mock.patch.object(app, 'log_dir', return_value=folder):
                    app.refresh_settings()
                self.assertEqual('Open logs' in self.labels(app.settings_panel), shown)

    def test_check_for_updates_is_enabled_until_a_check_starts(self):
        app = self.settings_app()
        self.refresh(app)
        self.assertEqual(len(self.check_buttons(app)), 1)
        self.assertTrue(self.check_buttons(app)[0].get_sensitive())
        app.update_checking = True
        self.refresh(app)
        self.assertFalse(self.check_buttons(app)[0].get_sensitive())

    def test_update_status_shows_as_caption_then_as_an_alert(self):
        app = self.settings_app()
        app.update_status = 'You are on the latest version.'
        self.refresh(app)
        labels = self.status_labels(app, app.update_status)
        self.assertEqual(len(labels), 1)
        self.assertNotIn('alert', list(labels[0].get_css_classes()))
        app.update_status = "Couldn't check for updates. Check your connection and try again."
        app.update_status_is_error = True
        self.refresh(app)
        labels = self.status_labels(app, app.update_status)
        self.assertEqual(len(labels), 1)
        self.assertIn('alert', list(labels[0].get_css_classes()))

    def auto_update_switches(self, app):
        return [widget for widget in self.widgets(app.settings_panel)
                if isinstance(widget, window.Gtk.Switch)
                and widget.get_parent().get_first_child().get_first_child().get_label()
                == 'Check for updates automatically']

    def test_auto_update_switch_renders_and_updates_state(self):
        app = self.settings_app()
        self.refresh(app)
        switches = self.auto_update_switches(app)
        self.assertEqual(len(switches), 1)
        self.assertTrue(switches[0].get_active())
        self.assertIn('Updates', [widget.get_label() for widget in self.widgets(app.settings_panel)
                                   if isinstance(widget, window.Gtk.Label)])

        app.update_state = state_stub(auto_check=False)
        self.refresh(app)
        switches = self.auto_update_switches(app)
        self.assertFalse(switches[0].get_active())

        with mock.patch.object(window.update, 'set_auto_check') as set_auto:
            switches[0].set_active(True)
        set_auto.assert_called_once_with(app.update_state, True)


def release_stub(version='99.0.0', notes=()):
    return window.update.Release(version, f'https://github.com/Multex/musubi/releases/tag/v{version}', notes)


def state_stub(last_check=0.0, dismissed=None, seen=None, auto_check=True):
    return {'last_check': last_check, 'dismissed_version': dismissed, 'last_seen_version': seen,
            'auto_check': auto_check}


def update_app(**fields):
    base = dict(window=object(), update_checking=True, update_state=state_stub(), update_status=None,
                update_status_is_error=False, _refresh_settings_if_visible=mock.Mock(),
                show_update_modal=mock.Mock())
    return types.SimpleNamespace(**{**base, **fields})


@unittest.skipIf(window is None, 'needs GTK 4')
class UpdateResultTest(unittest.TestCase):
    def result(self, value, error, manual, **fields):
        app = update_app(**fields)
        with mock.patch.object(window.update, 'record_checked') as checked:
            handled = window.App._on_update_result(app, value, error, manual)
        return app, checked, handled

    def test_a_manual_error_tells_the_user(self):
        app, checked, _ = self.result(None, OSError('no route'), manual=True)
        self.assertEqual(app.update_status, "Couldn't check for updates. Check your connection and try again.")
        self.assertTrue(app.update_status_is_error)
        app._refresh_settings_if_visible.assert_called_once_with()
        app.show_update_modal.assert_not_called()
        checked.assert_not_called()

    def test_an_automatic_error_stays_silent(self):
        app, checked, _ = self.result(None, OSError('no route'), manual=False)
        self.assertIsNone(app.update_status)
        app._refresh_settings_if_visible.assert_called_once_with()
        app.show_update_modal.assert_not_called()
        checked.assert_not_called()

    def test_a_manual_check_up_to_date(self):
        app, _, _ = self.result(release_stub(window.VERSION), None, manual=True)
        self.assertEqual(app.update_status, 'You are on the latest version.')
        self.assertFalse(app.update_status_is_error)
        app.show_update_modal.assert_not_called()

    def test_a_manual_newer_release_tells_and_asks(self):
        app, checked, _ = self.result(release_stub('99.0.0', ('New pads',)), None, manual=True)
        self.assertEqual(app.update_status, 'Musubi 99.0.0 is available.')
        self.assertFalse(app.update_status_is_error)
        app.show_update_modal.assert_called_once()
        self.assertEqual(app.show_update_modal.call_args.args, (release_stub('99.0.0', ('New pads',)),))
        self.assertFalse(app.show_update_modal.call_args.kwargs['remember_dismiss'])
        checked.assert_called_once_with(app.update_state)

    def test_an_automatic_newer_release_pops_up_once(self):
        app, checked, _ = self.result(release_stub(), None, manual=False)
        app.show_update_modal.assert_called_once_with(release_stub(), remember_dismiss=True)
        app._refresh_settings_if_visible.assert_called_once_with()
        checked.assert_called_once_with(app.update_state)

    def test_an_automatic_release_just_dismissed_stays_quiet(self):
        app, _, _ = self.result(release_stub(), None, manual=False,
                                update_state=state_stub(dismissed='99.0.0'))
        app.show_update_modal.assert_not_called()

    def test_turning_off_auto_updates_suppresses_inflight_automatic_popup_but_not_manual(self):
        app = update_app(update_state=state_stub(), check_for_updates=mock.Mock())
        with mock.patch.object(window.update, 'save_state'):
            window.App.on_auto_update_setting(app, False)
        self.assertFalse(app.update_state['auto_check'])
        with mock.patch.object(window.update, 'record_checked'):
            window.App._on_update_result(app, release_stub(), None, False)
        app.show_update_modal.assert_not_called()
        with mock.patch.object(window.update, 'record_checked'):
            window.App._on_update_result(app, release_stub(), None, True)
        app.show_update_modal.assert_called_once_with(release_stub(), remember_dismiss=False)

    def test_toggling_auto_updates_on_initializes_missing_state_without_checking(self):
        app = update_app(update_state=None, check_for_updates=mock.Mock())
        loaded = state_stub(auto_check=False)
        with mock.patch.object(window.update, 'load_state', return_value=loaded) as load_mock, \
                mock.patch.object(window.update, 'save_state') as save_mock:
            window.App.on_auto_update_setting(app, True)
        load_mock.assert_called_once_with()
        save_mock.assert_called_once()
        self.assertTrue(app.update_state['auto_check'])
        app.check_for_updates.assert_not_called()
        app.show_update_modal.assert_not_called()

    def test_a_result_without_a_window_is_dropped(self):
        app, checked, handled = self.result(release_stub(), None, manual=False, window=None)
        self.assertFalse(handled)
        self.assertIsNone(app.update_status)
        checked.assert_not_called()


@unittest.skipIf(window is None, 'needs GTK 4')
class StartUpdateChecksTest(unittest.TestCase):
    def start(self, state, exists, auto=True):
        app = types.SimpleNamespace(show_whats_new_modal=mock.Mock(), check_for_updates=mock.Mock())
        fake_core = types.SimpleNamespace(VERSION=window.VERSION,
                                          CONFIG_FILE=types.SimpleNamespace(exists=lambda: exists))
        with mock.patch.object(window.update, 'core', fake_core), \
                mock.patch.object(window.update, 'load_state', return_value=state), \
                mock.patch.object(window.update, 'record_seen_version') as seen, \
                mock.patch.object(window.update, 'should_auto_check', return_value=auto), \
                mock.patch.object(window.update, 'save_state'):
            window.App.start_update_checks(app)
        return app, seen

    def test_an_existing_install_sees_whats_new_on_first_launch(self):
        app, seen = self.start(state_stub(), exists=True)
        app.show_whats_new_modal.assert_called_once_with()
        seen.assert_called_once_with(state_stub(), window.VERSION)
        app.check_for_updates.assert_called_once_with(manual=False)

    def test_a_fresh_install_records_the_version_without_a_card(self):
        app, seen = self.start(state_stub(), exists=False)
        app.show_whats_new_modal.assert_not_called()
        seen.assert_called_once_with(state_stub(), window.VERSION)

    def test_a_version_bump_brings_the_card_back(self):
        app, seen = self.start(state_stub(seen='0.10.1'), exists=True)
        app.show_whats_new_modal.assert_called_once_with()
        seen.assert_called_once()

    def test_a_relaunch_at_the_same_version_shows_nothing(self):
        app, seen = self.start(state_stub(seen=window.VERSION), exists=True)
        app.show_whats_new_modal.assert_not_called()
        seen.assert_not_called()

    def test_auto_check_disabled_skips_startup_automatic_check(self):
        app = types.SimpleNamespace(show_whats_new_modal=mock.Mock(), check_for_updates=mock.Mock())
        state = state_stub(seen=window.VERSION, auto_check=False)
        fake_core = types.SimpleNamespace(VERSION=window.VERSION,
                                          CONFIG_FILE=types.SimpleNamespace(exists=lambda: True))
        with mock.patch.object(window.update, 'core', fake_core), \
                mock.patch.object(window.update, 'load_state', return_value=state), \
                mock.patch.object(window.update, 'save_state'):
            window.App.start_update_checks(app)
        app.check_for_updates.assert_not_called()


@unittest.skipUnless(window is not None and window.Gtk.init_check(), 'needs GTK 4 display')
class ModalTest(unittest.TestCase):
    def setUp(self):
        config = {'phones': {}, 'tray': True, 'sound_enabled': True, 'mic': False}
        with mock.patch.object(window.system, 'load_config', return_value=config):
            self.app = window.App()
            self.app.build_window()
        self.addCleanup(self.app.close_modal, False)

    def labels(self, widget):
        if isinstance(widget, window.Gtk.Label):
            yield widget.get_label()
        child = widget.get_first_child()
        while child is not None:
            yield from self.labels(child)
            child = child.get_next_sibling()

    def test_a_modal_disables_the_shell_until_escape_closes_it(self):
        self.app.show_modal('Hold on', body='Working', close_label='Close')
        self.assertIsNotNone(self.app.modal_scrim)
        self.assertFalse(self.app.shell.get_sensitive())
        self.assertTrue(self.app.on_key_pressed(None, window.Gdk.KEY_Escape, 0, 0))
        self.assertIsNone(self.app.modal_scrim)
        self.assertTrue(self.app.shell.get_sensitive())
        self.assertFalse(self.app.on_key_pressed(None, window.Gdk.KEY_Escape, 0, 0))

    def test_a_second_modal_waits_and_then_takes_over(self):
        self.app.show_modal('First', close_label='Close')
        self.app.show_modal('Second', close_label='Close')
        self.assertEqual(self.app.pending_modal[0], 'Second')
        self.assertEqual([label for label in self.labels(self.app.modal_scrim)], ['First', 'Close'])
        self.app.close_modal()
        self.assertIsNone(self.app.pending_modal)
        self.assertIsNotNone(self.app.modal_scrim)
        self.assertEqual([label for label in self.labels(self.app.modal_scrim)], ['Second', 'Close'])
        self.app.close_modal()
        self.assertIsNone(self.app.modal_scrim)
        self.assertIsNone(self.app.pending_modal)

    def test_show_modal_without_a_window_is_ignored(self):
        config = {'phones': {}, 'tray': True, 'sound_enabled': True, 'mic': False}
        with mock.patch.object(window.system, 'load_config', return_value=config):
            bare = window.App()
        bare.show_modal('Nothing to show')
        self.assertIsNone(bare.modal_scrim)

    def test_an_update_modal_queues_behind_whats_new(self):
        self.app.update_state = state_stub(seen='0.10.1')
        fake_core = types.SimpleNamespace(VERSION=window.VERSION,
                                          CONFIG_FILE=types.SimpleNamespace(exists=lambda: True))
        with mock.patch.object(window.update, 'core', fake_core), \
                mock.patch.object(window.update, 'load_state', return_value=self.app.update_state), \
                mock.patch.object(window.update, 'fetch_latest', return_value=release_stub()), \
                mock.patch.object(window.GLib, 'idle_add'), \
                mock.patch.object(window.update, 'save_state'):
            self.app.start_update_checks()
            self.assertIn("What's new in Musubi", next(iter(self.labels(self.app.modal_scrim))))
            self.app._on_update_result(release_stub(), None, False)
            self.assertEqual(self.app.pending_modal[0], 'Musubi 99.0.0 is available')
            self.app.close_modal()
            self.assertIn('99.0.0', next(iter(self.labels(self.app.modal_scrim))))
            self.app.close_modal()
        self.assertIsNone(self.app.modal_scrim)
        self.assertEqual(self.app.update_state['dismissed_version'], '99.0.0')


if __name__ == '__main__':
    unittest.main()
