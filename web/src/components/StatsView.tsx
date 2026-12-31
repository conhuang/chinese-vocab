import React, { useEffect, useMemo, useRef, useState } from 'react';
import type { AuthState, SourceMeta, SourceType, SrsStore, SyncStatus, VocabDataset } from '../types';
import { getExportUrl } from '../lib/api';
import { isCardDue } from '../lib/srs';
import {
  buildBookmarkletCode,
  getSourceBadgeClass,
  getSourceGroupLabel,
} from '../lib/sourceUtils';

interface StatsViewProps {
  dataset: VocabDataset;
  srs: SrsStore;
  authState: AuthState;
  syncStatus: SyncStatus | null;
  syncing: boolean;
  syncMessage: string | null;
  enrichingAction: boolean;
  dailyNewCap: number;
  pendingOfflineCount: number;
  isStaticFallback: boolean;
  onChangeDailyNewCap: (cap: number) => void;
  onTriggerSync: (force?: boolean) => void;
  onRetryFailedEnrichments: () => void;
  onManualRefresh: () => void;
  onStudyTier: (tier: 1 | 2 | 3 | 4) => void;
  onStudyBook: (book: string) => void;
  onStudySourceType: (sourceType: SourceType) => void;
  onImportSrs: (store: SrsStore, mode: 'merge' | 'replace') => void;
  onResetAll: () => void;
  onLogout: (allSessions?: boolean) => void;
}

const CAP_OPTIONS = [
  { value: 5, label: '5 / day' },
  { value: 10, label: '10 / day' },
  { value: 15, label: '15 / day (default)' },
  { value: 20, label: '20 / day' },
  { value: 30, label: '30 / day' },
  { value: 0, label: 'Unlimited' },
];

