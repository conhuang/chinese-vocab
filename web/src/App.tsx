import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type {
  AuthState,
  LastReviewRecord,
  PendingReview,
  Rating,
  SrsStore,
  StudyScope,
  SyncStatus,
  VocabDataset,
} from './types';
import {
  ApiError,
  fetchAuthMe,
  fetchDataset,
  fetchSrs,
  fetchSyncStatus,
  generateUuid,
  getClientSurface,
  logout,
  migrateLocalSrsIfNeeded,
  replayPendingReviews,
  resetWordSrs,
  submitReview,
  syncSrsBulk,
  triggerDropboxSync,
  triggerEnrichRun,
  undoReview,
} from './lib/api';
import { getPendingReviews, removePendingReview, setCachedSrs } from './lib/offlineDb';
import {
  computeNextReview,
  loadDailyNewCap,
  loadSrsStore,
  saveDailyNewCap,
  saveSrsStore,
} from './lib/srs';
import { LoginView } from './components/LoginView';
import { StudyView } from './components/StudyView';
import { ClustersView } from './components/ClustersView';
import { PriorityListView } from './components/PriorityListView';
import { StatsView } from './components/StatsView';
import { WordModal } from './components/WordModal';

type Tab = 'study' | 'clusters' | 'list' | 'stats';

const UNDO_WINDOW_MS = 15 * 60 * 1000;

function getInitialEink(): boolean {
  const params = new URLSearchParams(window.location.search);
  if (params.get('eink') === '1' || params.get('eink') === 'true') return true;
  if (params.get('eink') === '0') return false;
  try {
    return localStorage.getItem('moci_eink_v1') === '1';
  } catch {
    return false;
  }
}

