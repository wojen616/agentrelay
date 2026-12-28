"""Wybór języka interfejsu i kompletność katalogu tekstów."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from claude_overlay import i18n

ROOT = Path(__file__).parents[1]
DIACRITICS = re.compile(r"[ąćęłńóśźżĄĆĘŁŃÓŚŹŻ]")


@pytest.mark.parametrize("value", ["pl", "PL", "pl_PL", "pl_PL.UTF-8", "pl-PL", "pl_PL@euro", "polish", "Polish"])
def test_polish_values(value):
    assert i18n.detect({"LANG": value}, Path("/brak")) == "pl"


@pytest.mark.parametrize("value", ["", "en_US.UTF-8", "english", "de_DE", "C", "C.UTF-8", "POSIX", "plt_MG", "pap_AW"])
def test_everything_else_is_english(value):
    assert i18n.detect({"LANG": value}, Path("/brak")) == "en"


def test_session_order_like_gettext():
    detect = lambda **env: i18n.detect(env, Path("/brak"))
    assert detect(LANGUAGE="", LANG="pl_PL.UTF-8") == "pl"
    assert detect(LANGUAGE="en_GB:pl", LANG="pl_PL.UTF-8") == "en"
    assert detect(LANGUAGE="pl:en", LANG="en_US.UTF-8") == "pl"
    assert detect(LC_ALL="pl_PL.UTF-8", LC_MESSAGES="en_US.UTF-8") == "pl"
    assert detect(LC_MESSAGES="pl_PL.UTF-8", LANG="en_US.UTF-8") == "pl"
    assert detect() == "en"


def home(tmp_path, steam=None, plasma=None):
    if steam:
        (tmp_path / ".steam").mkdir()
        (tmp_path / ".steam" / "registry.vdf").write_text(
            '"Registry"\n{\n "HKCU"\n {\n  "Software"\n  {\n   "Valve"\n   {\n    "Steam"\n    {\n     "steamglobal"\n     {\n      "language" "english"\n     }\n'
            f'     "SourceModInstallPath" "C:\\\\a {{b}}"\n     "language" "{steam}"\n    }}\n   }}\n  }}\n }}\n}}\n', "utf-8")
    if plasma:
        (tmp_path / ".config").mkdir()
        (tmp_path / ".config" / "plasma-localerc").write_text(plasma, "utf-8")
    return tmp_path


def test_desktop_mode_follows_the_session_not_steam(tmp_path):
    assert i18n.detect({"LANG": "en_US.UTF-8"}, home(tmp_path, steam="polish")) == "en"


@pytest.mark.parametrize("marker", [{"XDG_CURRENT_DESKTOP": "gamescope"}, {"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"}])
def test_game_mode_follows_steam(tmp_path, marker):
    """Sesja trybu gry ma domyślne en_US, a użytkownik wybrał język w Steam."""
    assert i18n.detect({"LANG": "en_US.UTF-8", **marker}, home(tmp_path, steam="polish")) == "pl"


def test_game_mode_without_steam_uses_session(tmp_path):
    assert i18n.detect({"LANG": "pl_PL.UTF-8", "XDG_CURRENT_DESKTOP": "gamescope"}, tmp_path) == "pl"


def test_fallbacks_when_environment_is_silent(tmp_path):
    assert i18n.detect({}, home(tmp_path, steam="polish")) == "pl"
    assert i18n.detect({"LANG": "C.UTF-8"}, home(tmp_path, plasma="[Formats]\nLANG=en_US.UTF-8\n")) == "en"


def test_plasma_settings(tmp_path):
    assert i18n.detect({}, home(tmp_path, plasma="[Formats]\nLANG=en_US.UTF-8\n\n[Translations]\nLANGUAGE=pl:en_US\n")) == "pl"


def test_override(tmp_path):
    assert i18n.detect({"CLAUDE_OVERLAY_LANG": "pl", "LANG": "en_US.UTF-8"}, tmp_path) == "pl"
    assert i18n.detect({"CLAUDE_OVERLAY_LANG": "en", "LANG": "pl_PL.UTF-8"}, tmp_path) == "en"


def test_catalog_is_complete():
    for key, pair in i18n.STRINGS.items():
        assert len(pair) == 2 and all(pair), key
        assert sorted(re.findall(r"\{\w+\}", pair[0])) == sorted(re.findall(r"\{\w+\}", pair[1])), key
        assert not DIACRITICS.search(pair[1]), key


def test_used_keys_exist():
    sources = [*(ROOT / "claude_overlay").rglob("*.py"), *(ROOT / "claude_overlay" / "web" / "js").glob("*.js"), *(ROOT / "packaging").glob("*.sh")]
    for path in sources:
        text = path.read_text("utf-8")
        for key in re.findall(r"""\btr\(\s*\\?["']([a-z_]+\.\w+)\\?["']""", text) + re.findall(r"(?<![\w.])t (sh\.\w+)", text):
            assert key in i18n.STRINGS, f"{path.name}: {key}"


def test_no_polish_literals_in_the_page():
    """Komentarze są po polsku, ale napisy na ekranie mogą pochodzić tylko z katalogu."""
    for path in (ROOT / "claude_overlay" / "web" / "js").glob("*.js"):
        for number, line in enumerate(path.read_text("utf-8").splitlines(), 1):
            code = re.sub(r"(^|\s)//.*$|/\*.*?\*/|^\s*\*.*$", "", line)
            assert not DIACRITICS.search(code), f"{path.name}:{number}"


@pytest.mark.parametrize("lang, usage", [("pl_PL.UTF-8", "Użycie: uninstall.sh"), ("de_DE.UTF-8", "Usage: uninstall.sh")])
def test_scripts_and_command_line_follow_the_system(tmp_path, lang, usage):
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "LANG": lang, "PYTHONPATH": str(ROOT)}
    script = subprocess.run(["bash", str(ROOT / "packaging" / "uninstall.sh"), "--zle"], env=env, capture_output=True, text=True)
    assert script.returncode == 2 and script.stdout.startswith(usage)
    program = subprocess.run([sys.executable, "-m", "claude_overlay", "--help"], env=env, capture_output=True, text=True)
    assert ("nowa rozmowa" if lang.startswith("pl") else "new chat") in program.stdout


def test_model_markers_follow_the_language(monkeypatch):
    from claude_overlay.services import dispatch
    for lang, finished, result in (("pl", "Wątek … skończył", "Wynik:"), ("en", "Thread … finished", "Result:")):
        monkeypatch.setattr(dispatch, "language", lambda lang=lang: lang)
        assert finished in dispatch.prompt() and result in dispatch.task_note()
        assert dispatch.summary(f"Opis.\n\n**{result}** gotowe.") == "gotowe."
