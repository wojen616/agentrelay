// Panel ustawień. Zmiany zapisują się od razu.
import { act, ask, bytes, dialog, h, icon, toast } from "./dom.js";
import { select } from "./context.js";
import { toQt } from "./keys.js";
import { call, on } from "./rpc.js";
import { usagePanel } from "./usage.js";
import { open, save, setting, state } from "./state.js";

const put = (key) => act((value) => save({ [key]: value }));
const row = (label, control, hint) => h("div.setting", h("div.grow", h("span", label), hint && h("small", hint)), control);
const toggle = (key, label, hint) => row(label, h("input.switch", { type: "checkbox", checked: setting(key), "aria-label": label, onchange: (e) => put(key)(e.target.checked) }), hint);
const pick = (key, label, options, hint) => row(label, select(setting(key), options, put(key)), hint);
function slider(key, label, min, max, step, format = String, hint) {
  const out = h("output", format(setting(key)));
  return row(label, h("span.slider", h("input", { type: "range", min, max, step, value: String(setting(key)), "aria-label": label,
    oninput: (e) => { out.textContent = format(Number(e.target.value)); }, onchange: (e) => put(key)(Number(e.target.value)) }), out), hint);
}
const numeric = (key, label, min, max, hint) => row(label, h("input", { type: "number", min, max, value: String(setting(key)), "aria-label": label,
  onchange: act(async (e) => { const v = Math.max(min, Math.min(max, Number(e.target.value) || min)); e.target.value = v; await save({ [key]: v }); }) }), hint);
const button = (label, run, cls = "") => h("button.button", { type: "button", class: cls, onclick: act(run) }, label);
const heading = (text) => h("h3", text);

