# AgentRelay — dokument postępu przebudowy

Branch: `refactor/agentrelay`. Bez push, merge i wydania.

## Stan etapów
- [x] 1. Audyt, branch, testy bazowe, pomiary „przed”
- [x] 2. Rebranding, ścieżki, instalacja, migracja (testy: komplet 32 grup + test_migration, test_install)
- [x] 3. Adaptery dostawców i wykrywanie możliwości (testy: 337 jednostkowych)
- [x] 4. Role, profile, uprawnienia, wspólny kontekst (interfejs w etapie 7; testy: test_roles)
- [x] 5. Task Manager niezależny od dostawcy (testy: komplet 32 grup, 356 jednostkowych, test_tasks)
- [x] 6. Zdarzenia, wyniki, artefakty, konsultant (testy: komplet 32 grup, 361 jednostkowych, test_results)
- [x] 7. UI, Task Center, ustawienia, powiadomienia, usunięcie obsługi pada (testy: komplet grup, e2e_tasks)
- [x] 8. Projekty i współpraca agentów
- [x] 9. Testy, pomiary, dokumentacja (osobna optymalizacja nie była potrzebna, patrz pomiary)

## Audyt (stan wyjściowy, commit 92ba093)
- Python 3.13 + PySide6/QtWebEngine, frontend z modułów ES bez budowania, SQLite (13 migracji).
- `services/engine.py`: silnik rozmów (drzewo wariantów, wątki, kolejka, wtrącenia/FORCE, czekanie na limit). Historia należy do aplikacji, nie do sesji CLI.
- Claude: `providers/claude_code.py` (`claude -p`, stream-json, bez zapisu sesji) i `providers/anthropic_provider.py` (API).
- Codex: `codex/` (App Server, własny silnik rozmów, kolejka zadań w worktree, review, pamięć wątku, przekazywanie promptów).
- Zadania w tle istnieją tylko dla Codexa; zadania Claude to wątki rozmowy. Brak wyboru wykonawcy, ról, artefaktów i dziennika zdarzeń.
- Sztywne zależności: `claude.*` jako model domyślny, `codex_tasks`, review tylko przez Codexa, narzędzia delegowania tylko dla Claude (plan).
- Zgodność z `CLAUDE.md`: repozytorium każe po zmianie robić push i instalację. Zlecenie przebudowy tego zabrania i ma pierwszeństwo.

## Testy bazowe
`tests/run_all.sh`: 32 grupy OK, w tym 310 testów jednostkowych.

## Pomiary „przed” (`tools/measure.py`, KWin bez monitora, 1920×1080)
| Miara | Wartość |
|---|---|
| start do gotowego okna | 2,02 s |
| pamięć PSS na starcie | 414 MB (5 procesów) |
| CPU w bezczynności (z pętlą testową) | 1,3 % |
| otwarcie rozmowy z 600 wiadomościami | 0,68 s |
| pamięć z długą rozmową | 696 MB |

## Decyzje
### Etap 2
- Pakiet, polecenie, katalogi XDG, D-Bus (`org.agentrelay.App`), skróty, skrypt KWin, pliki desktop: `agentrelay`. Dawne nazwy są tylko w `agentrelay/legacy.py`.
- Migracja (`agentrelay/migration.py`): kopia do katalogu przejściowego, weryfikacja (quick_check, liczby wierszy, sumy plików), zmiana nazwy; znacznik `migration.json`; archiwum bazy i ustawień w `~/.config/agentrelay/backups/`. Stare dane tylko czytane.
- Klucz API nie jest kopiowany: magazyn haseł czytany także pod dawnym atrybutem.
- Drzewa robocze Git niezastosowanych zadań zostają w `~/.local/state/claude-overlay/` (repozytoria użytkownika trzymają ich pełne ścieżki). Nie wolno usuwać tego katalogu, dopóki są tam zmiany.
- Katalog projektu (`claude_ui`) nie został przeniesiony: trwa w nim praca i działa z niego bieżąca sesja.

