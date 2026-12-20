"""Musubi for Windows. This process is the receiver; the Linux GTK window runs as its own process and speaks the
same JSON lines as on Linux, so GTK's memory goes away with the window."""
import json
import logging
import platform
import queue
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # core.py is shared with Linux, one folder up

import core  # noqa: E402
import firewall  # noqa: E402
import main as win_main  # noqa: E402
import pad as win_pad  # noqa: E402
import win_tray  # noqa: E402
from core import Levels  # noqa: E402

log = logging.getLogger('musubi')
# Window commands the hub handles itself. The rest go on to the receiver.
HUB_COMMANDS = ('stop', 'start', 'ignored', 'reload', 'page', 'driver')
NO_DRIVER = ("Controllers need the ViGEmBus driver, and this PC doesn't have it. Install it, then press Check again. "
             'Sound works without it.')
DEFAULT = object()  # Stands for "this OS's tray", because None already means no tray.


def idle_status(sound_enabled):
    return {'event': 'status', 'phone': None, 'pad': False, 'pads': [False] * core.MAX_PLAYERS, 'pad_error': None,
            'pending': [], 'sound_enabled': sound_enabled, 'sound_error': None}


def driver_missing():
    """Whether a virtual pad can't be made because ViGEmBus isn't installed. Any other failure shows up when a
    controller connects, with its own message."""
    try:
        win_pad.check_driver()
    except win_pad.DriverMissing:
        log.warning('the ViGEmBus driver is not installed')
        return True
    except OSError as ex:
        log.warning('driver check: %s', ex)
    return False


def spawn_window():
    script = [] if getattr(sys, 'frozen', False) else [str(Path(__file__).resolve())]
    return subprocess.Popen([sys.executable, *script, '--window'], stdin=subprocess.PIPE, stdout=subprocess.PIPE)


class Receiver(win_main.Console):
    """The console's loop, reporting to the window through `emit` the way Linux's run_service does."""

    def __init__(self, sock, emit, watching=False, **kwargs):
        self.emit = emit
        self.watching = watching
        self.levels = Levels()
        self.last_input = [[0.0, None] for _ in range(core.MAX_PLAYERS)]
        self.next_status = 0
        self.driver_missing = False
        super().__init__(sock, say=lambda text: None, **kwargs)
        self.bridge.on_input = self.on_input
        self.bridge.on_rumble = lambda slot, strong, weak: emit(
            {'event': 'rumble', 'slot': slot, 'strong': strong, 'weak': weak})

    def send_status(self):
        status = self.bridge.status()
        if self.driver_missing:
            status['pad_error'] = NO_DRIVER
        self.emit({'event': 'status', **status, 'cable_error': None, 'sound_enabled': self.config['sound_enabled'],
                   'sound_error': self.sound.error, 'driver_missing': self.driver_missing})

    def on_status(self):
        super().on_status()
        self.send_status()

    def on_input(self, slot, state):
        self.last_input[slot][1] = state
        now = time.monotonic()
        if self.watching and now - self.last_input[slot][0] >= 1 / 30:
            self.flush_input(slot, now)

    def flush_input(self, slot, now):
        self.last_input[slot][0] = now
        buttons, axes = self.last_input[slot][1]
        self.emit({'event': 'input', 'slot': slot, 'buttons': buttons, 'axes': axes})
        self.last_input[slot][1] = None

    def handle(self, kind, *details):
        # The console skips long silences, which add nothing to a peak, so this matches what the phone gets.
        if kind == 'audio' and self.watching and self.bridge.wants_audio() and details[0]:
            self.levels.add(details[0])
        super().handle(kind, *details)

    def command(self, command):
        if 'allow' in command:
            self.bridge.set_allowed(command['allow'])
        if 'watch' in command:
            self.watching = bool(command['watch'])
        if 'sound' in command:
            self.config['sound_enabled'] = bool(command['sound'])
            core.sync_sound(self.sound, self.config['sound_enabled'] and self.bridge.wants_audio())
            self.sound_said = (self.sound.capturing, self.sound.error)
            self.send_status()

    def step(self, timeout=core.TICK):
        sound_said = self.sound_said
        super().step(timeout)
        if self.sound_said != sound_said:
            self.next_status = 0
        now = time.monotonic()
        if self.watching:
            pair = self.levels.poll(now)
            if pair:
                self.emit({'event': 'levels', 'l': pair[0], 'r': pair[1]})
            # Trailing input after a throttled burst, so the drawing ends on the true state.
            for slot in range(core.MAX_PLAYERS):
                if self.last_input[slot][1] is not None and now - self.last_input[slot][0] >= 1 / 30:
                    self.flush_input(slot, now)
        # Repeating this covers any status the window's full queue dropped.
        if now >= self.next_status:
            self.next_status = now + 1
            self.send_status()


