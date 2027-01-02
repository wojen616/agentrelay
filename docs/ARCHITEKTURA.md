# Architektura

## Wybór technologii

Python 3.13 + PySide6 + Qt WebEngine + oficjalny SDK `anthropic`. Interfejs to moduły ES bez etapu budowania.

**Dlaczego nie Tauri.** Wymaga WebKitGTK, którego SteamOS nie ma, a partycja systemowa jest tylko do odczytu. Nie rozwiązuje też głównego problemu, czyli okien w Wayland. Qt ma koła binarne instalowane w katalogu domowym, natywną integrację z Plasmą i własny silnik strony. Ceną jest rozmiar (ok. 850 MB) i pamięć (ok. 300–400 MB).

## Moduły

| Katalog | Rola |
|---|---|
| `core/` | SQLite (`db`, `store`), załączniki (`media`), klucze (`secrets`), eksport i kopie (`transfer`), role (`roles`), budżet kontekstu (`context`), stan zadań dla konsultanta (`consult`), zdarzenia (`events`), powiadomienia (`notices`) |
| `providers/` | interfejs dostawcy (`adapter`, `adapters`), strumień rozmowy (`base`), rejestr, Claude (`claude_adapter`, `claude_code`) i API Anthropic |
| `tasks/` | zadania w tle niezależne od dostawcy: kolejka (`manager`), tabela (`store`), artefakty, współpraca (`collab`), API interfejsu |
| `services/` | `engine`: generowanie w osobnym wątku asyncio; `api`: metody dostępne dla interfejsu |
| `desktop/` | okna, KWin, skróty, screenshoty, D-Bus, schowek, autostart, Steam |
| `web/` | interfejs; `vendor/` zawiera marked, highlight.js, KaTeX i DOMPurify wraz z licencjami |
| `codex/` | opcjonalny moduł OpenAI Codex (opis niżej) |
| `app.py` | łączy moduły, obsługuje polecenia i zasobnik |

## Podział odpowiedzialności

```
interfejs (web/) ── rpc ── aplikacja (app.py, services/)
                              ├── Roles (core/roles)      kto co robi
                              ├── Tasks (tasks/manager)   co, kiedy i w jakim stanie
                              └── kontekst (core/context, core/consult, codex/memory)
                           Adapters (providers/adapters)
                              ├── ClaudeAdapter
                              ├── CodexAdapter
                              └── kolejne
```

**Adapter** (`providers/adapter.py`) ogłasza `Capabilities` (rozmowa, zadania, tryby, sandbox, wysiłek, limity) i `Status`, podaje modele, a dla zadań wykonuje `execute(Job) -> Outcome`. Anulowanie to anulowanie zadania asyncio; adapter kończy wtedy całą grupę procesów. Interfejs i menedżer pytają o możliwości, nie o nazwę dostawcy. Nowy dostawca: klasa adaptera, dla rozmowy dodatkowo dostawca strumienia z `providers/base.py` (model `dostawca:model`), rejestracja w `app.py`.

**Role** nie niosą uprawnień. Tryb (`chat` < `read` < `test` < `write`) należy do rozmowy lub zadania i przy przekazaniu może się tylko zawęzić albo zostać.

**Jedno źródło prawdy.** Stan zadania to wiersz tabeli `tasks`; tabela `events` jest dziennikiem (klucz odrzuca powtórki, progres przycinany). Interfejs dostaje zdarzenia i odczytuje stan na nowo, więc kolejność i restart strony niczego nie psują. Menedżer dodatkowo co 3 s sprawdza kolejkę (limity, zależności, wygasłe oczekiwania).

**Dostarczanie wyników.** Wiadomość i klucz `deliveries(zadanie, próba, rodzaj)` powstają w jednej transakcji, więc przerwanie w dowolnej chwili nie gubi i nie powtarza raportu; zaległe dochodzą po uruchomieniu. Odczyt wyniku przez konsultanta nie liczy się jako dostarczenie. Artefakty to kopie plików z katalogu zadania.

**Konsultant.** Claude (plan) dostaje narzędzia `agentrelay/*` przez MCP. Dostawcy bez narzędzi dostają migawkę stanu w bieżącej wiadomości i proponują działania znacznikiem `<relay action task/>`, który staje się przyciskiem.

## Najważniejsze decyzje

