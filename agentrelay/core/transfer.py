"""Eksport, import i kopie zapasowe."""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import sqlite3
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path

from . import db
from .. import legacy
from ..i18n import STRINGS, tr
from .media import BadFile, Media
from .store import Store

log = logging.getLogger(__name__)
FORMAT = "agentrelay/1"
OLD_FORMATS = (legacy.EXPORT_FORMAT,)  # eksporty z Claude Overlay wczytujemy tak samo
WHO = {"user": tr("export.you"), "assistant": "Claude"}
# Eksport z jednego języka musi dać się zaimportować w drugim.
USER_NAMES = tuple(STRINGS["export.you"])
MAX_IMPORT = 512 * 1024 * 1024


def safe_name(title: str) -> str:
    return re.sub(r"[^\w\- ]+", "", title).strip()[:80] or tr("export.file_name")


def export_text(store: Store, cid: str, markdown: bool) -> str:
    conv = store.conversation(cid)
    stamp = lambda t: datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M")
    out = [f"# {conv['title']}" if markdown else conv["title"], "",
           f"{'*' if markdown else ''}{tr('export.dates', created=stamp(conv['created_at']), updated=stamp(conv['updated_at']))}{'*' if markdown else ''}", ""]
    for m in store.thread(cid):
        if m["kind"] == "continue":
            continue
        who = "Codex" if m["role"] == "assistant" and conv["module"] == "codex" else WHO[m["role"]]
        head = f"{who} · {stamp(m['created_at'])}" + (f" · {m['model']}" if m["model"] and m["role"] == "assistant" else "")
        out += [f"## {head}" if markdown else f"--- {head} ---", ""]
        out += [f"{'- 📎 ' if markdown else tr('export.attachment') + ' '}{a['name']} ({a['size']} B)" for a in m["attachments"]]
        out += ([""] if m["attachments"] else []) + [m["text"], ""]
        if m["status"] in ("interrupted", "stopped", "error"):
            out += [f"*{tr('export.incomplete')}*" if markdown else tr("export.incomplete"), ""]
    return "\n".join(out)


def export_json(store: Store, media: Media, cids: list[str]) -> str:
    def one(cid: str) -> dict:
        conv = store.conversation(cid)
        messages = []
        for m in store.thread(cid):
            messages.append({k: m[k] for k in ("role", "kind", "text", "thinking", "status", "stop_reason", "model", "usage", "created_at")}
                            | {"attachments": [{"name": a["name"], "data": media.b64(a)} for a in m["attachments"]]})
        return {"title": conv["title"], "model": conv["model"], "module": conv["module"], "created_at": conv["created_at"], "updated_at": conv["updated_at"], "messages": messages}

    convs = []
    for cid in cids:
        shown = [m["id"] for m in store.thread(cid)]
        # Wątek z ukrytego wariantu przypinamy do końca eksportowanej gałęzi, żeby nie przepadł.
        threads = [one(t["id"]) | {"anchor": shown.index(t["anchor_id"]) if t["anchor_id"] in shown else len(shown) - 1} | ({"done": True} if t["done"] else {}) for t in store.threads(cid)]
        convs.append(one(cid) | ({"threads": threads} if threads else {}))
    return json.dumps({"format": FORMAT, "conversations": convs}, ensure_ascii=False, indent=1)


def _iso(value: object) -> float:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return time.time()


def _parse(raw: str, name: str) -> list[dict]:
    """Rozpoznaje eksport własny, eksport danych z claude.ai oraz nasz Markdown."""
    try:
        data = json.loads(raw)
    except ValueError:
        return [_parse_markdown(raw, name)]
    if isinstance(data, dict) and data.get("format") in (FORMAT, *OLD_FORMATS):
        return data["conversations"]
    if isinstance(data, dict) and "chat_messages" in data:
        data = [data]
    if isinstance(data, list) and all(isinstance(c, dict) and "chat_messages" in c for c in data):
        result = []
        for c in data:
            messages = []
            for m in c["chat_messages"]:
                text = m.get("text") or "\n\n".join(b.get("text", "") for b in m.get("content") or [] if b.get("type") == "text")
                files = [{"name": a.get("file_name") or tr("import.attachment_name"), "data": base64.b64encode(a["extracted_content"].encode()).decode()}
                         for a in m.get("attachments") or [] if a.get("extracted_content")]
                if text or files:
                    messages.append({"role": "user" if m.get("sender") == "human" else "assistant", "text": text,
                                     "attachments": files, "created_at": _iso(m.get("created_at"))})
            if messages:
                result.append({"title": c.get("name") or tr("import.claude_ai"), "messages": messages,
                               "created_at": _iso(c.get("created_at")), "updated_at": _iso(c.get("updated_at"))})
        return result
    raise ValueError(tr("import.bad_json"))


def _parse_markdown(raw: str, name: str) -> dict:
    title = re.match(r"#\s+(.+)", raw)
    parts = re.split(rf"^## ({'|'.join(USER_NAMES)}|Claude|Codex) · (\d{{4}}-\d\d-\d\d \d\d:\d\d)[^\n]*\n", raw, flags=re.M)
    if len(parts) < 4:
        raise ValueError(tr("import.bad_markdown"))
    messages = [{"role": "user" if who in USER_NAMES else "assistant", "text": text.strip(), "created_at": _iso(when)}
                for who, when, text in zip(parts[1::3], parts[2::3], parts[3::3])]
    return {"title": title[1].strip() if title else name, "messages": messages, "module": "codex" if "Codex" in parts[1::3] else "claude"}


