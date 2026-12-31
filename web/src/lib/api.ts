import type {
  AuthState,
  CaptureTextRequest,
  CaptureTextResponse,
  ClientSurface,
  ContextPatchRequest,
  PendingReview,
  SrsCardState,
  SrsStore,
  SyncRun,
  SyncStatus,
  VocabDataset,
  WordEncounter,
} from '../types';
import {
  enqueuePendingReview,
  getCachedDataset,
  getCachedSrs,
  getPendingReviews,
  removePendingReview,
  setCachedDataset,
  setCachedSrs,
} from './offlineDb';
import { computeNextReview, loadSrsStore, saveSrsStore } from './srs';

const MIGRATED_FLAG_KEY = 'moci_srs_migrated_v1';

export class ApiError extends Error {
  status: number;
  code: string;
  details?: Record<string, unknown>;

  constructor(status: number, code: string, message: string, details?: Record<string, unknown>) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export function getClientSurface(eink: boolean): ClientSurface {
  if (eink) return 'kobo';
  if (typeof navigator !== 'undefined') {
    const ua = navigator.userAgent || '';
    if (/iPhone|iPad|iPod/i.test(ua)) return 'ios';
    if (/Kobo/i.test(ua)) return 'kobo';
  }
  return 'desktop';
}

export function generateUuid(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  // RFC-4122 v4 fallback for older Kobo QtWebKit browsers
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    const v = c === 'x' ? r : (r & 0x3) | 0x8;
    return v.toString(16);
  });
}

async function parseErrorResponse(res: Response): Promise<ApiError> {
  try {
    const data = await res.json();
    if (data && data.error) {
      return new ApiError(
        res.status,
        String(data.error.code || `HTTP_${res.status}`),
        String(data.error.message || res.statusText || 'Request failed'),
        data.error.details
      );
    }
    if (data && typeof data.detail === 'string') {
      return new ApiError(res.status, `HTTP_${res.status}`, data.detail);
    }
  } catch {
    // ignore non-JSON body
  }
  return new ApiError(res.status, `HTTP_${res.status}`, res.statusText || `HTTP ${res.status}`);
}

function isNetworkFailure(err: unknown): boolean {
  if (err instanceof ApiError) return false;
  if (err instanceof TypeError) return true;
  if (typeof navigator !== 'undefined' && navigator.onLine === false) return true;
  return false;
}

async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers || {});
  const method = (init.method || 'GET').toUpperCase();
  if (method !== 'GET' && method !== 'HEAD') {
    if (!headers.has('Content-Type') && typeof init.body === 'string') {
      headers.set('Content-Type', 'application/json');
    }
    headers.set('X-Requested-With', 'fetch');
  }

  return fetch(path, {
    ...init,
    headers,
    credentials: 'same-origin',
  });
}

export async function fetchAuthMe(): Promise<AuthState> {
  const res = await apiFetch('/api/auth/me');
  if (!res.ok) {
    if (res.status === 401) {
      return { authenticated: false, authRequired: true };
    }
    throw await parseErrorResponse(res);
  }
  const data = await res.json();
  return {
    authenticated: Boolean(data.authenticated),
    authRequired: Boolean(data.authRequired ?? data.auth_required),
  };
}

export async function loginWithPassphrase(passphrase: string): Promise<void> {
  const res = await apiFetch('/api/auth/login', {
    method: 'POST',
    body: JSON.stringify({ passphrase }),
  });
  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
}

export async function logout(allSessions = false): Promise<void> {
  const path = allSessions ? '/api/auth/logout-all' : '/api/auth/logout';
  const res = await apiFetch(path, {
    method: 'POST',
    body: JSON.stringify({}),
  });
  if (!res.ok && res.status !== 401) {
    throw await parseErrorResponse(res);
  }
}

export interface DatasetLoadResult {
  dataset: VocabDataset;
  etag: string | null;
  fromCache: boolean;
  isStaticFallback: boolean;
}

