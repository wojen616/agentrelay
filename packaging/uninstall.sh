#!/usr/bin/env bash
# Usuwa aplikację. Rozmowy i ustawienia zostają, chyba że podasz --purge.
set -euo pipefail
purge=''
src=$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)
t() { python3 "$src/claude_overlay/i18n.py" "$@"; }
case ${1:-} in '') ;; --purge) purge=1;; *) t sh.uninstall_usage; exit 2;; esac
root=$HOME/.local/opt/claude-overlay bin=$HOME/.local/bin/claude-overlay
data=${XDG_DATA_HOME:-$HOME/.local/share} config=${XDG_CONFIG_HOME:-$HOME/.config}
cd "$HOME"
if [ -x "$bin" ]; then
  # Zwalnia skróty globalne w KDE; przy --purge usuwa też klucz API z magazynu haseł.
  "$bin" --quit || true
  for _ in $(seq 50); do busctl --user status org.claudeoverlay.App >/dev/null 2>&1 || break; sleep .1; done
  PYTHONPATH=$root/app PURGE=$purge "$root/runtime/venv/bin/python" - <<'P' || t sh.cleanup_failed
import os
from claude_overlay.desktop.shortcuts import forget
forget()
if os.environ["PURGE"]:
    from claude_overlay.core.secrets import Vault
    Vault().delete("anthropic")
P
fi
# Komunikaty przygotowujemy teraz: za chwilę katalog aplikacji razem z tekstami zniknie.
if [ -n "$purge" ]; then done_msg=$(t sh.removed_all); else done_msg=$(t sh.removed "path=$data/claude-overlay"); fi
steam_msg=$(t sh.steam_entry)
if [ -n "$purge" ]; then
  custom=$(sed -n 's/.*"data\.dir": *"\([^"]*\)".*/\1/p' "$config/claude-overlay/settings.json" 2>/dev/null || true)
  rm -rf "$data/claude-overlay" "$config/claude-overlay" "${XDG_CACHE_HOME:-$HOME/.cache}/claude-overlay" "${XDG_STATE_HOME:-$HOME/.local/state}/claude-overlay"
  [ -z "$custom" ] || t sh.custom_kept "path=$custom"
fi
link=$(xdg-user-dir DESKTOP)/claude-overlay.desktop; [ ! -L "$link" ] || rm -f "$link"
rm -f "$bin" "$data/applications/claude-overlay.desktop" "$data/icons/hicolor/scalable/apps/claude-overlay.svg" "$config/autostart/claude-overlay.desktop"
rm -rf "$root"
printf '%s\n' "$done_msg" "$steam_msg"