const pages = {
  appearance: ["Wygląd", () => [
    pick("appearance.theme", "Motyw", [["dark", "Grafitowy"], ["midnight", "Czarny (OLED)"], ["light", "Jasny"], ["system", "Jak w systemie"]]),
    slider("appearance.font_size", "Wielkość czcionki", 11, 26, 1, (v) => `${v} px`),
    pick("appearance.density", "Gęstość interfejsu", [["compact", "Zwarta"], ["comfortable", "Wygodna"], ["touch", "Dotykowa"]], "Dotykowa powiększa przyciski do minimum 48 px."),
    slider("appearance.sidebar_width", "Szerokość historii", 200, 480, 4, (v) => `${v} px`),
    slider("appearance.context_width", "Szerokość panelu kontekstu", 220, 520, 4, (v) => `${v} px`),
    toggle("appearance.animations", "Animacje"),
    slider("overlay.opacity", "Krycie nakładki", 0.3, 1, 0.02, (v) => `${Math.round(v * 100)}%`, "Przezroczyste jest tło; tekst pozostaje w pełni czytelny."),
  ]],
  overlay: ["Nakładka", () => [
    pick("overlay.mode", "Tryb przy otwarciu", [["overlay", "Nakładka"], ["mini", "Mini"]]),
    toggle("overlay.always_on_top", "Zawsze na wierzchu", "Aktywna gra pełnoekranowa może zasłonić nakładkę bez fokusu; skrót przywołuje ją z powrotem."),
    toggle("overlay.frameless", "Bez ramki systemowej"),
    pick("overlay.on_blur", "Po utracie fokusu", [["stay", "Pozostaw na ekranie"], ["hide", "Ukryj"]]),
    pick("overlay.open_with", "Po wywołaniu", [["last", "Kontynuuj ostatnią rozmowę"], ["new", "Zacznij nową rozmowę"]]),
    row("Pozycja i rozmiar", button("Przywróć domyślne", async () => { await save({ "overlay.geometry": null, "overlay.mini_geometry": null }); toast("Zadziała przy następnym otwarciu nakładki"); }), "Zapamiętywane po każdym przesunięciu, osobno dla nakładki i trybu mini."),
    toggle("window.close_to_tray", "Zamknięcie okna zostawia aplikację w tle", "Bez tego skrót globalny przestanie działać po zamknięciu okna."),
    autostart(),
  ]],
  shortcuts: ["Skróty", () => [h("p.muted", "Kliknij skrót i naciśnij nową kombinację. Esc anuluje, Backspace wyłącza skrót."), shortcuts()]],
  claude: ["Claude", () => [
    heading("Plan Claude"), plan(), heading("Klucz API (opcjonalnie)"), apiKey(), heading("Generowanie"),
    row("Domyślny model", select(setting("claude.model"), (state.models.some((m) => m.id === setting("claude.model")) ? state.models : [{ id: setting("claude.model"), name: setting("claude.model") }, ...state.models]).map((m) => [m.id, m.name]), put("claude.model")),
      "„plan” oznacza limit Twojej subskrypcji, pozostałe modele są płatne z klucza API. Opus i Fable zużywają limit szybciej niż Sonnet i Haiku."),
    state.key.present && row("Lista modeli API", button("Pobierz z API", async () => { state.models = await call("models.refresh"); toast(`Dostępne modele: ${state.models.length}`); draw(); })),
    pick("claude.effort", "Domyślny wysiłek", [["low", "Niski"], ["medium", "Średni"], ["high", "Wysoki"], ["xhigh", "Bardzo wysoki"], ["max", "Maksymalny"]], "Wyższy daje dokładniejsze odpowiedzi, ale trwa dłużej i kosztuje więcej. Zastępuje „temperaturę”, której nowe modele już nie przyjmują."),
    numeric("claude.max_tokens", "Limit odpowiedzi (tokeny)", 256, 128000, "Obejmuje także tok rozumowania."),
    toggle("claude.show_thinking", "Pokazuj tok rozumowania"),
    toggle("claude.can_look", "Claude może poprosić o zrzut ekranu", "Gdy napiszesz np. „zobacz na ekran”, aplikacja sama zrobi zrzut i dołączy go do Twojej wiadomości. Trafia na niego wszystko, co widać."),
    toggle("claude.fallback", "Model zastępczy przy odmowie", "Dotyczy API. Gdy filtr bezpieczeństwa odrzuci zapytanie, API samo spróbuje innego modelu (rozliczanego według jego stawek)."),
    toggle("composer.enter_sends", "Enter wysyła wiadomość", "Shift+Enter wstawia nową linię. Skrót wysyłania działa zawsze."),
    systemPrompt(), heading("Połączenie i limity"),
    numeric("claude.timeout", "Limit czasu (s)", 15, 3600, "Najdłuższa przerwa bez danych z API."),
    numeric("claude.retries", "Automatyczne ponowienia", 0, 8),
    row("Adres API", h("input", { type: "url", value: setting("claude.base_url"), placeholder: "https://api.anthropic.com", "aria-label": "Adres API",
      onchange: act((e) => save({ "claude.base_url": e.target.value.trim() })) }), "Tylko dla własnego pośrednika. Pod ten adres trafia klucz API, więc dozwolone jest wyłącznie HTTPS lub localhost."),
    numeric("limits.file_mb", "Maksymalny rozmiar pliku (MB)", 1, 32), numeric("limits.text_kb", "Maksymalny plik tekstowy (KB)", 16, 8192),
    numeric("limits.image_edge", "Dłuższy bok obrazu (px)", 512, 8000, "Większe obrazy są zmniejszane. 2576 px to pełna rozdzielczość, z jakiej korzystają obecne modele."),
  ]],
  access: ["Dostęp", () => access()],
  data: ["Dane", () => [dataPage()]],
  gamepad: ["Kontroler", () => [
    toggle("gamepad.enabled", "Obsługa kontrolera"), gamepads(),
    toggle("gamepad.auto_keyboard", "Klawiatura ekranowa po wejściu w pole tekstowe", "Wymaga uruchomionego Steam."),
    slider("gamepad.deadzone", "Martwa strefa gałek", 0.1, 0.9, 0.05, (v) => `${Math.round(v * 100)}%`),
    slider("gamepad.repeat_ms", "Powtarzanie kierunku", 60, 500, 10, (v) => `${v} ms`),
    slider("gamepad.scroll_speed", "Szybkość przewijania", 0.2, 4, 0.1, (v) => `${v.toFixed(1)}×`),
    heading("Przyciski"), ...padMap(),
  ]],
  about: ["Diagnostyka", () => [diagnostics()]],
  usage: ["Użycie", () => [usagePanel()]],
};

function later(promise, fill) {
  const box = h("div.stack");
  act(async () => box.replaceChildren(...[fill(await promise)].flat().filter(Boolean)))();
  return box;
}

const autostart = () => later(call("system.state"), (s) => [
  row("Uruchamiaj z sesją Desktop Mode", h("input.switch", { type: "checkbox", checked: s.autostart, disabled: !s.installed, "aria-label": "Autostart",
    onchange: act(async (e) => { e.target.checked = await call("system.autostart", { enabled: e.target.checked }); }) }), s.installed ? "Startuje ukryta w zasobniku." : "Dostępne po zainstalowaniu aplikacji."),
  s.steam && row("Biblioteka Steam", button("Dodaj do Steam", async () => { await call("system.add_to_steam"); toast("Wysłano do Steam. Sprawdź bibliotekę: Spoza Steam."); }), "Potrzebne do użycia w trybie gry i do pełnej obsługi kontrolera."),
]);

