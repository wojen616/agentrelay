"""Kontroler przez evdev, bez dodatkowych bibliotek.

Steam Input wystawia grze wirtualny pad (Xbox 360), a zwykłe pady mają własne urządzenie.
Zdarzenia przekazujemy tylko wtedy, gdy aktywne jest okno aplikacji.
"""
from __future__ import annotations

import errno
import fcntl
import logging
import os
import struct
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, QSocketNotifier, QTimer, Signal

log = logging.getLogger(__name__)
EVENT = struct.Struct("llHHi")
EV_KEY, EV_ABS = 1, 3
BUTTONS = {0x130: "south", 0x131: "east", 0x133: "west", 0x134: "north", 0x136: "l1", 0x137: "r1", 0x138: "l2", 0x139: "r2",
           0x13a: "select", 0x13b: "start", 0x13d: "l3", 0x13e: "r3",
           0x220: "up", 0x221: "down", 0x222: "left", 0x223: "right"}
# Xbox/Steam Input: 0x133 to X (lewy), 0x134 to Y (górny). Sony i Nintendo zgłaszają je odwrotnie.
SWAPPED = ("sony", "dualsense", "dualshock", "wireless controller", "nintendo", "pro controller")
DIRECTIONS = ("up", "down", "left", "right")
AXES = {0: "lx", 1: "ly", 2: "lt", 3: "rx", 4: "ry", 5: "rt", 16: "hx", 17: "hy"}


def _ioc(number: int, size: int) -> int:
    return 2 << 30 | size << 16 | ord("E") << 8 | number


class Pad:
    """Stan jednego urządzenia. `feed` zamienia surowe bajty na zdarzenia logiczne."""

    def __init__(self, ranges: dict[int, tuple[int, int]] | None = None, swap: bool = False):
        self.ranges = ranges or {}
        self.buttons = {**BUTTONS, 0x133: "north", 0x134: "west"} if swap else BUTTONS
        self.axes = dict.fromkeys(AXES.values(), 0.0)
        self.held: set[str] = set()
        self._rest = b""

    def feed(self, data: bytes) -> list[tuple[str, bool]]:
        data = self._rest + data
        usable = len(data) - len(data) % EVENT.size
        self._rest = data[usable:]
        out: list[tuple[str, bool]] = []
        for _, _, kind, code, value in EVENT.iter_unpack(data[:usable]):
            if kind == EV_KEY and code in self.buttons and value in (0, 1):
                self._set(self.buttons[code], bool(value), out)
            elif kind == EV_ABS and code in AXES:
                name = AXES[code]
                low, high = self.ranges.get(code, (-1, 1) if name in ("hx", "hy") else (0, 255) if name in ("lt", "rt") else (-32768, 32767))
                span = (value - low) / ((high - low) or 1)
                self.axes[name] = span if name in ("lt", "rt") else span * 2 - 1
                if name == "hx":
                    self._set("left", value < 0, out)
                    self._set("right", value > 0, out)
                elif name == "hy":
                    self._set("up", value < 0, out)
                    self._set("down", value > 0, out)
                elif name in ("lt", "rt"):  # spust analogowy jako przycisk, z histerezą
                    button = "l2" if name == "lt" else "r2"
                    self._set(button, self.axes[name] > (0.35 if button in self.held else 0.6), out)
        return out

    def _set(self, name: str, down: bool, out: list) -> None:
        if down != (name in self.held):
            (self.held.add if down else self.held.discard)(name)
            out.append((name, down))


