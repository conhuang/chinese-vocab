import type { PendingReview, SrsStore, VocabDataset } from '../types';

const DB_NAME = 'moci_offline_v1';
const DB_VERSION = 1;
const STORE_KV = 'kv';
const STORE_REVIEWS = 'pending_reviews';
const FALLBACK_PENDING_KEY = 'moci_pending_reviews_v1';

export interface CachedDatasetRecord {
  dataset: VocabDataset;
  etag: string | null;
  cachedAt: number;
}

// In-memory fallback for older Kobo QtWebKit browsers or private browsing without IndexedDB
let memoryDataset: CachedDatasetRecord | null = null;
let memorySrs: SrsStore | null = null;
let memoryPendingReviews: PendingReview[] = [];
let idbUnavailable = false;
let dbPromise: Promise<IDBDatabase | null> | null = null;

function readFallbackPending(): PendingReview[] {
  try {
    const raw = localStorage.getItem(FALLBACK_PENDING_KEY);
    if (!raw) return [...memoryPendingReviews];
    const parsed = JSON.parse(raw);
    if (Array.isArray(parsed)) {
      memoryPendingReviews = parsed;
      return [...parsed];
    }
  } catch {
    // ignore storage errors
  }
  return [...memoryPendingReviews];
}

function writeFallbackPending(items: PendingReview[]): void {
  memoryPendingReviews = [...items];
  try {
    if (items.length === 0) {
      localStorage.removeItem(FALLBACK_PENDING_KEY);
    } else {
      localStorage.setItem(FALLBACK_PENDING_KEY, JSON.stringify(items));
    }
  } catch {
    // ignore quota errors
  }
}

function openDb(): Promise<IDBDatabase | null> {
  if (idbUnavailable) return Promise.resolve(null);
  if (typeof window === 'undefined' || !('indexedDB' in window) || !window.indexedDB) {
    idbUnavailable = true;
    return Promise.resolve(null);
  }
  if (dbPromise) return dbPromise;

  dbPromise = new Promise<IDBDatabase | null>((resolve) => {
    let settled = false;
    const finish = (db: IDBDatabase | null) => {
      if (settled) return;
      settled = true;
      if (!db) {
        idbUnavailable = true;
        dbPromise = null;
      }
      resolve(db);
    };

    // Guard against hung IDB open in older embedded WebKit engines
    const timer = window.setTimeout(() => finish(null), 1500);

    try {
      const req = window.indexedDB.open(DB_NAME, DB_VERSION);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(STORE_KV)) {
          db.createObjectStore(STORE_KV);
        }
        if (!db.objectStoreNames.contains(STORE_REVIEWS)) {
          db.createObjectStore(STORE_REVIEWS, { keyPath: 'clientReviewId' });
        }
      };
      req.onsuccess = () => {
        window.clearTimeout(timer);
        const db = req.result;
        db.onversionchange = () => {
          db.close();
          dbPromise = null;
        };
        finish(db);
      };
      req.onerror = () => {
        window.clearTimeout(timer);
        finish(null);
      };
      req.onblocked = () => {
        window.clearTimeout(timer);
        finish(null);
      };
    } catch {
      window.clearTimeout(timer);
      finish(null);
    }
  });

  return dbPromise;
}

async function kvGet<T>(key: string): Promise<T | null> {
  const db = await openDb();
  if (!db) return null;
  return new Promise<T | null>((resolve) => {
    try {
      const tx = db.transaction(STORE_KV, 'readonly');
      const req = tx.objectStore(STORE_KV).get(key);
      req.onsuccess = () => resolve((req.result as T | undefined) ?? null);
      req.onerror = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
}

async function kvSet<T>(key: string, value: T): Promise<void> {
  const db = await openDb();
  if (!db) return;
  return new Promise<void>((resolve) => {
    try {
      const tx = db.transaction(STORE_KV, 'readwrite');
      tx.objectStore(STORE_KV).put(value, key);
      tx.oncomplete = () => resolve();
      tx.onerror = () => resolve();
    } catch {
      resolve();
    }
  });
}

export async function getCachedDataset(): Promise<CachedDatasetRecord | null> {
  if (memoryDataset) return memoryDataset;
  const record = await kvGet<CachedDatasetRecord>('dataset');
  if (record && record.dataset) {
    memoryDataset = record;
    return record;
  }
  return null;
}

export async function setCachedDataset(dataset: VocabDataset, etag: string | null): Promise<void> {
  const record: CachedDatasetRecord = {
    dataset,
    etag,
    cachedAt: Date.now(),
  };
  memoryDataset = record;
  await kvSet('dataset', record);
}

export async function getCachedSrs(): Promise<SrsStore | null> {
  if (memorySrs) return memorySrs;
  const record = await kvGet<{ store: SrsStore; cachedAt: number }>('srs');
  if (record && record.store) {
    memorySrs = record.store;
    return record.store;
  }
  return null;
}

export async function setCachedSrs(store: SrsStore): Promise<void> {
  memorySrs = store;
  await kvSet('srs', { store, cachedAt: Date.now() });
}

export async function getPendingReviews(): Promise<PendingReview[]> {
  const db = await openDb();
  if (!db) {
    return readFallbackPending().sort((a, b) => a.clientReviewedAt - b.clientReviewedAt);
  }
  return new Promise<PendingReview[]>((resolve) => {
    try {
      const tx = db.transaction(STORE_REVIEWS, 'readonly');
      const req = tx.objectStore(STORE_REVIEWS).getAll();
      req.onsuccess = () => {
        const items = Array.isArray(req.result) ? (req.result as PendingReview[]) : [];
        items.sort((a, b) => a.clientReviewedAt - b.clientReviewedAt);
        resolve(items);
      };
      req.onerror = () => resolve(readFallbackPending());
    } catch {
      resolve(readFallbackPending());
    }
  });
}

export async function enqueuePendingReview(review: PendingReview): Promise<void> {
  const db = await openDb();
  if (!db) {
    const existing = readFallbackPending().filter((r) => r.clientReviewId !== review.clientReviewId);
    existing.push(review);
    writeFallbackPending(existing);
    return;
  }
  return new Promise<void>((resolve) => {
    try {
      const tx = db.transaction(STORE_REVIEWS, 'readwrite');
      tx.objectStore(STORE_REVIEWS).put(review);
      tx.oncomplete = () => resolve();
      tx.onerror = () => {
        const existing = readFallbackPending().filter((r) => r.clientReviewId !== review.clientReviewId);
        existing.push(review);
        writeFallbackPending(existing);
        resolve();
      };
    } catch {
      resolve();
    }
  });
}

export async function removePendingReview(clientReviewId: string): Promise<void> {
  const db = await openDb();
  if (!db) {
    writeFallbackPending(readFallbackPending().filter((r) => r.clientReviewId !== clientReviewId));
    return;
  }
  return new Promise<void>((resolve) => {
    try {
      const tx = db.transaction(STORE_REVIEWS, 'readwrite');
      tx.objectStore(STORE_REVIEWS).delete(clientReviewId);
      tx.oncomplete = () => resolve();
      tx.onerror = () => resolve();
    } catch {
      resolve();
    }
  });
}