function shortcuts() {
  return later(call("shortcuts.status"), ({ backend, actions }) => [
    backend === "none" && h("p.problem", icon("info"), "Ta sesja nie udostępnia skrótów globalnych. W ustawieniach systemu przypisz klawisz do polecenia: claude-overlay --toggle"),
    backend === "portal" && h("p.muted", "O ostatecznych klawiszach skrótów globalnych decyduje okno systemowe."),
    ...Object.entries(state.shortcuts).map(([id, { label, can_global }]) => {
      const keys = setting("shortcuts.keys")[id], global = setting("shortcuts.global")[id], live = actions[id];
      const status = !can_global ? "Działa w oknie aplikacji" : !global ? "Działa tylko w oknie aplikacji" : live?.conflict ? `Konflikt: ${live.conflict}` : live?.active ? "Aktywny w całym systemie" : keys ? "Nieaktywny" : "Wyłączony";
      const capture = h("button.keycap", { type: "button", "aria-label": `Zmień skrót: ${label}` }, keys.replace("Return", "Enter") || "—");
      capture.addEventListener("click", () => {
        capture.textContent = "Naciśnij…";
        const done = () => { removeEventListener("keydown", listen, true); capture.removeEventListener("blur", done); capture.textContent = (setting("shortcuts.keys")[id] || "—").replace("Return", "Enter"); };
        const listen = act(async (e) => {
          e.preventDefault(); e.stopPropagation();
          const value = e.key === "Backspace" ? "" : toQt(e);
          if (value === null) return;
          if (value === "Escape" && id !== "hide") return done();
          const check = await call("shortcuts.check", { action: id, keys: value });
          done();
          if (!check.ok) return toast(check.problem, "error");
          await save({ "shortcuts.keys": { ...setting("shortcuts.keys"), [id]: check.keys } });
          draw();
        });
        addEventListener("keydown", listen, true);
        capture.addEventListener("blur", done);
      });
      return h("div.setting", h("div.grow", h("span", label), h("small", { class: live?.conflict ? "bad" : "" }, status)),
        can_global && h("label.inline", h("input", { type: "checkbox", checked: global, onchange: act(async (e) => { await save({ "shortcuts.global": { ...setting("shortcuts.global"), [id]: e.target.checked } }); draw(); }) }), "globalny"), capture);
    }),
    row("Domyślne skróty", button("Przywróć", async () => {
      await save({ "shortcuts.keys": { toggle: "Ctrl+Space", new: "Ctrl+Shift+Space", screenshot: "Ctrl+Shift+S", look: "Ctrl+Alt+Space", clipboard: "Ctrl+Shift+V", search: "Ctrl+Shift+F", send: "Ctrl+Return", hide: "Escape" } });
      draw();
    })),
  ]);
}

function plan() {
  const p = state.key.plan ?? {}, name = p.type ? p.type[0].toUpperCase() + p.type.slice(1) : "";
  const text = p.ready ? `Połączono z planem ${name}. Rozmowy korzystają z limitu subskrypcji. Dopłata jest możliwa tylko wtedy, gdy masz na koncie włączone płatne dodatkowe użycie.`
    : p.installed ? "Claude Code nie jest zalogowany kontem claude.ai. Uruchom w terminalu polecenie „claude”, wpisz /login i sprawdź ponownie."
      : "Nie znaleziono Claude Code. Zainstaluj go i zaloguj się, żeby korzystać z planu bez klucza API.";
  return h("div.stack", row(p.ready ? "Działa przez Claude Code" : "Niepołączono", button("Sprawdź ponownie", async () => { const now = await call("plan.check"); toast(now.ready ? "Plan jest dostępny" : "Plan nadal niedostępny", now.ready ? "info" : "error"); draw(); }), text),
    h("p.muted", "Aplikacja uruchamia oficjalny program Claude Code i nie ma dostępu do Twojego logowania. Limit jest wspólny z claude.ai i Claude Code."));
}

