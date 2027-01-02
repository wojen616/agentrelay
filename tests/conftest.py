import atexit
import os
import shutil
import tempfile

import pytest

# Testy sprawdzają polskie napisy, niezależnie od języka komputera. Musi być ustawione przed importem aplikacji.
os.environ.setdefault("AGENTRELAY_LANG", "pl")
os.environ["AGENTRELAY_CODEX"] = "/brak"  # testy nigdy nie uruchamiają prawdziwego Codexa


# Żaden test nie może dotknąć prawdziwych danych użytkownika: katalogi XDG są tymczasowe zawsze, także dla modułu,
# który nie importuje fixtur z `test_core`.
_SANDBOX = tempfile.mkdtemp(prefix="agentrelay-xdg-")
atexit.register(shutil.rmtree, _SANDBOX, True)
for _name in ("CONFIG", "DATA", "CACHE", "STATE"):
    os.environ[f"XDG_{_name}_HOME"] = f"{_SANDBOX}/{_name.lower()}"


@pytest.fixture(autouse=True)
def xdg(tmp_path, monkeypatch):
    for name in ("CONFIG", "DATA", "CACHE", "STATE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))

