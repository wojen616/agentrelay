# Claude Overlay

[English](README.md) | Polski

Desktopowy klient Claude z nakładką dostępną nad każdą aplikacją. Powstał dla SteamOS (Desktop Mode, Plasma/Wayland), działa też na innych dystrybucjach x86_64 z KDE Plasma 6.

- **Pełne okno**: historia, projekty, foldery, czat, panel kontekstu.
- **Nakładka**: `Ctrl+Space` nad dowolnym oknem; zapamiętuje pozycję i rozmiar.
- **Tryb mini**: samo pole tekstowe i ostatnia odpowiedź. Przy nowej rozmowie najpierw pyta, czy pracować w projekcie, czy zadać szybkie pytanie poza nim. Selektor projektu w górnej belce przełącza między projektami, tworzy nowy albo zaczyna osobną rozmowę bez projektu.

Co zostało sprawdzone, a co nie: [docs/STATUS.md](docs/STATUS.md). Jak to jest zbudowane: [docs/ARCHITEKTURA.md](docs/ARCHITEKTURA.md).

Interfejs jest po polsku, gdy system jest ustawiony po polsku, a w każdym innym przypadku po angielsku. W Desktop Mode liczy się język sesji KDE, w trybie gry język Steam. Jest czytany przy starcie, więc po zmianie uruchom aplikację ponownie. Zmienna `CLAUDE_OVERLAY_LANG=pl` lub `en` wymusza język.

## Instalacja

```bash
git clone https://github.com/wojen616/claude_ui_steamos.git
cd claude_ui_steamos
packaging/install.sh               # opcje: --desktop (ikona na pulpicie)  --autostart  --steam  --no-start  --no-restart (bez zamykania działającej aplikacji)
```

Bez `sudo` i bez zmian w partycji systemowej. Skrypt pobiera własnego Pythona i biblioteki (ok. 250 MB, na dysku ok. 850 MB) i sprawdza ich sumy kontrolne. Aktualizacje SteamOS niczego nie usuwają, bo wszystko leży w katalogu domowym:

| Co | Gdzie |
|---|---|
| Program | `~/.local/opt/claude-overlay` |
| Polecenie | `~/.local/bin/claude-overlay` |
| Rozmowy, załączniki, kopie | `~/.local/share/claude-overlay` (można przenieść w ustawieniach) |
| Ustawienia | `~/.config/claude-overlay/settings.json` |
| Log bez treści rozmów i kluczy | `~/.local/state/claude-overlay/claude-overlay.log` |

## Połączenie z Claude

### Plan Claude (domyślnie)

