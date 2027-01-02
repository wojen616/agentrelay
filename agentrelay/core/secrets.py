"""Klucz API w systemowym magazynie (Secret Service: KWallet / GNOME Keyring).

Jeżeli magazyn jest niedostępny, klucz żyje wyłącznie w pamięci procesu —
nigdy nie zapisujemy go do pliku.
"""
from __future__ import annotations

import logging
import threading
import time

import secretstorage
from jeepney import DBusAddress, new_method_call

from .. import APP_ID, legacy
from ..i18n import tr

log = logging.getLogger(__name__)
_ATTRS = {"application": APP_ID, "type": "api-key"}
_OLD_ATTRS = {"application": legacy.APP_ID, "type": "api-key"}  # klucz zapisany przez Claude Overlay


class VaultError(RuntimeError):
    pass


class Vault:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._memory: dict[str, str] = {}
        self._loaded: set[str] = set()
        self.persistent = True

    def _collection(self, bus):
        collection = secretstorage.get_default_collection(bus)
        if collection.is_locked() and collection.unlock():
            raise VaultError(tr("vault.locked"))
        return collection

    def _run(self, work):
        bus = secretstorage.dbus_init()
        try:
            if not secretstorage.check_service_availability(bus):
                self._wake_kwallet(bus)
            return work(bus)
        finally:
            bus.close()

    @staticmethod
    def _wake_kwallet(bus) -> None:
        """Plasma uruchamia magazyn przy logowaniu; gdy jeszcze nie działa, budzimy go sami."""
        dbus = DBusAddress("/org/freedesktop/DBus", "org.freedesktop.DBus", "org.freedesktop.DBus")
        bus.send_and_get_reply(new_method_call(dbus, "StartServiceByName", "su", ("org.kde.secretservicecompat", 0)), timeout=10)
        for _ in range(30):
            if secretstorage.check_service_availability(bus):
                return
            time.sleep(0.1)

    def _items(self, bus, provider: str, old: bool = True) -> list:
        # Szukamy we wszystkich kolekcjach: sam odczyt nie zakłada magazynu i nie pyta o hasło,
        # dopóki naprawdę nie ma w nim naszego klucza. Klucz dawnej aplikacji liczy się, gdy nie ma nowego.
        items = list(secretstorage.search_items(bus, {**_ATTRS, "provider": provider}))
        if old:
            items += secretstorage.search_items(bus, {**_OLD_ATTRS, "provider": provider})
        for item in items:
            if item.is_locked() and item.unlock():
                raise VaultError(tr("vault.locked"))
        return items

    def peek(self, provider: str) -> str | None:
        """Klucz już wczytany do pamięci; nigdy nie czeka na okno odblokowania."""
        return self._memory.get(provider)

    def get(self, provider: str) -> str | None:
        with self._lock:
            if provider not in self._loaded:
                try:
                    value = self._run(lambda bus: next((i.get_secret().decode() for i in self._items(bus, provider)), None))
                    if value:
                        self._memory[provider] = value
                    self.persistent = True
                    self._loaded.add(provider)
                except Exception as exc:  # brak usługi, odmowa odblokowania, błąd D-Bus
                    log.warning("Magazyn poświadczeń niedostępny: %s", type(exc).__name__)
                    self.persistent = False
            return self._memory.get(provider)

    def set(self, provider: str, value: str) -> bool:
        """Zwraca True, gdy klucz zapisano trwale; False, gdy tylko na czas sesji."""
        with self._lock:
            self._memory[provider] = value
            self._loaded.add(provider)
            try:
                self._run(lambda bus: self._collection(bus).create_item(f"AgentRelay ({provider})", {**_ATTRS, "provider": provider}, value.encode(), replace=True))
                self.persistent = True
            except Exception as exc:
                log.warning("Nie zapisano klucza w magazynie: %s", type(exc).__name__)
                self.persistent = False
            return self.persistent

    def delete(self, provider: str) -> None:
        with self._lock:
            self._memory.pop(provider, None)
            self._loaded.add(provider)

            def drop(bus):
                for item in self._items(bus, provider):
                    item.delete()
            try:
                self._run(drop)
            except Exception as exc:
                self.persistent = False
                raise VaultError(tr("vault.delete_unconfirmed")) from exc


def hint(key: str) -> str:
    return f"{key[:7]}…{key[-4:]}" if len(key) > 20 else "…"
