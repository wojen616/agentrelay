#!/usr/bin/env bash
# Pełny zestaw testów, po trzy sesje naraz (~2 min). Wymaga KDE (kwin_wayland, spectacle) i środowiska w .dev/venv:
#   uv venv --python 3.13 .dev/venv && uv pip install --python .dev/venv/bin/python -r packaging/requirements.txt pytest
cd "$(dirname "$0")/.." || exit 1
py=$PWD/.dev/venv/bin/python fail=0
# Resztki po przerwanych i nieudanych przebiegach; tylko starsze niż doba, więc trwające zostają.
find "${TMPDIR:-/tmp}" -maxdepth 1 -name 'agentrelay-test.*' -user "$(id -u)" -mmin +1440 -exec rm -rf {} +
out=$(mktemp -d -t agentrelay-test.XXXXXX) || exit 1
# Po udanym lub przerwanym przebiegu katalog znika, po błędzie zostaje do wglądu. KEEP=1 zostawia zawsze.
cleanup() { if [ "$fail" = 0 ] && [ -z "${KEEP:-}" ]; then rm -rf "$out"; fi; }
trap cleanup EXIT
trap 'exit 130' INT TERM HUP
export out py
one() { # nazwa, opcje sesji, skrypt i argumenty
  local name=$1 opts=$2; shift 2
  # shellcheck disable=SC2086
  tests/nested.sh $opts "$out/$name" "$py" "$@" > "$out/$name.txt" 2>&1; echo $? > "$out/$name.rc"
}
unit() { PYTHONPATH=.:tests QT_QPA_PLATFORM=offscreen "$py" -m pytest tests -q -p no:cacheprovider > "$out/unit.txt" 2>&1; echo $? > "$out/unit.rc"; }
x11() { QT_QPA_PLATFORM=xcb one "$@"; }
restart() { # dwa uruchomienia aplikacji na tych samych danych
  one "$1" "$2" "$3" first && mv "$out/$1.txt" "$out/$1.first" && if [ "$(cat "$out/$1.rc")" = 0 ]; then one "$1" "$2" "$3" restart; fi
  cat "$out/$1.first" >> "$out/$1.txt"
}
jobs=(
  "unit"
  "one overlay-1 '-t 50' tests/e2e_overlay.py toggle chat drag_and_remember resize mini mini_asks_where pin_off to_full"
  "one overlay-2 '-t 50' tests/e2e_overlay.py over_fullscreen blur_hides new_from_hidden new_and_rebind"
  "x11 x11 '-t 60' tests/e2e_overlay.py toggle chat drag_and_remember resize over_fullscreen new_from_hidden new_and_rebind"
  "one czat '-t 50' tests/e2e_full.py markdown long_stream stop_and_continue races edit_and_variants draft_survives memory"
  "one selektor '-t 180' tests/e2e_picker.py"
  "one wejscie '-t 50' tests/e2e_full.py clipboard drag_drop shot_region shot_whole"
  "one bez-myszy '-t 50' tests/e2e_full.py markdown keyboard_only settings_pages"
  "one monitory '-n 2 -t 40' tests/e2e_monitors.py"
  "one zarzadzanie '-t 50' tests/e2e_manage.py"
  "one tryb-gry '-t 30' tests/e2e_manage.py game_mode"
  "one plan '-t 40' tests/e2e_plan.py"
  "one kolejka '-t 90' tests/e2e_queue.py"
  "one force '-t 120' tests/e2e_force.py"
  "one watki '-t 90' tests/e2e_threads.py"
  "restart zakres-watkow '-t 90' tests/e2e_thread_scope.py"
  "one wskazniki '-t 90' tests/e2e_activity.py"
  "one codex '-t 150' tests/e2e_codex.py"
  "one przekazywanie '-t 170' tests/e2e_handoff.py"
  "one review '-t 150' tests/e2e_review.py"
  "one statusy '-t 150' tests/e2e_status.py"
  "one wtracenia '-t 170' tests/e2e_followup.py"
  "one worker '-t 120' tests/e2e_worker.py"
  "one zadania '-s 1920x1080 -t 120' tests/e2e_tasks.py"
  "one codex-monitory '-n 2 -t 90' tests/e2e_codex_monitors.py"
  "one ekran '-t 50' tests/e2e_look.py"
  "one jezyk-pl '-t 50' tests/e2e_lang.py pl"
  "one jezyk-en '-t 50' tests/e2e_lang.py en"
  "one portfel '-t 40' tests/e2e_wallet.py"
  "one 800p '-s 1280x800 -t 40' tests/e2e_views.py"
  "one 1080p '-s 1920x1080 -t 40' tests/e2e_views.py"
  "one 1440p '-s 2560x1440 -t 40' tests/e2e_views.py"
  "one 4k '-s 3840x2160 -t 40' tests/e2e_views.py"
)
for job in "${jobs[@]}"; do
  while [ "$(jobs -rp | wc -l)" -ge 3 ]; do wait -n; done
  eval "$job" &
done
wait
for rc in "$out"/*.rc; do
  name=$(basename "$rc" .rc); txt=$out/$name.txt
  if [ "$(cat "$rc")" = 0 ] && ! grep -q '^BŁĄD\|: BŁĄD' "$txt"; then echo "OK    $name"; else fail=1; echo "BŁĄD  $name"; grep -E '^BŁĄD|: BŁĄD|failed|Error|przekroczono' "$txt" | head -5; fi
done
if [ "$fail" = 0 ] && [ -z "${KEEP:-}" ]; then echo "Logi i zrzuty usunięte (KEEP=1 je zostawia)."; else echo "Logi i zrzuty: $out"; fi
exit $fail
