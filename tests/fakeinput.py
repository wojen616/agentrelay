"""Minimalny klient Wayland: wstrzykuje klawisze, mysz i dotyk przez org_kde_kwin_fake_input.

Zdarzenia przechodzą przez KWin tak samo jak z fizycznych urządzeń, więc testują także
skróty globalne, fokus i stos okien. Działa tylko w sesji testowej (tests/nested.sh).
"""
import os
import socket
import struct
import time

KEYS = {"ctrl": 29, "shift": 42, "alt": 56, "space": 57, "enter": 28, "esc": 1, "up": 103, "down": 108, "left": 105, "right": 106, "tab": 15, "backspace": 14,
        **{c: k for row, start in (("qwertyuiop", 16), ("asdfghjkl", 30), ("zxcvbnm", 44), ("1234567890", 2)) for c, k in zip(row, range(start, 99))}}


class FakeInput:
    def __init__(self):
        self.s = socket.socket(socket.AF_UNIX)
        self.s.connect(os.path.join(os.environ["XDG_RUNTIME_DIR"], os.environ["WAYLAND_DISPLAY"]))
        self._send(1, 1, struct.pack("I", 2))  # get_registry
        self._send(1, 0, struct.pack("I", 3))  # sync
        buf, found, done = b"", None, False
        while not done:
            buf += self.s.recv(65536)
            while len(buf) >= 8:
                obj, word = struct.unpack("II", buf[:8])
                size = word >> 16
                if len(buf) < size:
                    break
                body, buf = buf[8:size], buf[size:]
                if obj == 2 and word & 0xFFFF == 0:
                    name, n = struct.unpack("II", body[:8])
                    if body[8:8 + n - 1] == b"org_kde_kwin_fake_input":
                        found = name, struct.unpack("I", body[-4:])[0]
                done |= obj == 3
        assert found, "KWin nie udostępnia fake_input"
        name, version = found
        self._send(2, 0, struct.pack("I", name) + self._str("org_kde_kwin_fake_input") + struct.pack("II", min(version, 4), 4))
        self._send(4, 0, self._str("test") + self._str("test"))
        time.sleep(.2)

    @staticmethod
    def _str(s):
        raw = s.encode() + b"\0"
        return struct.pack("I", len(raw)) + raw + b"\0" * (-len(raw) % 4)

    def _send(self, obj, opcode, body=b""):
        self.s.sendall(struct.pack("II", obj, (len(body) + 8) << 16 | opcode) + body)

    def key(self, combo):
        codes = [KEYS[k] for k in combo.split("+")]
        for c in codes:
            self._send(4, 10, struct.pack("II", c, 1))
            time.sleep(.015)
        for c in reversed(codes):
            self._send(4, 10, struct.pack("II", c, 0))
        time.sleep(.03)

    def type(self, text):
        for c in text:
            self.key("space" if c == " " else c)

    def move(self, x, y):
        self._send(4, 9, struct.pack("ii", int(x * 256), int(y * 256)))
        time.sleep(.02)

    def button(self, down, code=0x110):
        self._send(4, 2, struct.pack("II", code, int(down)))
        time.sleep(.03)

    def click(self, x, y, code=0x110):
        self.move(x, y)
        self.button(True, code)
        self.button(False, code)

    def drag(self, x1, y1, x2, y2, steps=14):
        self.move(x1, y1)
        self.button(True)
        for i in range(1, steps + 1):
            self.move(x1 + (x2 - x1) * i / steps, y1 + (y2 - y1) * i / steps)
        time.sleep(.08)
        self.button(False)

    def tap(self, x, y):
        self._send(4, 4, struct.pack("Iii", 0, int(x * 256), int(y * 256)))
        self._send(4, 8)
        time.sleep(.05)
        self._send(4, 6, struct.pack("I", 0))
        self._send(4, 8)
        time.sleep(.03)
