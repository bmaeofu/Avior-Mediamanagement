/**
 * The last boot state, kept in the browser.
 *
 * Pressing F5 used to throw the whole state away and pull 14 MB of decisions
 * again, with a blocking overlay on top. The state the service answered last is
 * therefore kept in IndexedDB: the page renders from it immediately and refreshes
 * in the background. The store holds one record; a new boot replaces it.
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

export async function saveBootCache(payload: BootCache): Promise<void> {
  const database = await open();
  if (!database) return;
  try {
    // Vue hands out reactive proxies; structured clone refuses them, so the
    // payload is reduced to plain data first.
    const plain = JSON.parse(JSON.stringify(payload)) as BootCache;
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
 * Remembers the library page the operator last saw. It is one page of rows, so it
 * is stored next to the boot state rather than inside it - rewriting the boot
 * record would clone every decision again.
 */
/**
 * Bumped whenever the row payload gains a field: a page cached by the previous
 * version would be shown without it and the new columns would read empty.
 */
const LIBRARY_CACHE_VERSION = 2;

export async function saveLibraryCache(page: unknown): Promise<void> {
  const database = await open();
  if (!database) return;
  try {
    const { promise, resolve } = Promise.withResolvers<void>();
    const transaction = database.transaction(STORE, "readwrite");
    transaction.objectStore(STORE).put(
      JSON.parse(JSON.stringify({ page, version: LIBRARY_CACHE_VERSION })),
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
    // An older page carries fewer fields than the table now renders.
    if (!stored || stored.version !== LIBRARY_CACHE_VERSION) return null;
    return stored.page ?? null;
  } finally {
    database.close();
  }
}
