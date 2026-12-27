#!/usr/bin/env bash
# Instaluje lub aktualizuje Claude Overlay wyłącznie w katalogu domowym (bez sudo, bez pacmana).
# Rozmowy, ustawienia i klucz API pozostają nietknięte.
#   install.sh [--desktop] [--autostart] [--steam] [--no-start]
set -euo pipefail

UV_VERSION=0.14.0
UV_SHA256=5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9
PYTHON=3.13

src=$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)
root=$HOME/.local/opt/claude-overlay
data=${XDG_DATA_HOME:-$HOME/.local/share}
bin=$HOME/.local/bin
desktop='' autostart='' steam='' start=1
for a in "$@"; do case $a in
  --desktop) desktop=1;; --autostart) autostart=1;; --steam) steam=1;; --no-start) start='';;
  *) sed -n '2,4p' "$0" | cut -c3-; exit 2;; esac; done

say() { printf '\033[1m==>\033[0m %s\n' "$*"; }
die() { printf 'Błąd: %s\n' "$*" >&2; exit 1; }
[ "$(id -u)" != 0 ] || die "uruchom bez sudo; aplikacja instaluje się w katalogu domowym"
[ "$(uname -m)" = x86_64 ] || die "obsługiwana jest architektura x86_64"
[ -f "$src/claude_overlay/__main__.py" ] || die "brak plików aplikacji w $src"
mkdir -p "$root" "$bin"
exec 9>"$root/.lock"; flock -n 9 || die "instalacja już trwa"

# Środowisko zależy tylko od listy zależności, więc aktualizacja samego kodu nie pobiera niczego.
id=$(cat "$src/packaging/requirements.txt" <(echo "$PYTHON") | sha256sum | cut -c1-12)
runtime=$root/runtime-$id
if [ ! -e "$runtime/.complete" ]; then
  free=$(df --output=avail -B1M "$root" | tail -1)
  [ "$free" -ge 2000 ] || die "potrzeba około 2 GB wolnego miejsca (jest ${free} MB)"
  tmp=$(mktemp -d "$root/.install.XXXX"); trap 'rm -rf "$tmp"' EXIT
  uv=${CLAUDE_OVERLAY_UV:-}
  if [ -z "$uv" ]; then
    say "Pobieranie uv $UV_VERSION"
    curl -fsSL --retry 3 --proto '=https' -o "$tmp/uv.tar.gz" "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-x86_64-unknown-linux-gnu.tar.gz"
    echo "$UV_SHA256  $tmp/uv.tar.gz" | sha256sum -c --quiet || die "suma kontrolna uv się nie zgadza"
    tar -xzf "$tmp/uv.tar.gz" -C "$tmp" --strip-components=1
    uv=$tmp/uv
  fi
  say "Instalowanie Pythona $PYTHON i zależności (ok. 250 MB pobierania)"
  rm -rf "$runtime"
  export UV_PYTHON_INSTALL_DIR=$runtime/python UV_PYTHON_INSTALL_BIN=0 UV_CACHE_DIR=${CLAUDE_OVERLAY_CACHE:-$tmp/cache}
  "$uv" venv --quiet --managed-python --python "$PYTHON" "$runtime/venv"
  "$uv" pip install --quiet --python "$runtime/venv/bin/python" --require-hashes -r "$src/packaging/requirements.txt"
  "$runtime/venv/bin/python" -c "import PySide6.QtWebEngineWidgets, anthropic, secretstorage" || die "środowisko nie działa"
  touch "$runtime/.complete"
fi

say "Kopiowanie aplikacji"
rm -rf "$root/app.new"; mkdir "$root/app.new"
cp -r "$src/claude_overlay" "$src/packaging" "$root/app.new/"
find "$root/app.new" -name __pycache__ -prune -exec rm -rf {} +
PYTHONPATH=$root/app.new "$runtime/venv/bin/python" -m claude_overlay --version >/dev/null || die "nowa wersja się nie uruchamia; poprzednia pozostaje bez zmian"
running=''
# Pytamy D-Bus o nazwę aplikacji; szukanie po wierszu poleceń trafia też w obce procesy.
alive() { busctl --user status org.claudeoverlay.App >/dev/null 2>&1; }
if [ -x "$bin/claude-overlay" ] && alive; then
  running=1; "$bin/claude-overlay" --quit || true
  for _ in $(seq 50); do alive || break; sleep .1; done
fi
rm -rf "$root/app.old"; [ ! -e "$root/app" ] || mv "$root/app" "$root/app.old"
mv "$root/app.new" "$root/app"
ln -sfn "runtime-$id" "$root/runtime"

cat > "$bin/claude-overlay.new" <<'L'
#!/bin/sh
# Biblioteki nakładki i środowiska Steam zakłócają pracę Qt WebEngine.
unset LD_PRELOAD LD_LIBRARY_PATH PYTHONHOME QT_PLUGIN_PATH
root=$HOME/.local/opt/claude-overlay
PYTHONPATH=$root/app PYTHONDONTWRITEBYTECODE=1 exec "$root/runtime/venv/bin/python" -m claude_overlay "$@"
L
chmod 755 "$bin/claude-overlay.new"; mv "$bin/claude-overlay.new" "$bin/claude-overlay"
install -Dm644 "$src/claude_overlay/web/icon.svg" "$data/icons/hicolor/scalable/apps/claude-overlay.svg"
mkdir -p "$data/applications"
sed "s|@BIN@|$bin/claude-overlay|" "$src/packaging/claude-overlay.desktop" > "$data/applications/claude-overlay.desktop"
chmod 755 "$data/applications/claude-overlay.desktop"  # Plasma pyta o zaufanie do plików bez prawa wykonywania
command -v update-desktop-database >/dev/null && update-desktop-database -q "$data/applications" || true
command -v kbuildsycoca6 >/dev/null && kbuildsycoca6 >/dev/null 2>&1 || true

# Stare środowiska usuwamy dopiero po udanej podmianie.
rm -rf "$root/app.old"
for r in "$root"/runtime-*; do [ "$r" = "$runtime" ] || rm -rf "$r"; done

py() { PYTHONPATH=$root/app "$root/runtime/venv/bin/python" -c "from claude_overlay.desktop import integration as i; $1"; }
[ -z "$desktop" ] || { ln -sfn "$data/applications/claude-overlay.desktop" "$(xdg-user-dir DESKTOP)/claude-overlay.desktop"; say "Dodano ikonę na pulpicie"; }
[ -z "$autostart" ] || { py "i.set_autostart(True)"; say "Włączono autostart w Desktop Mode"; }
[ -z "$steam" ] || { py "i.add_to_steam()" 2>/dev/null && say "Dodano do biblioteki Steam" || say "Nie dodano do Steam: uruchom Steam i użyj Ustawienia → Nakładka → Dodaj do Steam"; }
[ -z "$running$start" ] || { setsid -f "$bin/claude-overlay" $([ -n "$start" ] || echo --hidden) >/dev/null 2>&1 9>&- </dev/null; }
say "Gotowe: Claude Overlay $("$bin/claude-overlay" --version). Uruchom z menu programów albo poleceniem: $bin/claude-overlay"