class Hub:
    """Linux's hub for Windows: the tray icon, the receiver and the window. Its state lives on one thread."""

    def __init__(self, make_pad=None, make_sound=None, port=core.PORT, config_path=core.CONFIG_FILE,
                 spawn_window=spawn_window, driver_missing=driver_missing, ensure_firewall=win_main.ensure_firewall,
                 make_tray=DEFAULT, hidden=False):
        if make_tray is DEFAULT:
            make_tray = win_tray.Tray if sys.platform == 'win32' else None
        self.make_tray = make_tray
        self.hidden = bool(hidden)
        self.make_pad = make_pad
        self.make_sound = make_sound
        self.port = port
        self.config_path = config_path
        self.spawn_window = spawn_window
        self.check_driver = driver_missing
        self.ensure_firewall = ensure_firewall
        self.driver_missing = False
        self.config = core.load_config(config_path)
        self.receiver = None
        self.window = None
        self.error = None
        self.stopped = False
        self.status = idle_status(self.config['sound_enabled'])
        self.ignored = set()
        self.page = 'overview'  # The window's sidebar item, kept like Linux keeps it for a reopened window.
        self.watch = False
        self.running = True
        self.tray = None
        self.asking = []
        self.outbox = None
        self.reader = None
        self.writer = None
        self.events = queue.SimpleQueue()

    def start_receiver(self):
        self.config = core.load_config(self.config_path)
        self.error = None
        self.stopped = False
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind(('0.0.0.0', self.port))
        except OSError as ex:
            sock.close()
            log.error('bind: %s', ex)
            self.error = f'Another program is using UDP port {self.port}. Is Musubi already running?'
            return
        log.info('listening, local address %s', core.local_ip())
        self.receiver = Receiver(sock, self.on_receiver_event, self.watch, make_pad=self.make_pad,
                                 config_path=self.config_path, make_sound=self.make_sound)
        self.receiver.driver_missing = self.driver_missing

    def stop_receiver(self):
        receiver, self.receiver = self.receiver, None
        if receiver:
            receiver.close()
            for sock in (receiver.sock, receiver.wake, receiver.waker):
                sock.close()
        self.status = idle_status(self.config['sound_enabled'])

    def on_receiver_event(self, event):
        if event['event'] == 'status':
            self.status = event
            self.refresh()
        self.send_window(event)

    def show_window(self):
        if self.window is not None:
            self.send_window({'event': 'present'})
            return
        try:
            self.window = self.spawn_window()
        except OSError:
            log.exception('could not start window')
            if not self.tray:
                self.running = False
            return
        # One queue per window, so an old writer thread can't take the next window's lines.
        self.outbox = queue.Queue(maxsize=256)
        log.info('window started')
        self.reader = threading.Thread(target=self.read_window, args=(self.window,), daemon=True)
        self.reader.start()
        self.writer = threading.Thread(target=self.write_window, args=(self.window.stdin, self.outbox), daemon=True)
        self.writer.start()
        self.send_state()

    def send_window(self, event):
        if self.outbox is None:
            return
        # A stuck window drops lines instead of stalling the receiver. Status repeats every second.
        try:
            self.outbox.put_nowait(json.dumps(event).encode() + b'\n')
        except queue.Full:
            pass

    def send_state(self):
        """Hub-owned state, plus the latest status so the window can draw at once."""
        self.send_window({'event': 'state', 'error': self.error, 'stopped': self.stopped,
                          'ignored': sorted(self.ignored), 'page': self.page})
        self.send_window(self.status)

    def on_window_line(self, line):
        try:
            command = json.loads(line)
        except ValueError:
            return
        if not isinstance(command, dict):
            return
        if 'stop' in command:
            self.stop_receiver()
            self.stopped = True
        if 'start' in command:
            # A failed save leaves the receiver running, and a second one couldn't bind the port.
            self.stop_receiver()
            self.start_receiver()
        if 'stop' in command or 'start' in command:
            self.send_state()
        if 'ignored' in command:
            self.ignored = set(command['ignored'])
        if 'reload' in command:
            self.config = core.load_config(self.config_path)
        if 'page' in command:
            self.page = command['page']
        if 'watch' in command:
            self.watch = bool(command['watch'])
        if 'driver' in command:
            self.sync_driver()
        relay = {key: value for key, value in command.items() if key not in HUB_COMMANDS}
        if relay and self.receiver:
            self.receiver.command(relay)
        self.refresh()

    def refresh(self):
        asking = [phone['ip'] for phone in core.pending_phones(self.status, self.ignored)]
        # An open window raises itself for a new phone. A closed one opens once per new request.
        if asking and asking != self.asking and self.window is None and not self.error:
            self.show_window()
        self.asking = asking
        if self.tray:
            self.tray.set_status(core.tray_text(self.status, self.error, self.stopped, self.ignored,
                                                self.config['phones']))

    def sync_driver(self):
        """Looks for the driver again, and lets a pad that failed without it be tried once more."""
        self.driver_missing = self.check_driver()
        if self.receiver:
            self.receiver.driver_missing = self.driver_missing
            self.receiver.bridge.pad_error = None
            self.receiver.send_status()

    def on_tray_open(self):
        self.events.put(('open',))
        self.wake()

    def on_tray_quit(self):
        self.events.put(('quit',))
        self.wake()

    def close_window(self):
        window, self.window = self.window, None
        outbox, self.outbox = self.outbox, None
        reader, self.reader = self.reader, None
        writer, self.writer = self.writer, None
        if window is None:
            return
        try:
            outbox.put_nowait(None)
        except queue.Full:
            try:
                outbox.get_nowait()
            except queue.Empty:
                pass
            outbox.put_nowait(None)
        # Closing stdin waits for a write in progress, which only ends if a stuck window dies first.
        if writer is not None:
            writer.join(1)
            if writer.is_alive():
                window.kill()
        try:
            window.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            window.wait(timeout=2)
        except subprocess.TimeoutExpired:
            window.kill()
            window.wait()
        if reader is not None and threading.current_thread() is not reader:
            reader.join(1)
        try:
            window.stdout.close()
        except OSError:
            pass

    def on_window_end(self, window):
        if window is not self.window:
            return
        log.info('window closed')
        self.close_window()
        self.watch = False
        if self.receiver:
            self.receiver.command({'watch': False})
        self.config = core.load_config(self.config_path)
        if not (self.config['tray'] and self.tray):
            self.running = False

    def read_window(self, window):
        """Reader thread: hands the window's lines to the main thread, then says the window is gone."""
        try:
            for line in window.stdout:
                if line.strip():
                    self.events.put(('line', window, line))
                    self.wake()
        except (OSError, ValueError):
            pass
        self.events.put(('window_end', window))
        self.wake()

    def wake(self):
        receiver = self.receiver  # Only read here. The main thread owns it, and may have just closed it.
        if receiver is not None:
            try:
                receiver.post('wake')
            except OSError:
                pass

    def write_window(self, stdin, outbox):
        try:
            while (item := outbox.get()) is not None:
                stdin.write(item)
                stdin.flush()
        except (OSError, ValueError):
            pass  # The window is gone, and the reader thread reports that.

    def run(self):
        memory = win_main.memory_mb() if sys.platform == 'win32' else None
        log.info('build %s, %s, python %s, %s MB', win_main.BUILD, platform.platform(), platform.python_version(),
                 memory)
        try:
            # The tray comes before the firewall prompt, so a second launch during it finds this one.
            if self.make_tray is not None:
                try:
                    self.tray = self.make_tray(self.on_tray_open, self.on_tray_quit)
                except OSError as ex:
                    log.warning('tray: %s', ex)
                    self.tray = None
            self.ensure_firewall()
            self.start_receiver()
            # Started with the PC, it waits in the tray. Without a tray there would be no way back in.
            if not (self.hidden and self.tray is not None):
                self.show_window()
            self.refresh()
            # After the window is up, because a driver that is slow to answer takes seconds here.
            self.sync_driver()
            while self.running:
                if self.receiver is not None:
                    self.receiver.step()
                block = self.receiver is None
                try:
                    while self.running:
                        kind, *details = self.events.get(block, core.TICK)
                        block = False
                        if kind == 'line':
                            self.on_window_line(details[1])
                        elif kind == 'window_end':
                            self.on_window_end(details[0])
                        elif kind == 'open':
                            self.show_window()
                        elif kind == 'quit':
                            self.running = False
                except queue.Empty:
                    pass
        finally:
            self.close_window()
            self.stop_receiver()
            if self.tray:
                self.tray.close()
            log.info('stopped')


def main():
    if '--firewall' in sys.argv:
        return 0 if firewall.open_port(sys.executable) else 1
    if '--window' in sys.argv:
        import gtk_window  # Only the window process loads GTK, and it keeps its own log.
        return gtk_window.main()
    # Before the log, which the running Musubi holds open.
    if win_tray.wake_existing():
        return 0
    win_main.setup_log()
    try:
        Hub(hidden='--hidden' in sys.argv).run()
    except Exception:
        log.exception('crashed')


if __name__ == '__main__':
    sys.exit(main())
