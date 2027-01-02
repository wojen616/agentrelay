# Stan funkcji

## AgentRelay (01.01.2027)

Sprawdzone na testowych dostawcach i atrapach programów, w KWin bez monitora. **Nie sprawdzono z prawdziwym Claude ani Codexem** po przebudowie (żadnych płatnych wywołań), na zainstalowanej kopii w prawdziwej sesji ani po restarcie komputera.

Po code review dodano `tests/test_review_fixes.py` (numery testów = numery uwag). Po drugim przeglądzie doszedł `tests/test_review_round2.py` (numery = numery uwag z drugiej rundy). Po trzecim doszedł `tests/test_review_round3.py` (numery = numery uwag z trzeciej rundy) i kroki w `tests/e2e_tasks.py` (pasek ról przy dwóch projektach, podgląd przed zleceniem, historia prób). Po czwartym doszedł `tests/test_review_round4.py` i kroki w `tests/e2e_worker.py` (formularz z pustego czatu, minimalny kontekst) oraz `tests/e2e_tasks.py` (pamięć miniatur). Po piątym doszedł `tests/test_review_round5.py` i kroki w `tests/e2e_tasks.py` (zmiana roli w pustym czacie, zgoda klikana w oknie, potwierdzenie przekazania) oraz `tests/e2e_worker.py` (skrót w formularzu szczegółów). Tabela opisuje, co testy naprawdę obejmują; „częściowo” znaczy, że scenariusza nie przeszedł żaden test od początku do końca na tym, czego użyje użytkownik.

| # | Scenariusz | Jak sprawdzono |
|---|---|---|
| 1 | Claude konsultantem, Codex wykonawcą | automatycznie: `test_codex` (delegowanie przez MCP), `e2e_worker`; na atrapach |
| 2 | Codex konsultantem, Claude wykonawcą | automatycznie: `test_review_round2::test_19_…` (wiadomość → odpowiedź atrapy Codexa ze znacznikiem → przypisany Wykonawca Claude → wynik w rozmowie), `test_results::test_codex_consultant_with_claude_worker`; tylko atrapy |
| 3 | Jeden dostawca dla wszystkich ról | automatycznie: `test_roles` |
| 4 | Zmiana modelu bez utraty historii | częściowo: `test_adapters` na testowych dostawcach; prawdziwej zmiany Claude ↔ Codex w jednej rozmowie nie sprawdzono |
| 5 | Wykonawca w tle i dalsza rozmowa | automatycznie: `e2e_tasks` |
| 6 | Wynik sam w rozmowie | automatycznie: `e2e_tasks`, `test_results` |
| 7 | Podgląd wygenerowanego obrazu | automatycznie: `e2e_tasks` |
| 8 | Raport i zmiany w kodzie | automatycznie: `test_results` (pliki i diff), `e2e_tasks` (raport), `e2e_codex`; wygląd diffu obejrzany tylko w testach |
| 9 | Anulowanie bez nowego agenta | automatycznie: `test_tasks`, `test_results`, `e2e_tasks` |
| 10 | Zadanie czekające na decyzję | automatycznie: `test_tasks`, `e2e_tasks` |
| 11 | Nagłe zakończenie procesu | częściowo: `test_tasks`, `test_codex`, `test_review_fixes` (04, 13); przerwanie symulowane w procesie, bez zabijania prawdziwej aplikacji |
| 12 | Zmiana projektu w trakcie zadania | automatycznie: `test_results` (izolacja i adres wyniku) |
| 13 | Stan po restarcie | automatycznie: `test_tasks`, `test_results`; restart symulowany w procesie |
| 14 | Równoległe zadania | automatycznie: `test_tasks` (limit) |
| 15 | Migracja z Claude Overlay | częściowo: `test_review_round2` (07, 08), `test_migration` (także baza schematu 13 i własny folder danych), `test_install` na danych testowych w tymczasowym HOME; kopii prawdziwych danych nie użyto |
| 16 | Brak dostawcy | automatycznie: `test_tasks`, `test_roles`, `test_codex` |
| 17 | 1920×1080 | automatycznie: `e2e_tasks` i grupa `1080p`; zrzuty w `docs/screenshots/` |
| 18 | Skróty i integracja | automatycznie w KWin testowym; w prawdziwej sesji po instalacji nie sprawdzono |
| 19 | Dotychczasowe funkcje | komplet `tests/run_all.sh`; usunięto kontroler i dotyk (zgodnie ze zleceniem) |
| 20 | Brak zużycia tokenów przy monitorowaniu | automatycznie: `test_results::test_watching_tasks_costs_no_model_calls` |

Poniżej stan sprzed przebudowy (Claude Overlay), bez pozycji o kontrolerze.

Środowisko testów: SteamOS, KWin 6.7.3, 28.12.2026. Testy interfejsu biegną w prawdziwym KWin, ale w osobnej sesji bez monitora, a API zastępuje lokalny serwer.

**Nie sprawdzono**, bo nie było klucza, sprzętu lub zgody na zmianę prawdziwej sesji:

- rozmowy przez płatne API Anthropic (brak klucza),
- klawiatury i myszy na innym sprzęcie niż testowy,
- przycisku „Dodaj do Steam”,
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
| 3 | Wysłanie wiadomości | przetestowane na serwerze zastępczym | klawiatura, przycisk |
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

Nie sprawdzono: prawdziwego trybu gry, X11 dla okna Codexa, prośby o zgodę w trakcie pracy z prawdziwym Codexem (tylko atrapa).

Ponadto przetestowano: 1280×800, 1080p, 1440p i 4K, instalację, aktualizację i odinstalowanie.

## Ograniczenia systemu

- **Aktywne okno pełnoekranowe zasłania nakładkę bez fokusu.** `Ctrl+Space` pokazuje ją nad grą, ale kliknięcie w grę chowa ją pod spód. Tak KWin układa warstwy.
- **Tryb gry**: brak skrótów globalnych i nakładki; aplikacja działa jako pełne okno.
- **Poza KDE** (kod jest, bez testów): skróty przez portal, screenshoty przez portal, w Wayland bez ustawiania pozycji i warstwy.
- **Przezroczystość** dotyczy tła nakładki; tekst zostaje w pełni kryjący.
