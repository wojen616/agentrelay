# AgentRelay — dokument postępu przebudowy

Branch: `refactor/agentrelay`. Bez push, merge i wydania.

## Stan etapów
- [x] 1. Audyt, branch, testy bazowe, pomiary „przed”
- [ ] 2. Rebranding, ścieżki, instalacja, migracja
- [ ] 3. Adaptery dostawców i wykrywanie możliwości
- [ ] 4. Role, profile, uprawnienia, wspólny kontekst
- [ ] 5. Task Manager niezależny od dostawcy
- [ ] 6. Zdarzenia, wyniki, artefakty, konsultant
- [ ] 7. UI, Task Center, ustawienia, powiadomienia, usunięcie obsługi pada
- [ ] 8. Projekty i współpraca agentów
- [ ] 9. Optymalizacja, testy, dokumentacja

## Audyt (stan wyjściowy, commit 92ba093)
- Python 3.13 + PySide6/QtWebEngine, frontend z modułów ES bez budowania, SQLite (11 migracji).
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