### Etap 3
- `providers/adapter.py` (`Adapter`, `Capabilities`, `Job`, `Outcome`), `providers/adapters.py` (lista), `providers/claude_adapter.py`, `codex/adapter.py`.
- Codex może prowadzić rozmowę w głównym oknie (`codex:model`): sesja na odpowiedź, historia w treści, więc zmiana dostawcy nie gubi rozmowy.
- Tryby chat/read/test/write: Claude dostaje tylko narzędzia trybu (`--tools`), Codex sandbox. Claude nie ma sandboxa poleceń, więc `Capabilities.sandbox = False` i każde polecenie zadania wymaga zgody.

### Etap 4
- `core/roles.py`: 8 ról wbudowanych i własne; `provider` pusty = automatycznie; profile; nadpisania projektu (`projects.roles`, migracja 14).
- Konsultant: domyślny model nowych rozmów i instrukcje roli. Uprawnienia rozmowy (`params.access`) są niezależne od modelu.
- `core/context.py`: historia ponad budżet (`context.budget`, 60 tys. tokenów) dostaje deterministyczny skrót najstarszych tur; granica przesuwa się skokami co 8.

### Etap 5
- `tasks/manager.py` i `tasks/store.py` (tabela `tasks`): jedna kolejka dla wszystkich dostawców; dostawcę wybiera rola albo zlecający.
- Nowe stany: `paused` (tylko zadanie czekające w kolejce), `starting`, `input` (pytanie do użytkownika), `interrupted`, `disconnected`. Wynik ma ocenę `outcome` (success/partial/failed/unknown) niezależną od zakończenia procesu.
- Po restarcie osierocony proces zadania jest kończony tylko przy zgodnym numerze i czasie startu.
- Fallback (`tasks.fallback`) domyślnie wyłączony, najwyżej raz na zadanie; łańcuch przekazań ograniczony do 4.
- Testy: `tests/conftest.py` izoluje XDG dla każdego testu. Wcześniej `test_tasks.py` zapisał dane testowe w prawdziwych `~/.config|.local/share|.cache/agentrelay`; usunięte po sprawdzeniu, że były tam tylko dane z testów.

### Etap 6
- `core/events.py`: tabela `events` (migracja 16); powtórki odrzuca `key`, stan i tak pochodzi z tabeli `tasks`.
- `tasks/artifacts.py`: tylko pliki istniejące, zmienione w trakcie zadania i leżące w jego katalogu; kopiowane do `<dane>/artifacts/<zadanie>/` (do 50 MB), diff jako `zmiany.patch`. Kopie zapasowe i eksport ich nie obejmują.
- Wynik trafia do rozmowy zlecającej; `delivered` dopiero po zapisie wiadomości, zaległe dochodzą po uruchomieniu.
- Konsultant: Claude (plan) ma narzędzia `agentrelay/task_*` (stare `codex_*` jako aliasy). Codex i klucz API dostają migawkę stanu w bieżącej wiadomości i proponują działania znacznikiem `<relay .../>` (przycisk; wykonuje kliknięcie użytkownika).
- Poprawiony wyścig: przegląd zmian tuż po zakończeniu zadania zgłaszał „brak zmian”.


### Etap 7
- Task Center (obok rozmowy od 1500 px szerokości, węziej jako panel nad nią), karty wyników, pasek ról, 13 działów ustawień, powiadomienia z wyciszaniem typów.
- Usunięte: obsługa pada, klawiatura ekranowa, gęstość „dotyk”. Zachowanie w trybie gry (pełne okno) zostało.
- Układy: compact = nakładka i mini, standard = pełne okno, expanded = pełne okno z zadokowanym Task Center.

### Etap 8
- Druga opinia i porównanie: przycisk w Task Center i w menu odpowiedzi. Przekazanie, przegląd i poprawki z weryfikacją: na karcie zadania.
- Role projektu w „Modele i role” (wybór „Dotyczy”); konsultant projektu jest stosowany do nowych odpowiedzi rozmów bez wybranego modelu.

### Etap 9 — pomiary „po” (`tools/measure.py`, dwa przebiegi)
| Miara | Przed | Po |
|---|---|---|
| start do gotowego okna | 2,02 s | 1,68–1,72 s |
| pamięć PSS na starcie | 414 MB | 416–418 MB |
| CPU w bezczynności (z pętlą testową) | 1,3 % | 1,6–1,8 % |
| otwarcie rozmowy z 600 wiadomościami | 0,68 s | 0,65 s |
| pamięć z długą rozmową | 696 MB | 701–704 MB |

