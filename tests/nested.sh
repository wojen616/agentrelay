#!/usr/bin/env bash
# Uruchamia polecenie w odizolowanej sesji KWin Wayland (bez monitora, własny D-Bus,
# własne katalogi XDG), więc testy nie dotykają prawdziwego pulpitu ani danych.
# Użycie: tests/nested.sh [-s SZERxWYS] [-t SEKUNDY] [-n ILE_EKRANÓW] KATALOG_ROBOCZY polecenie...
set -u
size=1280x800 limit=50 outputs=1
while getopts s:t:n: o; do case $o in s) size=$OPTARG;; t) limit=$OPTARG;; n) outputs=$OPTARG;; *) exit 2;; esac; done
shift $((OPTIND-1)); work=$1; shift
mkdir -p "$work"/{config,data,cache,state,run}; chmod 700 "$work/run"
printf '#!/usr/bin/env bash\n%s\necho $? > %q\nexit 0\n' "$(printf '%q ' "$@") > $(printf %q "$work/out.log") 2>&1" "$work/exit" > "$work/session.sh"
rm -f "$work/exit"
sock="wl-co-$$"
# setsid: osobna grupa procesów, którą na końcu zamykamy w całości.
setsid env -u DISPLAY -u WAYLAND_DISPLAY -u QT_WAYLAND_RECONNECT -u DBUS_SESSION_BUS_ADDRESS \
  XDG_CONFIG_HOME="$work/config" XDG_DATA_HOME="$work/data" XDG_CACHE_HOME="$work/cache" XDG_STATE_HOME="$work/state" \
  XDG_CURRENT_DESKTOP=KDE KWIN_WAYLAND_NO_PERMISSION_CHECKS=1 KWIN_SCREENSHOT_NO_PERMISSION_CHECKS=1 \
  QT_LOGGING_RULES='kwin_scripting.debug=true;js.debug=true' \
  dbus-run-session -- kwin_wayland --virtual --width "${size%x*}" --height "${size#*x}" --output-count "$outputs" \
  --socket "$sock" --xwayland --exit-with-session "bash $work/session.sh" > "$work/kwin.log" 2>&1 < /dev/null &
pid=$!
for ((i=0; i<limit*5; i++)); do [ -e "$work/exit" ] && break; kill -0 $pid 2>/dev/null || break; sleep .2; done
kill -TERM -- -$pid 2>/dev/null; sleep .5; kill -KILL -- -$pid 2>/dev/null
cat "$work/out.log"
[ -e "$work/exit" ] || { echo "nested: przekroczono ${limit}s lub sesja padła (log: $work/kwin.log)"; exit 124; }
exit "$(cat "$work/exit")"