Jeśli na komputerze jest [Claude Code](https://code.claude.com/docs) zalogowany Twoim kontem claude.ai, aplikacja sama go wykryje i niczego nie trzeba ustawiać. W przeciwnym razie uruchom w terminalu `claude`, wpisz `/login`, a potem w aplikacji wybierz **Ustawienia → Claude → Sprawdź ponownie**.

- Rozmowy zużywają ten sam limit co claude.ai i Claude Code. Wykorzystanie widać w panelu kontekstu.
- Domyślny model to Sonnet 5.6. Opus i Fable zużywają limit szybciej.
- Aplikacja uruchamia niezmieniony program `claude` i nie ma dostępu do logowania. Domyślnie działa on bez narzędzi, więc nie czyta plików i nie wykonuje poleceń.
- **Dostęp do plików i poleceń** włączysz w **Ustawienia → Dostęp**. „Pytaj przed zmianami” pokazuje w rozmowie każdą zmianę pliku i większość poleceń do zatwierdzenia; „Pełny, bez pytania” pozwala na wszystko. Dotyczy tylko modeli „plan”. Czytane pliki trafiają do Anthropic.
- To rozwiązanie do własnego użytku. Anthropic nie pozwala udostępniać innym aplikacji, która korzysta z ich logowania do planu; do tego służy klucz API.

### Klucz API (opcjonalnie)

1. Utwórz klucz w [Claude Console](https://platform.claude.com/settings/keys).
2. Wklej go w **Ustawienia → Claude → Zapisz i sprawdź**.

Klucz trafia do systemowego magazynu haseł (KWallet lub inny Secret Service). Gdy magazyn jest niedostępny, klucz żyje tylko do zamknięcia aplikacji; nigdy nie ląduje w pliku. Zamiast klucza można użyć zmiennej `ANTHROPIC_API_KEY` albo `ant auth login` ([ant CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)).

API jest rozliczane osobno, za zużyte tokeny, na koncie w Console. Zalogowanie do claude.ai nie daje dostępu tej aplikacji. Zużycie rozmowy widać w panelu kontekstu.

Wśród modeli API Claude Opus 5.6 wymaga w organizacji 30-dniowej retencji danych. Przy zerowej retencji wybierz Claude Opus 5.5. Domyślnie włączony jest też **model zastępczy**: gdy filtr bezpieczeństwa odrzuci zapytanie, API ponawia je na innym modelu (Ustawienia → Claude).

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

## Zadania w projektach

W projekcie główny czat służy do rozmowy i rozdzielania pracy. Claude zleca każde zadanie do osobnego wątku (najwyżej 5 z jednej odpowiedzi, pracują jednocześnie), a ty możesz w tym czasie pisać dalej. Po skończeniu wątek dopisuje do głównego czatu krótki wynik z przyciskiem **Otwórz wątek**. Prośby o zgodę pojawiają się w wątku, a powiadomienie prowadzi do niego. Po zatrzymaniu lub błędzie wynik nie wraca. Gdy Claude zleci nowe zadanie z wnętrza wątku, otworzy się ono jako kolejny wątek głównego czatu, a w czacie pojawi się informacja, skąd przyszło. Wątek otwarty w ten sposób nie zleci następnych, dopóki czegoś w nim nie napiszesz.

Każdy wątek to osobna sesja, więc zadania w projekcie szybciej zużywają limit planu.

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

Przy modelach z planu kółko obok przycisku modelu pokazuje, ile bieżącej 5-godzinnej sesji już wykorzystano. Kliknięcie (albo **Ustawienia → Użycie**) otwiera limity sesji i tygodniowe, czasy resetu i dodatkowe użycie. To te same dane co `/usage` w Claude Code, a ich pobranie nie zużywa tokenów. Anthropic podaje procenty, nie liczbę tokenów.

## Codex (opcjonalnie)

Gdy w systemie jest zainstalowany i zalogowany OpenAI Codex CLI (`codex login`), aplikacja dodaje drugiego, niezależnego asystenta. Niczego nie instaluje, nie wymaga osobnego klucza API i nie czyta poświadczeń Codexa; rozmawia z `codex app-server`. Wyłącznik: **Ustawienia → Codex**.

### Okno Codexa

Otwiera je Ctrl+Alt+Space, przycisk w nagłówku, zasobnik albo `claude-overlay --codex`. Działa jak okno Claude: projekty (wspólne dla obu), foldery, przypinanie, ulubione, archiwum, wyszukiwanie, eksport, warianty odpowiedzi, wątki obok czatu, kolejka i wtrącenia, panel kontekstu; historia rozmów jest osobna. Do tego import sesji Codexa, katalog roboczy rozmowy i załączniki (obrazy i pliki tekstowe, bez PDF). Codex nie zna limitu długości odpowiedzi, więc nie ma tego pola. Rozmowy i wątki nie mają narzędzi: pracę na plikach robi Worker. Można je przypiąć do pełnego okna albo trzymać osobno, także na drugim monitorze; przypięcie nie przerywa odpowiedzi.

- **Chat**: rozmowa. Codex nie ma tu narzędzia do poleceń ani zapisu.
- **Prompt Workshop**: rozmowa zamieniana w gotowy prompt, z osobnym edytorem, wersjami i szablonami. „Send to Claude” tylko wpisuje tekst w pole Claude; uruchomienie trzeba wybrać osobno.
- **Panel „Ask Codex”**: zwijany panel nad polem wiadomości Claude, z osobną konsultacją dla każdego czatu (tryb Chat albo Prompt Workshop, zrzuty, wklejanie, pliki). Zwinięcie niczego nie przerywa; pasek pokazuje trwającą albo nieprzeczytaną odpowiedź.
- **Przekazanie promptu do Claude**: każdy blok ` ```prompt ` w odpowiedzi Codexa (w panelu i w oknie) dostaje przyciski **Wstaw do Claude** (do pola wiadomości, bez wysyłania), **Wyślij do Claude** (do wybranego czatu, z jego ustawieniami) i **Kopiuj**. Razem z nim idą prawdziwe pliki: zrzuty i załączniki, które dostał Codex przy tym zadaniu; każdy można podejrzeć, odznaczyć albo usunąć z zestawu. Po wysłaniu promptu wcześniejsze pliki są przy następnych w tej konsultacji odznaczone. **Nowe zadanie** zaczyna osobną konsultację.
- **Worker**: zadanie w osobnej sesji, z uprawnieniami: tylko odczyt, odczyt i testy albo zmiany w plikach. Gdy w Chat zlecisz pracę na plikach, terminalu lub Git, Codex zapyta o przełączenie; po zgodzie wiadomość, załączniki, folder i kontekst rozmowy trafiają do edytora Workera, a wysyłasz je sam.
  - **Jedna rozmowa, dowolny tryb**: między Chat, Prompt Workshop i Worker przełączasz się dowolnie wiele razy. Zadanie Workera zostaje w rozmowie jako karta ze stanem na żywo, zgodami i polem instrukcji, a pole wiadomości działa w trakcie i po zakończeniu. Raport (zmienione pliki, testy, problemy) staje się częścią rozmowy, więc Chat może go omówić, a następne zadanie zna ustalenia i to, co zrobiono; w długich rozmowach starsze wiadomości są skracane. Nic nie przełącza się samo.
  - **Poprawki się sumują**: zadania z jednej rozmowy biegną po kolei. Następne zaczyna od niezintegrowanych zmian poprzedniego (przeglądasz i nakładasz je razem) albo od plików już nałożonych, a jeszcze niezacommitowanych.
  - **Prośby o zgodę** mają trzy odpowiedzi: zezwól jednorazowo, zezwól na wszystko w tej rozmowie albo odrzuć. Pełna zgoda obejmuje wszystkie kolejne prośby tego jednego zadania (polecenia, zmiany plików, dodatkowe uprawnienia, narzędzia MCP, scalenie jego zmian), jest oznaczona tarczą i można ją cofnąć w każdej chwili. Obowiązuje do zamknięcia aplikacji; ponowione zadanie pyta od nowa. Zatwierdzone polecenie może działać poza sandboxem, więc pełną zgodę dawaj tylko zadaniom, którym ufasz. Konfiguracja Codexa się nie zmienia.
  - **Interrupt**: w widoku zadania jest pole wiadomości. Instrukcje trafiają do trwającej tury bez restartu; czego Codex nie zdąży przyjąć, idzie następną turą w tej samej sesji. Przy każdej widać, czy została przekazana. Zatrzymanie zadania to osobny przycisk.

### Claude zleca pracę Codexowi

Przy modelach z planu Claude dostaje narzędzia `codex_*`: stan i limity, zlecenie, status, wynik, lista, anulowanie, podgląd i scalenie zmian. Zadanie biegnie obok, a wynik wraca do rozmowy jako wiadomość; sam nie uruchamia żadnej odpowiedzi. Codex nie ma narzędzia do zlecania czegokolwiek, więc nie powstaje pętla. Przez klucz API Claude tych narzędzi nie dostaje.

Autonomia (Ustawienia → Codex):

| Poziom | Co startuje bez pytania |
|---|---|
| Ręczny | nic |
| Półautomatyczny (domyślny) | zadania tylko do odczytu w folderze projektu lub wskazanym przez Ciebie, konsultacje bez plików |
| Autonomiczny | także testy i zmiany w tych folderach |

Prośba Codexa o wyjście poza przyznane uprawnienia zawsze trafia do Ciebie. Trybu pełnego dostępu dla Codexa nie ma.

### Panel „Aktywność agentów”

Pokazuje, co robi Claude, co robi Codex, co czeka w kolejce i na zgodę. Zadanie można rozwinąć (dokładna treść wysłana do Codexa, działania, wynik), anulować, ponowić, przejrzeć diff, scalić albo odrzucić.

### Ograniczenia

- Sandbox Codexa blokuje sieć i zapis poza folderem zadania **z wyjątkiem `/tmp`**, który Codex zostawia otwarty.
- Zadanie z zapisem w izolacji wymaga repozytorium Git i startuje od ostatniego commita: nie widzi niezapisanych zmian (dostaje ich listę).
- Scalenie odmawia, gdy te pliki masz zmienione poza Gitem, gdy zmiany wychodzą poza zakres albo się nie nakładają. Aplikacja nie commituje.
- Rezerwacja plików blokuje narzędziom Claude `Edit` i `Write` zapis w zarezerwowanych plikach, ale nie obejmuje poleceń powłoki.
- Limity to tylko to, co zwraca Codex; brakujące wartości są jako N/A.
- Treść wysłana do Codexa i pliki, które czyta, trafiają do OpenAI.
- Sesje z aplikacji widać też w historii samego Codexa.
- W trybie gry okno Codexa jest pełnoekranowe i nie da się go przypiąć; skrótu globalnego tam nie ma.

## Code review przez Codexa

Gdy Claude skończy pracę, która dotykała plików, pod odpowiedzią pojawia się przycisk **Review przez Codex** (tylko przy włączonym module i zainstalowanym Codexie). Nic nie rusza, dopóki go nie naciśniesz. Codex pracuje w sandboxie tylko do odczytu, bez sieci i bez zatwierdzeń, więc nie może zmienić projektu. Raport pojawia się pod odpowiedzią, z podziałem na priorytety, i zostaje w rozmowie. Zaznacz uwagi, naciśnij **Zleć poprawki Claude**, a potem uruchom review ponownie.

Na liście czatów widać, co dzieje się z każdym review (zlecone, w toku, OK, liczba uwag, błąd, poprawki w toku, do weryfikacji, anulowane), także w czatach, których nie oglądasz. Nieprzeczytany wynik jest wyróżniony, dopóki nie zobaczysz raportu, kliknięcie oznaczenia otwiera raport, a filtr nad listą zawęża ją do trwających, nieprzeczytanych albo wymagających uwagi.

## Pamięć wątku i linki

Codex w Ask Codex i Prompt Workshop wie, co w tym wątku zlecono Claude, co z tego wyszło, jakie uwagi dało review i co postanowiłeś, więc nie zleca ponownie wykonanej pracy. Przycisk ⓘ pokazuje tę pamięć i pozwala ją wyczyścić. Trafia ona do OpenAI razem z Twoimi wiadomościami.

Adresy WWW i e-mail oraz istniejące ścieżki w rozmowach, raportach i logach są klikalne i otwierają się w domyślnych aplikacjach systemu; `src/main.ts:125:8` otwiera edytor w tym miejscu. Programów aplikacja w ten sposób nie uruchamia, tylko pokazuje ich folder. Prawy przycisk kopiuje adres lub ścieżkę.

Żeby odróżnić zmiany Claude od Twoich, aplikacja przed każdą turą z dostępem do plików i po niej kopiuje pliki projektu do własnego katalogu danych (w Twoim repozytorium nic nie zapisuje). Nie da się tego zrobić dla katalogu domowego, bardzo dużych folderów i pracy wykonanej przy wyłączonym Codexie; raport wtedy to napisze. Treść rozmowy i zmiany trafiają do OpenAI.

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

Z terminala lub własnego skrótu: `claude-overlay --toggle | --mini | --new | --screenshot | --look | --codex | --full | --quit`.

### Claude widzi ekran

- **Poproś zdaniem**, np. „zobacz na ekran, co tu robić?”. Claude poprosi aplikację o zrzut i dopiero wtedy odpowie. Wyłącznik: Ustawienia → Claude.
- **Ikona oka** przy polu wiadomości dołącza świeży zrzut do każdej wiadomości, aż ją wyłączysz lub zamkniesz aplikację.
- **Ctrl+Alt+S** robi zrzut i otwiera nakładkę z gotowym załącznikiem. Wcześniej był to Ctrl+Alt+Space, który teraz otwiera Codexa.

To pojedyncze zdjęcia. Nakładka chowa się na czas zrzutu, ale trafia na niego wszystko inne, co widać, także czat i powiadomienia. Zrzut trafia do Anthropic i zostaje w historii rozmowy. Przy kilku monitorach aplikacja bierze ten z nakładką, a gdy nakładka jest ukryta, wszystkie.

## Steam i kontroler

- **Dodanie do biblioteki**: Ustawienia → Nakładka → „Dodaj do Steam”, `install.sh --steam` albo w Steam: Gry → Dodaj grę spoza Steam → Claude Overlay.
- **Kontroler**: uruchom aplikację ze Steam z układem „Gamepad”. A zatwierdza, B cofa, X przechodzi do pola tekstowego, Y otwiera klawiaturę ekranową, Start wysyła, LB/RB zmieniają rozmowę, LT/RT i prawa gałka przewijają. Mapowanie zmienisz w ustawieniach.
- **Bez Steam w Desktop Mode** działa układ pulpitowy: D-pad jako strzałki, A jako Enter, B jako Esc.
- **Dotyk**: Ustawienia → Wygląd → Gęstość „Dotykowa”.
- **Tryb gry (gamescope)**: aplikacja działa jako osobne okno pełnoekranowe. Nakładki nad grą tam nie ma, bo gamescope nie udostępnia programom skrótów globalnych ani warstw.

## Autostart

Ustawienia → Nakładka → „Uruchamiaj z sesją Desktop Mode” albo `install.sh --autostart`.

## Aktualizacja i odinstalowanie

```bash
packaging/install.sh               # z nowszych źródeł: podmienia program, dane zostają
packaging/uninstall.sh             # usuwa program, zostawia rozmowy i ustawienia
packaging/uninstall.sh --purge     # usuwa także rozmowy, ustawienia i klucz API
```

`uninstall.sh` znajdziesz też w `~/.local/opt/claude-overlay/app/packaging/`.

## Gdy coś nie działa

- **Skrót nie reaguje**: Ustawienia → Skróty pokazuje, czy jest aktywny i kto go zajął.
- **Nakładka chowa się pod grą**: aktywne okno pełnoekranowe zasłania okna bez fokusu; `Ctrl+Space` przywołuje nakładkę z powrotem.
- **„Claude Code nie jest zalogowany”**: uruchom `claude` w terminalu i wpisz `/login`.
- **Klucz znika po restarcie**: magazyn haseł był zablokowany; odblokuj KWallet i zapisz klucz ponownie.
- **Inne problemy**: Ustawienia → Diagnostyka oraz log.

## Praca nad kodem

```bash
uv venv --python 3.13 .dev/venv
uv pip install --python .dev/venv/bin/python -r packaging/requirements.txt pytest
.dev/venv/bin/python -m claude_overlay --verbose
tests/run_all.sh                   # izolowane sesje KWin, nie dotykają pulpitu ani danych
```
