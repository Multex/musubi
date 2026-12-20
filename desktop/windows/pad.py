"""The virtual Xbox 360 pad on Windows, through the ViGEmBus driver."""
import ctypes
import logging
import sys
from pathlib import Path

DRIVER_PAGE = 'https://github.com/nefarius/ViGEmBus/releases/tag/v1.22.0'
# PyInstaller unpacks the DLL into _MEIPASS; from source it sits next to this file.
DLL = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent)) / 'ViGEmClient.dll'
SUCCESS = 0x20000000
BUS_NOT_FOUND = 0xE0000001
# On the user's Windows 11 the first plug-in after a pause timed out (error 0xe0000007) and the next one worked.
PLUG_TRIES = 3
# Same bit order as the packet: A, B, X, Y, LB, RB, Back, Start, Guide, left stick, right stick.
BUTTON_BITS = [0x1000, 0x2000, 0x4000, 0x8000, 0x0100, 0x0200, 0x0020, 0x0010, 0x0400, 0x0040, 0x0080]
DPAD_UP, DPAD_DOWN, DPAD_LEFT, DPAD_RIGHT = 0x1, 0x2, 0x4, 0x8
log = logging.getLogger('musubi')


class Report(ctypes.Structure):
    _fields_ = [('buttons', ctypes.c_ushort), ('left_trigger', ctypes.c_ubyte), ('right_trigger', ctypes.c_ubyte),
                ('lx', ctypes.c_short), ('ly', ctypes.c_short), ('rx', ctypes.c_short), ('ry', ctypes.c_short)]


# Client, target, large motor, small motor, LED number, user data.
NOTIFY = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_ubyte,
                          ctypes.c_void_p)


def xbox_report(state):
    """Our (button bits, axes) as (buttons, left trigger, right trigger, lx, ly, rx, ry) for XInput."""
    bits, (lx, ly, rx, ry, left, right, hat_x, hat_y) = state
    buttons = sum(mask for bit, mask in enumerate(BUTTON_BITS) if bits >> bit & 1)
    buttons |= (DPAD_LEFT if hat_x < 0 else DPAD_RIGHT if hat_x > 0 else 0)
    buttons |= (DPAD_UP if hat_y < 0 else DPAD_DOWN if hat_y > 0 else 0)
    # The phone sends down as positive, and XInput wants up as positive.
    return buttons, left, right, lx, -ly, rx, -ry


def load():
    lib = ctypes.CDLL(str(DLL))
    pointer = ctypes.c_void_p
    # Without these ctypes cuts the 64-bit pointers down to 32 bits.
    for name, result, arguments in [
        ('vigem_alloc', pointer, []),
        ('vigem_free', None, [pointer]),
        ('vigem_connect', ctypes.c_uint, [pointer]),
        ('vigem_disconnect', None, [pointer]),
        ('vigem_target_x360_alloc', pointer, []),
        ('vigem_target_free', None, [pointer]),
        ('vigem_target_add', ctypes.c_uint, [pointer, pointer]),
        ('vigem_target_remove', ctypes.c_uint, [pointer, pointer]),
        ('vigem_target_x360_update', ctypes.c_uint, [pointer, pointer, Report]),
        ('vigem_target_x360_register_notification', ctypes.c_uint, [pointer, pointer, NOTIFY, pointer]),
        ('vigem_target_x360_unregister_notification', None, [pointer]),
    ]:
        function = getattr(lib, name)
        function.restype = result
        function.argtypes = arguments
    return lib


class DriverMissing(OSError):
    """ViGEmBus is not installed, which the user can fix, unlike a plug-in that failed."""


def check_driver():
    """Connects to ViGEmBus without plugging in a virtual pad. Raises DriverMissing if it isn't installed."""
    lib = load()
    client = lib.vigem_alloc()
    connected = False
    try:
        error = lib.vigem_connect(client)
        if error == BUS_NOT_FOUND:
            raise DriverMissing(f'The ViGEmBus driver is not installed. Get it from {DRIVER_PAGE}')
        if error != SUCCESS:
            raise OSError(f'ViGEm could not connect to the driver (error {error:#x}).')
        connected = True
    finally:
        if connected:
            lib.vigem_disconnect(client)
        if client:
            lib.vigem_free(client)


class Pad:
    """One Xbox 360 pad. `on_rumble(large, small)` gets motor levels 0..255 on a driver thread."""

    def __init__(self, on_rumble):
        self.lib = load()
        self.client = self.target = None
        self.connected = self.added = self.registered = False
        self.xinput_slot = None
        for attempt in range(PLUG_TRIES):
            try:
                self._plug(on_rumble)
                return
            except DriverMissing:
                self.close()
                raise
            except OSError:
                self.close()
                if attempt == PLUG_TRIES - 1:
                    raise

    def _plug(self, on_rumble):
        self.client = self.lib.vigem_alloc()
        error = self.lib.vigem_connect(self.client)
        if error == BUS_NOT_FOUND:
            raise DriverMissing(f'The ViGEmBus driver is not installed. Get it from {DRIVER_PAGE}')
        self._check(error, 'connect to the driver')
        self.connected = True
        self.target = self.lib.vigem_target_x360_alloc()
        self._check(self.lib.vigem_target_add(self.client, self.target), 'plug in the virtual pad')
        self.added = True

        def on_notify(client, target, large, small, led, data):
            if led != self.xinput_slot:
                self.xinput_slot = led
                log.info('virtual pad assigned to XInput player %d', led + 1)
            on_rumble(large, small)

        # Kept on self: ctypes frees a callback nobody holds, and the driver would call freed memory.
        self.notify = NOTIFY(on_notify)
        self._check(self.lib.vigem_target_x360_register_notification(self.client, self.target, self.notify, None),
                    'listen for rumble')
        self.registered = True

    def _check(self, error, action):
        if error != SUCCESS:
            raise OSError(f'ViGEm could not {action} (error {error:#x}).')

    def apply(self, state):
        self.lib.vigem_target_x360_update(self.client, self.target, Report(*xbox_report(state)))

    def close(self):
        self.xinput_slot = None
        if self.target:
            if self.registered:
                self.lib.vigem_target_x360_unregister_notification(self.target)
                self.registered = False
            if self.added:
                self.lib.vigem_target_remove(self.client, self.target)
                self.added = False
            self.lib.vigem_target_free(self.target)
            self.target = None
        if self.client:
            if self.connected:
                self.lib.vigem_disconnect(self.client)
                self.connected = False
            self.lib.vigem_free(self.client)
            self.client = None
