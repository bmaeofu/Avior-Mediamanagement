/**
 * Cached boot state in IndexedDB.
 *
 * The browser saves the last boot payload so a page reload renders immediately
 * while the app refreshes from the server in the background. The store keeps
 * one record; each new boot overwrites it.
 */
export interface BootCache {
  savedAt: string;
  status?: unknown;
  channels?: unknown;
  decisions?: unknown;
  timers?: unknown;
  history?: unknown;
  runs?: unknown;
  includes?: unknown;
  exclusions?: unknown;
  config?: unknown;
}

const DB_NAME = "avior-mediamanagement";
const STORE = "boot";
const KEY = "last";
/** The library page is stored apart: it changes on every visit, the boot state
 *  only once per reload. */
const LIBRARY_KEY = "library";

function open(): Promise<IDBDatabase | null> {
  if (typeof indexedDB === "undefined") return Promise.resolve(null);
  const { promise, resolve } = Promise.withResolvers<IDBDatabase | null>();
  const request = indexedDB.open(DB_NAME, 1);
  request.onupgradeneeded = () => {
    const database = request.result;
    if (!database.objectStoreNames.contains(STORE)) database.createObjectStore(STORE);
  };
  request.onsuccess = () => resolve(request.result);
  // A browser that refuses storage must not break the app.
  request.onerror = () => resolve(null);
  return promise;
}

export async function loadBootCache(): Promise<BootCache | null> {
  const database = await open();
  if (!database) return null;
  try {
    const { promise, resolve } = Promise.withResolvers<BootCache | null>();
    const request = database.transaction(STORE, "readonly").objectStore(STORE).get(KEY);
    request.onsuccess = () => resolve((request.result as BootCache | undefined) ?? null);
    request.onerror = () => resolve(null);
    return await promise;
  } finally {
    database.close();
  }
}

import { isProxy, toRaw } from "vue";

function unwrapPlain<T>(value: T): T {
  const raw = isProxy(value) ? toRaw(value) : value;
  if (raw === null || typeof raw !== "object") return raw;
  if (Array.isArray(raw)) {
    let changed = false;
    const out = new Array(raw.length);
    for (let i = 0; i < raw.length; i += 1) {
      const next = unwrapPlain(raw[i]);
      if (next !== raw[i]) changed = true;
      out[i] = next;
    }
    return (changed ? out : raw) as unknown as T;
  }
  if (raw instanceof Date || raw instanceof RegExp) return raw;
  const record = raw as Record<string, unknown>;
  const out: Record<string, unknown> = {};
  let changed = false;
  for (const key of Object.keys(record)) {
    const next = unwrapPlain(record[key]);
    if (next !== record[key]) changed = true;
    out[key] = next;
  }
  return (changed ? out : raw) as unknown as T;
}

export async function saveBootCache(payload: BootCache): Promise<void> {
  const database = await open();
  if (!database) return;
  try {
    // Omit decisions from boot cache writes: decisions load lazily on the planning tab.
    const { decisions: _omit, ...rest } = payload;
    const plain = unwrapPlain(rest) as BootCache;
    const { promise, resolve } = Promise.withResolvers<void>();
    const transaction = database.transaction(STORE, "readwrite");
    transaction.objectStore(STORE).put(plain, KEY);
    transaction.oncomplete = () => resolve();
    transaction.onerror = () => resolve();
    await promise;
  } finally {
    database.close();
  }
}

/**
 * Stores the library page separately from boot state so updating it does not rewrite
 * the whole boot record. Bump LIBRARY_CACHE_VERSION whenever row payloads gain fields.
 */
const LIBRARY_CACHE_VERSION = 2;

export async function saveLibraryCache(page: unknown): Promise<void> {
  const database = await open();
  if (!database) return;
  try {
    const { promise, resolve } = Promise.withResolvers<void>();
    const transaction = database.transaction(STORE, "readwrite");
    transaction.objectStore(STORE).put(
      unwrapPlain({ page, version: LIBRARY_CACHE_VERSION }),
      LIBRARY_KEY,
    );
    transaction.oncomplete = () => resolve();
    transaction.onerror = () => resolve();
    await promise;
  } finally {
    database.close();
  }
}

export async function loadLibraryCache<T>(): Promise<T | null> {
  const database = await open();
  if (!database) return null;
  try {
    const { promise, resolve } = Promise.withResolvers<void>();
    const request = database.transaction(STORE, "readonly").objectStore(STORE).get(LIBRARY_KEY);
    request.onsuccess = () => resolve();
    request.onerror = () => resolve();
    await promise;
    const stored = request.result as { page?: T; version?: number } | undefined;
    // Drop cached pages from an older schema version that lack newer table fields.
    if (!stored || stored.version !== LIBRARY_CACHE_VERSION) return null;
    return stored.page ?? null;
  } finally {
    database.close();
  }
}
