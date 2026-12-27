// Jedyny kanał do backendu: wywołania metod i zdarzenia.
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

/** @returns {Promise<any>} */
export function call(method, args = {}) {
  return new Promise((resolve, reject) => {
    const id = ++counter;
    waiting.set(id, { resolve, reject });
    backend.call(id, method, JSON.stringify(args));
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