function apiKey() {
  const input = h("input", { type: "password", placeholder: "sk-ant-…", autocomplete: "off", "aria-label": "Klucz API" });
  const k = state.key;
  return h("div.stack",
    h("p", k.present ? ["Zapisany klucz: ", h("code", k.hint)] : "Nie dodano klucza."),
    !k.persistent && h("p.problem", icon("info"), "Systemowy magazyn haseł jest niedostępny lub zablokowany. Klucz działa tylko do zamknięcia aplikacji; nie zapisuję go w pliku."),
    h("form.inline-form", { onsubmit: act(async (e) => {
      e.preventDefault();
      state.key = await call("key.set", { key: input.value });
      input.value = "";
      toast(state.key.persistent ? "Klucz zapisany w magazynie haseł" : "Klucz działa do zamknięcia aplikacji");
      draw();
      try { state.models = await call("models.refresh"); toast("Połączenie z API działa"); draw(); } catch (error) { toast(error.message, "error"); }
    }) }, input, h("button.button.primary", { type: "submit" }, "Zapisz i sprawdź"),
    k.present && button("Usuń", async () => { if (await ask("Usunąć klucz API?", { text: "Klucz zniknie z magazynu haseł na tym komputerze.", ok: "Usuń", danger: true })) { state.key = await call("key.delete"); draw(); } }, "danger")),
    h("p.muted", "Klucz utworzysz w ", h("a", { href: "https://platform.claude.com/settings/keys" }, "Claude Console"), ". API jest rozliczane osobno, za zużyte tokeny, na konto w Console. Zużycie i płatności sprawdzisz w Console."),
    h("p.muted", "Modele API bez zapisanego klucza użyją zmiennej ANTHROPIC_API_KEY albo logowania „ant auth login”, jeśli są skonfigurowane."));
}

const MODES = [["off", "Wyłączony"], ["ask", "Pytaj przed zmianami"], ["full", "Pełny, bez pytania"]];
function access() {
  const mode = setting("tools.mode"), folder = setting("tools.folder");
  const change = act(async (value) => {
    if (value !== "full" || await ask("Pozwolić na wszystko bez pytania?", { text: "Claude będzie zmieniać i usuwać pliki oraz uruchamiać polecenia bez Twojej zgody. Błędna odpowiedź albo podstępna treść w pliku lub na stronie może wtedy wyrządzić szkodę.", ok: "Pozwól", danger: true })) await save({ "tools.mode": value });
    draw();
  });
  return [
    row("Dostęp do plików i poleceń", select(mode, MODES, change), "Dotyczy modeli „plan”. Przy „Pytaj przed zmianami” Claude sam czyta pliki w folderze roboczym, a o zmiany i większość poleceń pyta w rozmowie."),
    mode !== "off" && row("Folder roboczy", h("span.inline", button("Wybierz…", async () => { await call("tools.folder"); draw(); }), folder && button("Domowy", async () => { await call("tools.folder", { reset: true }); draw(); })), folder || "Katalog domowy"),
    h("p.muted", "Czytane pliki trafiają do Anthropic, tak jak w Claude Code w terminalu, i zużywają limit planu. Wykonane działania znajdziesz w rozwijanym „Tok rozumowania i działania” nad odpowiedzią."),
  ];
}

function systemPrompt() {
  const area = h("textarea", { rows: 4, value: setting("claude.system"), placeholder: "Np. „Odpowiadaj po polsku, zwięźle.”", "aria-label": "Instrukcje dla wszystkich rozmów" });
  area.addEventListener("change", () => put("claude.system")(area.value));
  return h("label.field", h("span", "Instrukcje dla wszystkich rozmów"), area);
}

function dataPage() {
  return later(call("data.info"), (d) => [
    row("Folder danych", button("Przenieś…", async () => {
      const choice = await call("data.move_pick");
      if (choice && await ask("Przenieść dane?", { text: `Historia i załączniki zostaną skopiowane do ${choice.path}/claude-overlay. Stary folder pozostanie jako kopia.`, ok: "Przenieś" })) { const old = await call("data.move", { token: choice.token }); toast(`Gotowe. Poprzedni folder: ${old}`); }
    }), `${d.dir} · ${bytes(d.size)}`),
    heading("Eksport i import"),
    row("Eksport wszystkich rozmów", button("Eksportuj JSON", async () => { const token = await call("data.export_pick", { format: "json" }); if (token) toast(`Zapisano: ${await call("data.export", { token, format: "json" })}`); }), "Z załącznikami. Pojedynczą rozmowę wyeksportujesz do Markdown lub TXT z jej menu."),
    row("Import", button("Importuj…", async () => { const token = await call("data.import_pick"); if (!token) return; const ids = await call("data.import", { token }); toast(`Zaimportowano rozmów: ${ids.length}`); if (ids[0]) { current?.close(); await open(ids[0]); } }), "Eksport Claude Overlay (JSON, Markdown) oraz eksport danych z claude.ai (JSON, ZIP)."),
    heading("Kopie zapasowe"),
    toggle("data.auto_backup", "Codzienna kopia automatyczna"), numeric("data.backup_keep", "Ile kopii zachować", 1, 60),
    row("Kopia teraz", button("Utwórz kopię", async () => { toast(`Zapisano: ${await call("data.backup")}`); draw(); }), d.backups.length ? `Ostatnia: ${d.backups[0].name} (${bytes(d.backups[0].size)}), razem: ${d.backups.length}` : "Brak kopii"),
    row("Przywracanie", button("Przywróć z kopii…", async () => { const token = await call("data.restore_pick"); if (token && await ask("Przywrócić kopię?", { text: "Bieżąca historia zostanie zastąpiona. Najpierw powstanie jej kopia „przed-przywroceniem.zip”.", ok: "Przywróć", danger: true })) await call("data.restore", { token }); }, "danger")),
    heading("Pamięć podręczna"),
    row("Miniatury i porzucone pliki", button("Wyczyść", async () => { const r = await call("data.clear_cache"); toast(`Zwolniono ${bytes(r.bytes)}, usunięto porzuconych plików: ${r.attachments}`); draw(); }), `${bytes(d.cache)}. Rozmowy i ich załączniki zostają.`),
  ]);
}

