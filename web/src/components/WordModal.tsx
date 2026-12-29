import React, { useEffect, useMemo, useState } from 'react';
import type { SrsCardState, VocabDataset, VocabWord } from '../types';
import { PinyinDisplay } from '../lib/pinyin';
import { formatInterval, getCardStatus } from '../lib/srs';

const DEFAULT_VISIBLE_GLOSSES = 3;

interface WordModalProps {
  word: VocabWord;
  dataset: VocabDataset;
  srsState?: SrsCardState;
  eink: boolean;
  retryingWordId?: string | null;
  onClose: () => void;
  onSelectWord: (wordId: string) => void;
  onStudyCluster: (clusterId: string) => void;
  onStudyMorpheme: (char: string) => void;
  onResetWord?: (wordId: string) => void;
  onRetryEnrich?: (wordId: string) => void;
}

export const WordModal: React.FC<WordModalProps> = ({
  word,
  dataset,
  srsState,
  eink,
  retryingWordId,
  onClose,
  onSelectWord,
  onStudyCluster,
  onStudyMorpheme,
  onResetWord,
  onRetryEnrich,
}) => {
  const [showAllDictSenses, setShowAllDictSenses] = useState(false);
  const [confirmReset, setConfirmReset] = useState(false);

  useEffect(() => {
    setShowAllDictSenses(false);
    setConfirmReset(false);
  }, [word.id]);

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
            Book Context — {word.book}
            {(word.encounterCount ?? 1) > 1 ? ` (${word.encounterCount} encounters)` : ''}
          </div>
          {word.contexts && word.contexts.length > 1 ? (
            <div className="contexts-stack">
              {word.contexts.map((ctx) => (
                <div key={ctx.id} className="encounter-item">
                  <div className="muted-sm">{ctx.sourceTitle}</div>
                  {ctx.full && (
                    <blockquote className="context-quote">
                      {ctx.prev}
                      <mark className="context-highlight">{word.word}</mark>
                      {ctx.next}
                    </blockquote>
                  )}
                </div>
              ))}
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