def import_file(store: Store, media: Media, path: Path) -> list[str]:
    if path.stat().st_size > MAX_IMPORT:
        raise ValueError(tr("import.too_large"))
    if zipfile.is_zipfile(path):  # paczka eksportu z claude.ai
        with zipfile.ZipFile(path) as z:
            info = next((i for i in z.infolist() if i.filename.rsplit("/", 1)[-1] == "conversations.json"), None)
            if not info or info.file_size > MAX_IMPORT:
                raise ValueError(tr("import.no_conversations"))
            raw = z.read(info).decode("utf-8")
    else:
        raw = path.read_text("utf-8")
    ids = []
    convs = _parse(raw, path.stem)
    def add(conv: dict, store: Store, **thread: str) -> tuple[str, list[str]]:
            now = time.time()
            cid = store.create_conversation(model=conv.get("model"), **thread)["id"]
            parent, added = None, []
            for m in conv["messages"]:
                if m["role"] not in WHO:
                    raise ValueError(tr("import.bad_role"))
                atts = []
                for a in m.get("attachments") or []:
                    try:
                        atts.append(media.add_bytes(base64.b64decode(a["data"], validate=True), a["name"])["id"])
                    except BadFile as exc:
                        log.warning("Import: pominięto załącznik (%s)", type(exc).__name__)
                status = m.get("status") if m.get("status") in ("done", "stopped", "interrupted", "error") else "done"
                parent = store.add_message(cid, m["role"], str(m.get("text") or ""), parent, atts, status=status, thinking=str(m.get("thinking") or ""),
                                           kind=m["kind"] if m.get("kind") in ("continue", "report", "relay") else "normal", model=m.get("model"),
                                           stop_reason=m.get("stop_reason"), usage=m.get("usage") if isinstance(m.get("usage"), dict) else None,
                                           created_at=float(m.get("created_at") or now))["id"]
                added.append(parent)
            store.con.execute("UPDATE conversations SET title=?,title_auto=0,created_at=?,updated_at=? WHERE id=?",
                              (str(conv.get("title") or "Import")[:200], conv.get("created_at") or now, conv.get("updated_at") or now, cid))
            return cid, added

    with store.tx():  # wszystko albo nic
        for conv in convs:
            own = store.view("codex" if conv.get("module") == "codex" else "claude")
            cid, added = add(conv, own)
            ids.append(cid)
            for t in conv.get("threads") or []:
                if added:
                    thread, _ = add(t, own, thread_of=cid, anchor_id=added[max(0, min(int(t.get("anchor", 0)), len(added) - 1))])
                    if t.get("done"):  # dopiero po wiadomościach, bo one zdejmują oznaczenie
                        store.set_done(thread, True)
    return ids


# ---- kopie zapasowe ----------------------------------------------------------
def backup(store: Store, media: Media, target: Path) -> Path:
    """Spójna migawka bazy (SQLite backup API) razem z załącznikami, w jednym pliku ZIP."""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".part")
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        snapshot = Path(tmp) / "history.sqlite3"
        # Osobne połączenie, żeby kopia nie blokowała zapisu trwających odpowiedzi.
        src, dst = sqlite3.connect(store.path), sqlite3.connect(snapshot)
        try:
            src.backup(dst)
            files = dst.execute("SELECT DISTINCT sha,ext FROM attachments").fetchall()
        finally:
            src.close()
            dst.close()
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(snapshot, "history.sqlite3")
            for sha, ext in files:
                f = media.root / sha[:2] / f"{sha}.{ext}"
                if f.exists():
                    z.write(f, f"attachments/{sha[:2]}/{f.name}", zipfile.ZIP_DEFLATED if ext == "txt" else zipfile.ZIP_STORED)
    partial.chmod(0o600)
    os.replace(partial, target)
    return target


def auto_backup(store: Store, media: Media, keep: int) -> Path | None:
    directory = store.directory / "backups"
    target = directory / f"auto-{datetime.now():%Y-%m-%d}.zip"
    if target.exists() or not store._one("SELECT 1 FROM messages LIMIT 1"):
        return None
    backup(store, media, target)
    for old in sorted(directory.glob("auto-*.zip"))[:-int(keep)]:
        old.unlink()
    return target


def unpack_backup(source: Path, target: Path) -> None:
    """Rozpakowuje i sprawdza kopię w pustym katalogu `target`; nie rusza bieżących danych."""
    allowed = re.compile(r"history\.sqlite3|attachments/[0-9a-f]{2}/[0-9a-f]{64}\.[a-z]{3,4}")
    if not zipfile.is_zipfile(source):
        raise ValueError(tr("backup.not_backup"))
    with zipfile.ZipFile(source) as z:
        names = z.namelist()
        if "history.sqlite3" not in names or not all(allowed.fullmatch(n) for n in names):
            raise ValueError(tr("backup.unexpected"))
        z.extractall(target)
    db.check_file(target / "history.sqlite3")
    con = sqlite3.connect(target / "history.sqlite3", isolation_level=None)
    try:  # praca czekająca w chwili robienia kopii nie może po przywróceniu ruszyć sama
        if con.execute("SELECT 1 FROM sqlite_master WHERE name='waits'").fetchone():
            con.execute("DELETE FROM waits")
        for table in ("tasks", "codex_tasks"):  # kopia sprzed przebudowy ma jeszcze dawną nazwę
            if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                con.execute(f"UPDATE {table} SET status='paused', stage='restored', resume_at=NULL WHERE status IN ('queued','rate_limited')")
    finally:
        con.close()
