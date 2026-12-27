#!/usr/bin/env bash
# Usuwa aplikację. Rozmowy i ustawienia zostają, chyba że podasz --purge.
set -euo pipefail
purge=''
case ${1:-} in '') ;; --purge) purge=1;; *) echo "Użycie: uninstall.sh [--purge]"; exit 2;; esac
root=$HOME/.local/opt/claude-overlay bin=$HOME/.local/bin/claude-overlay
data=${XDG_DATA_HOME:-$HOME/.local/share} config=${XDG_CONFIG_HOME:-$HOME/.config}
cd "$HOME"
if [ -x "$bin" ]; then
  # Zwalnia skróty globalne w KDE; przy --purge usuwa też klucz API z magazynu haseł.
  "$bin" --quit || true
  for _ in $(seq 50); do busctl --user status org.claudeoverlay.App >/dev/null 2>&1 || break; sleep .1; done
  PYTHONPATH=$root/app PURGE=$purge "$root/runtime/venv/bin/python" - <<'P' || echo "Uwaga: nie udało się w pełni wyczyścić skrótów lub klucza API."
import os
from claude_overlay.desktop.shortcuts import forget
forget()
if os.environ["PURGE"]:
    from claude_overlay.core.secrets import Vault
    Vault().delete("anthropic")
P
fi
if [ -n "$purge" ]; then
  custom=$(sed -n 's/.*"data\.dir": *"\([^"]*\)".*/\1/p' "$config/claude-overlay/settings.json" 2>/dev/null || true)
  rm -rf "$data/claude-overlay" "$config/claude-overlay" "${XDG_CACHE_HOME:-$HOME/.cache}/claude-overlay" "${XDG_STATE_HOME:-$HOME/.local/state}/claude-overlay"
  [ -z "$custom" ] || echo "Dane w wybranym przez Ciebie folderze zostają: $custom"
fi
link=$(xdg-user-dir DESKTOP)/claude-overlay.desktop; [ ! -L "$link" ] || rm -f "$link"
rm -f "$bin" "$data/applications/claude-overlay.desktop" "$data/icons/hicolor/scalable/apps/claude-overlay.svg" "$config/autostart/claude-overlay.desktop"
rm -rf "$root"
[ -n "$purge" ] && echo "Usunięto aplikację wraz z danymi." || echo "Usunięto aplikację. Rozmowy zostają w $data/claude-overlay (usuniesz je przez --purge)."
echo "Wpis w bibliotece Steam, jeśli go dodano, usuń w Steam: Zarządzaj → Usuń grę spoza Steam."
