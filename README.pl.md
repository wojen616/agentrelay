# AgentRelay

[English](README.md) | Polski

**Your AI Agent Command Center.** Desktopowe centrum dowodzenia agentami AI z nakładką dostępną nad każdą aplikacją. Zlecasz zadanie jednemu agentowi, rozmawiasz dalej z drugim, a wynik sam wraca do rozmowy. Dla SteamOS i KDE Plasma 6 (Wayland). Dawniej *Claude Overlay*.

- **Rozmowa z konsultantem**: historia, projekty, foldery, wątki, załączniki, zrzuty ekranu; **nakładka** (`Ctrl+Space`) i tryb mini.
- **Zadania w tle**: kolejka, podgląd stanu, anulowanie, ponawianie. Wyniki przychodzą same, z podglądem obrazów, plików i zmian.
- **Wymienni dostawcy i role**: Claude i Codex mogą być konsultantem, wykonawcą, recenzentem, planistą, audytorem itd.
- **Task Center**, powiadomienia, druga opinia, porównanie modeli, wzajemny przegląd i przekazywanie zadań.

Co zostało sprawdzone, a co nie: [docs/STATUS.md](docs/STATUS.md). Jak to jest zbudowane: [docs/ARCHITEKTURA.md](docs/ARCHITEKTURA.md).

Interfejs jest po polsku lub angielsku, według języka systemu; `AGENTRELAY_LANG=pl` lub `en` go wymusza. Projekt nie jest związany z Anthropic ani OpenAI.

## Wymagania

