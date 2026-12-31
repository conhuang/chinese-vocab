import React, { useMemo, useState } from 'react';
import type { SourceType, SrsStore, VocabDataset, VocabWord } from '../types';
import { PinyinDisplay } from '../lib/pinyin';
import { getCardStatus, isCardDue } from '../lib/srs';

interface PriorityListViewProps {
  dataset: VocabDataset;
  srs: SrsStore;
  eink: boolean;
  onInspectWord: (wordId: string) => void;
}

const PAGE_SIZE = 20;

type SourceTypeFilter = 'all' | 'kobo' | 'text' | 'manual';
type SortMode = 'priority' | 'recent';

function getWordLatestCapturedAt(w: VocabWord): number {
  let latest = w.createdAt ?? 0;
  if (w.contexts && w.contexts.length > 0) {
    for (const c of w.contexts) {
      if (c.capturedAt && c.capturedAt > latest) latest = c.capturedAt;
    }
  }
  return latest;
}

function formatRelativeCaptured(tsMs: number): string {
  if (!tsMs) return '';
  const diffSec = Math.max(0, Math.floor((Date.now() - tsMs) / 1000));
  if (diffSec < 90) return 'Just now';
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin}m ago`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr}h ago`;
  const diffDay = Math.floor(diffHr / 24);
  if (diffDay === 1) return 'Yesterday';
  if (diffDay < 7) return `${diffDay}d ago`;
  return new Date(tsMs).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

function getWordSourceTypes(w: VocabWord): SourceType[] {
  if (w.sourceTypes && w.sourceTypes.length > 0) return w.sourceTypes;
  if (w.contexts && w.contexts.length > 0) {
    return Array.from(new Set(w.contexts.map((c) => c.sourceType)));
  }
  return ['kobo'];
}

function getWordEncounterCount(w: VocabWord): number {
  return Math.max(w.encounterCount ?? 1, w.contexts?.length ?? 1);
}

