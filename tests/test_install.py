"""Instalator i deinstalator w tymczasowym HOME: bez sieci (gotowe środowisko podstawione) i bez prawdziwego D-Bus."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from agentrelay import legacy
from agentrelay.core.store import Store

ROOT = Path(__file__).parents[1]


def environment(home: Path, old_running: bool = False) -> dict:
    tools = home / "tools"
    tools.mkdir(parents=True, exist_ok=True)
    # busctl decyduje, czy aplikacja „działa”; podstawiony, więc test nie widzi prawdziwej sesji.
    busctl = tools / "busctl"
    busctl.write_text(f"#!/bin/sh\ncase \"$*\" in *claudeoverlay*) exit {0 if old_running else 1};; *) exit 1;; esac\n")
    busctl.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
    return {**env, "HOME": str(home), "PATH": f"{tools}:{env['PATH']}", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nie/ma", "AGENTRELAY_LANG": "en"}


def prepare(home: Path) -> None:
    """Środowisko Pythona z repozytorium udaje to, które instalator by pobrał."""
    ident = hashlib.sha256((ROOT / "packaging" / "requirements.txt").read_bytes() + b"3.13\n").hexdigest()[:12]
    runtime = home / ".local" / "opt" / "agentrelay" / f"runtime-{ident}"
    (runtime / "venv" / "bin").mkdir(parents=True)
    (runtime / "venv" / "bin" / "python").write_text(f"#!/bin/sh\nexec {sys.executable} \"$@\"\n")
    (runtime / "venv" / "bin" / "python").chmod(0o755)
    (runtime / ".complete").touch()


def old_install(home: Path) -> Path:
    data = home / ".local" / "share" / legacy.APP_ID
    store = Store(data)
    chat = store.create_conversation()
    store.add_message(chat["id"], "user", "stara rozmowa")
    store.close()
    (home / ".config" / legacy.APP_ID).mkdir(parents=True)
    (home / ".config" / legacy.APP_ID / "settings.json").write_text(json.dumps({"appearance.theme": "light"}))
    apps = home / ".local" / "share" / "applications"
    apps.mkdir(parents=True)
    (apps / "claude-overlay.desktop").write_text("[Desktop Entry]\n")
    (home / ".local" / "bin").mkdir(parents=True)
    (home / ".local" / "bin" / "claude-overlay").write_text("#!/bin/sh\n")
    (home / ".local" / "bin" / "claude-overlay").chmod(0o755)
    return data


def run(script: str, env: dict, *args: str) -> str:
    done = subprocess.run(["bash", str(ROOT / "packaging" / script), *args], env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


def test_install_migrates_and_uninstall_keeps_data(tmp_path):
    home = tmp_path / "home"
    env = environment(home)
    old = old_install(home)
    prepare(home)
    before = (old / "history.sqlite3").read_bytes()
    out = run("install.sh", env, "--no-start", "--no-restart")
    local = home / ".local"
    assert (local / "bin" / "agentrelay").is_file() and (local / "opt" / "agentrelay" / "app" / "agentrelay" / "app.py").is_file()
    assert (local / "share" / "applications" / "agentrelay.desktop").is_file()
    assert (local / "share" / "icons" / "hicolor" / "scalable" / "apps" / "agentrelay.svg").is_file()
    assert (local / "share" / "agentrelay" / "history.sqlite3").is_file()
    assert json.loads((home / ".config" / "agentrelay" / "settings.json").read_text())["appearance.theme"] == "light"
    assert (old / "history.sqlite3").read_bytes() == before
    assert not (local / "share" / "applications" / "claude-overlay.desktop").exists()
    assert (local / "bin" / "claude-overlay").exists()
    assert "uninstall.sh --legacy" in out

    run("install.sh", env, "--no-start", "--no-restart")  # aktualizacja jest powtarzalna
    run("uninstall.sh", env, "--legacy")
    assert not (local / "bin" / "claude-overlay").exists() and (old / "history.sqlite3").is_file()
    run("uninstall.sh", env)
    assert not (local / "bin" / "agentrelay").exists() and not (local / "opt" / "agentrelay").exists()
    assert (local / "share" / "agentrelay" / "history.sqlite3").is_file()
    prepare(home)
    run("install.sh", env, "--no-start", "--no-restart")
    run("uninstall.sh", env, "--purge")
    assert not (local / "share" / "agentrelay").exists() and (old / "history.sqlite3").is_file()


def test_install_leaves_running_old_app_alone(tmp_path):
    home = tmp_path / "home"
    old_install(home)
    prepare(home)
    out = run("install.sh", environment(home, old_running=True), "--no-start", "--no-restart")
    assert "still running" in out
    assert not (home / ".local" / "share" / "agentrelay").exists()
    assert (home / ".local" / "share" / "applications" / "claude-overlay.desktop").exists()
