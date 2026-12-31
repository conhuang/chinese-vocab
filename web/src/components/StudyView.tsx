import React, { useCallback, useEffect, useMemo, useState } from 'react';
import type {
  LastReviewRecord,
  Rating,
  SrsStore,
  StudyScope,
  VocabDataset,
  VocabWord,
} from '../types';
import { PinyinDisplay } from '../lib/pinyin';
import { buildStudyQueue, filterWordsByScope } from '../lib/studyQueue';
import { countReviewedToday, getCardStatus, previewIntervals } from '../lib/srs';
import { getSourceBadgeClass, getSourceBadgeLabel, sanitizeHttpUrl } from '../lib/sourceUtils';

const DEFAULT_VISIBLE_GLOSSES = 3;

interface StudyViewProps {
  dataset: VocabDataset;
  srs: SrsStore;
  scope: StudyScope;
  eink: boolean;
  modalOpen: boolean;
  dailyNewCap: number;
  newStudiedToday: number;
  reviewedToday?: number;
  extraNewAllowed: number;
  lastReview: LastReviewRecord | null;
  undoing: boolean;
  pendingOfflineCount: number;
  retryingWordId: string | null;
  onChangeScope: (scope: StudyScope) => void;
  onRate: (wordId: string, rating: Rating) => void;
  onUndo: () => void;
  onLearnMoreNew: (amount: number) => void;
  onInspectWord: (wordId: string) => void;
  onRetryEnrich: (wordId: string) => void;
  onManualRefresh: () => void;
}

const RATING_LABELS: Record<Rating, string> = {
  again: 'Again',
  hard: 'Hard',
  good: 'Good',
  easy: 'Easy',
};

