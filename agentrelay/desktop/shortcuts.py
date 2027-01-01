"""Globalne skróty: KGlobalAccel (Plasma, X11 i Wayland), a poza KDE portal GlobalShortcuts."""
from __future__ import annotations

import logging
import secrets
from typing import Any

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QKeySequence

from .. import APP_NAME
from ..config import SHORTCUTS, Config
from ..i18n import tr
from .dbus import Bus

log = logging.getLogger(__name__)
COMPONENT = "agentrelay"
ACCEL = ("org.kde.kglobalaccel", "/kglobalaccel", "org.kde.KGlobalAccel")
PORTAL = ("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop", "org.freedesktop.portal.GlobalShortcuts")
SET_PRESENT, NO_AUTOLOADING = 2, 4


def _keys(seq: QKeySequence) -> list[int]:
    codes = [seq[i].toCombined() for i in range(seq.count())]
    return codes + [0] * (4 - len(codes))


class Shortcuts(QObject):
    triggered = Signal(str)

    def __init__(self, config: Config, bus: Bus | None):
        super().__init__()
        self.config, self.bus = config, bus
        self.state: dict[str, dict] = {}
        self.disabled: set[str] = set()  # skróty modułów, które teraz nie działają
        self.backend = "none"
        self._session: str | None = None
        if bus and bus.has(ACCEL[0]):
            self.backend = "kglobalaccel"
            bus.on_signal(self._accel_pressed, interface="org.kde.kglobalaccel.Component", member="globalShortcutPressed", path=f"/component/{COMPONENT}")
        elif bus and self._portal_version():
            self.backend = "portal"
            bus.on_signal(self._portal_pressed, interface=PORTAL[2], member="Activated")
            bus.on_signal(self._portal_response, interface="org.freedesktop.portal.Request", member="Response")

    # ---- KGlobalAccel --------------------------------------------------------
    def _action_id(self, action: str) -> list[str]:
        return [COMPONENT, action, APP_NAME, SHORTCUTS[action][1]]

    def _accel_pressed(self, component: str, action: str, _time: int) -> None:
        if component == COMPONENT and action in SHORTCUTS:
            self.triggered.emit(action)  # sygnał Qt przenosi nas do wątku głównego

    def owners(self, seq: QKeySequence) -> list[str]:
        """Kto w systemie używa już tego skrótu (bez nas)."""
        if self.backend != "kglobalaccel" or seq.isEmpty():
            return []
        found, = self.bus.call(*ACCEL, "globalShortcutsByKey", "(ai)(i)", (_keys(seq),), (0,))
        return [f"{f[3]}: {f[1]}" for f in found if f[2] != COMPONENT and COMPONENT not in f]

    def apply(self) -> None:
        keys, enabled = self.config["shortcuts.keys"], self.config["shortcuts.global"]
        self.state = {}
        if self.backend == "portal":
            self._portal_bind()
            return
        for action, (_, label, _, can_global) in SHORTCUTS.items():
            if not can_global:
                continue
            seq = QKeySequence(keys[action], QKeySequence.SequenceFormat.PortableText)
            want = enabled[action] and not seq.isEmpty() and action not in self.disabled
            entry = self.state[action] = {"active": False, "conflict": ""}
            if self.backend != "kglobalaccel":
                continue
            try:
                self.bus.call(*ACCEL, "doRegister", "as", self._action_id(action))
                if want and (owners := self.owners(seq)):
                    entry["conflict"] = ", ".join(owners)
                    want = False  # nie zabieramy skrótów innym programom
                wanted = [(_keys(seq),)] if want else []
                got, = self.bus.call(*ACCEL, "setShortcutKeys", "asa(ai)u", self._action_id(action), wanted, SET_PRESENT | NO_AUTOLOADING)
                entry["active"] = want and any(list(k[0])[:1] == _keys(seq)[:1] for k in got)
                if not want:
                    self.bus.call(*ACCEL, "setInactive", "as", self._action_id(action))
            except Exception as exc:
                log.error("Nie zarejestrowano skrótu %s (%s): %s", action, label, exc)

    def check(self, action: str, keys: str) -> dict:
        """Sprawdza proponowany skrót przed zapisaniem."""
        if action not in SHORTCUTS:
            raise ValueError(tr("shortcut.unknown"))
        seq = QKeySequence(keys, QKeySequence.SequenceFormat.PortableText)
        text = seq.toString(QKeySequence.SequenceFormat.PortableText)
        if keys and (seq.isEmpty() or seq.count() != 1 or seq[0].key() == Qt.Key.Key_unknown):
            return {"ok": False, "keys": "", "problem": tr("shortcut.bad_keys")}
        for other, value in self.config["shortcuts.keys"].items():
            if text and other != action and QKeySequence(value) == seq:
                return {"ok": False, "keys": text, "problem": tr("shortcut.taken_here", name=SHORTCUTS[other][1])}
        if SHORTCUTS[action][3] and self.config["shortcuts.global"][action]:
            if not seq.isEmpty() and seq[0].keyboardModifiers() in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ShiftModifier) \
                    and not Qt.Key.Key_F1 <= seq[0].key() <= Qt.Key.Key_F35:
                return {"ok": False, "keys": text, "problem": tr("shortcut.needs_modifier")}
            if owners := self.owners(seq):
                return {"ok": False, "keys": text, "problem": tr("shortcut.taken_by", owners=", ".join(owners))}
        return {"ok": True, "keys": text, "problem": ""}

    def status(self) -> dict:
        return {"backend": self.backend, "actions": self.state}

    # ---- portal --------------------------------------------------------------
    def _portal_version(self) -> int:
        try:
            value, = self.bus.call(PORTAL[0], PORTAL[1], "org.freedesktop.DBus.Properties", "Get", "ss", PORTAL[2], "version")
            return int(value[1])
        except Exception:
            return 0

    def _portal_bind(self) -> None:
        """Portal sam pokazuje użytkownikowi okno zgody i ostatecznie decyduje o klawiszach."""
        try:
            self._token = "co" + secrets.token_hex(6)
            self.bus.call(*PORTAL, "CreateSession", "a{sv}", {"handle_token": ("s", self._token), "session_handle_token": ("s", self._token)})
        except Exception as exc:
            log.error("Portal GlobalShortcuts niedostępny: %s", exc)

    def _portal_response(self, code: int, results: dict) -> None:
        if code == 0 and "session_handle" in results:
            self._session = results["session_handle"][1]
            keys, enabled = self.config["shortcuts.keys"], self.config["shortcuts.global"]
            wanted = [(a, {"description": ("s", SHORTCUTS[a][1]), "preferred_trigger": ("s", self._portal_trigger(keys[a]))})
                      for a in SHORTCUTS if SHORTCUTS[a][3] and enabled[a] and keys[a] and a not in self.disabled]
            self.bus.call(*PORTAL, "BindShortcuts", "oa(sa{sv})sa{sv}", self._session, wanted, "", {"handle_token": ("s", self._token + "b")})
        elif code == 0 and "shortcuts" in results:
            for action, _ in results["shortcuts"][1]:
                self.state[action] = {"active": True, "conflict": ""}

    @staticmethod
    def _portal_trigger(keys: str) -> str:
        *mods, key = keys.split("+")
        names = {"Ctrl": "CTRL", "Shift": "SHIFT", "Alt": "ALT", "Meta": "LOGO"}
        return "+".join([names.get(m, m) for m in mods] + [{"Space": "space"}.get(key, key.lower())])

    def _portal_pressed(self, session: str, action: str, *_: Any) -> None:
        if session == self._session and action in SHORTCUTS:
            self.triggered.emit(action)

    def close(self) -> None:
        if self.backend == "kglobalaccel":
            for action in self.state:
                try:
                    self.bus.call(*ACCEL, "setInactive", "as", self._action_id(action), timeout=1)
                except Exception:
                    return


def forget(component: str = COMPONENT) -> None:
    """Usuwa wpisy aplikacji z KGlobalAccel; używane przy odinstalowaniu i po migracji z dawnej nazwy."""
    bus = Bus()
    if bus.has(ACCEL[0]):
        for action in SHORTCUTS:
            bus.call(*ACCEL, "unregister", "ss", component, action)