- Linux x86_64 z KDE Plasma 6 (rozwijane i testowane na SteamOS).
- Około 2 GB wolnego miejsca przy instalacji (potem ok. 850 MB).
- Co najmniej jedno: [Claude Code](https://code.claude.com/docs) z płatnym planem, klucz API Anthropic (tylko rozmowa, bez zadań w tle) albo Codex CLI (`codex login`).

## Instalacja i aktualizacja

```bash
git clone https://github.com/wojen616/agentrelay.git
cd agentrelay
packaging/install.sh --desktop     # aktualizacja: git pull && packaging/install.sh
```

Opcje: `--desktop` (ikona na pulpicie), `--autostart`, `--steam`, `--no-start`, `--no-restart` (nie zamyka działającej aplikacji). Bez `sudo` i bez zmian w partycji systemowej.

| Co | Gdzie (zmienne XDG są uwzględniane) |
|---|---|
| Program | `~/.local/opt/agentrelay` |
| Polecenie | `~/.local/bin/agentrelay` |
| Rozmowy, załączniki, wyniki zadań, kopie | `~/.local/share/agentrelay` |
| Ustawienia | `~/.config/agentrelay/settings.json` |
| Pamięć podręczna | `~/.cache/agentrelay` |
| Log bez treści rozmów i kluczy, drzewa robocze Git | `~/.local/state/agentrelay` |

## Przejście z Claude Overlay

Uruchom `packaging/install.sh`. Zamknie starą aplikację, skopiuje ustawienia, rozmowy, projekty, załączniki, skróty i kopie w nowe miejsca, sprawdzi kopię (spójność bazy, liczby wierszy, sumy plików) i dopiero wtedy ją włączy. Przerwaną migrację można powtórzyć bez duplikatów. Gdy sprawdzenie się nie powiedzie, instalacja staje, a stara aplikacja działa dalej.

- Stare dane są tylko czytane, nigdy usuwane. Kopia zapasowa leży w `~/.config/agentrelay/backups/`.
- Klucz API nie jest kopiowany; AgentRelay czyta istniejący wpis w magazynie haseł. Logowań Claude Code i Codexa nie rusza.
- Nie usuwaj `~/.local/state/claude-overlay`, dopóki są tam niezastosowane zmiany zadań.
- Pliki starego programu zostają; usuwa je `packaging/uninstall.sh --legacy` (stare rozmowy i ustawienia zostają).
- Własny folder danych ze starych ustawień też jest kopiowany (obok, jako `agentrelay` lub `<nazwa>-agentrelay`); stary nie jest otwierany do zapisu.
- `--no-restart` przy działającej starej aplikacji pomija migrację; uruchom wtedy instalator jeszcze raz bez tej opcji.

## Dostawcy

**Plan Claude**: zainstaluj Claude Code, uruchom `claude`, wpisz `/login`. Aplikacja uruchamia niezmieniony program i nie widzi tokenów. Rozwiązanie do własnego użytku.

**Klucz API**: wklej w **Ustawienia → Dostawcy**. Płatny za tokeny, trzymany w magazynie haseł. Tylko rozmowa.

**Codex**: zainstaluj CLI i wykonaj `codex login`. Aplikacja rozmawia z `codex app-server` i nie czyta jego logowania.

**Ustawienia → Dostawcy** pokazują, co każdy naprawdę potrafi (rozmowa, zadania w tle, tryby, sandbox, wysiłek, limity). Czego dostawca nie umie, tego interfejs nie proponuje.

## Okno Codexa

`Ctrl+Alt+Space`, przycisk w nagłówku lub `agentrelay --codex` otwiera osobne okno Codexa z tych samych komponentów co główne (wspólne projekty, własna historia), z trybami Chat i Prompt Workshop oraz panelem „Zapytaj Codexa” nad polem wiadomości. Każdy blok ` ```prompt ` można wstawić do pola konsultanta, wysłać do wybranego czatu albo skopiować. Importuje sesje z Codex CLI.

Tekst wysyłany do Codexa i czytane przez niego pliki trafiają do OpenAI.

## Role i profile

Role: konsultant, wykonawca, recenzent, planista, audytor, diagnosta, autor promptów, streszczający oraz własne. Każdej przypiszesz dostawcę, model, wysiłek i instrukcje w **Ustawienia → Modele i role**, globalnie albo dla projektu. „Automatycznie” bierze gotowego dostawcę. Pasek nad czatem przełącza konsultanta, wykonawcę i recenzenta oraz zamienia konsultanta z wykonawcą. Cały układ zapiszesz jako profil. Każda rola pamięta osobno model i wysiłek dla każdego dostawcy. Zmiany ról i ustawień domyślnych dotyczą nowych rozmów i zadań: istniejąca rozmowa zachowuje model, dopóki nie zmienisz go przy polu wiadomości, a działającego zadania nic nie rusza.

Rozmowa może przechodzić między Claude i Codexem, bo historia należy do aplikacji. Bardzo długa historia idzie jako skrót najstarszych tur i pełne ostatnie, w budżecie `context.budget` (ok. 60 tys. tokenów).

## Tryby i uprawnienia

**Chat** (bez narzędzi), **Odczyt**, **Test** (polecenia bez zmian w plikach), **Zapis**. Egzekwują je narzędzia i sandbox dostawcy, nie treść promptu; zmiana modelu ani przekazanie zadania ich nie poszerza, a „zezwalaj w tej rozmowie” przestaje działać po zmianie dostawcy lub trybu. Codex w trybach Odczyt i Test nie może nawet poprosić o wyjście poza sandbox. Claude nie ma sandboxa poleceń, więc w jego zadaniach i w trybie Test każde polecenie wymaga zgody; Codex działa w sandboxie (bez sieci, zapis tylko w folderze zadania i w `/tmp`). Tryb Test nigdy nie pracuje na oryginale u Codexa: zadanie i rozmowa dostają kopię, więc rozmowa w tym trybie wymaga repozytorium. Ta kopia to osobny klon, więc niezatwierdzone pliki nie trafiają do magazynu obiektów Twojego repozytorium. Gdy po zmianie modelu tryb „domyślny” dawałby więcej niż dotąd, rozmowa zostaje przy dawnym poziomie, aż sam wybierzesz wyższy. Automatyczne przejęcie nie przenosi zadania innego niż odczyt z sandboxa do dostawcy bez sandboxa.

## Zadania w tle

Zadanie zlecisz przyciskiem **+ Zadanie** przy polu wiadomości, w **Task Center** albo prosząc konsultanta. Limit równoległych zadań ustawisz w **Ustawienia → Zadania** (domyślnie 2). Zadania zapisujące pracują w osobnym drzewie Git, dopóki nie przejrzysz diffu i go nie zastosujesz; aplikacja nie commituje. Drzewo startuje od ostatniego commita.

Wykonawca dostaje tę treść, którą zatwierdziłeś: instrukcje i wyniki, które dojdą w projekcie później, go nie obejmują (wyjątkiem są wyniki zadań, na które zlecenie czeka). Rozmowy nie da się przenieść do innego projektu, dopóki trwa w niej odpowiedź, czeka na wznowienie albo ma wiadomości w kolejce. Po przywróceniu kopii zapasowej zadania z kolejki są wstrzymane, aż je wznowisz.

Stany: w kolejce, wstrzymane, uruchamianie, w toku, czeka na odpowiedź lub zgodę, czeka na limit, ukończone, nieudane, anulowane, zablokowane, przerwane, rozłączone. Ukończone zadanie ma też ocenę: cel osiągnięty, częściowo, nieosiągnięty albo nieznany. Nie ma zmyślonych pasków postępu: widać czas, ostatni potwierdzony etap i dziennik.

Można anulować (z procesami potomnymi), ponowić, dosłać instrukcje, przekazać innemu dostawcy (po potwierdzeniu, kto i w jakim trybie będzie pracował i które niezastosowane zmiany przejmie), zlecić przegląd i poprawki, poprosić o drugą opinię albo porównać modele z zestawieniem. Łańcuch przekazań ma najwyżej 4 ogniwa. Automatyczne przejęcie po limicie jest wyłączone, dopóki nie wskażesz dostawcy.

W projekcie zlecenia konsultanta (znacznik `<watek>`) trafiają do kolejki jako zadania w tle Wykonawcy. Zlecenie, które wymaga więcej, niż pozwala tryb rozmowy (także rozmowa bez dostępu do plików), czeka na twoją zgodę. Zostają zwykłymi wątkami, gdy wybierzesz to w **Ustawienia → Zadania → Zlecenia konsultanta z projektu**, wyłączysz delegowanie, nikt nie może wykonać zadania w tle albo praca z zapisem lub testami dotyczy folderu bez Git.

**Wznów** kontynuuje zapisaną sesję dostawcy, **Ponów** zaczyna nową na zachowanych zmianach, a **Od nowa** je odrzuca po potwierdzeniu. Pliki z wcześniejszych prób zostają. Konsultant nie ponowi ani nie zleci od nowa bez twojej zgody pracy, którą odrzuciłeś lub anulowałeś, a dopóki jej nie ma, poprzedni wynik się nie zmienia. Widzi i obsługuje tylko zadania swojego projektu, a bez projektu swojej rozmowy; listę spoza niej (bez wyników) dostaje po twojej zgodzie.

Zadania należą do aplikacji, nie do okna: jego zamknięcie ich nie zatrzymuje. Zakończenie aplikacji lub awaria je przerywa; po restarcie widać je jako przerwane i można je wznowić lub ponowić.

## Wyniki

Wynik trafia do rozmowy, z której zlecono zadanie — raz, także gdy byłeś gdzie indziej lub aplikacja się restartowała. Obrazy mają miniaturę i powiększenie, raporty są sformatowane, zadania zapisujące pokazują listę zmian i diff. Pokazywane są tylko pliki, które naprawdę istnieją, powstały w trakcie zadania i leżą w jego folderze (kopie do 50 MB; kopie zapasowe i eksport ich nie obejmują). Na karcie: szczegóły, omów, popraw, do sprawdzenia, otwórz, folder, ponów, anuluj.

Claude (plan) sprawdza i obsługuje zadania własnymi narzędziami. Codex i API dostają z wiadomością rzeczywisty stan zadań i proponują działania przyciskami. Samo sprawdzanie stanu nie wywołuje modelu.

**Powiadomienia** (w aplikacji i systemowe): ukończenie, błąd, zgoda, pytanie, limit, awaria, nowy plik; każdy typ można wyciszyć.

## Wątki

Wątek to rozmowa poboczna obok głównego czatu. Otworzysz go przez **Odpowiedz w wątku** w menu wiadomości albo **Nowy wątek** w kolumnie wątków. Przycisk wątków w nagłówku pokazuje i chowa tę kolumnę; w wąskim oknie nakłada się ona na czat.

- Każdy czat pamięta swój wątek: po przełączeniu czatu panel pokazuje ten ostatnio w nim otwarty, a gdy żadnego nie wybrano, działający lub najnowszy. Zamknięty przez ciebie zostaje zamknięty. W wąskim oknie, nakładce i warsztacie Codexa zamknięty panel nie otwiera się sam, żeby nie zasłaniać czatu. Pamięć trwa do zamknięcia aplikacji.
- Claude zna główny czat do miejsca, w którym otwarto wątek. Z ręcznie otwartego wątku nic do niego nie wraca.
- Główny czat i wątek mogą pracować jednocześnie. Oba mogą zmieniać pliki, więc nie dawaj im tych samych.
- Gdy Claude skończy, wątek sam się zamyka i trafia do **Zakończonych**. **Otwórz ponownie** przywraca go.
- Wątek, który czeka na ciebie (pytanie, zgoda, błąd, przerwanie lub limit planu), zostaje otwarty, jest wyróżniony w kolumnie i zapala pomarańczową kropkę na przycisku wątków.
- Przełącznik nad kolumną wybiera **Bieżący projekt** (wątki otwartej rozmowy) albo **Wszystkie**: wątki ze wszystkich czatów i projektów, od ostatnio aktywnych, z nazwą projektu. Wybrany wątek otwiera się razem ze swoim czatem. Wybór jest zapamiętywany, osobno w oknie Claude i Codexa.
- Gdy wątek, na który nie patrzysz, skończy, padnie albo czeka na ciebie, dostajesz też powiadomienie.

### Znaki aktywności

Czaty na liście pokazują, co się w nich dzieje, razem z wątkami i zadaniami Workera zleconymi z nich przez Claude: kręcący się pierścień (praca), zielona kropka (nowa, nieprzeczytana odpowiedź), pomarańczowy **?** (czeka na twoją odpowiedź lub zgodę), czerwony **!** (błąd) albo szary pierścień (kolejka lub limit planu). Gdy w danym stanie jest więcej niż jeden wątek, obok stoi liczba. Te same znaki są przy wątkach, przy projektach i zwiniętych folderach, w menu **⋯** nakładki, a przycisk historii dostaje małą plakietkę, gdy inny czat pracuje lub cię potrzebuje. Błąd w głównym czacie zostaje, aż otworzysz go z listy albo wyślesz coś nowego.

Czaty, które pracują albo czekają na ciebie, niezależnie od wieku przechodzą do zwijalnej grupy **Aktywne** na górze listy: najpierw czekające, potem pracujące, w obu przypadkach od ostatnio używanego. Po zakończeniu pracy wracają do swojej grupy według daty. Lista czatu docelowego na kartach promptów grupuje je tak samo.

## Gdy skończy się limit

Odpowiedź, której zabrakło limitu planu, czeka do godziny jego odnowienia i wtedy sama się wznawia w tym samym miejscu. Pod nią możesz to **anulować** albo **wznowić od razu**; nowa wiadomość w tej rozmowie też zastępuje czekającą pracę. Czekanie jest zapisane w bazie, więc przetrwa zamknięcie nakładki i wyłączenie urządzenia. Wznowienie następuje tylko przy uruchomionej nakładce (po włączeniu urządzenia zadba o to autostart, domyślnie wyłączony). Zgody działają jak zwykle: prośba czeka na ciebie, a automatycznie wznowiona odpowiedź nie robi zrzutów ekranu.

## Folder projektu

W oknie projektu możesz wskazać **folder z plikami**. W rozmowach i wątkach tego projektu Claude pracuje w nim zamiast w folderze roboczym z ustawień. Działa z modelami „plan” po włączeniu dostępu do plików i poleceń. To folder startowy, a nie piaskownica: o dostępie poza nim decydują te same zgody co zwykle.

## Kolejka i wtrącenia

Gdy Claude jeszcze odpowiada, możesz pisać dalej:

- **Enter** („Do kolejki”): wiadomość pójdzie sama po zakończeniu odpowiedzi. Pozycje w kolejce można edytować i usuwać.
- **Ctrl+Enter** albo przycisk **Wtrąć**: agent dostaje tekst w trakcie pracy i pracuje dalej. Tylko sam tekst.
- **FORCE** (ten sam przycisk, czerwony, dopóki agent nie uwzględni wtrącenia): przerywa bieżącą odpowiedź lub polecenie i w tej samej sesji zajmuje się wtrąceniem od razu. Historia i wykonane zmiany zostają, treść nie idzie drugi raz. Kolejne wtrącenie przy czerwonym przycisku wyślesz Ctrl+Enter. Tak samo działają instrukcje dla zadań Workera.

Kiedy agent czyta zwykłe wtrącenie: Claude (plan) po bieżącym narzędziu, a gdy tylko pisze, dopiero po skończeniu odpowiedzi; Codex po około sekundzie podczas pisania, a podczas polecenia po jego zakończeniu. Claude przez płatne API nie przyjmuje niczego w trakcie: wtrącenie czeka na koniec odpowiedzi, a FORCE zatrzymuje ją i wysyła od razu. Przerwane polecenie mogło się nie dokończyć, więc agent może je sprawdzić i uruchomić ponownie.

Po zatrzymaniu lub błędzie kolejka czeka na „Wyślij”. Kolejka znika po zamknięciu aplikacji.

## Użycie planu

Przy modelach z planu kółko obok przycisku modelu pokazuje, ile bieżącej 5-godzinnej sesji już wykorzystano. Kliknięcie (albo **Ustawienia → Dostawcy**) otwiera limity sesji i tygodniowe, czasy resetu i dodatkowe użycie. To te same dane co `/usage` w Claude Code, a ich pobranie nie zużywa tokenów. Anthropic podaje procenty, nie liczbę tokenów.

## Code review

Gdy Claude skończy pracę, która dotykała plików, pod odpowiedzią pojawia się przycisk **Code review**. Sprawdza dostawca przypisany do roli Recenzenta (automatycznie: inny niż Claude, a gdy go nie ma, Claude). Nic nie rusza, dopóki go nie naciśniesz. Recenzent pracuje tylko do odczytu, bez zatwierdzeń, więc nie może zmienić projektu. Raport pojawia się pod odpowiedzią, z podziałem na priorytety, i zostaje w rozmowie. Zaznacz uwagi, naciśnij **Zleć poprawki Claude**, a potem uruchom review ponownie.

Na liście czatów widać, co dzieje się z każdym review (zlecone, w toku, OK, liczba uwag, błąd, poprawki w toku, do weryfikacji, anulowane), także w czatach, których nie oglądasz. Nieprzeczytany wynik jest wyróżniony, dopóki nie zobaczysz raportu, kliknięcie oznaczenia otwiera raport, a filtr nad listą zawęża ją do trwających, nieprzeczytanych albo wymagających uwagi.

## Pamięć wątku i linki

Codex w Ask Codex i Prompt Workshop wie, co w tym wątku zlecono Claude, co z tego wyszło, jakie uwagi dało review i co postanowiłeś, więc nie zleca ponownie wykonanej pracy. Przycisk ⓘ pokazuje tę pamięć i pozwala ją wyczyścić. Trafia ona do OpenAI razem z Twoimi wiadomościami.

Adresy WWW i e-mail oraz istniejące ścieżki w rozmowach, raportach i logach są klikalne i otwierają się w domyślnych aplikacjach systemu; `src/main.ts:125:8` otwiera edytor w tym miejscu. Programów aplikacja w ten sposób nie uruchamia, tylko pokazuje ich folder. Prawy przycisk kopiuje adres lub ścieżkę.

Żeby odróżnić zmiany Claude od Twoich, aplikacja przed każdą turą z dostępem do plików i po niej kopiuje pliki projektu do własnego katalogu danych (w Twoim repozytorium nic nie zapisuje). Nie da się tego zrobić dla katalogu domowego, bardzo dużych folderów i pracy wykonanej, gdy nie było dostępnego recenzenta; raport wtedy to napisze. Treść rozmowy i zmiany trafiają do OpenAI.

## Skróty

| Skrót | Działanie | Zasięg |
|---|---|---|
| Ctrl+Space | pokaż/ukryj nakładkę | cały system |
| Ctrl+Shift+Space | nowa rozmowa | cały system |
| Ctrl+Shift+S | screenshot | cały system |
| Ctrl+Alt+S | pokaż Claude ekran: zrzut od razu w wiadomości | cały system |
| Ctrl+Alt+Space | pokaż/ukryj okno Codexa (tylko gdy Codex działa) | cały system |
| Ctrl+Shift+V | dodaj zawartość schowka | okno aplikacji |
| Ctrl+Shift+F | szukaj w historii | okno aplikacji |
| Enter, Ctrl+Enter | wyślij | okno aplikacji |
| Escape | ukryj nakładkę | okno aplikacji |

`Ctrl+Shift+V` i `Ctrl+Shift+F` domyślnie nie są globalne, bo zabrałyby wklejanie terminalom i szukanie edytorom. Przełącznik „globalny” jest przy każdym z nich w **Ustawienia → Skróty**; tam też zmienisz kombinacje. Konflikt z innym programem jest zgłaszany, a cudzy skrót nie jest przejmowany.

Z terminala lub własnego skrótu: `agentrelay --toggle | --mini | --new | --screenshot | --look | --codex | --full | --quit`.

### Claude widzi ekran

- **Poproś zdaniem**, np. „zobacz na ekran, co tu robić?”. Claude poprosi aplikację o zrzut i dopiero wtedy odpowie. Wyłącznik: Ustawienia → Dostawcy.
- **Ikona oka** przy polu wiadomości dołącza świeży zrzut do każdej wiadomości, aż ją wyłączysz lub zamkniesz aplikację.
- **Ctrl+Alt+S** robi zrzut i otwiera nakładkę z gotowym załącznikiem. Wcześniej był to Ctrl+Alt+Space, który teraz otwiera Codexa.

To pojedyncze zdjęcia. Nakładka chowa się na czas zrzutu, ale trafia na niego wszystko inne, co widać, także czat i powiadomienia. Zrzut trafia do Anthropic i zostaje w historii rozmowy. Przy kilku monitorach aplikacja bierze ten z nakładką, a gdy nakładka jest ukryta, wszystkie.

## Dodawanie dostawcy

Zaimplementuj `Adapter` (`agentrelay/providers/adapter.py`): `id`, `name`, `color`, `capabilities()`, `status()`, `models()`, `refresh()` oraz dla zadań w tle `execute(job) -> Outcome`; dla rozmowy także `provider()` zwracający dostawcę z `providers/base.py` (`stream`, `models`, `close`; model ma postać `dostawca:model`). Zarejestruj go w `agentrelay/app.py`. Role, Task Center, karty i ustawienia biorą resztę z jego możliwości. Najprostszy przykład: `tests/fakes.py`.

## SteamOS i tryb gry

Używaj trybu pulpitu. W trybie gry aplikacja działa jako pełne okno bez nakładki i skrótów globalnych. Osobną obsługę kontrolera i dotyku usunięto w tej wersji.

## Odinstalowanie

```bash
packaging/uninstall.sh             # usuwa aplikację, zostawia rozmowy i ustawienia
packaging/uninstall.sh --purge     # usuwa też rozmowy, ustawienia i klucz API
packaging/uninstall.sh --legacy    # usuwa tylko pliki starego programu Claude Overlay
```

## Gdy coś nie działa

- **Ustawienia → Diagnostyka** i `~/.local/state/agentrelay/agentrelay.log`; więcej wypisze `agentrelay --verbose`.
- **Dostawca niedostępny**: Ustawienia → Dostawcy podają powód. Zadania czekają w kolejce i można je przypisać komu innemu.
- **Zadanie „rozłączone” lub „przerwane”**: otwórz je w Task Center, przejrzyj dziennik i ponów albo wznów.
- **Skrót nie działa**: Ustawienia → Skróty pokażą, czy jest aktywny i kto jeszcze go używa.
- **Nakładka chowa się za grą**: naciśnij `Ctrl+Space`.
- **Migracja się nie powiodła**: stara aplikacja i dane są nietknięte; log wskazuje, co się nie zgadzało.

## Praca nad kodem

```bash
uv venv --python 3.13 .dev/venv
uv pip install --python .dev/venv/bin/python -r packaging/requirements.txt pytest
.dev/venv/bin/python -m agentrelay --verbose
tests/run_all.sh                   # wymaga KDE; osobne sesje KWin
```