class Gamepads(QObject):
    button = Signal(str)          # nazwa przycisku (naciśnięcie, z powtarzaniem kierunków)
    scroll = Signal(float)        # prawa gałka, -1..1 na takt
    changed = Signal()

    def __init__(self, setting: Callable[[str], object], active: Callable[[], bool]):
        super().__init__()
        self.setting, self.active = setting, active
        self.pads: dict[str, tuple[int, Pad, QSocketNotifier, str]] = {}
        self._seen: dict[str, float] = {}
        self._repeat: tuple[str, int] | None = None
        self._scan = QTimer(self, interval=3000, timeout=self.rescan)
        self._tick = QTimer(self, interval=16, timeout=self._step)

    def start(self) -> None:
        if self.setting("gamepad.enabled"):
            self.rescan()
            self._scan.start()
        else:
            self.stop()

    def stop(self) -> None:
        self._scan.stop()
        self._tick.stop()
        for path in list(self.pads):
            self._drop(path)

    def rescan(self) -> None:
        for entry in Path("/dev/input").glob("event*"):
            path = str(entry)
            try:
                stamp = entry.stat().st_ctime
            except OSError:
                continue
            if path in self.pads or self._seen.get(path) == stamp:
                continue  # sprawdzone wcześniej: to nie pad
            self._seen[path] = stamp
            try:
                self.attach(path)
            except OSError as exc:
                if exc.errno in (errno.EACCES, errno.EPERM):
                    continue
                log.debug("Pominięto %s: %s", path, exc)

    def attach(self, path: str) -> bool:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            keys = bytearray(96)
            fcntl.ioctl(fd, _ioc(0x20 + EV_KEY, len(keys)), keys)
            if not keys[0x130 // 8] >> (0x130 % 8) & 1:  # brak BTN_SOUTH: mysz, klawiatura itp.
                os.close(fd)
                return False
            name = bytearray(128)
            fcntl.ioctl(fd, _ioc(0x06, len(name)), name)
            ranges = {}
            for code in AXES:
                info = bytearray(24)
                try:
                    fcntl.ioctl(fd, _ioc(0x40 + code, 24), info)
                except OSError:
                    continue
                _, low, high, *_ = struct.unpack("6i", info)
                if high > low:
                    ranges[code] = (low, high)
        except OSError:
            os.close(fd)
            raise
        label = name.split(b"\0")[0].decode("utf-8", "replace")
        self.adopt(path, fd, Pad(ranges, any(s in label.lower() for s in SWAPPED)), label)
        return True

    def adopt(self, path: str, fd: int, pad: Pad, name: str) -> None:
        notifier = QSocketNotifier(fd, QSocketNotifier.Type.Read, self)
        notifier.activated.connect(lambda *_: self._read(path))
        self.pads[path] = (fd, pad, notifier, name)
        log.info("Podłączono kontroler: %s", name)
        self.changed.emit()

    def _drop(self, path: str) -> None:
        fd, _, notifier, name = self.pads.pop(path)
        notifier.setEnabled(False)
        os.close(fd)
        self._seen.pop(path, None)
        log.info("Odłączono kontroler: %s", name)
        self.changed.emit()

    def _read(self, path: str) -> None:
        if path not in self.pads:
            return
        fd, pad, _, _ = self.pads[path]
        try:
            data = os.read(fd, EVENT.size * 64)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            self._drop(path)
            return
        for name, down in pad.feed(data):
            if down and self.active():
                self.button.emit(name)
                if name in DIRECTIONS:
                    self._repeat = (name, 0)
            elif not down and self._repeat and self._repeat[0] == name:
                self._repeat = None
        if not self._tick.isActive() and self.active():
            self._tick.start()

    def _stick(self) -> str | None:
        dead = float(self.setting("gamepad.deadzone"))
        for _, pad, _, _ in self.pads.values():
            x, y = pad.axes["lx"], pad.axes["ly"]
            if max(abs(x), abs(y)) > dead + 0.15:
                return ("right" if x > 0 else "left") if abs(x) > abs(y) else ("down" if y > 0 else "up")
        return None

    def _step(self) -> None:
        """Powtarzanie kierunków i przewijanie; śpi, gdy nic się nie dzieje."""
        if not self.active():
            self._repeat = None
            self._tick.stop()
            return
        dead = float(self.setting("gamepad.deadzone")) / 2
        ry = max((p.axes["ry"] for _, p, _, _ in self.pads.values()), key=abs, default=0.0)
        if abs(ry) > dead:
            self.scroll.emit((abs(ry) - dead) / (1 - dead) * (1 if ry > 0 else -1))
        held = {d for _, p, _, _ in self.pads.values() for d in p.held if d in DIRECTIONS}
        direction = next(iter(held), None) or self._stick()
        if direction is None:
            self._repeat = None
            if abs(ry) <= dead:
                self._tick.stop()
            return
        if not self._repeat or self._repeat[0] != direction:
            self._repeat = (direction, 0)
            if direction not in held:
                self.button.emit(direction)
            return
        elapsed = self._repeat[1] + self._tick.interval()
        if elapsed >= 380:
            elapsed = 380 - int(self.setting("gamepad.repeat_ms"))
            self.button.emit(direction)
        self._repeat = (direction, elapsed)

    def names(self) -> list[str]:
        return [p[3] for p in self.pads.values()]
