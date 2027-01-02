// Dostawcy i role widziane przez interfejs: jedno miejsce, które je pobiera i pamięta.
import { call, on } from "./rpc.js";

export const directory = { providers: [], roles: null };
const listeners = new Set();
export const onDirectory = (fn) => { listeners.add(fn); return fn; };
const changed = () => listeners.forEach((fn) => fn());

let generation = 0, lastLoad, writes = Promise.resolve();
// Kolejność kliknięć jest ważna także wtedy, gdy pula RPC ma kilka wolnych wątków.
export function changeRole(method, args) {
  const request = writes.then(() => call(method, args));
  writes = request.catch(() => {});
  return request;
}

export function loadDirectory() {
  const ticket = ++generation, roles = directory.roles;
  lastLoad = Promise.all([call("providers.list"), call("roles.get")]).then(([providers, rows]) => {
    if (ticket !== generation) return lastLoad;
    directory.providers = providers;
    if (roles === directory.roles) directory.roles = rows; // nowsze zdarzenie roles ma pierwszeństwo
    changed();
    return directory;
  });
  return lastLoad;
}

// To samo porównanie co `same_model` w providers/adapter.py.
export const sameModel = (a, b) => { const plain = (m) => (m ?? "").split(":").pop().replace(/-\d{8}$/, ""); return plain(a) === plain(b); };
export const providerName = (id) => directory.providers.find((p) => p.id === id)?.name ?? id ?? "";
export const providerColor = (id) => directory.providers.find((p) => p.id === id)?.color ?? "var(--faint)";
/** Wykonawcy, którzy mogą teraz przyjąć zadanie w tle. */
export const workers = () => directory.providers.filter((p) => p.status.ready && p.capabilities.tasks);

on("roles", (roles) => { directory.roles = roles; changed(); });
on("models", () => { loadDirectory().catch(() => {}); });
