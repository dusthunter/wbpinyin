"""evdev mouse-button listener for hold-to-talk voice input.

Reads the Logitech mouse's event node passively (no grab — the mouse keeps
working normally) and reports press/release of a configured button. The
event node number changes across reboots/reconnects, so the device is
re-discovered by name and the listener reconnects on failure.

Requires the user to be in the `input` group (one-time, needs re-login).
"""

import os
import re
import struct
import threading
import time

# struct input_event on 64-bit Linux: timeval(2x long) + u16 type + u16 code
# + s32 value = 24 bytes
_EVENT_FMT = 'llHHi'
_EVENT_SIZE = struct.calcsize(_EVENT_FMT)

EV_SYN = 0x00
EV_KEY = 0x01

# Common button codes (from linux/input-event-codes.h), for config readability
BUTTON_NAMES = {
    272: 'BTN_LEFT',
    273: 'BTN_RIGHT',
    274: 'BTN_MIDDLE',
    275: 'BTN_SIDE',
    276: 'BTN_EXTRA',
    277: 'BTN_FORWARD',
    278: 'BTN_BACK',
    279: 'BTN_TASK',
}
BUTTON_CODES = {v: k for k, v in BUTTON_NAMES.items()}


def button_label(code):
    return BUTTON_NAMES.get(code, f'CODE_{code}')


def resolve_button(value):
    """Config value (int, 'BTN_SIDE', or '275') -> int code, or None."""
    if value is None or value == '':
        return None
    if isinstance(value, int):
        return value
    s = str(value).strip()
    if s in BUTTON_CODES:
        return BUTTON_CODES[s]
    try:
        return int(s)
    except ValueError:
        return None


def list_input_devices():
    """[(name, event_path)] for all devices that have an event node."""
    devices = []
    try:
        with open('/proc/bus/input/devices', encoding='utf-8') as f:
            content = f.read()
    except OSError:
        return devices
    for block in re.split(r'\n\s*\n', content):
        name_m = re.search(r'N: Name="([^"]+)"', block)
        handlers_m = re.search(r'H: Handlers=(.*)', block)
        if not name_m or not handlers_m:
            continue
        events = [h for h in handlers_m.group(1).split()
                  if h.startswith('event')]
        if not events:
            continue
        devices.append((name_m.group(1), f'/dev/input/{events[0]}'))
    return devices


def find_device(name_pattern):
    """Event path of the first device whose name contains name_pattern."""
    for name, path in list_input_devices():
        if name_pattern.lower() in name.lower():
            return path
    return None


def iter_key_events(path):
    """Yield (code, value) for EV_KEY events on `path` until interrupted.

    Blocking read; Ctrl+C raises KeyboardInterrupt and closes the fd.
    """
    fd = os.open(path, os.O_RDONLY)
    try:
        buf = b''
        while True:
            data = os.read(fd, 4096)
            if not data:
                return
            buf += data
            while len(buf) >= _EVENT_SIZE:
                rec, buf = buf[:_EVENT_SIZE], buf[_EVENT_SIZE:]
                _sec, _usec, ev_type, code, value = \
                    struct.unpack_from(_EVENT_FMT, rec, 0)
                if ev_type == EV_KEY:
                    yield (code, value)
    finally:
        os.close(fd)


class MouseKeyListener:
    """Watches one button on a named mouse device in a background thread.

    on_press / on_release are called with no arguments. The listener
    re-discovers the device and reconnects automatically on failure.
    """

    def __init__(self, cfg, on_press, on_release, log=None):
        self._pattern = cfg.get('mouse_device_match', 'MX Master')
        self._button = resolve_button(cfg.get('mouse_button'))
        self._on_press = on_press
        self._on_release = on_release
        self._log = log or (lambda msg: None)
        self._stop = threading.Event()
        self._thread = None

    @property
    def button(self):
        return self._button

    def start(self):
        if self._button is None:
            self._log('mouse listener disabled (no mouse_button configured)')
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return True

    def stop(self):
        self._stop.set()

    # -- internals ---------------------------------------------------------

    def _run(self):
        while not self._stop.is_set():
            path = find_device(self._pattern)
            if path is None:
                self._log(f'mouse device matching {self._pattern!r} not found')
                if self._stop.wait(5.0):
                    break
                continue
            try:
                self._listen(path)
            except OSError as e:
                # permission (not in input group yet) or device vanished
                self._log(f'mouse listener error on {path}: {e}')
                if self._stop.wait(3.0):
                    break

    def _listen(self, path):
        fd = os.open(path, os.O_RDONLY)
        try:
            self._log(f'mouse listener attached to {path} '
                      f'(button {button_label(self._button)})')
            held = False
            buf = b''
            while not self._stop.is_set():
                try:
                    data = os.read(fd, 4096)
                except BlockingIOError:
                    time.sleep(0.02)
                    continue
                if not data:
                    break
                buf += data
                while len(buf) >= _EVENT_SIZE:
                    rec, buf = buf[:_EVENT_SIZE], buf[_EVENT_SIZE:]
                    _sec, _usec, ev_type, code, value = \
                        struct.unpack_from(_EVENT_FMT, rec, 0)
                    if ev_type != EV_KEY or code != self._button:
                        continue
                    if value == 1 and not held:      # press
                        held = True
                        self._safe(self._on_press)
                    elif value == 0 and held:        # release
                        held = False
                        self._safe(self._on_release)
                    # value == 2 is autorepeat: ignore
        finally:
            os.close(fd)

    @staticmethod
    def _safe(fn):
        try:
            fn()
        except Exception:  # noqa: BLE001
            pass