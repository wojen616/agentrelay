"""Połączenie SQLite, schemat i migracje."""
from __future__ import annotations

import logging
import sqlite3
import tempfile
import unicodedata
import zipfile
from pathlib import Path

from ..i18n import tr

log = logging.getLogger(__name__)

# Każdy element to jedna migracja; PRAGMA user_version = liczba zastosowanych.
MIGRATIONS = ["""
CREATE TABLE projects(
  id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
  instructions TEXT NOT NULL DEFAULT '', context TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE folders(id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE attachments(
  id TEXT PRIMARY KEY, sha TEXT NOT NULL, ext TEXT NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL,
  mime TEXT NOT NULL, size INTEGER NOT NULL, width INTEGER, height INTEGER, created_at REAL NOT NULL);
CREATE TABLE project_files(
  project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  attachment_id TEXT NOT NULL REFERENCES attachments(id), position INTEGER NOT NULL,
  PRIMARY KEY(project_id, attachment_id));
CREATE TABLE conversations(
  id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', title_auto INTEGER NOT NULL DEFAULT 1,
  project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
  folder_id TEXT REFERENCES folders(id) ON DELETE SET NULL,
  model TEXT, params TEXT NOT NULL DEFAULT '{}', leaf_id TEXT,
  pinned INTEGER NOT NULL DEFAULT 0, favorite INTEGER NOT NULL DEFAULT 0, archived INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, updated_at REAL NOT NULL, opened_at REAL NOT NULL);
CREATE INDEX conversations_updated ON conversations(updated_at DESC);
-- Wiadomości tworzą drzewo: edycja lub ponowienie dodaje rodzeństwo zamiast kasować historię.
CREATE TABLE messages(
  id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  parent_id TEXT REFERENCES messages(id) ON DELETE CASCADE,
  role TEXT NOT NULL CHECK(role IN ('user','assistant')), kind TEXT NOT NULL DEFAULT 'normal',
  text TEXT NOT NULL DEFAULT '', thinking TEXT NOT NULL DEFAULT '', blocks TEXT,
  status TEXT NOT NULL DEFAULT 'done', stop_reason TEXT, error TEXT, model TEXT, usage TEXT,
  prefix_hash TEXT, created_at REAL NOT NULL);
CREATE INDEX messages_conversation ON messages(conversation_id, created_at);
CREATE INDEX messages_parent ON messages(parent_id);
CREATE TABLE message_attachments(
  message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
  attachment_id TEXT NOT NULL REFERENCES attachments(id), position INTEGER NOT NULL,
  PRIMARY KEY(message_id, position));
CREATE INDEX message_attachments_att ON message_attachments(attachment_id);
CREATE TABLE drafts(key TEXT PRIMARY KEY, text TEXT NOT NULL, attachments TEXT NOT NULL, updated_at REAL NOT NULL);
-- „ł” nie rozkłada się na literę i znak, więc remove_diacritics go nie obejmuje; zamieniamy je sami.
CREATE VIRTUAL TABLE messages_fts USING fts5(text, content='messages', content_rowid='rowid',
  tokenize="unicode61 remove_diacritics 2", prefix='2 3');
CREATE TRIGGER messages_ai AFTER INSERT ON messages BEGIN
  INSERT INTO messages_fts(rowid, text) VALUES (new.rowid, replace(replace(new.text,'ł','l'),'Ł','L')); END;
CREATE TRIGGER messages_ad AFTER DELETE ON messages BEGIN
  INSERT INTO messages_fts(messages_fts, rowid, text) VALUES('delete', old.rowid, replace(replace(old.text,'ł','l'),'Ł','L')); END;
CREATE TRIGGER messages_au AFTER UPDATE OF text ON messages BEGIN
  INSERT INTO messages_fts(messages_fts, rowid, text) VALUES('delete', old.rowid, replace(replace(old.text,'ł','l'),'Ł','L'));
  INSERT INTO messages_fts(rowid, text) VALUES (new.rowid, replace(replace(new.text,'ł','l'),'Ł','L')); END;
""", """
-- Wątek to rozmowa poboczna: zna główny czat do wiadomości anchor_id, ale niczego do niego nie dopisuje.
ALTER TABLE conversations ADD COLUMN thread_of TEXT REFERENCES conversations(id) ON DELETE CASCADE;
ALTER TABLE conversations ADD COLUMN anchor_id TEXT;
CREATE INDEX conversations_thread ON conversations(thread_of);
""", """
-- Folder z plikami projektu: katalog roboczy Claude w jego rozmowach (przy włączonym dostępie do plików).
ALTER TABLE projects ADD COLUMN folder TEXT NOT NULL DEFAULT '';
""", """
-- Wątek z zadaniem zleconym przez Claude (task) i wiadomość z jego wynikiem w głównym czacie (ref = id wątku).
ALTER TABLE conversations ADD COLUMN task INTEGER NOT NULL DEFAULT 0;
ALTER TABLE messages ADD COLUMN ref TEXT;
""", """
-- Wątek ręcznie oznaczony przez użytkownika jako zakończony; nowa praca w nim zdejmuje oznaczenie.
ALTER TABLE conversations ADD COLUMN done INTEGER NOT NULL DEFAULT 0;
""", """
-- Praca czekająca na odnowienie limitu. Wiersz żyje, aż wznowiona odpowiedź się uda, więc przetrwa też wyłączenie
-- komputera w trakcie. resume_at = czas zegarowy; NULL: użytkownik anulował wznawianie, zostaje tylko ręczne.
CREATE TABLE waits(
  conversation_id TEXT PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
  message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
  resume_at REAL, reason TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  tasks TEXT NOT NULL DEFAULT '[]', queue TEXT NOT NULL DEFAULT '[]');
""", """
-- Dlaczego wątek czeka na użytkownika (pytanie, błąd, limit, przerwanie); pusty: nie czeka.
ALTER TABLE conversations ADD COLUMN attention TEXT NOT NULL DEFAULT '';
""", """
-- Moduł Codex ma własną historię; z rozmowami Claude łączy ją tylko projekt i opcjonalne odnośniki.
-- kind: chat | workshop | task (sesja robocza zadania). thread_id: identyfikator sesji po stronie Codexa.
CREATE TABLE codex_chats(
  id TEXT PRIMARY KEY, kind TEXT NOT NULL DEFAULT 'chat', thread_id TEXT, title TEXT NOT NULL DEFAULT '',
  project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
  cwd TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '', effort TEXT NOT NULL DEFAULT '',
  pinned INTEGER NOT NULL DEFAULT 0, draft TEXT NOT NULL DEFAULT '{}', prompt TEXT NOT NULL DEFAULT '',
  tokens TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE codex_messages(
  id TEXT PRIMARY KEY, chat_id TEXT NOT NULL REFERENCES codex_chats(id) ON DELETE CASCADE,
  turn_id TEXT, role TEXT NOT NULL, text TEXT NOT NULL DEFAULT '', thinking TEXT NOT NULL DEFAULT '',
  ops TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'done', error TEXT, model TEXT, effort TEXT,
  usage TEXT, attachments TEXT NOT NULL DEFAULT '[]', created_at REAL NOT NULL);
CREATE INDEX codex_messages_chat ON codex_messages(chat_id, created_at);
-- Wersje gotowych promptów (template=0) i zapisane szablony (template=1).
CREATE TABLE codex_prompts(
  id TEXT PRIMARY KEY, chat_id TEXT REFERENCES codex_chats(id) ON DELETE CASCADE,
  title TEXT NOT NULL DEFAULT '', text TEXT NOT NULL, template INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL);
-- Zadania delegowane. spec: treść zlecenia (JSON), result: ustrukturyzowany wynik, sent: dokładnie to, co dostał Codex.
CREATE TABLE codex_tasks(
  id TEXT PRIMARY KEY, title TEXT NOT NULL, spec TEXT NOT NULL, status TEXT NOT NULL,
  source TEXT NOT NULL, priority INTEGER NOT NULL DEFAULT 0,
  conversation_id TEXT REFERENCES conversations(id) ON DELETE SET NULL,
  chat_id TEXT REFERENCES codex_chats(id) ON DELETE SET NULL,
  stage TEXT NOT NULL DEFAULT '', sent TEXT NOT NULL DEFAULT '', result TEXT, error TEXT,
  repo TEXT NOT NULL DEFAULT '', worktree TEXT NOT NULL DEFAULT '', branch TEXT NOT NULL DEFAULT '',
  base TEXT NOT NULL DEFAULT '', integration TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
  usage TEXT, attempts INTEGER NOT NULL DEFAULT 0, delivered INTEGER NOT NULL DEFAULT 0, resume_at REAL,
  created_at REAL NOT NULL, started_at REAL, finished_at REAL);
CREATE INDEX codex_tasks_status ON codex_tasks(status);
""", """
-- Codex dostaje te same rozmowy co Claude (drzewo wariantów, wątki, foldery, archiwum, szukanie); rozdziela je kolumna `module`.
ALTER TABLE conversations ADD COLUMN module TEXT NOT NULL DEFAULT 'claude';
-- Tylko Codex: katalog roboczy wybrany dla rozmowy, tryb (chat | workshop), prompt z warsztatu i zużycie kontekstu sesji.
ALTER TABLE conversations ADD COLUMN cwd TEXT NOT NULL DEFAULT '';
ALTER TABLE conversations ADD COLUMN mode TEXT NOT NULL DEFAULT 'chat';
ALTER TABLE conversations ADD COLUMN prompt TEXT NOT NULL DEFAULT '';
ALTER TABLE conversations ADD COLUMN tokens TEXT;
CREATE INDEX conversations_module ON conversations(module, updated_at DESC);
-- Sesja i tura Codexa, w których powstała odpowiedź: z nich wznawiamy lub rozgałęziamy rozmowę.
ALTER TABLE messages ADD COLUMN session TEXT;
ALTER TABLE messages ADD COLUMN turn_id TEXT;
CREATE INDEX messages_session ON messages(session) WHERE session IS NOT NULL;
ALTER TABLE folders ADD COLUMN module TEXT NOT NULL DEFAULT 'claude';

INSERT INTO conversations(id,title,project_id,model,params,pinned,created_at,updated_at,opened_at,module,cwd,mode,prompt,tokens)
  SELECT id,title,project_id,NULLIF(model,''),CASE WHEN effort!='' THEN json_object('effort',effort) ELSE '{}' END,pinned,created_at,updated_at,
         updated_at,'codex',cwd,kind,prompt,tokens FROM codex_chats WHERE kind!='task';
INSERT INTO messages(id,conversation_id,parent_id,role,text,thinking,status,error,model,usage,created_at,session,turn_id)
  SELECT m.id,m.chat_id,LAG(m.id) OVER (PARTITION BY m.chat_id ORDER BY m.created_at,m.rowid),m.role,m.text,m.thinking,m.status,m.error,NULLIF(m.model,''),
         CASE WHEN m.usage IS NOT NULL THEN json_object(
           'input_tokens',max(0,coalesce(json_extract(m.usage,'$.inputTokens'),0)-coalesce(json_extract(m.usage,'$.cachedInputTokens'),0)),
           'cache_read_input_tokens',coalesce(json_extract(m.usage,'$.cachedInputTokens'),0),
           'output_tokens',coalesce(json_extract(m.usage,'$.outputTokens'),0)) END,
         m.created_at,CASE WHEN m.role='assistant' AND m.turn_id IS NOT NULL THEN c.thread_id END,m.turn_id
  FROM codex_messages m JOIN codex_chats c ON c.id=m.chat_id WHERE c.kind!='task' ORDER BY m.created_at,m.rowid;
UPDATE conversations SET leaf_id=(SELECT id FROM messages m WHERE m.conversation_id=conversations.id ORDER BY m.created_at DESC,m.rowid DESC LIMIT 1)
  WHERE module='codex';
INSERT INTO message_attachments
  SELECT m.id,j.value,j.key FROM codex_messages m JOIN codex_chats c ON c.id=m.chat_id, json_each(m.attachments) j
  WHERE c.kind!='task' AND j.value IN (SELECT id FROM attachments);
INSERT OR REPLACE INTO drafts
  SELECT id,coalesce(json_extract(draft,'$.text'),''),coalesce(json_extract(draft,'$.attachments'),'[]'),updated_at FROM codex_chats
  WHERE kind!='task' AND draft NOT IN ('{}','');
-- Wersje promptów wskazują teraz rozmowę, nie dawną tabelę Codexa.
CREATE TABLE codex_prompts_new(
  id TEXT PRIMARY KEY, chat_id TEXT REFERENCES conversations(id) ON DELETE CASCADE,
  title TEXT NOT NULL DEFAULT '', text TEXT NOT NULL, template INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL);
INSERT INTO codex_prompts_new SELECT * FROM codex_prompts WHERE chat_id IS NULL OR chat_id IN (SELECT id FROM conversations);
DROP TABLE codex_prompts;
ALTER TABLE codex_prompts_new RENAME TO codex_prompts;
-- W codex_chats zostają tylko sesje robocze zadań Workera.
DELETE FROM codex_chats WHERE kind!='task';
""", """
-- Konsultacja z Codexem w panelu okna Claude: do którego czatu Claude należy ('new': do jeszcze niezapisanego).
ALTER TABLE conversations ADD COLUMN consult_of TEXT;
CREATE INDEX conversations_consult ON conversations(consult_of) WHERE consult_of IS NOT NULL;
-- Przekazywanie gotowego promptu do Claude: wybór załączników i celu dla konkretnej wersji oraz ślad wysłania.
CREATE TABLE handoffs(
  message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE, block INTEGER NOT NULL,
  state TEXT NOT NULL DEFAULT '{}', sent_at REAL, sent_to TEXT,
  PRIMARY KEY(message_id, block));
""", """
-- Dodatkowe instrukcje dla działającego zadania Workera: treść i czy Codex ją już dostał.
ALTER TABLE codex_tasks ADD COLUMN instructions TEXT;
""", """
-- Migawki plików projektu przed turą Claude (before) i po niej (after): drzewa w osobnym repozytorium w katalogu stanu.
-- dirty: pliki z niezacommitowanymi zmianami sprzed tury; overlap: w folderze pracowała naraz inna rozmowa.
CREATE TABLE work_segments(
  conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  message_id TEXT NOT NULL, root TEXT NOT NULL DEFAULT '', before TEXT NOT NULL DEFAULT '', after TEXT NOT NULL DEFAULT '',
  dirty TEXT NOT NULL DEFAULT '[]', note TEXT NOT NULL DEFAULT '', overlap INTEGER NOT NULL DEFAULT 0,
  finished INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL);
CREATE INDEX work_segments_conversation ON work_segments(conversation_id);
-- Review Codexa przypięty do odpowiedzi Claude. report: uwagi w JSON; raw: odpowiedź, której nie dało się odczytać.
CREATE TABLE reviews(
  id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
  status TEXT NOT NULL, stage TEXT NOT NULL DEFAULT '', report TEXT, raw TEXT NOT NULL DEFAULT '', error TEXT, scope TEXT,
  prompt TEXT NOT NULL DEFAULT '', sent TEXT, model TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, finished_at REAL);
CREATE INDEX reviews_conversation ON reviews(conversation_id);
""", """
-- Status review na liście czatów: czy użytkownik widział raport i którą wiadomością zlecił poprawki.
ALTER TABLE reviews ADD COLUMN seen INTEGER NOT NULL DEFAULT 0;
ALTER TABLE reviews ADD COLUMN fix_message TEXT;
UPDATE reviews SET seen=1;
-- Pamięć Codexa: wątek (czat Claude), do którego należy rozmowa z Codexem. Odpięcie konsultacji go nie zdejmuje.
ALTER TABLE conversations ADD COLUMN memory_of TEXT;
CREATE INDEX conversations_memory ON conversations(memory_of) WHERE memory_of IS NOT NULL;
UPDATE conversations SET memory_of=consult_of WHERE module='codex' AND consult_of IS NOT NULL AND consult_of!='new';
UPDATE conversations SET memory_of=(SELECT h.sent_to FROM handoffs h JOIN messages m ON m.id=h.message_id
  WHERE m.conversation_id=conversations.id AND h.sent_to IS NOT NULL ORDER BY h.sent_at DESC LIMIT 1) WHERE module='codex' AND memory_of IS NULL;
-- Notatki Codexa z odpowiedzi (ops) i to, co z pamięci zna już jej sesja (sent).
ALTER TABLE messages ADD COLUMN memory TEXT;
ALTER TABLE handoffs ADD COLUMN sent_text TEXT;
CREATE TABLE memory_cleared(scope TEXT PRIMARY KEY, at REAL NOT NULL);
""", """
-- Role (dostawca, model, wysiłek, instrukcje) ustawione tylko dla projektu; JSON jak w ustawieniu `roles`.
ALTER TABLE projects ADD COLUMN roles TEXT NOT NULL DEFAULT '{}';
""", """
-- Zadania należą do aplikacji, nie do Codexa: każde ma dostawcę i rolę.
ALTER TABLE codex_tasks RENAME TO tasks;
ALTER TABLE tasks ADD COLUMN provider TEXT NOT NULL DEFAULT 'codex';
ALTER TABLE tasks ADD COLUMN role TEXT NOT NULL DEFAULT 'worker';
ALTER TABLE tasks ADD COLUMN effort TEXT NOT NULL DEFAULT '';
-- outcome: success | partial | failed | unknown; samo zakończenie nie oznacza sukcesu. question: na co czeka.
ALTER TABLE tasks ADD COLUMN outcome TEXT NOT NULL DEFAULT '';
ALTER TABLE tasks ADD COLUMN question TEXT NOT NULL DEFAULT '';
ALTER TABLE tasks ADD COLUMN heartbeat REAL;
ALTER TABLE tasks ADD COLUMN seen INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tasks ADD COLUMN pid TEXT NOT NULL DEFAULT '';
-- group_id: porównanie modeli; parent_id: przekazanie, przegląd i poprawki.
ALTER TABLE tasks ADD COLUMN group_id TEXT NOT NULL DEFAULT '';
ALTER TABLE tasks ADD COLUMN parent_id TEXT NOT NULL DEFAULT '';
UPDATE tasks SET seen=1, outcome=CASE WHEN status='completed' THEN 'success' ELSE '' END;
""", """
-- Historia zdarzeń zadań; `key` odrzuca powtórzone dostarczenie tego samego.
CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, task_id TEXT NOT NULL DEFAULT '',
                    data TEXT NOT NULL DEFAULT '{}', key TEXT UNIQUE, at REAL NOT NULL);
CREATE INDEX events_task ON events(task_id, seq);
-- Pliki, które zadanie naprawdę wytworzyło. `path` względny: kopia w katalogu danych; `source`: skąd pochodzi.
CREATE TABLE artifacts(id TEXT PRIMARY KEY, task_id TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL,
                       path TEXT NOT NULL, source TEXT NOT NULL DEFAULT '', size INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL);
CREATE INDEX artifacts_task ON artifacts(task_id);
""", """
-- Co już dopisano do rozmów: klucz (zadanie, próba, rodzaj raportu) zapisuje się razem z wiadomością.
CREATE TABLE deliveries(key TEXT PRIMARY KEY, at REAL NOT NULL);
-- Task Center filtruje i liczy w bazie, także przy tysiącach zadań.
CREATE INDEX tasks_created ON tasks(created_at DESC);
CREATE INDEX tasks_project ON tasks(json_extract(spec,'$.project'), created_at DESC);
CREATE INDEX tasks_undelivered ON tasks(delivered) WHERE delivered=0;
CREATE INDEX messages_card ON messages(ref) WHERE kind='task';
CREATE INDEX tasks_pending ON tasks(id) WHERE integration='pending';
""", """
-- Tekst do szukania w zadaniach, liczony przy zapisie: liczenie go przy szukaniu trwało sekundy przy tysiącach zadań.
CREATE TABLE task_search(id TEXT PRIMARY KEY, text TEXT NOT NULL) WITHOUT ROWID;
INSERT INTO task_search SELECT id, fold(id||' '||title||' '||coalesce(json_extract(spec,'$.goal'),'')||' '||
  coalesce(json_extract(result,'$.summary'),'')) FROM tasks;
CREATE TRIGGER task_search_added AFTER INSERT ON tasks BEGIN
  INSERT OR REPLACE INTO task_search VALUES(new.id, fold(new.id||' '||new.title||' '||coalesce(json_extract(new.spec,'$.goal'),'')||' '||
    coalesce(json_extract(new.result,'$.summary'),'')));
END;
CREATE TRIGGER task_search_changed AFTER UPDATE OF title, spec, result ON tasks BEGIN
  INSERT OR REPLACE INTO task_search VALUES(new.id, fold(new.id||' '||new.title||' '||coalesce(json_extract(new.spec,'$.goal'),'')||' '||
    coalesce(json_extract(new.result,'$.summary'),'')));
END;
CREATE TRIGGER task_search_removed AFTER DELETE ON tasks BEGIN
  DELETE FROM task_search WHERE id=old.id;
END;
""", """
-- Wyniki i pliki każdej próby zadania osobno: ponowienie nie kasuje poprzednich.
ALTER TABLE artifacts ADD COLUMN attempt INTEGER NOT NULL DEFAULT 0;
UPDATE artifacts SET attempt=coalesce((SELECT attempts FROM tasks WHERE tasks.id=artifacts.task_id), 0);
""", """
-- Każda próba zadania zostaje ze swoim raportem i sesją; rekord w `tasks` pokazuje tylko bieżącą.
CREATE TABLE task_attempts(task_id TEXT NOT NULL, attempt INTEGER NOT NULL, status TEXT NOT NULL, outcome TEXT NOT NULL DEFAULT '',
                           result TEXT, error TEXT, chat_id TEXT, provider TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
                           started_at REAL, finished_at REAL, PRIMARY KEY(task_id, attempt)) WITHOUT ROWID;
-- Wątki należą do projektu swojej rozmowy; dawne przeniesienia zostawiały je w poprzednim.
UPDATE conversations SET project_id=(SELECT p.project_id FROM conversations p WHERE p.id=conversations.thread_of) WHERE thread_of IS NOT NULL;
""", """
-- Raporty czekające, aż rozmowa skończy odpowiadać: przeżywają zamknięcie i kolejne próby zadania.
CREATE TABLE outbox(key TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                    task_id TEXT NOT NULL, body TEXT NOT NULL, at REAL NOT NULL);
""", """
-- Sposób izolacji jest częścią zlecenia. Starsze zadania powstały, gdy zapis zawsze szedł do osobnej kopii.
UPDATE tasks SET spec=json_set(spec,'$.isolation','worktree') WHERE json_extract(spec,'$.isolation') IS NULL;
""", """
-- Ustawienie odziedziczone przez rozmowę. Jawny wybór nadal ma pierwszeństwo w params.effort.
ALTER TABLE conversations ADD COLUMN default_effort TEXT;
"""
]