export const StudyView: React.FC<StudyViewProps> = ({
  dataset,
  srs,
  scope,
  eink,
  modalOpen,
  dailyNewCap,
  newStudiedToday,
  reviewedToday: serverReviewedToday,
  extraNewAllowed,
  lastReview,
  undoing,
  pendingOfflineCount,
  retryingWordId,
  onChangeScope,
  onRate,
  onUndo,
  onLearnMoreNew,
  onInspectWord,
  onRetryEnrich,
  onManualRefresh,
}) => {
  const [revealed, setRevealed] = useState(false);
  const [showPinyinHint, setShowPinyinHint] = useState(false);
  const [showContextOnFront, setShowContextOnFront] = useState(true);
  const [practiceAheadIdx, setPracticeAheadIdx] = useState<number | null>(null);
  const [showAllDictSenses, setShowAllDictSenses] = useState(false);
  const [showConnections, setShowConnections] = useState(!eink);
  const [activeContextIdx, setActiveContextIdx] = useState(0);

  const reviewedToday = useMemo(
    () => serverReviewedToday ?? countReviewedToday(srs),
    [serverReviewedToday, srs]
  );

  const queueData = useMemo(
    () =>
      buildStudyQueue(dataset, srs, scope, {
        dailyNewCap,
        newStudiedToday,
        extraNewAllowed,
      }),
    [dataset, srs, scope, dailyNewCap, newStudiedToday, extraNewAllowed]
  );

  const allInScope = useMemo(
    () => filterWordsByScope(dataset, scope).words,
    [dataset, scope]
  );

  const recent7dCount = useMemo(
    () => filterWordsByScope(dataset, { type: 'recent7d' }).words.length,
    [dataset]
  );

  const seen2xCount = useMemo(
    () => filterWordsByScope(dataset, { type: 'seen2x' }).words.length,
    [dataset]
  );

  // Reset reveal state when scope changes
  useEffect(() => {
    setRevealed(false);
    setShowPinyinHint(false);
    setPracticeAheadIdx(null);
    setShowAllDictSenses(false);
  }, [scope]);

  // Sync default connections collapse when toggling eink
  useEffect(() => {
    setShowConnections(!eink);
  }, [eink]);

  const activeWord: VocabWord | undefined =
    practiceAheadIdx !== null
      ? allInScope[practiceAheadIdx % Math.max(1, allInScope.length)]
      : queueData.queue[0];

  // Reset collapsible CC-CEDICT senses & active encounter index when active card changes
  useEffect(() => {
    setShowAllDictSenses(false);
    setActiveContextIdx(0);
  }, [activeWord?.id]);

  const handleRate = useCallback(
    (rating: Rating) => {
      if (!activeWord) return;
      onRate(activeWord.id, rating);
      setRevealed(false);
      setShowPinyinHint(false);
      setShowAllDictSenses(false);
      if (practiceAheadIdx !== null) {
        setPracticeAheadIdx((i) => (i !== null ? i + 1 : null));
      }
    },
    [activeWord, onRate, practiceAheadIdx]
  );

  // Keyboard shortcuts: Space/Enter to reveal, 1-4 to rate, Ctrl/Cmd+Z to Undo
  // Strictly isolated when WordModal or any dialog is open (SPEC §8.2)
  useEffect(() => {
    if (modalOpen) return;
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const tag = target?.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target?.isContentEditable) {
        return;
      }
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'z' && lastReview && !undoing) {
        e.preventDefault();
        onUndo();
        return;
      }
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      if (!activeWord) return;

      if (!revealed && (e.code === 'Space' || e.key === 'Enter')) {
        e.preventDefault();
        setRevealed(true);
      } else if (revealed) {
        if (e.key === '1') {
          e.preventDefault();
          handleRate('again');
        } else if (e.key === '2') {
          e.preventDefault();
          handleRate('hard');
        } else if (e.key === '3' || e.code === 'Space') {
          e.preventDefault();
          handleRate('good');
        } else if (e.key === '4') {
          e.preventDefault();
          handleRate('easy');
        }
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [modalOpen, activeWord, revealed, handleRate, lastReview, undoing, onUndo]);

  const cluster = activeWord
    ? dataset.semanticClusters.find((c) => c.id === activeWord.clusterId)
    : undefined;

  const clusterSiblings = useMemo(() => {
    if (!activeWord || !cluster) return [];
    const wordMap = new Map(dataset.words.map((w) => [w.id, w]));
    return cluster.words
      .filter((id) => id !== activeWord.id)
      .slice(0, 8)
      .map((id) => wordMap.get(id))
      .filter((w): w is VocabWord => Boolean(w));
  }, [activeWord, cluster, dataset.words]);

  const relevantContrastGuides = useMemo(() => {
    if (!activeWord || !cluster) return [];
    return cluster.contrastGuides.filter((g) => g.words.includes(activeWord.word));
  }, [activeWord, cluster]);

  // Collapsible CC-CEDICT sense calculations (SPEC §8.2: show primary entry + first 3 glosses by default)
  const dictSummary = useMemo(() => {
    const entries = activeWord?.dictionary?.entries ?? [];
    if (entries.length === 0) {
      return { totalGlosses: 0, extraGlossCount: 0, visibleEntries: entries };
    }
    const totalGlosses = entries.reduce((sum, entry) => sum + entry.definitions.length, 0);
    if (showAllDictSenses || (entries.length === 1 && totalGlosses <= DEFAULT_VISIBLE_GLOSSES)) {
      return { totalGlosses, extraGlossCount: 0, visibleEntries: entries };
    }
    const primary = entries[0];
    const slicedPrimary = {
      ...primary,
      definitions: primary.definitions.slice(0, DEFAULT_VISIBLE_GLOSSES),
    };
    const shownCount = slicedPrimary.definitions.length;
    return {
      totalGlosses,
      extraGlossCount: Math.max(0, totalGlosses - shownCount),
      visibleEntries: [slicedPrimary],
    };
  }, [activeWord?.dictionary, showAllDictSenses]);

  const intervals = activeWord ? previewIntervals(activeWord.id, srs[activeWord.id]) : null;
  const activeStatus = activeWord ? getCardStatus(srs[activeWord.id]) : 'new';

  const encounters = activeWord?.contexts ?? [];
  const safeContextIdx = encounters.length > 0 ? activeContextIdx % encounters.length : 0;
  const activeEncounter = encounters.length > 0 ? encounters[safeContextIdx] : undefined;
  const encounterCount = activeWord
    ? Math.max(activeWord.encounterCount ?? 1, encounters.length)
    : 1;

  const activeSyllables =
    activeEncounter?.syllables && activeEncounter.syllables.length > 0
      ? activeEncounter.syllables
      : activeWord?.syllables ?? [];

  const hasPolyphoneOverride = Boolean(
    activeEncounter?.pinyin &&
      activeWord &&
      activeEncounter.pinyin !== activeWord.pinyin
  );

  const matchedTradPill =
    activeEncounter?.matchedText &&
    activeWord &&
    activeEncounter.matchedText !== activeWord.word
      ? activeEncounter.matchedText
      : null;

  const displayContextFull = activeEncounter
    ? activeEncounter.full
    : activeWord?.context.full ?? '';
  const displayContextPrev = activeEncounter
    ? activeEncounter.prev
    : activeWord?.context.prev ?? '';
  const displayContextNext = activeEncounter
    ? activeEncounter.next
    : activeWord?.context.next ?? '';
  const hasContextSplit = Boolean(
    displayContextPrev ||
      displayContextNext ||
      (activeWord && displayContextFull === activeWord.word)
  );

  const displaySourceType = activeEncounter?.sourceType ?? 'kobo';
  const displaySourceTitle = activeEncounter?.sourceTitle || activeWord?.book || '';
  const displaySourceUrl = !eink ? sanitizeHttpUrl(activeEncounter?.sourceUrl) : null;

  const activeContextMeaning =
    activeEncounter?.contextMeaning ||
    activeWord?.contextMeaning ||
    activeWord?.meaning ||
    'No LLM gloss yet.';
  const isEncounterEnrichPending = Boolean(
    activeEncounter &&
      !activeEncounter.contextMeaning &&
      (activeEncounter.contextEnrichmentStatus === 'pending' ||
        activeEncounter.contextEnrichmentStatus === 'enriching')
  );

  const enrichmentStatus = activeWord?.enrichmentStatus ?? 'ready';
  const isEnrichmentPending =
    enrichmentStatus === 'pending' || enrichmentStatus === 'enriching';
  const isEnrichmentFailed = enrichmentStatus === 'failed';

  const hasConnections = Boolean(
    activeWord &&
      ((activeWord.morphemes.length > 0 && activeWord.morphemePeers.length > 0) ||
        (cluster && clusterSiblings.length > 0))
  );

  const isCustomScope =
    scope.type === 'semantic' ||
    scope.type === 'morpheme' ||
    scope.type === 'book' ||
    scope.type === 'sourceType';

  const effectiveDailyCap = dailyNewCap > 0 ? dailyNewCap + extraNewAllowed : 0;

  return (
    <div className="study-container">
      {/* Scope Bar */}
      <div className="scope-bar">
        <div className="scope-chips">
          <button
            type="button"
            className={`scope-pill ${scope.type === 'recommended' ? 'active' : ''}`}
            onClick={() => onChangeScope({ type: 'recommended' })}
          >
            Recommended Queue
          </button>
          <button
            type="button"
            className={`scope-pill ${scope.type === 'recent7d' ? 'active' : ''}`}
            onClick={() => onChangeScope({ type: 'recent7d' })}
          >
            Recently Captured (7d) ({recent7dCount})
          </button>
          <button
            type="button"
            className={`scope-pill ${scope.type === 'seen2x' ? 'active' : ''}`}
            onClick={() => onChangeScope({ type: 'seen2x' })}
          >
            Seen 2+× ({seen2xCount})
          </button>
          {([1, 2, 3, 4] as const).map((tier) => (
            <button
              key={tier}
              type="button"
              className={`scope-pill ${scope.type === 'tier' && scope.tier === tier ? 'active' : ''}`}
              onClick={() => onChangeScope({ type: 'tier', tier })}
            >
              Tier {tier} ({dataset.stats.tierCounts[String(tier)] ?? 0})
            </button>
          ))}
          {isCustomScope && (
            <span className="scope-pill active custom-scope-pill">
              {queueData.scopeLabel}
              <button
                type="button"
                className="pill-clear"
                onClick={() => onChangeScope({ type: 'recommended' })}
                aria-label="Clear filter"
              >
                ✕
              </button>
            </span>
          )}
        </div>

        <div className="queue-metrics">
          <span className="metric-item">
            <strong>{queueData.dueWords.length}</strong> due
          </span>
          <span className="metric-sep">·</span>
          <span className="metric-item">
            <strong>{queueData.cappedNewWords.length}</strong> new
            {effectiveDailyCap > 0 && (
              <span className="metric-sub">
                {' '}
                ({Math.min(newStudiedToday, effectiveDailyCap)}/{effectiveDailyCap} cap)
              </span>
            )}
          </span>
          <span className="metric-sep">·</span>
          <span className="metric-item">
            <strong>{reviewedToday}</strong> reviewed today
          </span>
          {pendingOfflineCount > 0 && (
            <>
              <span className="metric-sep">·</span>
              <span className="badge status-badge offline-badge">
                Offline ({pendingOfflineCount} pending)
              </span>
            </>
          )}
          {eink && (
            <button
              type="button"
              className="btn btn-outline btn-xs"
              onClick={onManualRefresh}
            >
              Refresh
            </button>
          )}
          <label className="inline-toggle">
            <input
              type="checkbox"
              checked={showContextOnFront}
              onChange={(e) => setShowContextOnFront(e.target.checked)}
            />
            <span>Context on front</span>
          </label>
        </div>
      </div>

      {/* 1-tap Undo Bar after Rating */}
      {lastReview && (
        <div className="undo-bar" role="status" aria-live="polite">
          <span>
            Rated <strong className="zh-inline">{lastReview.wordText}</strong>{' '}
            <em>{RATING_LABELS[lastReview.rating]}</em>
            {lastReview.wasOffline ? ' (saved offline)' : ''}
          </span>
          <button
            type="button"
            className="btn btn-outline btn-sm undo-btn"
            onClick={onUndo}
            disabled={undoing}
          >
            {undoing ? 'Undoing…' : '↺ Undo'}
          </button>
        </div>
      )}

      {/* Main Flashcard */}
      {!activeWord ? (
        <div className="card empty-card">
          {queueData.newCapReached ? (
            <>
              <h3>Daily new-card goal reached!</h3>
              <p className="muted">
                You&apos;ve completed all due reviews and studied <strong>{newStudiedToday}</strong> new
                words today ({queueData.newWords.length} more unseen words remain in{' '}
                <strong>{queueData.scopeLabel}</strong>).
              </p>
              <div className="empty-actions">
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={() => onLearnMoreNew(10)}
                >
                  Learn 10 More New Words
                </button>
                <button
                  type="button"
                  className="btn btn-outline"
                  onClick={() => setPracticeAheadIdx(0)}
                >
                  Practice Ahead ({allInScope.length} words)
                </button>
              </div>
            </>
          ) : (
            <>
              <h3>All caught up in this queue!</h3>
              <p className="muted">
                You&apos;ve reviewed every due and new word in{' '}
                <strong>{queueData.scopeLabel}</strong> ({queueData.totalInScope} words).
              </p>
              <div className="empty-actions">
                {allInScope.length > 0 && (
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={() => setPracticeAheadIdx(0)}
                  >
                    Practice Ahead ({allInScope.length} words)
                  </button>
                )}
                {scope.type !== 'recommended' && (
                  <button
                    type="button"
                    className="btn btn-outline"
                    onClick={() => onChangeScope({ type: 'recommended' })}
                  >
                    Return to Full Priority Queue
                  </button>
                )}
              </div>
            </>
          )}
        </div>
      ) : (
        <article className="card flashcard">
          {/* Card Top Metadata */}
          <div className="flashcard-meta">
            <div className="badge-row">
              <span className={`badge tier-badge tier-${activeWord.priorityTier}`}>
                Tier {activeWord.priorityTier} · #{activeWord.priorityRank}
              </span>
              {cluster && (
                <button
                  type="button"
                  className="badge cluster-badge"
                  onClick={() => onChangeScope({ type: 'semantic', clusterId: cluster.id })}
                  title="Focus study on this cluster"
                >
                  {cluster.zhName} · {cluster.name}
                </button>
              )}
              {activeWord.hsk > 0 && (
                <span className="badge neutral-badge">HSK {activeWord.hsk}</span>
              )}
              <span className="badge neutral-badge">{activeWord.register}</span>
              <span className={`badge status-badge status-${activeStatus}`}>
                {practiceAheadIdx !== null ? 'practice' : activeStatus}
              </span>
              {encounterCount > 1 && (
                <span className="badge seen-multi-badge">Seen {encounterCount}×</span>
              )}
              {isEnrichmentPending && (
                <span className="badge enrich-pending-badge">Pending AI enrichment</span>
              )}
              {isEnrichmentFailed && (
                <span className="badge enrich-failed-badge">AI enrichment failed</span>
              )}
            </div>
            <div className="source-row">
              <span className={`badge ${getSourceBadgeClass(displaySourceType)}`}>
                {getSourceBadgeLabel(displaySourceType)}
              </span>
              {displaySourceUrl ? (
                <a
                  href={displaySourceUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="book-source source-link"
                  title={displaySourceTitle}
                >
                  {displaySourceTitle}
                </a>
              ) : (
                <span className="book-source" title={displaySourceTitle}>
                  {displaySourceTitle}
                </span>
              )}
              {encounters.length > 1 && (
                <button
                  type="button"
                  className="context-switcher-btn"
                  onClick={() => setActiveContextIdx((i) => (i + 1) % encounters.length)}
                  title="Cycle through captured contexts for this word"
                >
                  {safeContextIdx + 1} / {encounters.length} contexts ▸
                </button>
              )}
            </div>
          </div>

          {/* Front Face */}
          <div className="flashcard-front">
            <h1 className="zh-headword-xl">{activeWord.word}</h1>

            {!revealed && showPinyinHint && (
              <div className="pinyin-hint">
                <PinyinDisplay syllables={activeSyllables} eink={eink} />
              </div>
            )}

            {(showContextOnFront || revealed) && displayContextFull && (
              <blockquote className="context-quote flashcard-context">
                {hasContextSplit ? (
                  <>
                    {displayContextPrev}
                    <mark className="context-highlight">{activeWord.word}</mark>
                    {displayContextNext}
                  </>
                ) : (
                  displayContextFull
                )}
              </blockquote>
            )}

            {!revealed && (
              <div className="front-actions">
                {!showPinyinHint && (
                  <button
                    type="button"
                    className="btn btn-outline"
                    onClick={() => setShowPinyinHint(true)}
                  >
                    Pinyin Hint
                  </button>
                )}
                <button
                  type="button"
                  className="btn btn-primary btn-lg reveal-btn"
                  onClick={() => setRevealed(true)}
                >
                  Show Answer {!eink && <span className="kbd-hint">Space</span>}
                </button>
              </div>
            )}
          </div>

          {/* Back Face (Fold-Aware Layout per SPEC §8.2) */}
          {revealed && (
            <div className="flashcard-back">
              {/* 1. Pinyin + POS + Zipf Header */}
              <div className="answer-header">
                <div className="pinyin-xl">
                  <PinyinDisplay syllables={activeSyllables} eink={eink} />
                </div>
                {hasPolyphoneOverride && (
                  <span className="badge neutral-badge" title={`Default reading: ${activeWord.pinyin}`}>
                    Context reading
                  </span>
                )}
                {activeWord.pos && <span className="pos-pill">{activeWord.pos}</span>}
                <span className="zipf-pill">Zipf {activeWord.zipf.toFixed(2)}</span>
                {matchedTradPill && (
                  <span className="dict-trad">原文 {matchedTradPill}</span>
                )}
              </div>

              {activeWord.fullExpression && (
                <div className="callout callout-note">
                  <strong>Full expression / context note:</strong> {activeWord.fullExpression}
                </div>
              )}

              {/* 2. Dual Definition Block: LLM FIRST on Mobile/E-Ink, Side-by-Side on Desktop */}
              <div className="dual-def-grid">
                <div className="llm-block">
                  <div className="detail-label">LLM Explanation · In This Sentence</div>
                  {isEnrichmentPending ? (
                    <div className="enrich-notice">
                      <strong>Pending AI enrichment</strong>
                      <p className="muted-sm">
                        Enriching with Gemini in the background — CC-CEDICT dictionary entry is ready below.
                      </p>
                    </div>
                  ) : isEnrichmentFailed ? (
                    <div className="enrich-notice enrich-notice-failed">
                      <div>
                        <strong>LLM enrichment unavailable — using CC-CEDICT</strong>
                        {activeWord.enrichmentError && (
                          <p className="muted-sm">{activeWord.enrichmentError}</p>
                        )}
                      </div>
                      <button
                        type="button"
                        className="btn btn-outline btn-sm"
                        disabled={retryingWordId === activeWord.id}
                        onClick={() => onRetryEnrich(activeWord.id)}
                      >
                        {retryingWordId === activeWord.id ? 'Retrying…' : 'Retry Enrichment'}
                      </button>
                    </div>
                  ) : (
                    <>
                      <p className="meaning-primary">{activeContextMeaning}</p>
                      {isEncounterEnrichPending && (
                        <p className="muted-sm">
                          Generating encounter-specific note in the background…
                        </p>
                      )}
                      {activeWord.usageNote && (
                        <div className="llm-sub-note">
                          <span className="llm-sub-label">Usage & Collocation:</span>{' '}
                          {activeWord.usageNote}
                        </div>
                      )}
                    </>
                  )}
                </div>

                {activeWord.dictionary && activeWord.dictionary.entries.length > 0 && (
                  <div className="dict-block">
                    <div className="detail-label">
                      Dictionary ({activeWord.dictionary.source}
                      {!activeWord.dictionary.exactMatch ? ' · Components' : ''})
                    </div>
                    <div className="dict-entries">
                      {dictSummary.visibleEntries.map((entry, idx) => (
                        <div key={idx} className="dict-entry">
                          <div className="dict-entry-head">
                            {!activeWord.dictionary?.exactMatch && (
                              <strong className="dict-subword">{entry.headword}</strong>
                            )}
                            {entry.traditional && (
                              <span className="dict-trad">繁 {entry.traditional}</span>
                            )}
                            {(idx > 0 || !activeWord.dictionary?.exactMatch) && (
                              <span className="dict-py">{entry.pinyin}</span>
                            )}
                          </div>
                          <ul className="dict-gloss-list">
                            {entry.definitions.map((def, di) => (
                              <li key={di}>{def}</li>
                            ))}
                          </ul>
                          {entry.classifiers.length > 0 && (
                            <div className="dict-cl">
                              Measure word: {entry.classifiers.join(', ')}
                            </div>
                          )}
                        </div>
                      ))}
                    </div>
                    {(dictSummary.extraGlossCount > 0 || showAllDictSenses) && (
                      <button
                        type="button"
                        className="btn-link dict-toggle-btn"
                        onClick={() => setShowAllDictSenses((v) => !v)}
                      >
                        {showAllDictSenses
                          ? 'Hide extra senses'
                          : `Show ${dictSummary.extraGlossCount} more ${
                              dictSummary.extraGlossCount === 1 ? 'sense' : 'senses'
                            }`}
                      </button>
                    )}
                  </div>
                )}
              </div>

              {/* 3. Contrast Notes (Per-word + Cluster Contrast Guide) */}
              {(activeWord.contrastNote || relevantContrastGuides.length > 0) && (
                <div className="contrast-box">
                  <div className="detail-label">Contrast & Nuance (Avoid Mixing Up)</div>
                  {activeWord.contrastNote && <p className="body-text">{activeWord.contrastNote}</p>}
                  {relevantContrastGuides.map((g, idx) => (
                    <div key={idx} className="guide-callout">
                      <div className="chip-row">
                        {g.words.map((gw) => (
                          <button
                            key={gw}
                            type="button"
                            className={`word-chip ${gw === activeWord.word ? 'current' : ''}`}
                            onClick={() => gw !== activeWord.word && onInspectWord(gw)}
                          >
                            {gw}
                          </button>
                        ))}
                      </div>
                      <p className="body-text">{g.note}</p>
                    </div>
                  ))}
                  {activeWord.contrastWords.length > 0 && relevantContrastGuides.length === 0 && (
                    <div className="chip-row">
                      {activeWord.contrastWords.map((cw) => (
                        <button
                          key={cw}
                          type="button"
                          className="word-chip"
                          onClick={() => onInspectWord(cw)}
                        >
                          Compare: {cw}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              )}

              {/* 4. SRS Rating Bar — Positioned ABOVE Morpheme/Cluster Chips per SPEC §8.2 */}
              {intervals && (
                <div className="rating-bar" role="group" aria-label="Rate your recall">
                  <button
                    type="button"
                    className="rate-btn rate-again"
                    onClick={() => handleRate('again')}
                  >
                    <span className="rate-label">Again {!eink && <kbd>1</kbd>}</span>
                    <span className="rate-interval">{intervals.again}</span>
                  </button>
                  <button
                    type="button"
                    className="rate-btn rate-hard"
                    onClick={() => handleRate('hard')}
                  >
                    <span className="rate-label">Hard {!eink && <kbd>2</kbd>}</span>
                    <span className="rate-interval">{intervals.hard}</span>
                  </button>
                  <button
                    type="button"
                    className="rate-btn rate-good"
                    onClick={() => handleRate('good')}
                  >
                    <span className="rate-label">Good {!eink && <kbd>3</kbd>}</span>
                    <span className="rate-interval">{intervals.good}</span>
                  </button>
                  <button
                    type="button"
                    className="rate-btn rate-easy"
                    onClick={() => handleRate('easy')}
                  >
                    <span className="rate-label">Easy {!eink && <kbd>4</kbd>}</span>
                    <span className="rate-interval">{intervals.easy}</span>
                  </button>
                </div>
              )}

              {/* 5. Exploratory Connections (Below Rating Bar, Collapsible on E-Ink) */}
              {hasConnections && (
                <div className="connections-section">
                  <button
                    type="button"
                    className="btn-link connections-toggle"
                    onClick={() => setShowConnections((v) => !v)}
                    aria-expanded={showConnections}
                  >
                    {showConnections
                      ? '▾ Hide Related Morphemes & Cluster Siblings'
                      : '▸ Show Related Morphemes & Cluster Siblings'}
                  </button>

                  {showConnections && (
                    <div className="connections-grid">
                      {activeWord.morphemes.length > 0 && activeWord.morphemePeers.length > 0 && (
                        <div className="connection-card">
                          <div className="detail-label">
                            Shared Morphemes ({activeWord.morphemes.map((c) => `「${c}」`).join(' ')})
                          </div>
                          <div className="chip-row">
                            {activeWord.morphemePeers.slice(0, 8).map((peer) => (
                              <button
                                key={peer}
                                type="button"
                                className="word-chip"
                                onClick={() => onInspectWord(peer)}
                              >
                                <span className={`dot dot-${getCardStatus(srs[peer])}`} />
                                {peer}
                              </button>
                            ))}
                          </div>
                        </div>
                      )}

                      {cluster && clusterSiblings.length > 0 && (
                        <div className="connection-card">
                          <div className="detail-label">
                            In Cluster: {cluster.zhName} ({cluster.wordCount} words)
                          </div>
                          <div className="chip-row">
                            {clusterSiblings.map((sib) => (
                              <button
                                key={sib.id}
                                type="button"
                                className="word-chip"
                                onClick={() => onInspectWord(sib.id)}
                              >
                                <span className={`dot dot-${getCardStatus(srs[sib.id])}`} />
                                {sib.word}
                              </button>
                            ))}
                          </div>
                        </div>
                      )}
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </article>
      )}
    </div>
  );
};
