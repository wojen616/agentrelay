"""Pomiary wydajności w izolowanej sesji: start, pamięć, CPU w bezczynności, długa rozmowa.

Uruchomienie: tests/nested.sh -t 120 /tmp/pomiar .dev/venv/bin/python tools/measure.py
"""
import os
import sys
import time
from pathlib import Path

started = time.time()
sys.path.insert(0, str(Path(__file__).parents[1] / "tests"))
from harness import Harness  # noqa: E402

TICKS = os.sysconf("SC_CLK_TCK")
MESSAGES = 600


def tree() -> list[int]:
    parents = {}
    for p in Path("/proc").iterdir():
        if p.name.isdigit():
            try:
                parents[int(p.name)] = int((p / "stat").read_text().rsplit(")", 1)[1].split()[1])
            except OSError:
                pass
    found, queue = [], [os.getpid()]
    while queue:
        pid = queue.pop()
        found.append(pid)
        queue += [c for c, parent in parents.items() if parent == pid]
    return found


def memory() -> float:
    """PSS w MB: pamięć współdzielona liczona proporcjonalnie, więc sumę procesów można porównywać."""
    total = 0
    for pid in tree():
        try:
            total += sum(int(line.split()[1]) for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines() if line.startswith("Pss:"))
        except OSError:
            pass
    return total / 1024


def cpu() -> float:
    total = 0
    for pid in tree():
        try:
            fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            total += int(fields[11]) + int(fields[12])
        except OSError:
            pass
    return total / TICKS


h = Harness(command="full")
h.ready("full")
startup = time.time() - started
h.spin(4)
print(f"start do gotowego okna: {startup:.2f} s")
print(f"pamięć (PSS) na starcie: {memory():.0f} MB, procesy: {len(tree())}")
before, mark = cpu(), time.time()
h.spin(15)
# Pętla testowa sama obraca zdarzenia co 4 ms, więc to górne ograniczenie; ważne jest porównanie przed i po.
print(f"CPU w bezczynności: {100 * (cpu() - before) / (time.time() - mark):.1f} %")
store = h.app.store
cid = store.create_conversation()["id"]
leaf = None
for i in range(MESSAGES):
    text = f"Wiadomość {i}\n\n```python\nfor x in range(10):\n    print(x)\n```\n\n- punkt **jeden**\n- punkt dwa\n" * 2
    leaf = store.add_message(cid, "user" if i % 2 == 0 else "assistant", text, leaf)["id"]
times = []
for _ in range(3):
    mark = time.time()
    h.app.emit("claude_prefill", {"open": cid}, "full")
    h.wait_js(f"document.querySelectorAll('main .message').length >= {MESSAGES}", role="full", timeout=60)
    h.js("document.body.offsetHeight", role="full")
    times.append(time.time() - mark)
    h.app.emit("new_chat", {}, "full")
    h.wait_js("!document.querySelectorAll('main .message').length", role="full", timeout=30)
print(f"otwarcie rozmowy z {MESSAGES} wiadomościami: {sorted(times)[1]:.2f} s (mediana z 3)")
h.app.emit("claude_prefill", {"open": cid}, "full")
h.spin(4)
print(f"pamięć (PSS) z długą rozmową: {memory():.0f} MB")
h.finish()