export const PriorityListView: React.FC<PriorityListViewProps> = ({
  dataset,
  srs,
  eink,
  onInspectWord,
}) => {
  const [query, setQuery] = useState('');
  const [tierFilter, setTierFilter] = useState<number>(0);
  const [sourceTypeFilter, setSourceTypeFilter] = useState<SourceTypeFilter>('all');
  const [onlySeen2x, setOnlySeen2x] = useState<boolean>(false);
  const [bookFilter, setBookFilter] = useState<string>('all');
  const [statusFilter, setStatusFilter] = useState<string>('all');
  const [sortBy, setSortBy] = useState<SortMode>('priority');
  const [page, setPage] = useState(1);

  const clusterNameMap = useMemo(
    () => new Map(dataset.semanticClusters.map((c) => [c.id, c.zhName])),
    [dataset.semanticClusters]
  );

  const sourceCounts = useMemo(() => {
    let kobo = 0;
    let text = 0;
    let manual = 0;
    let seen2x = 0;
    for (const w of dataset.words) {
      const types = getWordSourceTypes(w);
      if (types.includes('kobo')) kobo += 1;
      if (types.includes('text')) text += 1;
      if (types.includes('manual')) manual += 1;
      if (getWordEncounterCount(w) >= 2) seen2x += 1;
    }
    return { all: dataset.words.length, kobo, text, manual, seen2x };
  }, [dataset.words]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = dataset.words.filter((w) => {
      if (tierFilter > 0 && w.priorityTier !== tierFilter) return false;
      if (sourceTypeFilter !== 'all') {
        const types = getWordSourceTypes(w);
        if (!types.includes(sourceTypeFilter)) return false;
      }
      if (onlySeen2x && getWordEncounterCount(w) < 2) return false;
      if (
        bookFilter !== 'all' &&
        w.book !== bookFilter &&
        !(w.contexts?.some((c) => c.sourceTitle === bookFilter) ?? false)
      ) {
        return false;
      }
      const st = srs[w.id];
      const status = getCardStatus(st);
      if (statusFilter === 'new' && status !== 'new') return false;
      if (statusFilter === 'due' && !isCardDue(st)) return false;
      if (statusFilter === 'studied' && status === 'new') return false;
      if (statusFilter === 'mastered' && status !== 'mastered') return false;
      if (statusFilter === 'pending_ai' && w.enrichmentStatus !== 'pending' && w.enrichmentStatus !== 'enriching') {
        return false;
      }
      if (statusFilter === 'failed_ai' && w.enrichmentStatus !== 'failed') return false;

      if (q) {
        const dictGloss = w.dictionary?.entries?.[0]?.definitions?.join(' ') ?? '';
        const ctxText = w.contexts?.map((c) => `${c.sourceTitle} ${c.full}`).join(' ') ?? '';
        const hay = `${w.word} ${w.pinyin} ${w.meaning} ${w.contextMeaning} ${dictGloss} ${w.book} ${ctxText}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    if (sortBy === 'recent') {
      return [...list].sort(
        (a, b) =>
          getWordLatestCapturedAt(b) - getWordLatestCapturedAt(a) ||
          (b.seq ?? 0) - (a.seq ?? 0)
      );
    }
    return list;
  }, [dataset.words, query, tierFilter, sourceTypeFilter, onlySeen2x, bookFilter, statusFilter, sortBy, srs]);

  const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const safePage = Math.min(page, totalPages);
  const pageWords = filtered.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);

  const getWordPreview = (w: VocabWord) => {
    if (w.contextMeaning) return w.contextMeaning;
    if (w.meaning) return w.meaning;
    const firstDict = w.dictionary?.entries?.[0]?.definitions?.[0];
    if (firstDict) return firstDict;
    return w.enrichmentStatus === 'failed'
      ? 'AI enrichment failed'
      : 'Pending AI enrichment…';
  };

  return (
    <div className="list-view">
      <div className="card filter-panel">
        <div className="filter-top">
          <input
            type="search"
            className="search-input"
            placeholder="Search Chinese, pinyin, or English meaning…"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setPage(1);
            }}
          />
          <select
            className="select-input"
            value={bookFilter}
            onChange={(e) => {
              setBookFilter(e.target.value);
              setPage(1);
            }}
            aria-label="Filter by book"
          >
            <option value="all">All Sources ({dataset.books.length})</option>
            {dataset.books.map((b) => (
              <option key={b.name} value={b.name}>
                {b.name} ({b.count})
              </option>
            ))}
          </select>
          <select
            className="select-input"
            value={statusFilter}
            onChange={(e) => {
              setStatusFilter(e.target.value);
              setPage(1);
            }}
            aria-label="Filter by status"
          >
            <option value="all">All Status</option>
            <option value="new">New Only</option>
            <option value="due">Due Now</option>
            <option value="studied">Studied</option>
            <option value="mastered">Mastered</option>
            <option value="pending_ai">Pending AI Enrichment</option>
            <option value="failed_ai">Failed AI Enrichment</option>
          </select>
        </div>

        <div className="source-filter-row" role="group" aria-label="Filter by source type">
          {(
            [
              { key: 'all', label: `All (${sourceCounts.all})` },
              { key: 'kobo', label: `Kobo (${sourceCounts.kobo})` },
              { key: 'text', label: `Web/Text (${sourceCounts.text})` },
              { key: 'manual', label: `Manual (${sourceCounts.manual})` },
            ] as const
          ).map((item) => (
            <button
              key={item.key}
              type="button"
              className={`scope-pill ${sourceTypeFilter === item.key ? 'active' : ''}`}
              onClick={() => {
                setSourceTypeFilter(item.key);
                setPage(1);
              }}
            >
              {item.label}
            </button>
          ))}
          <button
            type="button"
            className={`scope-pill ${onlySeen2x ? 'active' : ''}`}
            aria-pressed={onlySeen2x}
            onClick={() => {
              setOnlySeen2x((v) => !v);
              setPage(1);
            }}
          >
            Seen 2+× ({sourceCounts.seen2x})
          </button>
        </div>

        <div className="tier-filter-row">
          <button
            type="button"
            className={`scope-pill ${tierFilter === 0 ? 'active' : ''}`}
            onClick={() => {
              setTierFilter(0);
              setPage(1);
            }}
          >
            All Tiers ({dataset.words.length})
          </button>
          {dataset.tiers.map((t) => (
            <button
              key={t.tier}
              type="button"
              className={`scope-pill ${tierFilter === t.tier ? 'active' : ''}`}
              onClick={() => {
                setTierFilter(t.tier);
                setPage(1);
              }}
            >
              T{t.tier} {t.label} ({dataset.stats.tierCounts[String(t.tier)] ?? 0})
            </button>
          ))}
        </div>
      </div>

      <div className="card">
        <div className="list-header-bar">
          <div className="list-header-left">
            <span>
              Showing <strong>{pageWords.length}</strong> of <strong>{filtered.length}</strong> words
            </span>
            <div className="segmented" role="group" aria-label="Sort words">
              <button
                type="button"
                className={`seg-btn ${sortBy === 'priority' ? 'active' : ''}`}
                onClick={() => {
                  setSortBy('priority');
                  setPage(1);
                }}
              >
                Priority
              </button>
              <button
                type="button"
                className={`seg-btn ${sortBy === 'recent' ? 'active' : ''}`}
                onClick={() => {
                  setSortBy('recent');
                  setPage(1);
                }}
              >
                Recently Added
              </button>
            </div>
          </div>
          <div className="pagination">
            <button
              type="button"
              className="btn btn-outline btn-sm"
              disabled={safePage <= 1}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
            >
              ← Prev
            </button>
            <span className="page-indicator">
              Page {safePage} / {totalPages}
            </span>
            <button
              type="button"
              className="btn btn-outline btn-sm"
              disabled={safePage >= totalPages}
              onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
            >
              Next →
            </button>
          </div>
        </div>

        <div className="word-table">
          {pageWords.map((w) => (
            <button
              key={w.id}
              type="button"
              className="word-row"
              onClick={() => onInspectWord(w.id)}
            >
              <div className="word-row-left">
                <span className="rank-num">#{w.priorityRank}</span>
                <span className={`dot dot-${getCardStatus(srs[w.id])}`} />
                <span className="zh-row-word">{w.word}</span>
                <PinyinDisplay syllables={w.syllables} eink={eink} className="row-pinyin" />
              </div>
              <div className="word-row-mid">
                <span>{getWordPreview(w)}</span>
              </div>
              <div className="word-row-right">
                {sortBy === 'recent' && getWordLatestCapturedAt(w) > 0 && (
                  <span className="badge neutral-badge">
                    {formatRelativeCaptured(getWordLatestCapturedAt(w))}
                  </span>
                )}
                {getWordEncounterCount(w) >= 2 && (
                  <span
                    className="badge encounter-count-badge"
                    title={`Seen ${getWordEncounterCount(w)} times`}
                  >
                    {getWordEncounterCount(w)}×
                  </span>
                )}
                {(w.enrichmentStatus === 'pending' || w.enrichmentStatus === 'enriching') && (
                  <span className="badge enrich-pending-badge hide-mobile">Pending</span>
                )}
                {w.enrichmentStatus === 'failed' && (
                  <span className="badge enrich-failed-badge hide-mobile">Failed</span>
                )}
                {clusterNameMap.get(w.clusterId) && (
                  <span className="badge neutral-badge hide-mobile">
                    {clusterNameMap.get(w.clusterId)}
                  </span>
                )}
                <span className={`badge tier-badge tier-${w.priorityTier}`}>
                  T{w.priorityTier}
                </span>
                <span className="score-num">{w.priorityScore}</span>
              </div>
            </button>
          ))}
        </div>

        {totalPages > 1 && (
          <div className="list-footer-bar">
            <button
              type="button"
              className="btn btn-outline btn-sm"
              disabled={safePage <= 1}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
            >
              ← Prev Page
            </button>
            <span className="page-indicator">
              Page {safePage} / {totalPages}
            </span>
            <button
              type="button"
              className="btn btn-outline btn-sm"
              disabled={safePage >= totalPages}
              onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
            >
              Next Page →
            </button>
          </div>
        )}
      </div>
    </div>
  );
};