**Plan zamiast API** (`providers/claude_code.py`). Subskrypcji nie da się użyć przez Messages API, więc aplikacja uruchamia oficjalny `claude -p` w trybie `stream-json`. Zasady tej ścieżki:
- Nie dotykamy tokenów. Ze środowiska usuwane są zmienne `ANTHROPIC_*` i `CLAUDE*`, a gdy program zgłosi użycie klucza API, zapytanie jest przerywane, żeby nie naliczyć opłat.
- Program działa bez hooków, MCP, ustawień użytkownika i zapisu sesji; domyślnie także bez narzędzi, w pustym katalogu.
- Po włączeniu dostępu (`tools.mode`) dostaje stałą listę narzędzi i folder roboczy. O zgodę pyta zdarzeniem `control_request`; silnik pokazuje pytanie w rozmowie i odsyła `control_response`. Tryb bez pytania to ta sama droga z automatycznym „tak”. Dziennik działań zapisuje się w toku rozumowania, więc nie wraca do modelu.
- CLI przyjmuje tylko nową wiadomość, więc historia trafia do jej treści jako kolejne tury. Zapis tur jest stały, dzięki czemu działa pamięć podręczna, a edycja i warianty nie wymagają sesji CLI.
- Zatrzymanie odpowiedzi kończy całą grupę procesów.
- Kompromis: poprzedni tok rozumowania nie wraca do modelu, a protokół CLI może się zmienić w nowszej wersji Claude Code.

**Okna w Wayland.** Klient nie może ustawić swojej pozycji, warstwy ani fokusu. Robi to skrypt KWin (`kwin.js`), który przez D-Bus pyta aplikację o stan i działa tylko na oknach jej procesu. Poza KDE na X11 używane są zwykłe funkcje okien, a na innych kompozytorach Wayland ograniczenie jest opisane w Diagnostyce.
KWin numeruje skrypty według ich liczby, więc numery się powtarzają. Skrypt uruchamia dlatego `Scripting.start`, a nie ścieżka z numerem.

**Skróty.** KGlobalAccel w Plasmie, portal GlobalShortcuts gdzie indziej. Zajętego skrótu aplikacja nie przejmuje.

**Rozmowa jest drzewem.** Edycja i ponowienie tworzą wariant obok, nic nie jest nadpisywane. `conversations.leaf_id` wskazuje widoczną gałąź.

**Wątki** to zwykłe rozmowy z polami `thread_of` i `anchor_id`. Silnik przy każdym zapytaniu dokleja przed nimi główny czat do tej wiadomości, a dopisek o wątku trafia do pierwszej tury wątku, nie do instrukcji systemowej, żeby początek zapytania trafiał w pamięć podręczną. Interfejs ma dwa panele (`Pane` w `web/js/state.js`) z osobnym czatem i edytorem.

**Zadania w projektach** (`services/dispatch.py`). Tak jak przy zrzucie, model zleca zadanie znacznikiem w tekście, więc działa to przez plan i API. Silnik wyjmuje znaczniki ze strumienia, a po udanej odpowiedzi otwiera wątki z `task=1`. Pierwsza udana odpowiedź takiego wątku trafia skrótem do głównego czatu jako wiadomość `kind='report'` (`ref` = wątek); gdy czat jest zajęty, wynik czeka w pamięci na koniec tury. Zlecenie z wnętrza wątku też otwiera wątek głównego czatu (`task=2`), a w czacie zostaje wiadomość `kind='relay'`; taki wątek nie zleca dalej, dopóki użytkownik czegoś w nim nie napisze.

**Wątek czy zadanie** (`CodexService.dispatch_delegated`). W czacie projektu znacznik trafia do kolejki zadań z pułapem trybu rozmowy (`CodexService.level`, `permissions.exceeds`): praca ponad pułap czeka na zgodę. Wątkiem zostaje przy `tasks.delegated = threads`, wyłączonym delegowaniu, w oknie Codexa, bez wykonawcy zadań w tle i gdy zapis lub test dotyczy folderu bez Git. Ten sam pułap obowiązuje narzędzia `task_*`.

**Zakres zadań** (`CodexService.in_scope`): projekt, a bez projektu rozmowa z jej wątkami; obowiązuje zależności i wszystkie narzędzia konsultanta. **Ponowienie** czekające na zgodę (`spec.rerun`) nie zmienia wyniku ani plików; artefakty są osobne dla każdej próby. Drzewo robocze nigdy nie powstaje na zajętej ścieżce.

**Zamykanie wątków.** Po odpowiedzi silnik (`Engine._settle`) albo zamyka wątek (`done`), albo zapisuje w `attention`, dlaczego czeka na użytkownika (pytanie, błąd, limit, przerwanie, urwana odpowiedź). Pytanie model zgłasza znacznikiem `<czeka/>`; zapasowo liczy się znak zapytania na końcu odpowiedzi. Nowa praca w wątku czyści oba pola.

**Trwałość.** WAL i `synchronous=FULL`. Odpowiedź jest zapisywana co sekundę w trakcie strumienia; po awarii dostaje status „przerwana” i można ją kontynuować. Szkic wiadomości też jest w bazie.

