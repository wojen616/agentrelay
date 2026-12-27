"""Prawdziwy KWallet (Secret Service) w sesji testowej: zapis, odczyt w nowym procesie, usunięcie."""
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parents[1]), str(Path(__file__).parent)]
from fakeinput import FakeInput  # noqa: E402

from claude_overlay.core.secrets import Vault  # noqa: E402

KEY = "sk-ant-test-" + "x" * 30
out = Path(__import__("os").environ["XDG_DATA_HOME"]).parent
result = []


def work():
    try:
        Vault().set("anthropic", KEY)
        result.append("ok")
    except Exception as exc:
        result.append(f"{type(exc).__name__}: {exc}")


subprocess.run(["dbus-update-activation-environment", "WAYLAND_DISPLAY", "XDG_CURRENT_DESKTOP"], check=True)  # w Plasmie robi to startplasma
threading.Thread(target=work, daemon=True).start()
fake = FakeInput()
for i in range(7):  # kreator nowego portfela: puste hasło i potwierdzenia
    time.sleep(1.5)
    if result:
        break
    subprocess.run(["spectacle", "-b", "-n", "-f", "-o", str(out / f"portfel-{i}.png")], stderr=subprocess.DEVNULL, timeout=10)
    if i == 0:
        fake.click(488, 401)  # „Plik zaszyfrowany algorytmem blowfish”
    fake.key("enter")
print("zapis:", result or "BŁĄD: czeka na okno")
if result == ["ok"]:
    code = "from claude_overlay.core.secrets import Vault; v = Vault(); print(v.get('anthropic')); v.delete('anthropic'); print(Vault().get('anthropic'))"
    got = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parents[1], capture_output=True, text=True, timeout=20).stdout.split()
    print("odczyt i usunięcie w osobnym procesie:", "OK" if got == [KEY, "None"] else "BŁĄD")
    leaks = [p for p in out.rglob("*") if p.is_file() and p.stat().st_size < 5e7 and KEY.encode() in p.read_bytes()]
    print("klucz jawnym tekstem na dysku:", leaks or "nigdzie")
