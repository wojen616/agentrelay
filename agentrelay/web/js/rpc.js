// Jedyny kanał do backendu: wywołania metod i zdarzenia.
import { codex } from "./flavor.js";

let backend;
let counter = 0;
const waiting = new Map();
const listeners = new Map();

export function connect() {
  return new Promise((resolve) => {
    new QWebChannel(qt.webChannelTransport, (channel) => {
      backend = channel.objects.backend;
      backend.reply.connect((id, raw) => {
        const { ok, value, error } = JSON.parse(raw);
        const { resolve: yes, reject: no } = waiting.get(id);
        waiting.delete(id);
        ok ? yes(value) : no(new Error(error));
      });
      backend.event.connect((name, raw) => emit(name, JSON.parse(raw)));
      resolve();
    });
  });
}

// W oknie Codexa te same wywołania trafiają do jego historii i silnika (backend rejestruje je z przedrostkiem „codex.”).
const SHARED = /^(chat|thread|draft|folder|activity)\.|^(app\.(lists|current|set_current)|data\.export(_pick)?|screen\.(eye|look)|shot\.take)$/;
const route = codex ? (method) => (SHARED.test(method) ? `codex.${method}` : method) : (method) => method;

/** Panel „Ask Codex” w oknie Claude woła te same metody co okno Codexa. */
export const codexCall = (method, args) => call(SHARED.test(method) ? `codex.${method}` : method, args);

/** @returns {Promise<any>} */
export function call(method, args = {}) {
  return new Promise((resolve, reject) => {
    const id = ++counter;
    waiting.set(id, { resolve, reject });
    backend.call(id, route(method), JSON.stringify(args));
  });
}

export function on(name, fn) {
  if (!listeners.has(name)) listeners.set(name, new Set());
  listeners.get(name).add(fn);
  return () => listeners.get(name).delete(fn);
}

export function emit(name, payload) {
  for (const fn of listeners.get(name) ?? []) fn(payload);
}
