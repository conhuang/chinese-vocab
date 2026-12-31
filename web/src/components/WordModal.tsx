import React, { useEffect, useMemo, useState } from 'react';
import type {
  ContextPatchRequest,
  SrsCardState,
  VocabDataset,
  VocabWord,
  WordEncounter,
} from '../types';
import { PinyinDisplay } from '../lib/pinyin';
import { formatInterval, getCardStatus } from '../lib/srs';
import { getSourceBadgeClass, getSourceBadgeLabel, sanitizeHttpUrl } from '../lib/sourceUtils';

const DEFAULT_VISIBLE_GLOSSES = 3;

interface WordModalProps {
  word: VocabWord;
  dataset: VocabDataset;
  srsState?: SrsCardState;
  eink: boolean;
  isStaticFallback?: boolean;
  retryingWordId?: string | null;
  onClose: () => void;
  onSelectWord: (wordId: string) => void;
  onStudyCluster: (clusterId: string) => void;
  onStudyMorpheme: (char: string) => void;
  onResetWord?: (wordId: string) => void;
  onRetryEnrich?: (wordId: string) => void;
  onUpdateContext?: (contextId: number, patch: ContextPatchRequest) => Promise<void>;
  onDeleteContext?: (contextId: number) => Promise<void>;
}

export const WordModal: React.FC<WordModalProps> = ({
  word,
  dataset,
  srsState,
  eink,
  isStaticFallback = false,
  retryingWordId,
  onClose,
  onSelectWord,
  onStudyCluster,
  onStudyMorpheme,
  onResetWord,
  onRetryEnrich,
  onUpdateContext,
  onDeleteContext,
}) => {
  const [showAllDictSenses, setShowAllDictSenses] = useState(false);
  const [confirmReset, setConfirmReset] = useState(false);
  const [editingContextId, setEditingContextId] = useState<number | null>(null);
  const [editTitle, setEditTitle] = useState('');
  const [editUrl, setEditUrl] = useState('');
  const [editFull, setEditFull] = useState('');
  const [editError, setEditError] = useState<string | null>(null);
  const [savingContextId, setSavingContextId] = useState<number | null>(null);
  const [confirmDeleteContextId, setConfirmDeleteContextId] = useState<number | null>(null);
  const [deletingContextId, setDeletingContextId] = useState<number | null>(null);

  useEffect(() => {
    setShowAllDictSenses(false);
    setConfirmReset(false);
    setEditingContextId(null);
    setEditError(null);
    setConfirmDeleteContextId(null);
  }, [word.id]);

  const startEditingContext = (ctx: WordEncounter) => {
    setEditingContextId(ctx.id);
    setEditTitle(ctx.sourceTitle || '');
    setEditUrl(ctx.sourceUrl || '');
    setEditFull(ctx.full || '');
    setEditError(null);
    setConfirmDeleteContextId(null);
  };

  const handleSaveContextEdit = async (ctxId: number) => {
    if (!onUpdateContext || savingContextId !== null) return;
    const trimmedTitle = editTitle.trim();
    if (!trimmedTitle) {
      setEditError('Source title cannot be empty.');
      return;
    }
    const trimmedUrl = editUrl.trim();
    let safeUrl: string | null = null;
    if (trimmedUrl) {
      safeUrl = sanitizeHttpUrl(trimmedUrl);
      if (!safeUrl) {
        setEditError('Source URL must start with http:// or https://');
        return;
      }
    }

    setEditError(null);
    setSavingContextId(ctxId);
    try {
      await onUpdateContext(ctxId, {
        sourceTitle: trimmedTitle,
        sourceUrl: safeUrl,
        full: editFull.trim(),
      });
      setEditingContextId(null);
    } catch (err) {
      setEditError(err instanceof Error ? err.message : 'Could not update encounter.');
    } finally {
      setSavingContextId(null);
    }
  };

  const handleConfirmDeleteContext = async (ctxId: number) => {
    if (!onDeleteContext || deletingContextId !== null) return;
    setDeletingContextId(ctxId);
    setEditError(null);
    try {
      await onDeleteContext(ctxId);
      setConfirmDeleteContextId(null);
      if (editingContextId === ctxId) {
        setEditingContextId(null);
      }
    } catch (err) {
      setEditError(err instanceof Error ? err.message : 'Could not delete encounter.');
    } finally {
      setDeletingContextId(null);
    }
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  const cluster = dataset.semanticClusters.find((c) => c.id === word.clusterId);
  const status = getCardStatus(srsState);
  const enrichmentStatus = word.enrichmentStatus ?? 'ready';
  const isPending = enrichmentStatus === 'pending' || enrichmentStatus === 'enriching';
  const isFailed = enrichmentStatus === 'failed';

  const dictSummary = useMemo(() => {
    const entries = word.dictionary?.entries ?? [];
    if (entries.length === 0) {
      return { extraGlossCount: 0, visibleEntries: entries };
    }
    const totalGlosses = entries.reduce((sum, entry) => sum + entry.definitions.length, 0);
    if (showAllDictSenses || (entries.length === 1 && totalGlosses <= DEFAULT_VISIBLE_GLOSSES)) {
      return { extraGlossCount: 0, visibleEntries: entries };
    }
    const primary = entries[0];
    const slicedPrimary = {
      ...primary,
      definitions: primary.definitions.slice(0, DEFAULT_VISIBLE_GLOSSES),
    };
    return {
      extraGlossCount: Math.max(0, totalGlosses - slicedPrimary.definitions.length),
      visibleEntries: [slicedPrimary],
    };
  }, [word.dictionary, showAllDictSenses]);

  const bodyContent = (
    <>
      <div className="modal-header">
        {eink ? (
          <button
            type="button"
            className="btn btn-outline btn-sm"
            onClick={onClose}
          >
            ← Back
          </button>
        ) : null}
        <div className="badge-row">
          <span className={`badge tier-badge tier-${word.priorityTier}`}>
            Tier {word.priorityTier} · #{word.priorityRank}
          </span>
          <span className="badge neutral-badge">Score {word.priorityScore}</span>
          {word.hsk > 0 && <span className="badge neutral-badge">HSK {word.hsk}</span>}
          <span className="badge neutral-badge">{word.register}</span>
          {isPending && <span className="badge enrich-pending-badge">Pending AI enrichment</span>}
          {isFailed && <span className="badge enrich-failed-badge">AI enrichment failed</span>}
        </div>
        {!eink && (
          <button type="button" className="btn btn-ghost btn-sm" onClick={onClose} aria-label="Close">
            ✕ Close
          </button>
        )}
      </div>

      <div className="modal-body">
        <div className="word-hero-inline">
          <h2 className="zh-headword-lg">{word.word}</h2>
          <div>
            <div className="pinyin-lg">
              <PinyinDisplay syllables={word.syllables} eink={eink} />
            </div>
            <div className="pos-line">
              {word.pos ? `${word.pos} · ` : ''}Zipf {word.zipf.toFixed(2)} · Status:{' '}
              <strong>{status}</strong>
              {srsState ? ` (next: ${formatInterval(srsState.intervalDays)})` : ''}
            </div>
          </div>
        </div>

        {word.fullExpression && (
          <div className="callout callout-note">
            <strong>Captured fragment / note:</strong> {word.fullExpression}
          </div>
        )}

        <div className="detail-section llm-block">
          <div className="detail-label">LLM Explanation · In Your Context</div>
          {isPending ? (
            <div className="enrich-notice">
              <strong>Pending AI enrichment</strong>
              <p className="muted-sm">
                Enriching with Gemini in the background — CC-CEDICT dictionary definitions are available below.
              </p>
            </div>
          ) : isFailed ? (
            <div className="enrich-notice enrich-notice-failed">
              <div>
                <strong>LLM enrichment unavailable — using CC-CEDICT</strong>
                {word.enrichmentError && <p className="muted-sm">{word.enrichmentError}</p>}
              </div>
              {onRetryEnrich && (
                <button
                  type="button"
                  className="btn btn-outline btn-sm"
                  disabled={retryingWordId === word.id}
                  onClick={() => onRetryEnrich(word.id)}
                >
                  {retryingWordId === word.id ? 'Retrying…' : 'Retry Enrichment'}
                </button>
              )}
            </div>
          ) : (
            <>
              <p className="meaning-primary">{word.contextMeaning || word.meaning}</p>
              {word.usageNote && (
                <div className="llm-sub-note">
                  <span className="llm-sub-label">Usage &amp; Collocation:</span> {word.usageNote}
                </div>
              )}
            </>
          )}
        </div>

        {word.dictionary && word.dictionary.entries.length > 0 && (
          <div className="detail-section dict-block">
            <div className="detail-label">
              Dictionary Definition ({word.dictionary.source}
              {!word.dictionary.exactMatch ? ' · Components' : ''})
            </div>
            <div className="dict-entries">
              {dictSummary.visibleEntries.map((entry, idx) => (
                <div key={idx} className="dict-entry">
                  <div className="dict-entry-head">
                    {!word.dictionary?.exactMatch && (
                      <strong className="dict-subword">{entry.headword}</strong>
                    )}
                    {entry.traditional && (
                      <span className="dict-trad">繁 {entry.traditional}</span>
                    )}
                    {(idx > 0 || !word.dictionary?.exactMatch) && (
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

        <div className="detail-section">
          <div className="detail-label">
            Encounters &amp; Contexts
            {word.contexts && word.contexts.length > 0
              ? ` (${word.contexts.length})`
              : word.book
                ? ` — ${word.book}`
                : ''}
          </div>
          {editError && (
            <div className="alert-banner alert-danger" role="alert">
              {editError}
            </div>
          )}
          {word.contexts && word.contexts.length > 0 ? (
            <div className="contexts-stack">
              {word.contexts.map((ctx) => {
                const safeUrl = !eink ? sanitizeHttpUrl(ctx.sourceUrl) : null;
                const isEditing = editingContextId === ctx.id;
                const isConfirmingDelete = confirmDeleteContextId === ctx.id;
                const hasCustomPinyin = Boolean(ctx.pinyin && ctx.pinyin !== word.pinyin);
                const hasSplit = Boolean(ctx.prev || ctx.next || ctx.full === word.word);

                return (
                  <div key={ctx.id} className="encounter-item">
                    <div className="encounter-header">
                      <div className="encounter-meta">
                        <span className={`badge ${getSourceBadgeClass(ctx.sourceType)}`}>
                          {getSourceBadgeLabel(ctx.sourceType)}
                        </span>
                        {safeUrl ? (
                          <a
                            href={safeUrl}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="encounter-source-title source-link"
                          >
                            {ctx.sourceTitle}
                          </a>
                        ) : (
                          <span className="encounter-source-title">{ctx.sourceTitle}</span>
                        )}
                        {ctx.matchedText && ctx.matchedText !== word.word && (
                          <span className="dict-trad">原文 {ctx.matchedText}</span>
                        )}
                        {hasCustomPinyin && (
                          <span className="encounter-pinyin-pill">
                            {ctx.syllables && ctx.syllables.length > 0 ? (
                              <PinyinDisplay syllables={ctx.syllables} eink={eink} />
                            ) : (
                              ctx.pinyin
                            )}
                          </span>
                        )}
                      </div>

                      {!isStaticFallback && (onUpdateContext || onDeleteContext) && !isEditing && (
                        <div className="encounter-actions">
                          {onUpdateContext && (
                            <button
                              type="button"
                              className="btn btn-ghost btn-xs"
                              onClick={() => startEditingContext(ctx)}
                            >
                              Edit
                            </button>
                          )}
                          {onDeleteContext && !isConfirmingDelete && (
                            <button
                              type="button"
                              className="btn btn-ghost btn-xs"
                              onClick={() => {
                                setConfirmDeleteContextId(ctx.id);
                                setEditingContextId(null);
                              }}
                            >
                              Delete
                            </button>
                          )}
                        </div>
                      )}
                    </div>

                    {isConfirmingDelete && (
                      <div className="inline-confirm-box encounter-delete-confirm">
                        <span className="muted-sm">
                          Delete this encounter? The word 「{word.word}」 and its SRS schedule will be preserved.
                        </span>
                        <div className="chip-row" style={{ marginTop: '8px' }}>
                          <button
                            type="button"
                            className="btn btn-primary btn-xs"
                            disabled={deletingContextId === ctx.id}
                            onClick={() => void handleConfirmDeleteContext(ctx.id)}
                          >
                            {deletingContextId === ctx.id ? 'Deleting…' : 'Confirm Delete'}
                          </button>
                          <button
                            type="button"
                            className="btn btn-outline btn-xs"
                            disabled={deletingContextId === ctx.id}
                            onClick={() => setConfirmDeleteContextId(null)}
                          >
                            Cancel
                          </button>
                        </div>
                      </div>
                    )}

                    {isEditing ? (
                      <div className="encounter-edit-form">
                        <div className="form-field">
                          <label className="form-label" htmlFor={`edit-title-${ctx.id}`}>
                            Source Title
                          </label>
                          <input
                            id={`edit-title-${ctx.id}`}
                            type="text"
                            className="text-input"
                            value={editTitle}
                            onChange={(e) => setEditTitle(e.target.value)}
                          />
                        </div>
                        <div className="form-field">
                          <label className="form-label" htmlFor={`edit-url-${ctx.id}`}>
                            Source URL <span className="muted-sm">(optional)</span>
                          </label>
                          <input
                            id={`edit-url-${ctx.id}`}
                            type="url"
                            className="text-input"
                            value={editUrl}
                            onChange={(e) => setEditUrl(e.target.value)}
                            placeholder="https://..."
                          />
                        </div>
                        <div className="form-field">
                          <label className="form-label" htmlFor={`edit-context-${ctx.id}`}>
                            Context Sentence
                          </label>
                          <textarea
                            id={`edit-context-${ctx.id}`}
                            className="textarea-input zh-input"
                            rows={2}
                            value={editFull}
                            onChange={(e) => setEditFull(e.target.value)}
                          />
                        </div>
                        <div className="chip-row">
                          <button
                            type="button"
                            className="btn btn-primary btn-xs"
                            disabled={savingContextId === ctx.id}
                            onClick={() => void handleSaveContextEdit(ctx.id)}
                          >
                            {savingContextId === ctx.id ? 'Saving…' : 'Save Changes'}
                          </button>
                          <button
                            type="button"
                            className="btn btn-outline btn-xs"
                            disabled={savingContextId === ctx.id}
                            onClick={() => {
                              setEditingContextId(null);
                              setEditError(null);
                            }}
                          >
                            Cancel
                          </button>
                        </div>
                      </div>
                    ) : (
                      <>
                        {ctx.full && (
                          <blockquote className="context-quote">
                            {hasSplit ? (
                              <>
                                {ctx.prev}
                                <mark className="context-highlight">{word.word}</mark>
                                {ctx.next}
                              </>
                            ) : (
                              ctx.full
                            )}
                          </blockquote>
                        )}
                        {ctx.contextMeaning && (
                          <p className="encounter-meaning">{ctx.contextMeaning}</p>
                        )}
                      </>
                    )}
                  </div>
                );
              })}
            </div>
          ) : (
            word.context.full && (
              <blockquote className="context-quote">
                {word.context.prev}
                <mark className="context-highlight">{word.word}</mark>
                {word.context.next}
              </blockquote>
            )
          )}
        </div>

        {(word.contrastNote || word.contrastWords.length > 0) && (
          <div className="detail-section contrast-box">
            <div className="detail-label">Near-Synonym Contrast</div>
            {word.contrastNote && <p className="body-text">{word.contrastNote}</p>}
            {word.contrastWords.length > 0 && (
              <div className="chip-row">
                {word.contrastWords.map((cw) => (
                  <button
                    key={cw}
                    type="button"
                    className="word-chip"
                    onClick={() => onSelectWord(cw)}
                  >
                    {cw}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        <div className="detail-section">
          <div className="detail-label">Priority Score Breakdown ({word.priorityScore} / 100)</div>
          <div className="breakdown-grid">
            <div className="breakdown-item">
              <span>Corpus Frequency</span>
              <strong>{word.scoreBreakdown.frequency} / 45</strong>
            </div>
            <div className="breakdown-item">
              <span>HSK &amp; Utility</span>
              <strong>{word.scoreBreakdown.utility} / 42</strong>
            </div>
            <div className="breakdown-item">
              <span>Morpheme Leverage</span>
              <strong>{word.scoreBreakdown.morphemeLeverage} / 13</strong>
            </div>
          </div>
        </div>

        <div className="detail-section">
          <div className="detail-label">Clusters &amp; Shared Morphemes</div>
          <div className="chip-row">
            {cluster && (
              <button
                type="button"
                className="btn btn-outline btn-sm"
                onClick={() => {
                  onClose();
                  onStudyCluster(cluster.id);
                }}
              >
                Study Cluster: {cluster.zhName} ({cluster.wordCount})
              </button>
            )}
            {word.morphemes.map((ch) => (
              <button
                key={ch}
                type="button"
                className="btn btn-outline btn-sm"
                onClick={() => {
                  onClose();
                  onStudyMorpheme(ch);
                }}
              >
                Morpheme 「{ch}」
              </button>
            ))}
          </div>
          {word.morphemePeers.length > 0 && (
            <div className="peer-row">
              <span className="muted-sm">Shared-character peers in your deck:</span>
              <div className="chip-row">
                {word.morphemePeers.map((peer) => (
                  <button
                    key={peer}
                    type="button"
                    className="word-chip"
                    onClick={() => onSelectWord(peer)}
                  >
                    {peer}
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>

        {srsState && onResetWord && (
          <div className="modal-footer-actions">
            {!confirmReset ? (
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => setConfirmReset(true)}
              >
                Reset SRS Progress for 「{word.word}」
              </button>
            ) : (
              <div className="chip-row">
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  onClick={() => {
                    onResetWord(word.id);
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
            )}
          </div>
        )}
      </div>
    </>
  );

  // In Kobo E-Ink mode (?eink=1), render as crisp inline full-bleed panel without position:fixed or backdrop (SPEC §8.4)
  if (eink) {
    return (
      <section className="card eink-detail-panel" aria-label={`Word details for ${word.word}`}>
        {bodyContent}
      </section>
    );
  }

  return (
    <div className="modal-backdrop" onClick={onClose} role="dialog" aria-modal="true">
      <div className="modal-sheet" onClick={(e) => e.stopPropagation()}>
        {bodyContent}
      </div>
    </div>
  );
};