export const App: React.FC = () => {
  const [authState, setAuthState] = useState<AuthState>({
    authenticated: true,
    authRequired: false,
  });
  const [authChecked, setAuthChecked] = useState(false);

  const [dataset, setDataset] = useState<VocabDataset | null>(null);
  const [isStaticFallback, setIsStaticFallback] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  const [tab, setTab] = useState<Tab>('study');
  const [scope, setScope] = useState<StudyScope>({ type: 'recommended' });
  const [srs, setSrs] = useState<SrsStore>(() => loadSrsStore());
  const [serverReviewedToday, setServerReviewedToday] = useState<number | undefined>(undefined);
  const [newStudiedToday, setNewStudiedToday] = useState<number>(0);
  const [dailyNewCap, setDailyNewCap] = useState<number>(() => loadDailyNewCap());
  const [extraNewAllowed, setExtraNewAllowed] = useState<number>(0);

  const [eink, setEink] = useState<boolean>(() => getInitialEink());
  const [inspectedWordId, setInspectedWordId] = useState<string | null>(null);

  const [lastReview, setLastReview] = useState<LastReviewRecord | null>(null);
  const [undoing, setUndoing] = useState(false);
  const [pendingOfflineCount, setPendingOfflineCount] = useState(0);

  const [syncStatus, setSyncStatus] = useState<SyncStatus | null>(null);
  const [syncing, setSyncing] = useState(false);
  const [syncMessage, setSyncMessage] = useState<string | null>(null);
  const [enrichingAction, setEnrichingAction] = useState(false);
  const [retryingWordId, setRetryingWordId] = useState<string | null>(null);

  const srsRef = useRef(srs);
  srsRef.current = srs;

  const showToast = useCallback((message: string) => {
    setToast(message);
  }, []);

  useEffect(() => {
    if (!toast) return;
    const t = window.setTimeout(() => setToast(null), 5000);
    return () => window.clearTimeout(t);
  }, [toast]);

  // Apply E-Ink data attribute
  useEffect(() => {
    document.documentElement.dataset.eink = eink ? 'true' : 'false';
    try {
      localStorage.setItem('moci_eink_v1', eink ? '1' : '0');
    } catch {
      // ignore
    }
  }, [eink]);

  const refreshSyncStatus = useCallback(async () => {
    try {
      const status = await fetchSyncStatus();
      setSyncStatus(status);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setAuthState({ authenticated: false, authRequired: true });
      }
    }
  }, []);

  const loadAppData = useCallback(
    async (opts?: { forceDataset?: boolean; silent?: boolean }) => {
      if (!opts?.silent) {
        setLoading(true);
        setError(null);
      }

      try {
        // 1. Check auth state first (gracefully falls through if backend isn't running)
        let backendReachable = true;
        try {
          const auth = await fetchAuthMe();
          setAuthState(auth);
          setAuthChecked(true);
          if (auth.authRequired && !auth.authenticated) {
            setLoading(false);
            return;
          }
        } catch (err) {
          if (err instanceof ApiError && err.status === 401) {
            setAuthState({ authenticated: false, authRequired: true });
            setAuthChecked(true);
            setLoading(false);
            return;
          }
          backendReachable = false;
          setAuthChecked(true);
        }

        // 2. Load dataset (ETag + IndexedDB cache + static fallback)
        const dsResult = await fetchDataset({ force: opts?.forceDataset });
        setDataset(dsResult.dataset);
        setIsStaticFallback(dsResult.isStaticFallback);

        // 3. Replay any offline reviews first if backend is live
        let pendingCount = (await getPendingReviews()).length;
        if (backendReachable && !dsResult.isStaticFallback && pendingCount > 0) {
          const replay = await replayPendingReviews();
          pendingCount = replay.remaining;
          if (replay.replayed > 0) {
            showToast(
              `Synced ${replay.replayed} offline ${replay.replayed === 1 ? 'review' : 'reviews'} to MoCi`
            );
          }
        }
        setPendingOfflineCount(pendingCount);

        // 4. Load SRS state + run one-time Phase 1 localStorage -> backend migration
        if (backendReachable && !dsResult.isStaticFallback) {
          const srsRes = await fetchSrs();
          let currentStore = srsRes.store;
          if (!srsRes.offline) {
            try {
              const migration = await migrateLocalSrsIfNeeded(currentStore);
              if (migration.migratedCount > 0) {
                currentStore = migration.mergedStore;
                showToast(`Synced ${migration.migratedCount} local reviews to MoCi`);
              }
            } catch {
              // Non-fatal; will retry on next load
            }
          }
          setSrs(currentStore);
          saveSrsStore(currentStore);
          if (typeof srsRes.reviewedToday === 'number') {
            setServerReviewedToday(srsRes.reviewedToday);
          }
          if (typeof srsRes.newStudiedToday === 'number') {
            setNewStudiedToday(srsRes.newStudiedToday);
          }
          void refreshSyncStatus();
        }
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) {
          setAuthState({ authenticated: false, authRequired: true });
          setAuthChecked(true);
        } else {
          setError(
            err instanceof Error
              ? `Failed to load vocabulary dataset: ${err.message}`
              : 'Failed to load vocabulary dataset.'
          );
        }
      } finally {
        setLoading(false);
      }
    },
    [refreshSyncStatus, showToast]
  );

  useEffect(() => {
    void loadAppData();
  }, [loadAppData]);

  // Replay offline reviews automatically when browser comes back online
  useEffect(() => {
    const handleOnline = async () => {
      if (isStaticFallback || (authState.authRequired && !authState.authenticated)) return;
      const replay = await replayPendingReviews();
      setPendingOfflineCount(replay.remaining);
      if (replay.replayed > 0) {
        setSrs((prev) => {
          const merged = { ...prev, ...replay.updatedCards };
          saveSrsStore(merged);
          void setCachedSrs(merged);
          return merged;
        });
        showToast(
          `Back online — synced ${replay.replayed} queued ${replay.replayed === 1 ? 'review' : 'reviews'}`
        );
      }
    };
    window.addEventListener('online', handleOnline);
    return () => window.removeEventListener('online', handleOnline);
  }, [isStaticFallback, authState, showToast]);

  // Gentle background polling for pending enrichments ONLY on non-E-Ink devices
  // (SPEC §8.4: zero unsolicited background polling/re-renders in ?eink=1 mode)
  useEffect(() => {
    if (eink || isStaticFallback || (authState.authRequired && !authState.authenticated)) return;
    const pendingTotal =
      (syncStatus?.pendingEnrichments ??
        dataset?.stats.pendingWords ??
        dataset?.stats.pendingEnrichments ??
        0) + (syncStatus?.enrichingCount ?? 0);
    if (pendingTotal <= 0 && !syncStatus?.running) return;

    const timer = window.setInterval(async () => {
      try {
        const nextStatus = await fetchSyncStatus();
        setSyncStatus(nextStatus);
        const nextPending = nextStatus.pendingEnrichments + nextStatus.enrichingCount;
        if (nextPending < pendingTotal || (!nextStatus.running && syncStatus?.running)) {
          const dsRes = await fetchDataset();
          setDataset(dsRes.dataset);
        }
      } catch {
        // ignore transient poll errors
      }
    }, 8000);
    return () => window.clearInterval(timer);
  }, [
    eink,
    isStaticFallback,
    authState,
    syncStatus,
    dataset?.stats.pendingWords,
    dataset?.stats.pendingEnrichments,
  ]);

  const wordMap = useMemo(() => {
    if (!dataset) return new Map();
    return new Map(dataset.words.map((w) => [w.id, w]));
  }, [dataset]);

  const handleChangeDailyNewCap = (cap: number) => {
    setDailyNewCap(cap);
    saveDailyNewCap(cap);
    setExtraNewAllowed(0);
  };

  const handleRate = async (wordId: string, rating: Rating) => {
    const prevState = srsRef.current[wordId];
    const wasNew = !prevState;
    const now = Date.now();
    const clientReviewId = generateUuid();
    const wordText = wordMap.get(wordId)?.word ?? wordId;

    // Optimistic FSRS update for instant responsiveness across iPhone, Mac, and Kobo
    const optimisticCard = computeNextReview(wordId, prevState, rating, now);
    setSrs((prev) => {
      const updated = { ...prev, [wordId]: optimisticCard };
      saveSrsStore(updated);
      void setCachedSrs(updated);
      return updated;
    });
    if (wasNew) {
      setNewStudiedToday((n) => n + 1);
    }
    setServerReviewedToday((n) => (typeof n === 'number' ? n + 1 : undefined));

    const record: LastReviewRecord = {
      wordId,
      wordText,
      rating,
      clientReviewId,
      reviewLogId: null,
      prevState,
      reviewedAt: now,
      wasOffline: isStaticFallback,
    };
    setLastReview(record);

    if (isStaticFallback) return;

    const payload: PendingReview = {
      clientReviewId,
      wordId,
      rating,
      clientReviewedAt: now,
      surface: getClientSurface(eink),
    };

    try {
      const res = await submitReview(payload, prevState);
      setSrs((prev) => {
        const updated = { ...prev, [wordId]: res.card };
        saveSrsStore(updated);
        void setCachedSrs(updated);
        return updated;
      });
      setLastReview((cur) =>
        cur && cur.clientReviewId === clientReviewId
          ? { ...cur, reviewLogId: res.reviewLogId ?? null, wasOffline: res.queuedOffline }
          : cur
      );
      if (res.queuedOffline) {
        const count = (await getPendingReviews()).length;
        setPendingOfflineCount(count);
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setAuthState({ authenticated: false, authRequired: true });
      } else {
        showToast(err instanceof Error ? `Review sync warning: ${err.message}` : 'Review sync error');
      }
    }
  };

  const handleUndo = async () => {
    if (!lastReview || undoing) return;
    if (Date.now() - lastReview.reviewedAt > UNDO_WINDOW_MS) {
      setLastReview(null);
      showToast('Undo window (15 minutes) has expired.');
      return;
    }

    setUndoing(true);
    const target = lastReview;
    try {
      if (target.wasOffline || isStaticFallback) {
        await removePendingReview(target.clientReviewId);
        setPendingOfflineCount((await getPendingReviews()).length);
        setSrs((prev) => {
          const next = { ...prev };
          if (target.prevState) {
            next[target.wordId] = target.prevState;
          } else {
            delete next[target.wordId];
          }
          saveSrsStore(next);
          void setCachedSrs(next);
          return next;
        });
      } else {
        const res = await undoReview(target.reviewLogId);
        const restoredWordId = res.wordId || target.wordId;
        setSrs((prev) => {
          const next = { ...prev };
          if (res.card) {
            next[restoredWordId] = res.card;
          } else {
            delete next[restoredWordId];
          }
          saveSrsStore(next);
          void setCachedSrs(next);
          return next;
        });
      }
      if (!target.prevState) {
        setNewStudiedToday((n) => Math.max(0, n - 1));
      }
      setServerReviewedToday((n) => (typeof n === 'number' ? Math.max(0, n - 1) : undefined));
      setLastReview(null);
      showToast(`Undid review for 「${target.wordText}」`);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setAuthState({ authenticated: false, authRequired: true });
      } else {
        showToast(err instanceof Error ? `Undo failed: ${err.message}` : 'Undo failed');
      }
    } finally {
      setUndoing(false);
    }
  };

  const handleResetWord = async (wordId: string) => {
    setSrs((prev) => {
      const next = { ...prev };
      delete next[wordId];
      saveSrsStore(next);
      void setCachedSrs(next);
      return next;
    });
    if (!isStaticFallback) {
      try {
        await resetWordSrs(wordId);
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) {
          setAuthState({ authenticated: false, authRequired: true });
        }
      }
    }
  };

  const handleImportSrs = async (incoming: SrsStore, mode: 'merge' | 'replace') => {
    if (isStaticFallback) {
      const nextStore = mode === 'replace' ? incoming : { ...srsRef.current, ...incoming };
      setSrs(nextStore);
      saveSrsStore(nextStore);
      return;
    }
    try {
      const res = await syncSrsBulk(incoming, mode);
      let updated =
        res.store ?? (mode === 'replace' ? incoming : { ...srsRef.current, ...incoming });
      if (!res.store) {
        const refreshed = await fetchSrs();
        if (!refreshed.offline) {
          updated = refreshed.store;
        }
      }
      setSrs(updated);
      saveSrsStore(updated);
      void setCachedSrs(updated);
      showToast(
        `Imported ${res.imported} cards${res.skippedIds.length ? ` (${res.skippedIds.length} unknown skipped)` : ''}`
      );
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setAuthState({ authenticated: false, authRequired: true });
      } else {
        showToast(err instanceof Error ? `Import failed: ${err.message}` : 'Import failed');
      }
    }
  };

  const handleResetAll = async () => {
    setSrs({});
    saveSrsStore({});
    void setCachedSrs({});
    setLastReview(null);
    setNewStudiedToday(0);
    setServerReviewedToday(0);
    if (!isStaticFallback) {
      try {
        await syncSrsBulk({}, 'replace');
        showToast('Reset all SRS study progress.');
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) {
          setAuthState({ authenticated: false, authRequired: true });
        }
      }
    }
  };

  const handleTriggerSync = async (force = false) => {
    if (syncing || isStaticFallback) return;
    setSyncing(true);
    setSyncMessage(null);
    try {
      const run = await triggerDropboxSync(force);
      if (run.status === 'skipped') {
        setSyncMessage('Kobo vocabulary is already up to date (no changes).');
      } else if (run.status === 'success') {
        setSyncMessage(
          `Synced Kobo: +${run.wordsAdded} new words, +${run.contextsAdded} new contexts.`
        );
        const dsRes = await fetchDataset({ force: true });
        setDataset(dsRes.dataset);
      } else if (run.status === 'failed') {
        setSyncMessage(`Sync failed: ${run.errorMessage ?? 'unknown error'}`);
      } else {
        setSyncMessage(`Sync status: ${run.status}`);
      }
      await refreshSyncStatus();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setAuthState({ authenticated: false, authRequired: true });
      } else if (err instanceof ApiError && err.status === 409) {
        setSyncMessage('A Kobo Dropbox sync is already running.');
      } else if (err instanceof ApiError && err.status === 429) {
        setSyncMessage('Sync rate limit reached. Please wait before syncing again.');
      } else {
        setSyncMessage(err instanceof Error ? `Sync failed: ${err.message}` : 'Sync failed.');
      }
      await refreshSyncStatus();
    } finally {
      setSyncing(false);
    }
  };

  const handleRetryEnrichWord = async (wordId: string) => {
    if (isStaticFallback) return;
    setRetryingWordId(wordId);
    try {
      await triggerEnrichRun({ retryFailed: true, wordIds: [wordId] });
      showToast('Queued AI enrichment retry…');
      await refreshSyncStatus();
      const dsRes = await fetchDataset({ force: true });
      setDataset(dsRes.dataset);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setAuthState({ authenticated: false, authRequired: true });
      } else {
        showToast(err instanceof Error ? `Retry failed: ${err.message}` : 'Retry failed');
      }
    } finally {
      setRetryingWordId(null);
    }
  };

  const handleRetryFailedAll = async () => {
    if (isStaticFallback || enrichingAction) return;
    setEnrichingAction(true);
    try {
      await triggerEnrichRun({ retryFailed: true });
      setSyncMessage('Triggered Gemini enrichment retry for failed words.');
      await refreshSyncStatus();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setAuthState({ authenticated: false, authRequired: true });
      } else {
        setSyncMessage(err instanceof Error ? `Enrichment retry failed: ${err.message}` : 'Retry failed');
      }
    } finally {
      setEnrichingAction(false);
    }
  };

  const handleLogout = async (allSessions = false) => {
    try {
      await logout(allSessions);
    } finally {
      setAuthState({ authenticated: false, authRequired: true });
      setDataset(null);
      setInspectedWordId(null);
    }
  };

  const jumpToStudy = (nextScope: StudyScope) => {
    setScope(nextScope);
    setTab('study');
  };

  // Gate UI behind LoginView when auth is required and user is unauthenticated
  if (authChecked && authState.authRequired && !authState.authenticated) {
    return (
      <LoginView
        eink={eink}
        onToggleEink={() => setEink((v) => !v)}
        onAuthenticated={() => {
          setAuthState({ authenticated: true, authRequired: true });
          void loadAppData({ forceDataset: true });
        }}
      />
    );
  }

  const inspectedWord = inspectedWordId ? wordMap.get(inspectedWordId) : null;
  const showInlineEinkDetail = Boolean(eink && dataset && inspectedWord);

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="topbar-inner">
          <div className="brand">
            <span className="brand-seal" aria-hidden="true">墨</span>
            <div>
              <div className="brand-title">墨词 MoCi</div>
              <div className="brand-sub">Chinese Vocab Studio</div>
            </div>
          </div>

          <nav className="desktop-nav" aria-label="Main navigation">
            <button
              type="button"
              className={`nav-btn ${tab === 'study' ? 'active' : ''}`}
              onClick={() => {
                setInspectedWordId(null);
                setTab('study');
              }}
            >
              Study
            </button>
            <button
              type="button"
              className={`nav-btn ${tab === 'clusters' ? 'active' : ''}`}
              onClick={() => {
                setInspectedWordId(null);
                setTab('clusters');
              }}
            >
              Clusters
            </button>
            <button
              type="button"
              className={`nav-btn ${tab === 'list' ? 'active' : ''}`}
              onClick={() => {
                setInspectedWordId(null);
                setTab('list');
              }}
            >
              Priority List
            </button>
            <button
              type="button"
              className={`nav-btn ${tab === 'stats' ? 'active' : ''}`}
              onClick={() => {
                setInspectedWordId(null);
                setTab('stats');
              }}
            >
              Progress
            </button>
          </nav>

          <button
            type="button"
            className={`eink-btn ${eink ? 'active' : ''}`}
            onClick={() => setEink((v) => !v)}
            aria-pressed={eink}
            title="Toggle high-contrast, zero-animation E-Ink mode for Kobo browser (?eink=1)"
          >
            {eink ? 'E-Ink: ON' : 'E-Ink Mode'}
          </button>
        </div>
      </header>

      <main className="main-content">
        {toast && (
          <div className="toast-banner" role="status" aria-live="polite">
            <span>{toast}</span>
            <button
              type="button"
              className="btn btn-ghost btn-xs"
              onClick={() => setToast(null)}
              aria-label="Dismiss notification"
            >
              ✕
            </button>
          </div>
        )}

        {error && (
          <div className="card error-card">
            <h3>Could not load vocabulary dataset</h3>
            <p>{error}</p>
            <button
              type="button"
              className="btn btn-primary btn-sm"
              onClick={() => void loadAppData({ forceDataset: true })}
            >
              Retry
            </button>
          </div>
        )}

        {loading && !dataset && !error && (
          <div className="card loading-card">Loading your vocabulary deck…</div>
        )}

        {/* In E-Ink mode, render inspected word as a clean inline full-bleed panel */}
        {showInlineEinkDetail && dataset && inspectedWord ? (
          <WordModal
            word={inspectedWord}
            dataset={dataset}
            srsState={srs[inspectedWord.id]}
            eink={true}
            retryingWordId={retryingWordId}
            onClose={() => setInspectedWordId(null)}
            onSelectWord={setInspectedWordId}
            onStudyCluster={(clusterId) => jumpToStudy({ type: 'semantic', clusterId })}
            onStudyMorpheme={(char) => jumpToStudy({ type: 'morpheme', char })}
            onResetWord={handleResetWord}
            onRetryEnrich={handleRetryEnrichWord}
          />
        ) : (
          <>
            {dataset && tab === 'study' && (
              <StudyView
                dataset={dataset}
                srs={srs}
                scope={scope}
                eink={eink}
                modalOpen={Boolean(inspectedWord)}
                dailyNewCap={dailyNewCap}
                newStudiedToday={newStudiedToday}
                reviewedToday={serverReviewedToday}
                extraNewAllowed={extraNewAllowed}
                lastReview={lastReview}
                undoing={undoing}
                pendingOfflineCount={pendingOfflineCount}
                retryingWordId={retryingWordId}
                onChangeScope={setScope}
                onRate={handleRate}
                onUndo={handleUndo}
                onLearnMoreNew={(amt) => setExtraNewAllowed((prev) => prev + amt)}
                onInspectWord={setInspectedWordId}
                onRetryEnrich={handleRetryEnrichWord}
                onManualRefresh={() => void loadAppData({ forceDataset: true, silent: true })}
              />
            )}

            {dataset && tab === 'clusters' && (
              <ClustersView
                dataset={dataset}
                srs={srs}
                eink={eink}
                onStudySemantic={(clusterId) => jumpToStudy({ type: 'semantic', clusterId })}
                onStudyMorpheme={(char) => jumpToStudy({ type: 'morpheme', char })}
                onInspectWord={setInspectedWordId}
              />
            )}

            {dataset && tab === 'list' && (
              <PriorityListView
                dataset={dataset}
                srs={srs}
                eink={eink}
                onInspectWord={setInspectedWordId}
              />
            )}

            {dataset && tab === 'stats' && (
              <StatsView
                dataset={dataset}
                srs={srs}
                authState={authState}
                syncStatus={syncStatus}
                syncing={syncing}
                syncMessage={syncMessage}
                enrichingAction={enrichingAction}
                dailyNewCap={dailyNewCap}
                pendingOfflineCount={pendingOfflineCount}
                isStaticFallback={isStaticFallback}
                onChangeDailyNewCap={handleChangeDailyNewCap}
                onTriggerSync={handleTriggerSync}
                onRetryFailedEnrichments={handleRetryFailedAll}
                onManualRefresh={() => void loadAppData({ forceDataset: true, silent: true })}
                onStudyTier={(tier) => jumpToStudy({ type: 'tier', tier })}
                onStudyBook={(book) => jumpToStudy({ type: 'book', book })}
                onImportSrs={handleImportSrs}
                onResetAll={handleResetAll}
                onLogout={handleLogout}
              />
            )}
          </>
        )}
      </main>

      {/* Mobile Bottom Navigation */}
      <nav className="mobile-nav" aria-label="Mobile navigation">
        <button
          type="button"
          className={`mobile-nav-btn ${tab === 'study' ? 'active' : ''}`}
          onClick={() => {
            setInspectedWordId(null);
            setTab('study');
          }}
        >
          <span>学</span>
          <small>Study</small>
        </button>
        <button
          type="button"
          className={`mobile-nav-btn ${tab === 'clusters' ? 'active' : ''}`}
          onClick={() => {
            setInspectedWordId(null);
            setTab('clusters');
          }}
        >
          <span>群</span>
          <small>Clusters</small>
        </button>
        <button
          type="button"
          className={`mobile-nav-btn ${tab === 'list' ? 'active' : ''}`}
          onClick={() => {
            setInspectedWordId(null);
            setTab('list');
          }}
        >
          <span>表</span>
          <small>Priority</small>
        </button>
        <button
          type="button"
          className={`mobile-nav-btn ${tab === 'stats' ? 'active' : ''}`}
          onClick={() => {
            setInspectedWordId(null);
            setTab('stats');
          }}
        >
          <span>览</span>
          <small>Progress</small>
        </button>
      </nav>

      {/* Standard (non-E-Ink) Modal */}
      {!eink && dataset && inspectedWord && (
        <WordModal
          word={inspectedWord}
          dataset={dataset}
          srsState={srs[inspectedWord.id]}
          eink={false}
          retryingWordId={retryingWordId}
          onClose={() => setInspectedWordId(null)}
          onSelectWord={setInspectedWordId}
          onStudyCluster={(clusterId) => jumpToStudy({ type: 'semantic', clusterId })}
          onStudyMorpheme={(char) => jumpToStudy({ type: 'morpheme', char })}
          onResetWord={handleResetWord}
          onRetryEnrich={handleRetryEnrichWord}
        />
      )}
    </div>
  );
};

export default App;
