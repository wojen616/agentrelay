"""Cykl życia zainstalowanej aplikacji jako osobnego procesu. Etapy: „pierwszy”, potem „po-restarcie” w nowej sesji."""
import json
import os
import shlex
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parents[1]), str(Path(__file__).parent)]
from fakeinput import FakeInput  # noqa: E402
from mock_api import serve  # noqa: E402

from claude_overlay.desktop.dbus import Bus  # noqa: E402

OUT = Path(os.environ["XDG_DATA_HOME"]).parent
DB = OUT / "data/claude-overlay/history.sqlite3"
APP = str(Path.home() / ".local/bin/claude-overlay")
bus, fake, server, n = Bus(), FakeInput(), serve(), 0
NAME = "org.claudeoverlay.Test"
bus.own(NAME)
bus.start()
got = []
bus.expose("TestReport", got.append)
os.environ.setdefault("CLAUDE_OVERLAY_CLAUDE", "/brak")  # testy nie zużywają prawdziwego planu
os.environ["ANTHROPIC_API_KEY"] = "sk-ant-good-test-key"
conf = OUT / "config/claude-overlay/settings.json"
conf.parent.mkdir(parents=True, exist_ok=True)
values = json.loads(conf.read_text()) if conf.exists() else {}
conf.write_text(json.dumps({**values, "claude.base_url": f"http://127.0.0.1:{server.server_port}"}))


def windows():
    global n
    n += 1
    got.clear()
    script = OUT / f"q{n}.js"
    script.write_text(f"""callDBus("{NAME}", "/org/claudeoverlay/App", "{NAME}", "TestReport", JSON.stringify(workspace.stackingOrder.filter(w => w.normalWindow).map(w => (
        {{c: String(w.caption), g: [w.frameGeometry.x, w.frameGeometry.y, w.frameGeometry.width, w.frameGeometry.height], above: w.keepAbove, active: w.active}}))));""")
    # Celowo bez wyładowania: obce skrypty w KWin nie mogą przeszkadzać aplikacji.
    bus.call("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", "loadScript", "ss", str(script), f"q{n}")
    bus.call("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", "start")
    until(lambda: got, "raport KWin")
    return json.loads(got[0])


def until(check, what, timeout=12):
    end = time.time() + timeout
    while time.time() < end:
        if value := check():
            return value
        time.sleep(.03)
    raise SystemExit(f"BŁĄD  nie doczekano: {what}")


def window(title):
    return next((w for w in windows() if title in w["c"]), None)


def query(sql):
    if not DB.exists():
        return []
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def picture(name):
    time.sleep(.4)
    subprocess.run(["spectacle", "-b", "-n", "-f", "-o", str(OUT / f"{name}.png")], stderr=subprocess.DEVNULL, timeout=15)


def ok(text):
    print("OK   ", text, flush=True)


def toggle_until_visible():
    def attempt():
        if window("nakładka"):
            return True
        fake.key("ctrl+space")
        time.sleep(1.6)
        return window("nakładka")
    until(attempt, "nakładka po skrócie")
    return until(lambda: (w := window("nakładka")) and w["active"] and w["above"] and w, "fokus i warstwa")


if sys.argv[1] == "pierwszy":
    t = time.time()
    app = subprocess.Popen([APP, "--hidden"], start_new_session=True)
    toggle_until_visible()
    ok(f"zimny start do widocznej nakładki: {time.time() - t:.1f} s")
    t = time.time()
    assert subprocess.run([APP, "--new"], timeout=10).returncode == 0
    ok(f"druga instancja przekazuje polecenie i kończy ({time.time() - t:.1f} s)")
    time.sleep(1)
    fake.key("shift+s+l+o+w")
    fake.key("ctrl+enter")
    until(lambda: any(len(r[0]) > 60 for r in query("SELECT text FROM messages WHERE role='assistant'")), "tekst zapisany w trakcie strumienia")
    os.killpg(app.pid, signal.SIGKILL)
    app.wait()
    (status, text), = query("SELECT status, text FROM messages WHERE role='assistant'")
    assert status == "streaming"
    app = subprocess.Popen([APP], start_new_session=True)
    until(lambda: window("pulpit"), "pełne okno po awarii")
    until(lambda: query("SELECT status FROM messages WHERE role='assistant'") == [("interrupted",)], "oznaczenie przerwanej odpowiedzi")
    assert query("SELECT text FROM messages WHERE role='assistant'") == [(text,)]
    time.sleep(1)
    picture("po-awarii")
    ok(f"zabicie procesu w trakcie odpowiedzi: zachowano {len(text)} znaków")
    con = sqlite3.connect(DB)
    assert con.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    con.close()
    # przesunięta nakładka ma wrócić w to samo miejsce także w nowej sesji
    toggle_until_visible()
    subprocess.run([APP, "--quit"], timeout=10)
    assert app.wait(10) == 0
    ok("czyste zamknięcie poleceniem --quit")
    values = json.loads(conf.read_text())
    conf.write_text(json.dumps({**values, "overlay.geometry": [120, 90, 500, 560]}))
else:
    entry = (Path.home() / ".config/autostart/claude-overlay.desktop").read_text()
    command = shlex.split(next(line[5:] for line in entry.splitlines() if line.startswith("Exec=")))
    app = subprocess.Popen(command, start_new_session=True)
    w = toggle_until_visible()
    assert w["g"] == [120, 90, 500, 560], w
    assert len(windows()) == 1, "autostart nie powinien otwierać pełnego okna"
    time.sleep(1)
    picture("po-restarcie")
    assert query("SELECT count(*) FROM messages")[0][0] == 2
    ok("nowa sesja: autostart w tle, skrót, pozycja i historia działają")
    app.send_signal(signal.SIGTERM)
    assert app.wait(10) == 0
    ok("czyste zamknięcie przy wylogowaniu (SIGTERM)")
log = (OUT / "state/claude-overlay/claude-overlay.log").read_text()
assert "sk-ant" not in log and "SLOW" not in log and "słowo" not in log
print("log bez klucza i treści rozmów; ostrzeżenia:", [x for x in log.splitlines() if "WARNING" in x or "ERROR" in x][-4:])
os._exit(0)