export async function fetchDataset(options?: { force?: boolean }): Promise<DatasetLoadResult> {
  const cached = await getCachedDataset();
  const headers: Record<string, string> = {};
  if (!options?.force && cached?.etag) {
    headers['If-None-Match'] = cached.etag;
  }

  try {
    const res = await apiFetch('/api/dataset', { headers });
    if (res.status === 304 && cached) {
      return {
        dataset: cached.dataset,
        etag: cached.etag,
        fromCache: false,
        isStaticFallback: false,
      };
    }
    if (res.status === 401) {
      throw await parseErrorResponse(res);
    }
    if (!res.ok) {
      throw await parseErrorResponse(res);
    }
    const dataset = (await res.json()) as VocabDataset;
    const etag = res.headers.get('ETag');
    await setCachedDataset(dataset, etag);
    return {
      dataset,
      etag,
      fromCache: false,
      isStaticFallback: false,
    };
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) {
      throw err;
    }
    if (cached) {
      return {
        dataset: cached.dataset,
        etag: cached.etag,
        fromCache: true,
        isStaticFallback: false,
      };
    }
    // Graceful fallback to static Phase 1 /vocab_data.json if backend is not running
    try {
      const staticRes = await fetch('/vocab_data.json');
      if (staticRes.ok) {
        const staticData = (await staticRes.json()) as VocabDataset;
        return {
          dataset: staticData,
          etag: null,
          fromCache: false,
          isStaticFallback: true,
        };
      }
    } catch {
      // ignore fallback failure
    }
    throw err;
  }
}

function normalizeSrsPayload(data: unknown): {
  store: SrsStore;
  serverTime?: number;
  reviewedToday?: number;
  newStudiedToday?: number;
} {
  if (!data || typeof data !== 'object') {
    return { store: {} };
  }
  const obj = data as Record<string, unknown>;
  const rawCards = (obj.cards ?? obj.srs ?? obj.store) as Record<string, SrsCardState> | undefined;

  if (rawCards && typeof rawCards === 'object') {
    return {
      store: rawCards,
      serverTime: typeof obj.serverTime === 'number' ? obj.serverTime : undefined,
      reviewedToday: typeof obj.reviewedToday === 'number' ? obj.reviewedToday : undefined,
      newStudiedToday: typeof obj.newStudiedToday === 'number' ? obj.newStudiedToday : undefined,
    };
  }

  // Fallback if backend returned flat map of SrsCardState
  const store: SrsStore = {};
  for (const [k, v] of Object.entries(obj)) {
    if (v && typeof v === 'object' && 'dueAt' in (v as Record<string, unknown>)) {
      store[k] = v as SrsCardState;
    }
  }
  return { store };
}

export async function fetchSrs(): Promise<{
  store: SrsStore;
  serverTime?: number;
  reviewedToday?: number;
  newStudiedToday?: number;
  offline: boolean;
}> {
  const tzOffset = new Date().getTimezoneOffset();
  try {
    const res = await apiFetch(`/api/srs?tzOffsetMinutes=${encodeURIComponent(String(tzOffset))}`);
    if (res.status === 401) throw await parseErrorResponse(res);
    if (!res.ok) throw await parseErrorResponse(res);
    const parsed = normalizeSrsPayload(await res.json());
    await setCachedSrs(parsed.store);
    return { ...parsed, offline: false };
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) throw err;
    const cached = (await getCachedSrs()) ?? loadSrsStore();
    return { store: cached, offline: true };
  }
}

export async function submitReview(
  req: PendingReview,
  prevCard?: SrsCardState
): Promise<{
  card: SrsCardState;
  reviewLogId?: number | null;
  queuedOffline: boolean;
}> {
  try {
    const res = await apiFetch('/api/srs/review', {
      method: 'POST',
      body: JSON.stringify(req),
    });
    if (res.status === 401) throw await parseErrorResponse(res);
    if (!res.ok) throw await parseErrorResponse(res);
    const data = await res.json();
    return {
      card: data.card as SrsCardState,
      reviewLogId: typeof data.reviewLogId === 'number' ? data.reviewLogId : null,
      queuedOffline: false,
    };
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) throw err;
    if (isNetworkFailure(err) || (err instanceof ApiError && err.status >= 500)) {
      await enqueuePendingReview(req);
      const optimistic = computeNextReview(req.wordId, prevCard, req.rating, req.clientReviewedAt);
      return {
        card: optimistic,
        reviewLogId: null,
        queuedOffline: true,
      };
    }
    throw err;
  }
}

export async function replayPendingReviews(): Promise<{
  replayed: number;
  remaining: number;
  updatedCards: SrsStore;
}> {
  const pending = await getPendingReviews();
  const updatedCards: SrsStore = {};
  let replayed = 0;

  for (const item of pending) {
    try {
      const res = await apiFetch('/api/srs/review', {
        method: 'POST',
        body: JSON.stringify(item),
      });
      if (res.status === 401) {
        break;
      }
      if (res.ok) {
        const data = await res.json();
        if (data?.card) {
          updatedCards[item.wordId] = data.card as SrsCardState;
        }
        await removePendingReview(item.clientReviewId);
        replayed += 1;
      } else if (res.status >= 400 && res.status < 500 && res.status !== 429) {
        // Drop permanently invalid review (e.g. deleted word 404) so queue does not wedge forever
        await removePendingReview(item.clientReviewId);
      } else {
        break;
      }
    } catch {
      break;
    }
  }

  const remaining = (await getPendingReviews()).length;
  return { replayed, remaining, updatedCards };
}

