// Skróty w zapisie Qt („Ctrl+Shift+F”) dopasowywane do zdarzeń klawiatury strony.
import { setting } from "./state.js";

const NAMES = { " ": "Space", Enter: "Return", Escape: "Escape", ArrowUp: "Up", ArrowDown: "Down", ArrowLeft: "Left", ArrowRight: "Right", Delete: "Del", Insert: "Ins", PageUp: "PgUp", PageDown: "PgDown", "+": "+" };

export function toQt(e) {
  if (["Control", "Shift", "Alt", "Meta", "AltGraph", "Dead"].includes(e.key)) return null;
  // Litery i cyfry z położenia klawisza: Ctrl+Shift+2 to nadal „2”, nie „@”.
  const code = /^(?:Key|Digit)(.)$/.exec(e.code);
  const key = code ? code[1] : NAMES[e.key] ?? (e.key.length === 1 ? e.key.toUpperCase() : e.key);
  return [e.ctrlKey && "Ctrl", e.altKey && "Alt", e.shiftKey && "Shift", e.metaKey && "Meta", key].filter(Boolean).join("+");
}

const norm = (s) => { const p = s.replace(/\+\+$/, "+Plus").split("+"), k = p.pop(); return [...p.sort(), k === "Enter" ? "Return" : k === "Esc" ? "Escape" : k].join("+").toLowerCase(); };

export function matches(e, action) {
  const want = setting("shortcuts.keys")?.[action], got = toQt(e);
  return !!want && !!got && norm(want) === norm(got);
}