Procesów nadal 5.

Task Center przy 10 000 zadań w historii, 8 działających i 17 w kolejce (limity aplikacji), testowy dostawca, mediana: przegląd 24 ms, lista 1–67 ms, szukanie 50 ms (przed tabelą `task_search` 1,7 s), liczniki 20 ms. Mierzono same metody Pythona, bez rysowania w oknie.

## Znane ograniczenia
- Po przebudowie nie uruchamiano prawdziwego Claude ani Codexa; adaptery sprawdzone tylko na atrapach.
- Nie sprawdzono instalacji w prawdziwej sesji, X11/portali ani restartu komputera.
- Wznowienie i otwarcie natywnej sesji (Codex) sprawdzone tylko na atrapie i z pomocą `codex resume`; terminala nie otwierano.
- Konsultant nie przełącza widoku projektu („wróćmy do projektu X” daje podsumowanie, nie nawigację).
- Claude nie ma sandboxa poleceń: każde polecenie w jego zadaniu wymaga zgody.
- Klucz API Anthropic: tylko rozmowa.
- Lista rozmów i wiadomości nie jest wirtualizowana; Task Center stronicuje po 100.
- Artefakty nie wchodzą do kopii zapasowych ani eksportu.

## Dalsze prace
- Próba z prawdziwymi dostawcami i instalacja w prawdziwej sesji.
- Nawigacja do projektu z poziomu konsultanta, wirtualizacja długich list, sprzątanie starych artefaktów.
- Licencja projektu.

## Drugi code review (19 uwag)

Wszystkie uwagi potwierdziły się w kodzie i zostały poprawione. Testy: `tests/test_review_round2.py`, krok o Recenzencie projektu w `tests/e2e_review.py`.

Decyzje, które zmieniają zachowanie:
- `<watek>` w czacie projektu tworzy zadanie także przy automatycznym Wykonawcy; `tasks.delegated = threads` przywraca wątki.
- Pułapem zlecenia jest tryb rozmowy; w trybie automatycznym przy `tools.mode = off` każde zlecenie agenta czeka na zgodę.
- Codex w Read i Test ma `approvalPolicy: never`; prośby są też odrzucane po stronie aplikacji.
- Obca lub zmieniona baza w nowym miejscu zatrzymuje migrację komunikatem; obie bazy zostają.
- Baza: kolumna `artifacts.attempt`; pliki wcześniejszych prób nie są kasowane (zajmują miejsce).

Pomiar: stan zadań dla konsultanta bez narzędzi przy 10 000 zadań w historii (1000 w jego projekcie) i 25 niezakończonych: mediana 1,3 ms (same metody Pythona).

## Trzeci code review (18 uwag)

Wszystkie uwagi potwierdziły się w kodzie i zostały poprawione. Testy: `tests/test_review_round3.py`, nowe kroki w `tests/e2e_tasks.py`. Komplet: 33 grupy, 477 testów jednostkowych.

Decyzje, które zmieniają zachowanie:
- Pułapem delegowania są rzeczywiste uprawnienia dostawcy na starcie odpowiedzi; Codex i API bez wybranego trybu to `chat`.
- Przy `tasks.context = minimal` skrót rozmowy nie wychodzi sam (`<watek>` i tryb Worker w oknie Codexa).
- Izolacja jest zapisana w zleceniu (`spec.isolation`); zmiana ustawienia dotyczy tylko nowych zadań.
- Test u wykonawcy bez piaskownicy: pełna zgoda nie obejmuje poleceń, przycisk „na wszystko” jest ukryty.
- Przeniesienie rozmowy do projektu przenosi jej wątki; wątek nie ma własnego projektu.
- Zgoda przed startem i zlecenie po podglądzie są odrzucane, gdy treść zmieniła się od jej pokazania.
- Migracja staje, gdy istniejące nowe `settings.json` wskazują inny katalog danych.
- Przekazanie przez użytkownika zatrzymuje pracę jak anulowanie: agent potrzebuje nowej zgody, by wznowić źródło.
- Baza: tabela `task_attempts` (historia prób) i wyrównanie projektu istniejących wątków.

## Czwarty code review (19 uwag)

