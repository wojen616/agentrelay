"""Wspólny interfejs dostawcy AI. Dodanie dostawcy to jedna podklasa `Adapter` i wpis w `adapters.py`.

Adapter odpowiada na pytania: czy jest dostępny, co potrafi, jakie ma modele, ile zostało limitu. Rozmowę prowadzi
przez `Provider.stream` (wspólny silnik), a zadanie w tle przez `execute` (wspólny menedżer zadań).
"""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any, Awaitable, Callable

if TYPE_CHECKING:
    from .base import Provider

# Tryby pracy, od najmniejszych uprawnień. Nic ich samo nie podnosi: ani zmiana modelu, ani przekazanie zadania.
MODES = ("chat", "read", "test", "write")


def narrower(a: str, b: str) -> str:
    """Mniejsze z dwóch uprawnień."""
    return min(a, b, key=MODES.index)


@dataclass
class Status:
    installed: bool = False
    ready: bool = False
    version: str = ""
    detail: str = ""  # dla człowieka: dlaczego nie działa albo czym jest konto

    def public(self) -> dict:
        return asdict(self)


@dataclass
class Capabilities:
    """Co dostawca potrafi w tej instalacji. Interfejs chowa lub opisuje to, czego brakuje."""
    chat: bool = True
    streaming: bool = True
    tasks: bool = False  # zadania w tle
    modes: tuple[str, ...] = ("chat",)
    sandbox: bool = False  # polecenia zadań biegną w izolacji systemowej
    approvals: bool = False  # może poprosić o zgodę w trakcie pracy
    resume: bool = False  # wznowienie natywnej sesji
    open_session: bool = False  # otwarcie tej sesji w programie dostawcy
    interject: bool = False  # dodatkowa instrukcja w trakcie pracy
    images: bool = True
    pdf: bool = False
    usage: bool = False  # umie podać zużycie limitów
    effort: bool = False

    def public(self) -> dict:
        return asdict(self)


@dataclass
class Job:
    """Jedno wykonanie zadania. Menedżer daje uprawnienia i kanały, adapter prowadzi pracę i zwraca `Outcome`."""
    task_id: str
    title: str
    prompt: str
    cwd: str
    mode: str  # read | test | write
    model: str  # nazwa u dostawcy, bez przedrostka; pusta: domyślna
    effort: str
    timeout: float
    instructions_text: str = ""  # instrukcje roli
    attachments: list[dict] = field(default_factory=list)
    schema: dict | None = None
    approve: Callable[[str, str], Awaitable[bool]] = None  # (rodzaj, opis) → zgoda
    # kanał dodatkowych instrukcji od użytkownika
    wake: Any = None  # asyncio.Event
    waiting: Callable[[], list[dict]] = lambda: []
    unseen: Callable[[], bool] = lambda: False
    mark: Callable[[set[str], str], None] = lambda ids, status: None
    forcing: Callable[[], bool] = lambda: False
    forced: Callable[[], None] = lambda: None  # FORCE wykonany
    progress: Callable[..., None] = lambda **_: None  # (stage, thinking, ops)
    session: Callable[[str], None] = lambda sid: None
    spawned: Callable[[int], None] = lambda pid: None
    resume_session: str = ""  # wznów tę sesję zamiast zaczynać nową
    protect: str = ""  # repozytorium użytkownika, gdy zadanie pracuje na jego kopii: nie wolno w nim pisać


@dataclass
class Outcome:
    status: str = "done"  # done | error | stopped
    text: str = ""
    thinking: str = ""
    ops: list[dict] = field(default_factory=list)
    usage: dict | None = None
    tokens: dict | None = None
    error: dict | None = None
    finished_turns: int = 0
    final: str | None = None  # ostatnia wiadomość ostatniej tury; None: dostawca ich nie rozdziela
    model: str = ""  # model zgłoszony przez dostawcę, jeśli znany

    def last_text(self) -> str:
        """Tam szukamy raportu: wcześniejsza tura mogła zgłosić sukces, którego ostatnia nie potwierdza."""
        return self.text if self.final is None else self.final


def same_model(requested: str, reported: str) -> bool:
    """Wydanie z datą (`…-20260101`) i przedrostek dostawcy to nadal ten sam wybrany model."""
    def plain(model: str) -> str:
        return re.sub(r"-\d{8}$", "", model.rpartition(":")[2])
    return plain(requested) == plain(reported)


class Adapter(ABC):
    id: str
    name: str
    color: str = "#8b9dff"  # wyróżnienie w interfejsie

    @abstractmethod
    def status(self) -> Status:
        """Z pamięci, bez uruchamiania programów."""

    async def refresh(self) -> None:
        """Ponowne wykrycie instalacji, logowania i modeli."""

    @abstractmethod
    def capabilities(self) -> Capabilities: ...

    @abstractmethod
    def models(self) -> list[dict]:
        """[{id: pełny identyfikator (`dostawca:model`), name, efforts, images, default}]"""

    def owns(self, model: str) -> bool:
        return model.partition(":")[0] == self.id

    def model_name(self, model: str) -> str:
        """Identyfikator aplikacji → nazwa u dostawcy."""
        return model.partition(":")[2] if ":" in model else model

    def resolve(self, model: str, effort: str) -> tuple[str, str]:
        """Model i wysiłek, z którymi zadanie naprawdę ruszy. Puste wartości zastępują domyślne dostawcy, zanim
        użytkownik zobaczy podgląd: późniejsza zmiana ustawienia nie podmieni wykonania."""
        return model, effort

    def provider(self) -> "Provider | None":
        """Obiekt `Provider` dla rozmów, gdy ten adapter dostarcza go sam."""
        return None

    async def execute(self, job: Job) -> Outcome:
        raise NotImplementedError

    def session_command(self, session: str, cwd: str) -> list[str]:
        """Polecenie otwierające sesję w programie dostawcy; puste, gdy tego nie umie."""
        return []

    def limit_left(self) -> float | None:
        """Pozostały procent limitu, jeśli dostawca go podaje."""
        return None

    def limit_resets(self) -> float | None:
        return None

    def limit_exhausted(self) -> bool:
        return False

    def describe(self) -> dict:
        return {"id": self.id, "name": self.name, "color": self.color, "status": self.status().public(),
                "capabilities": self.capabilities().public(), "models": self.models(), "limit_left": self.limit_left()}
