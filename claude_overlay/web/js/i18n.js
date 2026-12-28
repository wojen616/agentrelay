// Teksty interfejsu w języku systemu. Dostarcza je backend (strings.js) z jednego katalogu strings.json.
const { lang, strings } = window.I18N;
export const locale = lang === "pl" ? "pl" : "en-US";
export const tr = (key, params) => {
  const text = strings[key] ?? key;
  return params ? text.replace(/\{(\w+)\}/g, (mark, name) => params[name] ?? mark) : text;
};
document.documentElement.lang = lang;
