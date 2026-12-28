"""Sidecart: buttons on the tablet that press keys on the MiSTer.

Two virtual devices through /dev/uinput, made once and kept, so the MiSTer
sees them like a plugged-in keyboard and controller:
  "Sidecart Keys" - F12 opens the MiSTer menu; F1-F4 load a save state and
                    Alt+F1-F4 save one (cores with save-state hotkeys).
  "Sidecart Pad"  - two buttons for fast forward and rewind. Cores that have
                    them (Game Boy, GBA) need those buttons mapped once in the
                    core's menu: Define joystick buttons, then tap the tablet's
                    button when asked for Fast Forward / Rewind.
"""
import fcntl
import os
import struct
import threading
import time

_UI_SET_EVBIT, _UI_SET_KEYBIT = 0x40045564, 0x40045565
_UI_SET_ABSBIT = 0x40045567
_UI_DEV_CREATE = 0x5501
_EV_SYN, _EV_KEY, _EV_ABS = 0, 1, 3
KEY_LEFTALT, KEY_F12 = 56, 88
KEY_F = {1: 59, 2: 60, 3: 61, 4: 62}
BTN_SOUTH, BTN_EAST, BTN_START, BTN_SELECT = 0x130, 0x131, 0x13b, 0x13a
BTN_FF, BTN_REW = 0x138, 0x139          # BTN_TL2 / BTN_TR2

_lock = threading.Lock()
_dev = {}
_ff_on = False


def _make(name, keys, product, abs_axes=()):
    fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
    fcntl.ioctl(fd, _UI_SET_EVBIT, _EV_KEY)
    for k in keys:
        fcntl.ioctl(fd, _UI_SET_KEYBIT, k)
    absmax = [0] * 64
    absmin = [0] * 64
    if abs_axes:
        fcntl.ioctl(fd, _UI_SET_EVBIT, _EV_ABS)
        for a in abs_axes:
            fcntl.ioctl(fd, _UI_SET_ABSBIT, a)
            absmax[a], absmin[a] = 255, 0
    dev = struct.pack("80sHHHHi", name.encode(), 0x06, 0x5343, product, 1, 0)   # BUS_VIRTUAL, "SC"
    dev += struct.pack("64i", *absmax) + struct.pack("64i", *absmin) + struct.pack("64i", *([0] * 64)) * 2
    os.write(fd, dev)
    fcntl.ioctl(fd, _UI_DEV_CREATE)
    time.sleep(1.0)                      # let the MiSTer notice the new device
    for a in abs_axes:                   # stick centred: 0 would read as held up / left
        _emit_abs(fd, a, 128)
    return fd


def _get(kind):
    if kind not in _dev:
        if kind == "keys":
            _dev[kind] = _make("Sidecart Keys", [KEY_LEFTALT, KEY_F12] + list(KEY_F.values()), 0x0001)
        else:
            _dev[kind] = _make("Sidecart Pad", [BTN_SOUTH, BTN_EAST, BTN_START, BTN_SELECT, BTN_FF, BTN_REW],
                               0x0002, abs_axes=(0, 1))
    return _dev[kind]


def _emit_abs(fd, axis, value):
    now = time.time()
    sec = int(now)
    usec = int((now - sec) * 1e6)
    os.write(fd, struct.pack("llHHi", sec, usec, _EV_ABS, axis, value) + struct.pack("llHHi", sec, usec, _EV_SYN, 0, 0))


def _emit(fd, code, value):
    now = time.time()
    sec = int(now)
    usec = int((now - sec) * 1e6)
    ev = struct.pack("llHHi", sec, usec, _EV_KEY, code, value)
    syn = struct.pack("llHHi", sec, usec, _EV_SYN, 0, 0)
    os.write(fd, ev + syn)


def _tap(fd, codes, hold=0.12):
    for c in codes:
        _emit(fd, c, 1)
        time.sleep(0.03)
    time.sleep(hold)
    for c in reversed(codes):
        _emit(fd, c, 0)
        time.sleep(0.03)


def warm():
    """At start-up: the keyboard only. The pad is made on first use, so it can
    never take player 1 from a controller that connects after the MiSTer starts."""
    try:
        with _lock:
            _get("keys")
    except OSError:
        pass


def press(action, slot=1):
    """action: menu | save | load | ff | rewind. Returns a flat dict."""
    global _ff_on
    try:
        slot = min(4, max(1, int(slot or 1)))
    except ValueError:
        slot = 1
    try:
        with _lock:
            if action == "menu":
                _tap(_get("keys"), [KEY_F12])
            elif action == "save":
                _tap(_get("keys"), [KEY_LEFTALT, KEY_F[slot]])
            elif action == "load":
                _tap(_get("keys"), [KEY_F[slot]])
            elif action == "ff":                       # toggles: on until tapped again
                fd = _get("pad")
                _ff_on = not _ff_on
                _emit(fd, BTN_FF, 1 if _ff_on else 0)
                return {"status": "ok", "did": "ff", "ff": 1 if _ff_on else 0}
            elif action in ("ff_hold", "ff_release"):  # held only while a finger is down
                _ff_on = action == "ff_hold"
                _emit(_get("pad"), BTN_FF, 1 if _ff_on else 0)
                return {"status": "ok", "did": action, "ff": 1 if _ff_on else 0}
            elif action == "rewind":                   # held for 3 seconds
                _tap(_get("pad"), [BTN_REW], hold=3.0)
            elif action.startswith("pad_"):            # set-up screen: one press of any pad input
                fd = _get("pad")
                b = {"pad_a": BTN_EAST, "pad_b": BTN_SOUTH, "pad_start": BTN_START, "pad_select": BTN_SELECT,
                     "pad_ff": BTN_FF, "pad_rew": BTN_REW}.get(action)
                if b:
                    _tap(fd, [b], hold=0.2)
                else:
                    axis, val = {"pad_up": (1, 0), "pad_down": (1, 255), "pad_left": (0, 0),
                                 "pad_right": (0, 255)}.get(action, (None, None))
                    if axis is None:
                        return {"status": "unknown_action"}
                    _emit_abs(fd, axis, val)
                    time.sleep(0.2)
                    _emit_abs(fd, axis, 128)
            else:
                return {"status": "unknown_action"}
        return {"status": "ok", "did": action, "slot": slot, "ff": 1 if _ff_on else 0}
    except OSError as e:
        return {"status": "failed", "error": str(e)[:80]}


def reset():
    """A new game: fast forward starts off."""
    global _ff_on
    if _ff_on and "pad" in _dev:
        try:
            _emit(_dev["pad"], BTN_FF, 0)
        except OSError:
            pass
    _ff_on = False