**Zrzut na prośbę modelu** (`services/look.py`). Zrzut ma działać także bez dostępu do plików i przez API, więc model prosi o zrzut umówionym znacznikiem w tekście, tak samo w obu ścieżkach. Silnik wyłapuje znacznik ze strumienia, robi zrzut, dopina go do wiadomości użytkownika i pyta ponownie, najwyżej raz na odpowiedź. Koszt: dwa zapytania zamiast jednego.

**Strumień a zrzut stanu.** Zdarzenia i odpowiedzi wywołań przychodzą niezależnie, więc każda porcja tekstu niesie swoją pozycję, a otwarcie rozmowy scala zrzut z tym, co już nadeszło (`web/js/state.js`).

**Bloki myślenia.** API wiąże je z dokładną treścią rozmowy. Odsyłamy je, dopóki skrót poprzedzającej treści się zgadza; przy błędzie 400 zapytanie jest raz ponawiane bez nich.

**„Kontynuuj”** to ukryta wiadomość użytkownika, bo obecne modele nie przyjmują zaczętej odpowiedzi asystenta. Z tego samego powodu nie ma „temperatury”; jej rolę pełni wysiłek (`effort`).

## Moduł Codex (`agentrelay/codex/`)

Kolejka zadań przeniosła się do `agentrelay/tasks/`; tu zostają App Server, okno rozmów, review i adapter (`adapter`).

| Plik | Rola |
|---|---|
| `detect` | znalezienie CLI, wersja, stan logowania, App Server; bez zapytań do modelu |
| `client` | jeden proces `codex app-server`, JSON-RPC po stdio, wznawianie po awarii |
| `runner` | jedna tura: sandbox, zatwierdzenia, strumień, zatrzymanie, błędy |
| `engine`, `provider` | rozmowy Chat i Prompt Workshop na wspólnym silniku (`services/engine.py`) |
| `isolation` | drzewa robocze Git, diff, scalenie |
| `permissions`, `context`, `usage`, `store` | autonomia, treść zlecenia, limity konta, prompty |
| `bridge` | narzędzia dla Claude (MCP) |
| `service`, `api` | cykl życia i metody dla interfejsu |

**Jedne komponenty, dwie historie.** Rozmowy obu modułów leżą w tych samych tabelach, rozdzielone kolumną `module`; `Store.view("codex")` widzi tylko swoje (foldery też). Projekty i załączniki są wspólne. Metody `chat.*`, `thread.*`, `folder.*`, `draft.*` i kilka innych rejestruje `shared()` w `services/api.py` także z przedrostkiem `codex.`, a strona Codexa dodaje go sama (`web/js/rpc.js`). Okno Codexa składa się z tych samych komponentów co Claude (historia, czat, wątki, kontekst, edytor, układ w `layout.js`); własne są tylko podklasy `codex*.js`. Teksty, które mówią o Claude, mają warianty `codex~klucz` w `strings.json`.

**Sesje Codexa a drzewo rozmowy.** Każda odpowiedź pamięta sesję i turę. Ciąg dalszy z końca sesji ją wznawia (`thread/resume`); edycja, ponowienie, duplikat i wątek rozgałęziają ją od tej tury (`thread/fork` z `lastTurnId`), więc wcześniejsze warianty zostają. Wtrącenie to `turn/steer`. Przy aktualizacji bazy dawne tabele rozmów Codexa przenoszą się do wspólnych, a przed migracją powstaje `backups/before-update-v*.zip`.

