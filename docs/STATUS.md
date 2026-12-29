# Stan funkcji

Środowisko testów: SteamOS, KWin 6.7.3, 28.12.2026. Testy interfejsu biegną w prawdziwym KWin, ale w osobnej sesji bez monitora, a API zastępuje lokalny serwer.

**Nie sprawdzono**, bo nie było klucza, sprzętu lub zgody na zmianę prawdziwej sesji:

- rozmowy przez płatne API Anthropic (brak klucza),
- fizycznego Steam Decka, kontrolera i ekranu dotykowego,
- klawiatury ekranowej Steam i przycisku „Dodaj do Steam”,
- ponownego uruchomienia komputera,
- ikony w zasobniku systemowym,
- trybu gry w prawdziwym gamescope.

## Lista kontrolna ze specyfikacji

| # | Funkcja | Stan | Jak sprawdzono |
|---|---|---|---|
| 1 | Uruchomienie | przetestowane | zainstalowana kopia, osobny proces |
| 2 | Konfiguracja API | przetestowane na serwerze zastępczym | zły i dobry klucz w ustawieniach; zapis, odczyt i usunięcie w prawdziwym KWallet |
| 2a | Rozmowa w ramach planu | przetestowane na żywo | konto Pro, Claude Code 2.1.358: tekst, obraz, PDF, pamięć rozmowy, limity; zatrzymanie i błędy na atrapie programu |
| 2b | Dostęp do plików i poleceń | przetestowane | zgoda, odmowa, zgoda na rozmowę, zatrzymanie i pełny dostęp na atrapie; zapis i odczyt pliku na żywo |
| 3 | Wysłanie wiadomości | przetestowane na serwerze zastępczym | klawiatura, przycisk, kontroler |
| 4 | Streaming | przetestowane na serwerze zastępczym | także 1500 akapitów i przełączanie rozmów w trakcie |
| 5 | Przerwanie generowania | przetestowane na serwerze zastępczym | częściowy tekst zostaje, połączenie zamknięte |
| 6 | Zapis historii | przetestowane | także zabicie procesu w trakcie odpowiedzi |
| 7 | Przywracanie historii | przetestowane | restart, eksport i import, kopia zapasowa |
| 8 | Wiele obrazów ze schowka | przetestowane | z obcej aplikacji |
| 9 | Tekst i obrazy razem | przetestowane | 5 obrazów, 2 pliki i tekst w jednej wiadomości |
| 10 | Drag & drop | przetestowane | 5 plików z obcej aplikacji |
| 11 | Screenshot ekranu | przetestowane | także dwa monitory |
| 11a | Zrzut na prośbę, ikona oka, Ctrl+Alt+Space | przetestowane | prośba zdaniem także na żywo |
| 12 | Screenshot fragmentu | przetestowane | także na drugim monitorze i kilka naraz |
| 13 | Globalny skrót | przetestowane | Wayland i X11 (XWayland), zmiana skrótu, konflikty |
| 14 | Always on top | przetestowane, ograniczone przez system | patrz niżej |
| 15 | Pełne okno / nakładka / mini | przetestowane | |
| 16 | Kontroler | częściowo | zdarzenia evdev przez symulowane urządzenie; bez fizycznego pada |
| 17 | Po restarcie systemu | częściowo | nowa sesja KWin z wpisem autostartu; bez restartu komputera |

## Moduł Codex (2026-12-29, Codex CLI 0.180.0, Claude Code 2.1.358)

„Na żywo” to krótkie zapytania do prawdziwych programów z osobnymi katalogami danych; „atrapa” to `fake_codex.py` i `fake_claude.py`, także w prawdziwym KWin.

| # | Scenariusz | Stan |
|---|---|---|
| 1 | Wykrycie zainstalowanego Codexa | na żywo |
| 2 | Aplikacja bez Codexa | atrapa (brak programu) |
| 3 | Brak uwierzytelnienia | atrapa |
| 4 | Rozmowa i jej wznowienie | na żywo |
| 5 | Streaming | na żywo (zatrzymanie) i atrapa (okno) |
| 6 | Załączniki | obraz na żywo; plik tekstowy, schowek, screenshot i przeciąganie na atrapie |
| 7 | Odczyt limitów | na żywo |
| 8 | Przypinanie i odpinanie | atrapa w KWin |
| 9 | Przenoszenie między monitorami | atrapa w KWin, dwa wirtualne ekrany |
| 10 | Prompt w Prompt Workshop | na żywo i atrapa (okno) |
| 11 | Przekazanie prompta do Claude | atrapa |
| 12 | Delegowanie przez Claude | na żywo (konsultacja) i atrapa |
| 13 | Równoległa praca Claude i Codexa | atrapa |
| 14 | Rozmowa w trakcie zadania | atrapa |
| 15 | Przekazanie wyniku do Claude | na żywo i atrapa |
| 16 | Izolacja zmian | na żywo |
| 17 | Wykrywanie konfliktów | atrapa i prawdziwy Git |
| 18 | Anulowanie zadania | atrapa |
| 19 | Wyczerpany limit | atrapa |
| 20 | Awaria procesu | atrapa |
| 21 | Wyłączenie modułu | atrapa |
| 22 | Dotychczasowe funkcje | komplet testów `tests/run_all.sh` |

Wspólny interfejs projektów (2026-12-29): wznowienie, rozgałęzienie (`thread/fork`) i wtrącenie (`turn/steer`) sprawdzone na żywo; migracja sprawdzona na kopii prawdziwej bazy; projekty, menu, wątki, wyszukiwanie i pamięć stanu w oknie Codexa na atrapie w KWin. Import sesji i czekanie na limit w rozmowie sprawdzone tylko na atrapie.

Nie sprawdzono: prawdziwego trybu gry, fizycznego pada i dotyku w oknie Codexa, klawiatury ekranowej, X11 dla okna Codexa, prośby o zgodę w trakcie pracy z prawdziwym Codexem (tylko atrapa).

Ponadto przetestowano: 1280×800, 1080p, 1440p i 4K, dotyk symulowany, instalację, aktualizację i odinstalowanie.

## Ograniczenia systemu

- **Aktywne okno pełnoekranowe zasłania nakładkę bez fokusu.** `Ctrl+Space` pokazuje ją nad grą, ale kliknięcie w grę chowa ją pod spód. Tak KWin układa warstwy.
- **Tryb gry**: brak skrótów globalnych i nakładki; aplikacja działa jako pełne okno.
- **Poza KDE** (kod jest, bez testów): skróty przez portal, screenshoty przez portal, w Wayland bez ustawiania pozycji i warstwy.
- **Przezroczystość** dotyczy tła nakładki; tekst zostaje w pełni kryjący.
- **Klawiatura ekranowa** wymaga uruchomionego Steam.