export async function undoReview(reviewLogId?: number | null): Promise<{
  wordId: string;
  card: SrsCardState | null;
}> {
  const body = typeof reviewLogId === 'number' ? { reviewLogId } : {};
  const res = await apiFetch('/api/srs/undo', {
    method: 'POST',
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
  const data = await res.json();
  return {
    wordId: String(data.wordId ?? data.word_id ?? ''),
    card: (data.card ?? data.restoredState ?? null) as SrsCardState | null,
  };
}

export async function syncSrsBulk(
  cards: SrsStore,
  mode: 'merge' | 'replace' = 'merge'
): Promise<{
  store?: SrsStore;
  imported: number;
  skippedIds: string[];
}> {
  const res = await apiFetch('/api/srs', {
    method: 'PUT',
    body: JSON.stringify({ cards, mode }),
  });
  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
  const data = await res.json();
  return {
    store: (data.cards ?? data.store) as SrsStore | undefined,
    imported: Number(data.imported ?? data.updated ?? Object.keys(cards).length),
    skippedIds: Array.isArray(data.skippedIds) ? data.skippedIds : [],
  };
}

export async function resetWordSrs(wordId: string): Promise<void> {
  const res = await apiFetch(`/api/srs/${encodeURIComponent(wordId)}`, {
    method: 'DELETE',
  });
  if (!res.ok && res.status !== 404) {
    throw await parseErrorResponse(res);
  }
}

export async function migrateLocalSrsIfNeeded(serverStore: SrsStore): Promise<{
  migratedCount: number;
  mergedStore: SrsStore;
}> {
  let alreadyMigrated = false;
  try {
    alreadyMigrated = localStorage.getItem(MIGRATED_FLAG_KEY) === '1';
  } catch {
    return { migratedCount: 0, mergedStore: serverStore };
  }
  if (alreadyMigrated) {
    return { migratedCount: 0, mergedStore: serverStore };
  }

  const localStore = loadSrsStore();
  const entries = Object.entries(localStore);
  if (entries.length === 0) {
    try {
      localStorage.setItem(MIGRATED_FLAG_KEY, '1');
    } catch {
      // ignore
    }
    return { migratedCount: 0, mergedStore: serverStore };
  }

  // Only upload local cards that are missing on server or strictly newer than server
  const toUpload: SrsStore = {};
  for (const [id, localCard] of entries) {
    const remote = serverStore[id];
    if (
      !remote ||
      localCard.lastReviewedAt > remote.lastReviewedAt ||
      (localCard.lastReviewedAt === remote.lastReviewedAt && localCard.reps > remote.reps)
    ) {
      toUpload[id] = localCard;
    }
  }

  if (Object.keys(toUpload).length === 0) {
    try {
      localStorage.setItem(MIGRATED_FLAG_KEY, '1');
    } catch {
      // ignore
    }
    return { migratedCount: 0, mergedStore: serverStore };
  }

  const result = await syncSrsBulk(toUpload, 'merge');
  try {
    localStorage.setItem(MIGRATED_FLAG_KEY, '1');
  } catch {
    // ignore
  }
  let mergedStore: SrsStore = result.store ?? { ...serverStore, ...toUpload };
  if (!result.store) {
    try {
      const refreshed = await fetchSrs();
      if (!refreshed.offline) {
        mergedStore = refreshed.store;
      }
    } catch {
      // keep optimistic merge
    }
  }
  saveSrsStore(mergedStore);
  await setCachedSrs(mergedStore);
  return {
    migratedCount: result.imported || Object.keys(toUpload).length,
    mergedStore,
  };
}

function normalizeSyncRun(raw: unknown): SyncRun | null {
  if (!raw || typeof raw !== 'object') return null;
  const r = raw as Record<string, unknown>;
  return {
    id: typeof r.id === 'number' ? r.id : null,
    source: typeof r.source === 'string' ? r.source : 'dropbox_kobo',
    status: (r.status as SyncRun['status']) || 'idle',
    wordsAdded: Number(r.wordsAdded ?? r.words_added ?? 0),
    contextsAdded: Number(r.contextsAdded ?? r.contexts_added ?? 0),
    errorMessage:
      typeof r.errorMessage === 'string'
        ? r.errorMessage
        : typeof r.error_message === 'string'
          ? r.error_message
          : null,
    startedAt:
      typeof r.startedAt === 'number'
        ? r.startedAt
        : typeof r.started_at === 'number'
          ? r.started_at
          : null,
    finishedAt:
      typeof r.finishedAt === 'number'
        ? r.finishedAt
        : typeof r.finished_at === 'number'
          ? r.finished_at
          : null,
  };
}

export async function triggerDropboxSync(force = false): Promise<SyncRun> {
  const res = await apiFetch('/api/sync/dropbox', {
    method: 'POST',
    body: JSON.stringify({ force }),
  });
  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
  const data = await res.json();
  return normalizeSyncRun(data.run ?? data) ?? {
    status: 'success',
    wordsAdded: 0,
    contextsAdded: 0,
  };
}

export async function fetchSyncStatus(): Promise<SyncStatus> {
  try {
    const res = await apiFetch('/api/sync/status');
    if (res.status === 401) throw await parseErrorResponse(res);
    if (res.ok) {
      const data = (await res.json()) as Record<string, unknown>;
      const lastRun = normalizeSyncRun(data.lastRun ?? data.last_run ?? data.lastDropboxSync);
      const recentRunsRaw = Array.isArray(data.recentRuns)
        ? data.recentRuns
        : Array.isArray(data.recent_runs)
          ? data.recent_runs
          : [];
      const recentRuns = recentRunsRaw
        .map(normalizeSyncRun)
        .filter((x): x is SyncRun => x !== null);
      const authRevoked = Boolean(
        data.authRevoked ??
          data.auth_revoked ??
          (lastRun?.errorMessage && /dropbox_auth_revoked|invalid_grant/i.test(lastRun.errorMessage))
      );
      return {
        configured: data.configured !== undefined ? Boolean(data.configured) : true,
        running: Boolean(data.running ?? data.inProgress ?? lastRun?.status === 'running'),
        activeRunId: typeof data.activeRunId === 'number' ? data.activeRunId : null,
        authRevoked,
        pendingEnrichments: Number(data.pendingEnrichments ?? data.pending_enrichments ?? 0),
        enrichingCount: Number(data.enrichingCount ?? data.enriching_count ?? 0),
        failedEnrichments: Number(data.failedEnrichments ?? data.failed_enrichments ?? 0),
        lastRun,
        recentRuns,
      };
    }
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) throw err;
  }

  // Fallback to /api/health summary if /api/sync/status is unavailable
  const healthRes = await apiFetch('/api/health');
  if (!healthRes.ok) {
    throw await parseErrorResponse(healthRes);
  }
  const h = (await healthRes.json()) as Record<string, unknown>;
  const lastRun = normalizeSyncRun(h.lastDropboxSync);
  return {
    configured: true,
    running: lastRun?.status === 'running',
    authRevoked: Boolean(
      lastRun?.errorMessage && /dropbox_auth_revoked|invalid_grant/i.test(lastRun.errorMessage)
    ),
    pendingEnrichments: Number(h.pendingEnrichments ?? 0),
    enrichingCount: 0,
    failedEnrichments: Number(h.failedEnrichments ?? 0),
    lastRun,
  };
}

export async function triggerEnrichRun(options?: {
  retryFailed?: boolean;
  autoSplit?: boolean;
  wordIds?: string[];
}): Promise<Record<string, unknown>> {
  const res = await apiFetch('/api/enrich/run', {
    method: 'POST',
    body: JSON.stringify({
      retryFailed: Boolean(options?.retryFailed),
      autoSplit: Boolean(options?.autoSplit),
      ...(options?.wordIds ? { wordIds: options.wordIds } : {}),
    }),
  });
  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
  return (await res.json()) as Record<string, unknown>;
}

export async function captureText(req: CaptureTextRequest): Promise<CaptureTextResponse> {
  const res = await apiFetch('/api/capture/text', {
    method: 'POST',
    body: JSON.stringify(req),
  });
  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
  return (await res.json()) as CaptureTextResponse;
}

export async function updateContext(
  contextId: number,
  patch: ContextPatchRequest
): Promise<{
  context: WordEncounter;
  datasetVersion?: number;
}> {
  const res = await apiFetch(`/api/contexts/${encodeURIComponent(String(contextId))}`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  });
  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
  return (await res.json()) as { context: WordEncounter; datasetVersion?: number };
}

export async function deleteContext(contextId: number): Promise<{
  deleted: boolean;
  contextId: number;
  wordId: string;
  newPrimaryContextId: number | null;
  datasetVersion?: number;
}> {
  const res = await apiFetch(`/api/contexts/${encodeURIComponent(String(contextId))}`, {
    method: 'DELETE',
  });
  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
  return (await res.json()) as {
    deleted: boolean;
    contextId: number;
    wordId: string;
    newPrimaryContextId: number | null;
    datasetVersion?: number;
  };
}

export function getExportUrl(): string {
  return '/api/export';
}
