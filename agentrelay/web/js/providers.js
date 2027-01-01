// Dostawcy i role widziane przez interfejs: jedno miejsce, które je pobiera i pamięta.
import { call, on } from "./rpc.js";

export const directory = { providers: [], roles: null };
const listeners = new Set();
export const onDirectory = (fn) => { listeners.add(fn); return fn; };
const changed = () => listeners.forEach((fn) => fn());

export async function loadDirectory() {
  [directory.providers, directory.roles] = await Promise.all([call("providers.list"), call("roles.get")]);
  changed();
  return directory;
}

export const providerName = (id) => directory.providers.find((p) => p.id === id)?.name ?? id ?? "";
export const providerColor = (id) => directory.providers.find((p) => p.id === id)?.color ?? "var(--faint)";
/** Wykonawcy, którzy mogą teraz przyjąć zadanie w tle. */
export const workers = () => directory.providers.filter((p) => p.status.ready && p.capabilities.tasks);

on("roles", (roles) => { directory.roles = roles; changed(); });
on("models", () => { loadDirectory().catch(() => {}); });
