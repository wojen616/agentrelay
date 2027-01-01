#!/usr/bin/env python3
"""Dopisuje lub zmienia napisy w `strings.json`, nie ruszając układu pliku (jeden klucz w linii, grupy rozdzielone).
Użycie: tools/strings_add.py plik.json  ({"klucz": ["po polsku", "in English"]})"""
import json
import sys
from pathlib import Path

TARGET = Path(__file__).resolve().parents[1] / "agentrelay" / "strings.json"
dump = lambda v: json.dumps(v, ensure_ascii=False)
lines = TARGET.read_text().rstrip().removesuffix("}").rstrip().split("\n")
for key, value in json.loads(Path(sys.argv[1]).read_text()).items():
    prefix, line = f"  {dump(key)}:", f"  {dump(key)}: {dump(value)}"
    for i, old in enumerate(lines):
        if old.startswith(prefix):
            lines[i] = line + ("," if old.endswith(",") else "")
            break
    else:
        if not lines[-1].endswith((",", "{")):
            lines[-1] += ","
        lines.append(line)
text = "\n".join(lines) + "\n}\n"
json.loads(text)
TARGET.write_text(text)
