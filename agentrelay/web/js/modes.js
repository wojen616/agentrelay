// Tryby głównego edytora Codexa. Rozmowa jest jedna; tryb mówi tylko, dokąd idzie następna wiadomość.
// `conversation`: tryb zapisywany w rozmowie, która sama odpowiada (instrukcje: MODE_NOTES w codex/engine.py).
// `task`: wiadomość staje się zadaniem w tle, a w rozmowie zostaje jego karta (codex/work.py).
export const MODES = [
  { id: "chat", label: "Chat", conversation: "chat" },
  { id: "workshop", label: "Prompt Workshop", conversation: "workshop" },
  { id: "worker", label: "Worker", task: true },
];
export const modeOf = (id) => MODES.find((m) => m.id === id) ?? MODES[0];
export const OPEN_STATUSES = ["queued", "paused", "starting", "running", "approval", "input", "rate_limited"]; // zadanie jeszcze nie skończone