Wszystkie uwagi potwierdziły się w kodzie i zostały poprawione. Testy: `tests/test_review_round4.py`, nowe kroki w `tests/e2e_worker.py` i `tests/e2e_tasks.py`. Komplet: 33 grupy, 504 testy jednostkowe.

Decyzje, które zmieniają zachowanie:
- Odcisk podglądu obejmuje treść, wykonawcę, model, wysiłek, folder, izolację i załączniki; podgląd pokazuje te parametry.
- Zatwierdzona treść jest zamrożona w zleceniu (`spec.frozen`): późniejsze instrukcje i wyniki projektu nie dochodzą. Zmieniony diff do przejrzenia wraca po zgodę.
- Rozmowy z trwającą, zawieszoną lub zakolejkowaną pracą nie da się przenieść ani usunąć jej projektu.
- Zmiana modelu nie poszerza dostępu trybu domyślnego.
- Następca (przekazanie, poprawki) dziedziczy izolację.
- Kopia trybu Test to osobny klon (`git clone --shared`), nie worktree.
- Okno Codexa nie otwiera rozmów głównego okna; omówienie zadania to osobna rozmowa.
- Po przywróceniu kopii zapasowej zadania z kolejki są wstrzymane.
- Baza: tabela `outbox` (raporty czekające na koniec odpowiedzi).

## Piąty code review (21 uwag)

Wszystkie uwagi potwierdziły się w kodzie i zostały poprawione. Testy: `tests/test_review_round5.py` oraz nowe kroki w `tests/e2e_tasks.py` i `tests/e2e_worker.py`.

Decyzje, które zmieniają zachowanie:
- Każda prośba o zgodę (także przed startem) ma numer; kliknięcie bez pasującego numeru nic nie robi.
- Zmiana ról, profilu lub `claude.model` zachowuje dostęp rozmów idących za domyślnym modelem, także niezapisanej.
- Rozmowy z niezakończonym zadaniem w tle albo niedostarczonym raportem nie da się przenieść; wynik nie trafia do rozmowy innego projektu.
- Domyślny model i wysiłek są rozstrzygane przy zlecaniu i zapisane w zadaniu; odcisk podglądu obejmuje też tytuł.
- Zmiana wykonawcy i automatyczne przejęcie zachowują zatwierdzone instrukcje i kontekst.
- Zadanie tylko do odczytu w folderze użytkownika nie daje artefaktów; poza tym liczy się zmiana względem stanu sprzed próby (pamiętamy najwyżej 200 000 plików folderu, ponad to nowych nie rozpoznajemy).
- Artefakty każdego wykonania leżą w osobnym, niepowtarzalnym katalogu.
- Przekazanie najpierw sprawdza następcę, potem zatrzymuje poprzednika, i pokazuje w oknie, co przejmie.
- Baza: migracja dopisuje starszym zadaniom `spec.isolation = worktree`.

## Szósty code review (6 uwag)

Wszystkie potwierdzone i poprawione (dwie dotyczyły skryptów kopii i powrotu w `~/agentrelay-backup-2027-01-02`, poza repozytorium). Testy: `tests/test_force.py` (spóźniona odpowiedź `turn/steer`), `tests/test_review_round5.py` (testy 22 i 23), `tests/e2e_tasks.py` (okno „Popraw”).

- Wtrącenia Codexa: `codex/steering.py`. FORCE przerywa turę bez czekania na odpowiedź `turn/steer`; wysłana wiadomość jest rozliczana przed końcem odpowiedzi.
- Dostęp pustych i niezapisanych rozmów jest zachowywany także po wykryciu dostawcy lub zmianie planu (`session.defaults`, `session.held`).
- „Przekaż”, „Popraw” i konsultant korzystają z jednego opisu przejmowanych zmian; konsultant pyta o zgodę, gdy jest co przejąć.

## Role, dostawcy i modele (02.01.2027)

Zmiana konsultanta na pasku ról przestawiała model otwartej rozmowy. Teraz rozmowa ma przypięty model i wysiłek (migracja: `conversations.default_effort`), a role pamiętają wybór osobno dla każdego dostawcy (`by_provider`). Testy: `tests/test_role_isolation.py`, `tests/e2e_tasks.py` (lista konsultanta).
