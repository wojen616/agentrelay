// Teksty interfejsu w języku systemu. Dostarcza je backend (strings.js) z jednego katalogu strings.json.
const { lang, strings } = window.I18N;
export const locale = lang === "pl" ? "pl" : "en-US";
// Okno Codexa ma własne brzmienie tekstów, które w oryginale mówią o Claude: klucz z przedrostkiem „codex~”.
const prefix = new URLSearchParams(location.search).get("view") === "codex" ? "codex~" : null;
export const has = (key) => key in strings;
export const tr = (key, params) => {
  const text = (prefix && strings[prefix + key]) ?? strings[key] ?? key;
  return params ? text.replace(/\{(\w+)\}/g, (mark, name) => params[name] ?? mark) : text;
};
document.documentElement.lang = lang;
