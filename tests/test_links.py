"""Rozpoznawanie ścieżek i bezpieczne otwieranie: nic z treści nie idzie do powłoki, programy nie są uruchamiane."""
from __future__ import annotations

import os

import pytest

from claude_overlay.desktop import links


@pytest.fixture
def opened(monkeypatch):
    calls: list = []
    monkeypatch.setattr(links, "_hand", lambda url: calls.append(("system", url.toString())))
    monkeypatch.setattr(links, "_spawn", lambda argv: calls.append(("run", argv)))
    monkeypatch.setattr(links, "default_editor", lambda: ("org.kde.kate.desktop", ["kate", "-b"]))
    return calls


@pytest.fixture
def project(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.ts").write_text("x\n" * 200)
    (tmp_path / "Mój folder").mkdir()
    (tmp_path / "Mój folder" / "plik (1) & co.txt").write_text("a\n")
    return tmp_path


def test_paths_with_positions_spaces_and_file_urls(project):
    for run, line, col, length in (("src/main.ts:125:8 i dalej", 125, 8, 17), ("src/main.ts(3,4).", 3, 4, 16),
                                   ("src/main.ts#L12-L20", 12, 0, 19), ("src/main.ts, bo", 0, 0, 11)):
        found = links.resolve(run, [project])
        assert (found["line"], found["col"], found["length"]) == (line, col, length), run
    name = "Mój folder/plik (1) & co.txt"
    assert links.resolve(f"{name} oraz reszta zdania", [project])["length"] == len(name)
    url = (project / "Mój folder" / "plik (1) & co.txt").as_uri()
    assert links.resolve(url, [])["path"].endswith("co.txt")
    assert links.resolve("src", [project])["kind"] == "dir"
    for bad in ("brak/plik.py", "src/main.ts", "x" * 5000, "a\0b.txt"):
        assert links.resolve(bad, []) is None


def test_each_kind_goes_to_its_program(project, opened):
    links.open_target("https://example.com/a?b=1&c=$(id)", [project])
    links.open_target("mailto:ktos@example.com", [project])
    links.open_target("src", [project])
    links.open_target("src/main.ts:125:8", [project])
    (project / "zdjecie.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    links.open_target("zdjecie.png", [project])
    assert [c[0] for c in opened] == ["system", "system", "system", "run", "system"]
    assert opened[3][1] == ["kate", "-b", "--line", "125", "--column", "8", str(project / "src" / "main.ts")]


def test_programs_are_never_run(project, opened):
    for name, data in (("run.sh", b"#!/bin/sh\nrm -rf ~\n"), ("x.desktop", b"[Desktop Entry]\nExec=rm\n"), ("narzedzie", b"#!/usr/bin/env python\n")):
        (project / name).write_bytes(data)
        os.chmod(project / name, 0o755)
        links.open_target(name, [project])
        assert opened[-1] == ("run", ["kate", "-b", str(project / name)]), name
    for name, data in (("prog", b"\x7fELF\x02\x01\x01" + b"\0" * 60), ("setup.exe", b"MZ" + b"\0" * 60)):
        (project / name).write_bytes(data)
        os.chmod(project / name, 0o755)
        with pytest.raises(ValueError):
            links.open_target(name, [project])
        assert opened[-1] == ("system", project.as_uri()), name


def test_other_schemes_and_missing_files_are_refused(project, opened):
    for bad in ("javascript:alert(1)", "data:text/html,x", "steam://run/1", "https://a\nb", "nie-ma.txt", "; rm -rf /"):
        with pytest.raises(ValueError):
            links.open_target(bad, [project])
    assert opened == []


def test_editor_arguments():
    assert links.editor_args("code.desktop", "/p", 4, 2) == ["--goto", "/p:4:2"]
    assert links.editor_args("org.gnome.TextEditor.desktop", "/p", 4, 0) == ["+4:1", "/p"]
    assert links.editor_args("nieznany", "/p", 4, 2) == ["/p"]
