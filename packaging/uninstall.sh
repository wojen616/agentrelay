#!/usr/bin/env bash
# Usuwa aplikację. Rozmowy i ustawienia zostają, chyba że podasz --purge.
set -euo pipefail
purge=''
src=$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)
t() { python3 "$src/agentrelay/i18n.py" "$@"; }
case ${1:-} in '') ;; --purge) purge=1;; --legacy) legacy=1;; *) t sh.uninstall_usage; exit 2;; esac
root=$HOME/.local/opt/agentrelay bin=$HOME/.local/bin/agentrelay
data=${XDG_DATA_HOME:-$HOME/.local/share} config=${XDG_CONFIG_HOME:-$HOME/.config}
cd "$HOME"
if [ -n "${legacy:-}" ]; then  # tylko pliki programu Claude Overlay; jego rozmowy i ustawienia zostają
  ! busctl --user status org.claudeoverlay.App >/dev/null 2>&1 || { t sh.legacy_running; exit 1; }
  rm -f "$HOME/.local/bin/claude-overlay" "$data/applications/claude-overlay.desktop" "$data/icons/hicolor/scalable/apps/claude-overlay.svg"
  rm -rf "$HOME/.local/opt/claude-overlay"
  t sh.legacy_removed "path=$data/claude-overlay"
  exit 0
fi
if [ -x "$bin" ]; then
  # Zwalnia skróty globalne w KDE; przy --purge usuwa też klucz API z magazynu haseł.
  "$bin" --quit || true
  for _ in $(seq 50); do busctl --user status org.agentrelay.App >/dev/null 2>&1 || break; sleep .1; done
  PYTHONPATH=$root/app PURGE=$purge "$root/runtime/venv/bin/python" - <<'P' || t sh.cleanup_failed
import os
from agentrelay.desktop.shortcuts import forget
forget()
if os.environ["PURGE"]:
    from agentrelay.core.secrets import Vault
    Vault().delete("anthropic")
P
fi
# Komunikaty przygotowujemy teraz: za chwilę katalog aplikacji razem z tekstami zniknie.
if [ -n "$purge" ]; then done_msg=$(t sh.removed_all); else done_msg=$(t sh.removed "path=$data/agentrelay"); fi
steam_msg=$(t sh.steam_entry)
if [ -n "$purge" ]; then
  custom=$(sed -n 's/.*"data\.dir": *"\([^"]*\)".*/\1/p' "$config/agentrelay/settings.json" 2>/dev/null || true)
  rm -rf "$data/agentrelay" "$config/agentrelay" "${XDG_CACHE_HOME:-$HOME/.cache}/agentrelay" "${XDG_STATE_HOME:-$HOME/.local/state}/agentrelay"
  [ -z "$custom" ] || t sh.custom_kept "path=$custom"
fi
link=$(xdg-user-dir DESKTOP)/agentrelay.desktop; [ ! -L "$link" ] || rm -f "$link"
rm -f "$bin" "$data/applications/agentrelay.desktop" "$data/icons/hicolor/scalable/apps/agentrelay.svg" "$config/autostart/agentrelay.desktop"
rm -rf "$root"
printf '%s\n' "$done_msg" "$steam_msg"