function formatTimestamp(ms?: number | null): string {
  if (!ms) return 'Never';
  try {
    return new Date(ms).toLocaleString(undefined, {
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  } catch {
    return new Date(ms).toISOString();
  }
}

export const StatsView: React.FC<StatsViewProps> = ({
  dataset,
  srs,
  authState,
  syncStatus,
  syncing,
  syncMessage,
  enrichingAction,
  dailyNewCap,
  pendingOfflineCount,
  isStaticFallback,
  onChangeDailyNewCap,
  onTriggerSync,
  onRetryFailedEnrichments,
  onManualRefresh,
  onStudyTier,
  onStudyBook,
  onStudySourceType,
  onImportSrs,
  onResetAll,
  onLogout,
}) => {
  const fileRef = useRef<HTMLInputElement>(null);
  const bookmarkletLinkRef = useRef<HTMLAnchorElement>(null);
  const [confirmReset, setConfirmReset] = useState(false);
  const [importNotice, setImportNotice] = useState<string | null>(null);
  const [pendingImportStore, setPendingImportStore] = useState<SrsStore | null>(null);
  const [downloadingDigest, setDownloadingDigest] = useState(false);
  const [digestNotice, setDigestNotice] = useState<string | null>(null);
  const [bookmarkletCopied, setBookmarkletCopied] = useState(false);
  const [showBookmarkletCode, setShowBookmarkletCode] = useState(false);

  const origin = typeof window !== 'undefined' ? window.location.origin : 'https://moci.local';
  const bookmarkletCode = useMemo(() => buildBookmarkletCode(origin), [origin]);

  // Attach javascript: href via DOM attribute to avoid React console security warning
  useEffect(() => {
    if (bookmarkletLinkRef.current) {
      bookmarkletLinkRef.current.setAttribute('href', bookmarkletCode);
    }
  }, [bookmarkletCode]);

  const handleCopyBookmarklet = async () => {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(bookmarkletCode);
      } else {
        const ta = document.createElement('textarea');
        ta.value = bookmarkletCode;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        ta.remove();
      }
      setBookmarkletCopied(true);
      window.setTimeout(() => setBookmarkletCopied(false), 2500);
    } catch {
      setShowBookmarkletCode(true);
    }
  };

  const groupedSources = useMemo(() => {
    const raw: SourceMeta[] =
      dataset.sources && dataset.sources.length > 0
        ? dataset.sources
        : dataset.books.map((b) => ({
            sourceType: 'kobo' as const,
            name: b.name,
            count: b.count,
          }));

    const order: SourceType[] = ['kobo', 'text', 'manual', 'video'];
    const buckets = new Map<SourceType, SourceMeta[]>();
    for (const s of raw) {
      const list = buckets.get(s.sourceType) ?? [];
      list.push(s);
      buckets.set(s.sourceType, list);
    }

    return order
      .map((type) => {
        const items = buckets.get(type) ?? [];
        const totalEncounters = items.reduce((acc, item) => acc + item.count, 0);
        return { type, items, totalEncounters };
      })
      .filter((g) => g.items.length > 0);
  }, [dataset.sources, dataset.books]);

  const totalSourceCount = useMemo(
    () => groupedSources.reduce((acc, g) => acc + g.items.length, 0),
    [groupedSources]
  );

  const studiedCount = Object.keys(srs).length;
  const dueCount = Object.values(srs).filter((st) => isCardDue(st)).length;
  const masteredCount = Object.values(srs).filter((st) => st.status === 'mastered').length;

  const pendingEnrichments =
    (syncStatus?.pendingEnrichments ??
      dataset.stats.pendingWords ??
      dataset.stats.pendingEnrichments ??
      0) + (syncStatus?.enrichingCount ?? 0);
  const failedEnrichments =
    syncStatus?.failedEnrichments ??
    dataset.stats.failedWords ??
    dataset.stats.failedEnrichments ??
    0;

  const lastRun = syncStatus?.lastRun;

  const handleExportSrs = () => {
    const blob = new Blob([JSON.stringify(srs, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `moci-srs-backup-${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const handleDownloadDigest = async () => {
    setDownloadingDigest(true);
    setDigestNotice(null);
    try {
      const res = await fetch('/api/digest.epub?limit=25', {
        credentials: 'same-origin',
      });
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}`);
      }
      const blob = await res.blob();
      const disposition = res.headers.get('Content-Disposition') || '';
      const match = disposition.match(/filename="?([^";]+)"?/i);
      const filename =
        match?.[1] || `moci-digest-${new Date().toISOString().slice(0, 10)}.epub`;
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch {
      setDigestNotice('Could not download Study Digest EPUB. Please check your connection.');
    } finally {
      setDownloadingDigest(false);
    }
  };

  const handleImportFile = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      try {
        const parsed = JSON.parse(String(reader.result));
        const candidate = parsed?.cards && typeof parsed.cards === 'object' ? parsed.cards : parsed;
        if (candidate && typeof candidate === 'object' && !Array.isArray(candidate)) {
          setPendingImportStore(candidate as SrsStore);
          setImportNotice(
            `Loaded ${Object.keys(candidate).length} SRS cards from backup. Choose Merge or Replace below.`
          );
        } else {
          setImportNotice('Invalid SRS JSON backup format.');
        }
      } catch {
        setImportNotice('Could not parse JSON backup file.');
      }
    };
    reader.readAsText(file);
    e.target.value = '';
  };

  return (
    <div className="stats-view">
      {/* Revoked Dropbox Token Warning Banner */}
      {syncStatus?.authRevoked && (
        <div className="alert-banner alert-danger" role="alert">
          <strong>Dropbox Authorization Revoked:</strong> Kobo auto-sync is paused because
          Dropbox returned <code>invalid_grant</code>. Generate a new{' '}
          <code>DROPBOX_REFRESH_TOKEN</code> in your server <code>.env</code> and restart MoCi.
        </div>
      )}

      {/* Kobo Dropbox Sync & Enrichment Control Card */}
      <div className="card section-card sync-card">
        <div className="sync-card-header">
          <div>
            <h3>Kobo Dropbox Sync &amp; AI Enrichment</h3>
            <p className="muted-sm">
              {isStaticFallback
                ? 'Running in static Phase 1 preview mode (backend API unreachable).'
                : syncStatus?.configured === false
                  ? 'Dropbox credentials not configured on server yet (see docs/kobo-dropbox-sync.md).'
                  : lastRun
                    ? `Last sync (${formatTimestamp(lastRun.finishedAt ?? lastRun.startedAt)}): ${lastRun.status}${
                        lastRun.wordsAdded > 0 ? ` · +${lastRun.wordsAdded} words` : ''
                      }${lastRun.contextsAdded > 0 ? ` · +${lastRun.contextsAdded} contexts` : ''}${
                        lastRun.errorMessage ? ` · ${lastRun.errorMessage}` : ''
                      }`
                    : 'No Dropbox sync recorded yet.'}
            </p>
          </div>
          <div className="sync-actions">
            <button
              type="button"
              className="btn btn-primary btn-sm"
              onClick={() => onTriggerSync(false)}
              disabled={syncing || isStaticFallback}
            >
              {syncing ? 'Syncing…' : 'Sync Kobo Now'}
            </button>
            <button
              type="button"
              className="btn btn-outline btn-sm"
              onClick={onManualRefresh}
              disabled={syncing}
            >
              Refresh Data
            </button>
          </div>
        </div>

        {(syncMessage || pendingEnrichments > 0 || failedEnrichments > 0 || pendingOfflineCount > 0) && (
          <div className="sync-status-strip">
            {syncMessage && <span className="sync-feedback">{syncMessage}</span>}
            {pendingEnrichments > 0 && (
              <span className="badge enrich-pending-badge">
                Enriching {pendingEnrichments} {pendingEnrichments === 1 ? 'word' : 'words'}…
              </span>
            )}
            {failedEnrichments > 0 && (
              <button
                type="button"
                className="btn btn-outline btn-sm"
                onClick={onRetryFailedEnrichments}
                disabled={enrichingAction || isStaticFallback}
              >
                {enrichingAction
                  ? 'Retrying…'
                  : `Retry Failed (${failedEnrichments})`}
              </button>
            )}
            {pendingOfflineCount > 0 && (
              <span className="badge status-badge offline-badge">
                Offline queue: {pendingOfflineCount} pending review
                {pendingOfflineCount === 1 ? '' : 's'}
              </span>
            )}
          </div>
        )}
      </div>

      {/* KPI Strip */}
      <div className="kpi-grid">
        <div className="card kpi-card">
          <div className="kpi-value">{dataset.stats.totalWords}</div>
          <div className="kpi-label">Total Saved Words</div>
        </div>
        <div className="card kpi-card">
          <div className="kpi-value">{dueCount}</div>
          <div className="kpi-label">Due for Review</div>
        </div>
        <div className="card kpi-card">
          <div className="kpi-value">{studiedCount}</div>
          <div className="kpi-label">Words Studied</div>
        </div>
        <div className="card kpi-card">
          <div className="kpi-value">{masteredCount}</div>
          <div className="kpi-label">Mastered (21d+)</div>
        </div>
      </div>

      {/* Daily New-Card Cap Setting */}
      <div className="card section-card">
        <div className="pref-row">
          <div>
            <h3>Daily New-Card Limit</h3>
            <p className="muted-sm">
              Caps newly introduced words per day while always prioritizing due SRS reviews and spacing out confusable near-synonyms.
            </p>
          </div>
          <div className="chip-row">
            {CAP_OPTIONS.map((opt) => (
              <button
                key={opt.value}
                type="button"
                className={`scope-pill ${dailyNewCap === opt.value ? 'active' : ''}`}
                onClick={() => onChangeDailyNewCap(opt.value)}
              >
                {opt.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* Priority Tiers Breakdown */}
      <div className="card section-card">
        <h3>Priority Tiers (Commonality + Usefulness + Morpheme Leverage)</h3>
        <div className="tier-cards">
          {dataset.tiers.map((t) => {
            const tierWords = dataset.words.filter((w) => w.priorityTier === t.tier);
            const tierStudied = tierWords.filter((w) => Boolean(srs[w.id])).length;
            const pct = tierWords.length ? Math.round((tierStudied / tierWords.length) * 100) : 0;
            return (
              <div key={t.tier} className="tier-summary-card">
                <div className="tier-summary-top">
                  <span className={`badge tier-badge tier-${t.tier}`}>
                    Tier {t.tier} · {t.zhLabel}
                  </span>
                  <strong>{tierWords.length} words</strong>
                </div>
                <div className="tier-summary-title">{t.label}</div>
                <p className="muted-sm">{t.description}</p>
                <div className="progress-track">
                  <div className="progress-fill" style={{ width: `${pct}%` }} />
                </div>
                <div className="tier-summary-bottom">
                  <span className="muted-sm">
                    {tierStudied} / {tierWords.length} studied ({pct}%)
                  </span>
                  <button
                    type="button"
                    className="btn btn-outline btn-sm"
                    onClick={() => onStudyTier(t.tier)}
                  >
                    Study Tier {t.tier}
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {/* Sources Breakdown (Grouped by sourceType) */}
      <div className="card section-card">
        <h3>Reading Sources ({totalSourceCount})</h3>
        <div className="source-groups-stack">
          {groupedSources.map((group) => (
            <div key={group.type} className="source-group-block">
              <div className="source-group-header">
                <div className="source-group-title-row">
                  <span className={`badge ${getSourceBadgeClass(group.type)}`}>
                    {getSourceGroupLabel(group.type)}
                  </span>
                  <span className="muted-sm">
                    {group.items.length} {group.items.length === 1 ? 'source' : 'sources'} ·{' '}
                    {group.totalEncounters} saved {group.totalEncounters === 1 ? 'entry' : 'entries'}
                  </span>
                </div>
                <button
                  type="button"
                  className="btn btn-outline btn-xs"
                  onClick={() => onStudySourceType(group.type)}
                >
                  Study All {getSourceGroupLabel(group.type)}
                </button>
              </div>
              <div className="book-list">
                {group.items.map((s) => (
                  <div key={`${group.type}-${s.name}`} className="book-row">
                    <div>
                      <div className="book-name">{s.name}</div>
                      <div className="muted-sm">
                        {s.count} saved {s.count === 1 ? 'word' : 'words'}
                      </div>
                    </div>
                    <button
                      type="button"
                      className="btn btn-outline btn-sm"
                      onClick={() => onStudyBook(s.name)}
                    >
                      Study Source
                    </button>
                  </div>
                ))}
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* Capture Toolkit (iPhone, Mac & Bookmarklet) */}
      <div className="card section-card capture-toolkit-card">
        <h3>Capture Toolkit (iPhone, Mac &amp; Bookmarklet)</h3>
        <div className="two-col-grid">
          <div className="toolkit-subcard">
            <div className="detail-label">Desktop Browser Bookmarklet (Mac Safari &amp; Chrome)</div>
            <p className="muted-sm">
              Highlight any Chinese word or sentence on any webpage and click this bookmark to extract the full enclosing sentence and open MoCi&apos;s quick-save popup (CSP-safe via <code>/capture</code>).
            </p>
            <div className="chip-row" style={{ marginTop: '10px' }}>
              <a
                ref={bookmarkletLinkRef}
                href="#moci-bookmarklet"
                className="btn btn-primary btn-sm bookmarklet-drag-btn"
                onClick={(e) => {
                  e.preventDefault();
                  void handleCopyBookmarklet();
                }}
                title="Drag to your browser bookmarks bar (or click to copy code)"
              >
                Save to MoCi
              </a>
              <button
                type="button"
                className="btn btn-outline btn-sm"
                onClick={() => void handleCopyBookmarklet()}
              >
                {bookmarkletCopied ? '✓ Copied Code' : 'Copy Bookmarklet Code'}
              </button>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => setShowBookmarkletCode((v) => !v)}
              >
                {showBookmarkletCode ? 'Hide Code' : 'View Code'}
              </button>
            </div>
            <p className="muted-sm" style={{ marginTop: '8px' }}>
              Drag <strong>Save to MoCi</strong> to your bookmarks bar. In Safari, allow pop-up windows for your reading sites if Safari blocks the capture popup.
            </p>
            {showBookmarkletCode && (
              <textarea
                className="textarea-input bookmarklet-code-box"
                rows={4}
                readOnly
                value={bookmarkletCode}
                onFocus={(e) => e.currentTarget.select()}
                aria-label="Bookmarklet JavaScript code"
              />
            )}
          </div>

          <div className="toolkit-subcard">
            <div className="detail-label">iPhone &amp; Mac Apple Shortcut (&quot;Save to MoCi&quot;)</div>
            <ul className="roadmap-list">
              <li>
                <strong>&lt;5s zero-prompt save (≤6 CJK chars):</strong> Highlight a word on iPhone Safari/apps or press <code>⌘⇧M</code> on Mac Services to save immediately with instant CC-CEDICT notification.
              </li>
              <li>
                <strong>Full sentence picker (&gt;6 CJK chars):</strong> Automatically strips WeChat Read / Kindle quote wrappers (<code>——摘自《书名》</code>) and lets you pick 1+ unfamiliar words.
              </li>
              <li>
                <strong>Clipboard fallback:</strong> Works via Action Button or Back Tap in apps without a Share Sheet. Full step-by-step setup in <code>docs/shortcuts.md</code>.
              </li>
            </ul>
          </div>
        </div>
      </div>

      {/* Data Export, SRS Backup & Account */}
      <div className="two-col-grid">
        <div className="card section-card">
          <h3>Full Deck Export &amp; SRS Backup</h3>
          <p className="muted-sm">
            Your FSRS progress syncs automatically across Mac, iPhone, and Kobo via MoCi&apos;s SQLite backend. Download a full deck snapshot or import/export SRS JSON anytime.
          </p>

          <div className="chip-row" style={{ marginTop: '12px' }}>
            {!isStaticFallback && (
              <a
                href={getExportUrl()}
                download
                className="btn btn-primary btn-sm"
              >
                Download Full Deck JSON
              </a>
            )}
            {!isStaticFallback && (
              <button
                type="button"
                className="btn btn-outline btn-sm"
                onClick={handleDownloadDigest}
                disabled={downloadingDigest}
              >
                {downloadingDigest ? 'Generating EPUB…' : 'Download Study Digest (.epub)'}
              </button>
            )}
            <button type="button" className="btn btn-outline btn-sm" onClick={handleExportSrs}>
              Export SRS JSON
            </button>
            <button
              type="button"
              className="btn btn-outline btn-sm"
              onClick={() => fileRef.current?.click()}
            >
              Import SRS Backup
            </button>
            <input
              ref={fileRef}
              type="file"
              accept="application/json"
              style={{ display: 'none' }}
              onChange={handleImportFile}
            />
          </div>

          {digestNotice && (
            <div className="inline-confirm-box">
              <p className="muted-sm">{digestNotice}</p>
            </div>
          )}

          {importNotice && (
            <div className="inline-confirm-box">
              <p className="muted-sm">{importNotice}</p>
              {pendingImportStore && (
                <div className="chip-row" style={{ marginTop: '8px' }}>
                  <button
                    type="button"
                    className="btn btn-primary btn-sm"
                    onClick={() => {
                      onImportSrs(pendingImportStore, 'merge');
                      setPendingImportStore(null);
                      setImportNotice('Merged backup into your SRS schedule.');
                    }}
                  >
                    Merge (Keep Newer)
                  </button>
                  <button
                    type="button"
                    className="btn btn-outline btn-sm"
                    onClick={() => {
                      onImportSrs(pendingImportStore, 'replace');
                      setPendingImportStore(null);
                      setImportNotice('Replaced SRS schedule with backup.');
                    }}
                  >
                    Replace All
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    onClick={() => {
                      setPendingImportStore(null);
                      setImportNotice(null);
                    }}
                  >
                    Cancel
                  </button>
                </div>
              )}
            </div>
          )}

          {studiedCount > 0 && (
            <div style={{ marginTop: '14px' }}>
              {!confirmReset ? (
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={() => setConfirmReset(true)}
                >
                  Reset All SRS Progress…
                </button>
              ) : (
                <div className="inline-confirm-box">
                  <span className="muted-sm">
                    Reset all {studiedCount} studied cards back to New?
                  </span>
                  <div className="chip-row" style={{ marginTop: '8px' }}>
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      onClick={() => {
                        onResetAll();
                        setConfirmReset(false);
                      }}
                    >
                      Confirm Reset
                    </button>
                    <button
                      type="button"
                      className="btn btn-outline btn-sm"
                      onClick={() => setConfirmReset(false)}
                    >
                      Cancel
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>

        <div className="card section-card">
          <h3>Deck Status &amp; Session</h3>
          <ul className="roadmap-list">
            <li>
              <strong>CC-CEDICT exact matches:</strong>{' '}
              {dataset.stats.cedictExactMatches ?? dataset.stats.totalWords} / {dataset.stats.totalWords}
            </li>
            <li>
              <strong>Enriched words:</strong> {dataset.stats.enrichedWords} / {dataset.stats.totalWords}
            </li>
            <li>
              <strong>Semantic clusters:</strong> {dataset.stats.semanticClusterCount} ·{' '}
              <strong>Content morphemes:</strong> {dataset.stats.contentMorphemeCount}
            </li>
            <li>
              <strong>Kobo E-Ink mode:</strong> Append <code>?eink=1</code> to the URL for strict
              high-contrast, zero-animation Kobo rendering.
            </li>
          </ul>

          {authState.authRequired && (
            <div className="chip-row" style={{ marginTop: '14px' }}>
              <button
                type="button"
                className="btn btn-outline btn-sm"
                onClick={() => onLogout(false)}
              >
                Sign Out
              </button>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => onLogout(true)}
              >
                Sign Out All Devices
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