**App Server zamiast `codex exec` i SDK.** To udokumentowany interfejs dla aplikacji (https://learn.chatgpt.com/docs/app-server): sesje, strumień, przerwanie tury, limity konta i prośby o zgodę w jednym połączeniu. `exec` nie daje zgód ani limitów, a SDK wymaga Node.

**Uprawnienia daje protokół, nie prompt.** W rozmowach sandbox jest tylko do odczytu, zatwierdzanie `never`, a narzędzia poleceń wyłączone przez `features.*`. Zadania mają `read-only` albo `workspace-write` bez sieci; prośby o więcej trafiają do użytkownika, a nieobsłużone są odmową. Wyłączone są też łączniki, wtyczki, hooki i wieloagentowość.

**Narzędzia dla Claude** to serwer MCP typu `sdk`, obsługiwany przez protokół sterujący `claude -p` po tym samym stdin/stdout. Działa z `--safe-mode`, więc izolacja Claude Code zostaje, a zwykłe serwery MCP użytkownika nadal się nie ładują.

**Review pracy Claude** (`codex/review.py`, `codex/snapshots.py`, `web/js/review.js`). Silnik przed turą z dostępem do plików i po niej robi migawkę (`Engine.work`): drzewo Git w osobnym repozytorium w katalogu stanu, więc repozytorium użytkownika służy tylko do odczytu, a projekt bez Gita działa tak samo. Para migawek każdej tury trafia do `work_segments`; z nich powstaje diff zadania, a zmiany sprzed tury, między turami i po pracy są nazwane osobno. Review to nowa sesja App Servera z `read-only`, `approvalPolicy: never`, bez funkcji zewnętrznych i z wyłączonymi serwerami MCP. Raport (`outputSchema`) leży w tabeli `reviews` przy odpowiedzi i nie wchodzi do historii modelu; do Claude trafiają tylko wybrane uwagi, jako zwykła wiadomość użytkownika.

**Status review na listach** (`Reviews.states`, `web/js/reviewStatus.js`). Stan nie jest osobno zapisywany: liczymy go z tabeli `reviews`, wiadomości z poprawkami (`fix_message`) i aktywnych odpowiedzi, więc po restarcie się zgadza. Osobno pamiętamy tylko, czy raport widziano (`seen`).

**Pamięć wątku** (`codex/memory.py`). Wątek to czat Claude z jego wątkami i rozmowami z Codexem (`conversations.memory_of`). Fakty o zleceniach (prompty, odpowiedzi Claude, review) są liczone z bazy przy każdej turze; decyzje, preferencje i deklaracje Codex dopisuje znacznikiem `<pamiec>`, który jest ukrywany i przypinany do wiadomości. Nowa sesja dostaje całość, kolejne tury tylko zmiany, a co 8 tur i po kompresji sesji znów całość.

**Linki** (`desktop/links.py`, `web/js/links.js`). Jeden obserwator dla całej treści; ścieżka staje się linkiem dopiero po potwierdzeniu, że plik istnieje. Otwieranie nigdy nie przechodzi przez powłokę i nie uruchamia programów.

**Wyłączalność.** Wyłączony moduł nie uruchamia żadnego procesu Codexa, chowa przyciski i zwalnia skrót. Reszta aplikacji dostaje od niego tylko cztery punkty zaczepienia: `Engine.app_tools`, `Engine.reserved_by`, `Engine.work` i `Request.mcp`.

**Jedno okno, dwa położenia.** Przypięcie przenosi ten sam `QWebEngineView` między oknami, więc strona i strumień zostają nietknięte.

Schematy protokołu dla zainstalowanej wersji: `codex app-server generate-ts` i `generate-json-schema`. Po aktualizacji Codexa warto uruchomić testy i krótką rozmowę.

## Bezpieczeństwo

- Strona nie ma dostępu do sieci (CSP i filtr żądań); z API łączy się tylko Python.
- Odpowiedzi modelu przechodzą przez DOMPurify; HTML i zdalne obrazy nie są renderowane.
- Interfejs nie widzi ścieżek plików, dostaje jednorazowe żetony.
- Załączniki są sprawdzane po zawartości, nie po rozszerzeniu, i mają limity rozmiaru.
- Logi są filtrowane z kluczy; wyjątki dostawcy zapisywane są bez treści komunikatu.
- Zależności są przypięte sumami SHA-256 (`packaging/requirements.txt`).

## Testy

`tests/nested.sh` uruchamia prawdziwy KWin bez monitora, z osobnym D-Bus i katalogami. `fakeinput.py` wstrzykuje klawisze i mysz przez kompozytor, więc skróty i fokus przechodzą zwykłą drogą. `mock_api.py` udaje Messages API razem z jego regułami walidacji. `fake_claude.py` i `fake_codex.py` udają oba programy; testy nigdy nie uruchamiają prawdziwych (`AGENTRELAY_CLAUDE`, `AGENTRELAY_CODEX`). `fakes.py` ma testowy adapter, `e2e_tasks.py` przechodzi zadania w tle w prawdziwym oknie.

## Język interfejsu

`agentrelay/i18n.py` wybiera przy starcie `pl` albo `en`, a wszystkie teksty widoczne dla użytkownika leżą w `agentrelay/strings.json` jako pary [polski, angielski]. Strona dostaje je przez `co://app/strings.js`, skrypty instalacyjne przez `python3 i18n.py klucz`. Na pulpicie liczą się kolejno: zmienne `LANGUAGE`, `LC_ALL`, `LC_MESSAGES`, `LANG`, potem `~/.config/plasma-localerc`, potem język Steam z `~/.steam/registry.vdf`. W trybie gry język Steam idzie na początek. Instrukcje dla modelu zostają po polsku; w wersji angielskiej zmieniają się w nich tylko znaczniki „Thread … finished” i „Result:”.
