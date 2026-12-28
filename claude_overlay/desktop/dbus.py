"""Cienka warstwa D-Bus: wywołania z limitem czasu oraz wątek odbierający sygnały i metody."""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable

from jeepney import DBusAddress, HeaderFields, MatchRule, MessageType, new_error, new_method_call, new_method_return
from jeepney.bus_messages import message_bus
from jeepney.io.blocking import open_dbus_connection

log = logging.getLogger(__name__)
SERVICE = "org.claudeoverlay.App"
PATH = "/org/claudeoverlay/App"


class DBusError(RuntimeError):
    pass


def _body(reply) -> tuple:
    if reply.header.message_type is MessageType.error:
        raise DBusError(str(reply.body[0]) if reply.body else reply.header.fields.get(HeaderFields.error_name, "D-Bus error"))
    return reply.body


class Bus:
    def __init__(self) -> None:
        self._out = open_dbus_connection("SESSION")
        self._lock = threading.Lock()
        self._in = open_dbus_connection("SESSION")
        self._signals: list[tuple[MatchRule, Callable[..., None]]] = []
        self._methods: dict[str, Callable[..., Any]] = {}
        self._closed = False

    @property
    def unique_name(self) -> str:
        return self._in.unique_name

    def call(self, service: str, path: str, interface: str, method: str, signature: str = "", *args: Any, timeout: float = 5) -> tuple:
        msg = new_method_call(DBusAddress(path, service, interface), method, signature or None, args)
        with self._lock:
            return _body(self._out.send_and_get_reply(msg, timeout=timeout))

    def has(self, name: str) -> bool:
        with self._lock:
            return bool(_body(self._out.send_and_get_reply(message_bus.NameHasOwner(name), timeout=5))[0])

    def own(self, name: str) -> bool:
        """Próbuje przejąć nazwę usługi; False oznacza, że działa już inna instancja."""
        reply = _body(self._in.send_and_get_reply(message_bus.RequestName(name, 4), timeout=5))  # 4 = DO_NOT_QUEUE
        return reply[0] in (1, 4)

    def on_signal(self, callback: Callable[..., None], **rule: str) -> None:
        match = MatchRule(type="signal", **rule)
        self._signals.append((match, callback))
        with self._lock:  # subskrypcja na połączeniu odbiorczym, niezależnie od wątku
            self._in.send(message_bus.AddMatch(match))

    def expose(self, name: str, fn: Callable[..., Any]) -> None:
        self._methods[name] = fn

    def start(self) -> None:
        threading.Thread(target=self._loop, name="dbus", daemon=True).start()

    def _loop(self) -> None:
        while not self._closed:
            try:
                msg = self._in.receive()
            except Exception as exc:
                if not self._closed:
                    log.error("Utracono połączenie D-Bus: %s", type(exc).__name__)
                return
            try:
                self._handle(msg)
            except Exception:
                log.exception("Błąd obsługi komunikatu D-Bus")

    def _handle(self, msg) -> None:
        kind = msg.header.message_type
        if kind is MessageType.signal:
            for rule, callback in list(self._signals):
                if rule.matches(msg):
                    callback(*msg.body)
        elif kind is MessageType.method_call:
            fn = self._methods.get(msg.header.fields.get(HeaderFields.member, ""))
            if not fn or msg.header.fields.get(HeaderFields.path) != PATH:
                self._in.send(new_error(msg, "org.freedesktop.DBus.Error.UnknownMethod"))
                return
            result = fn(*msg.body)
            self._in.send(new_method_return(msg, "s", (result,)) if isinstance(result, str) else new_method_return(msg))

    def close(self) -> None:
        self._closed = True
        for con in (self._in, self._out):
            try:
                con.close()
            except Exception:
                pass
