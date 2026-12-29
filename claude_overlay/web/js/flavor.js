// Które okno: Claude czy Codex. Komponenty są te same; tu są tylko różnice w nazwach i kluczach.
export const codex = new URLSearchParams(location.search).get("view") === "codex";
export const logo = codex ? "co://app/codex.svg" : "co://app/icon.svg";
/** Ustawienie ze stanem lewego panelu. */
export const historyKey = codex ? "codex.history" : "appearance.history";