const PAD_LABELS = { south: "A", east: "B", west: "X", north: "Y", l1: "LB / L1", r1: "RB / R1", l2: "LT / L2", r2: "RT / R2", start: "Menu (Start)", select: "Widok (Select)", l3: "Lewa gałka (klik)", r3: "Prawa gałka (klik)" };
const PAD_ACTIONS = { confirm: "Zatwierdź", back: "Cofnij / ukryj", send: "Wyślij", keyboard: "Klawiatura ekranowa", new: "Nowa rozmowa", screenshot: "Screenshot", look: "Pokaż Claude ekran", sidebar: "Historia", context: "Panel kontekstu", settings: "Ustawienia", stop: "Zatrzymaj odpowiedź", prev_chat: "Poprzednia rozmowa", next_chat: "Następna rozmowa", page_up: "Strona w górę", page_down: "Strona w dół", compose: "Przejdź do pola tekstowego", none: "Brak" };
const padMap = () => Object.entries(PAD_LABELS).map(([id, label]) => row(label, select(setting("gamepad.map")[id], state.pad_actions.map((a) => [a, PAD_ACTIONS[a]]), act((v) => save({ "gamepad.map": { ...setting("gamepad.map"), [id]: v } })))));
const gamepads = () => later(call("app.diagnostics"), (d) => h("p.muted", d.Kontrolery === "brak"
  ? "Nie wykryto kontrolera. Uruchom aplikację ze Steam (jako grę spoza Steam), aby Steam Input wystawił pad. W Desktop Mode bez tego działa układ pulpitowy: D-pad jako strzałki, A jako Enter, B jako Esc."
  : `Wykryto: ${d.Kontrolery}. D-pad i lewa gałka przesuwają fokus, prawa gałka przewija.`));

const diagnostics = () => later(Promise.all([call("app.diagnostics"), call("data.info")]), ([d, info]) => [
  ...Object.entries(d).map(([k, v]) => h("div.pair", h("span", k), h("b", v))), h("div.pair", h("span", "Log"), h("b", info.log)),
  h("div.actions", button("Kopiuj", async () => { await call("clipboard.write", { text: Object.entries(d).map(([k, v]) => `${k}: ${v}`).join("\n") }); toast("Skopiowano"); }), button("Zakończ aplikację", () => call("app.quit"), "danger"))]);

let current = null, page = "appearance";
function draw() {
  if (!current) return;
  const top = current.pane.scrollTop;
  current.tabs.replaceChildren(...Object.entries(pages).map(([id, [label]]) => h("button.tab", { type: "button", role: "tab", "aria-selected": String(id === page), onclick: () => { page = id; draw(); current.tabs.querySelector("[aria-selected=true]").focus(); } }, label)));
  current.pane.replaceChildren(...pages[page][1]().filter(Boolean));
  if (current.shown === page) requestAnimationFrame(() => { current && (current.pane.scrollTop = top); });
  current.shown = page;
}

export function openSettings(target) {
  if (target && pages[target]) page = target;
  if (!current) {
    const d = dialog("Ustawienia", { wide: true, onclose: () => { current = null; } });
    d.el.classList.add("settings");
    current = { close: d.close, tabs: h("div.settings-tabs", { role: "tablist" }), pane: h("div.settings-pane", { role: "tabpanel" }) };
    d.body.append(current.tabs, current.pane);
  }
  draw();
  current.tabs.querySelector("[aria-selected=true]").focus();
}
on("key-ready", () => { if (current && page === "claude" && document.activeElement?.type !== "password") draw(); });
on("gamepads", () => { if (current && page === "gamepad") draw(); });