def fold(text: str | None) -> str:
    """Postać do porównań: bez wielkości liter i znaków diakrytycznych."""
    plain = unicodedata.normalize("NFKD", (text or "").casefold().replace("ł", "l"))
    return "".join(c for c in plain if not unicodedata.combining(c))


def connect(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.create_function("fold", 1, fold, deterministic=True)
    con.execute("PRAGMA journal_mode=WAL")
    # FULL: zatwierdzona wiadomość przetrwa także nagłe odcięcie zasilania.
    con.execute("PRAGMA synchronous=FULL")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=5000")
    _keep_previous(con, path)
    migrate(con)
    path.chmod(0o600)
    return con


def _keep_previous(con: sqlite3.Connection, path: Path) -> None:
    """Przed zmianą schematu istniejącej bazy zostawia jej kopię w `backups/` (do przywrócenia w Ustawieniach)."""
    version = con.execute("PRAGMA user_version").fetchone()[0]
    if not 0 < version < len(MIGRATIONS):
        return
    target = path.parent / "backups" / f"before-update-v{version}.zip"
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        snapshot = Path(tmp) / "history.sqlite3"
        copy = sqlite3.connect(snapshot)
        try:
            con.backup(copy)
        finally:
            copy.close()
        with zipfile.ZipFile(Path(tmp) / "copy.zip", "w", zipfile.ZIP_DEFLATED) as z:
            z.write(snapshot, "history.sqlite3")
        (Path(tmp) / "copy.zip").chmod(0o600)
        (Path(tmp) / "copy.zip").replace(target)


def migrate(con: sqlite3.Connection) -> None:
    version = con.execute("PRAGMA user_version").fetchone()[0]
    if version > len(MIGRATIONS):
        raise RuntimeError(tr("db.newer"))
    for number, script in enumerate(MIGRATIONS[version:], version + 1):
        log.info("Migracja bazy do wersji %d", number)
        con.executescript(f"BEGIN; {script} PRAGMA user_version={number}; COMMIT;")


def check_file(path: Path) -> None:
    """Rzuca ValueError, jeżeli plik nie jest zdrową bazą AgentRelay."""
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            if con.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError(tr("db.corrupt"))
            con.execute("SELECT count(*) FROM conversations").fetchone()
            if con.execute("PRAGMA user_version").fetchone()[0] > len(MIGRATIONS):
                raise ValueError(tr("db.backup_newer"))
        finally:
            con.close()
    except sqlite3.Error as exc:
        raise ValueError(tr("db.not_ours", detail=exc)) from exc
