import React, { useMemo, useState } from 'react';
import type { SrsStore, VocabDataset, VocabWord } from '../types';
import { PinyinDisplay } from '../lib/pinyin';
import { getCardStatus } from '../lib/srs';

interface ClustersViewProps {
  dataset: VocabDataset;
  srs: SrsStore;
  eink: boolean;
  onStudySemantic: (clusterId: string) => void;
  onStudyMorpheme: (char: string) => void;
  onInspectWord: (wordId: string) => void;
}

export const ClustersView: React.FC<ClustersViewProps> = ({
  dataset,
  srs,
  eink,
  onStudySemantic,
  onStudyMorpheme,
  onInspectWord,
}) => {
  const [mode, setMode] = useState<'semantic' | 'morpheme'>('semantic');
  const [selectedSemanticId, setSelectedSemanticId] = useState<string>(
    dataset.semanticClusters[0]?.id ?? ''
  );
  const [selectedMorpheme, setSelectedMorpheme] = useState<string>('');
  const [includeFunctionChars, setIncludeFunctionChars] = useState(false);

  const wordMap = useMemo(
    () => new Map(dataset.words.map((w) => [w.id, w])),
    [dataset.words]
  );

  const visibleMorphemes = useMemo(() => {
    return dataset.morphemeClusters.filter(
      (m) => includeFunctionChars || !m.isFunctionChar
    );
  }, [dataset.morphemeClusters, includeFunctionChars]);

  const activeSemantic =
    dataset.semanticClusters.find((c) => c.id === selectedSemanticId) ??
    dataset.semanticClusters[0];

  const activeMorphemeObj =
    visibleMorphemes.find((m) => m.char === selectedMorpheme) ?? visibleMorphemes[0];

  const countStudied = (wordIds: string[]) =>
    wordIds.filter((id) => Boolean(srs[id])).length;

  const getWordPreviewGloss = (w: VocabWord) => {
    if (w.contextMeaning) return w.contextMeaning;
    if (w.meaning) return w.meaning;
    const firstDict = w.dictionary?.entries?.[0]?.definitions?.[0];
    if (firstDict) return firstDict;
    return w.enrichmentStatus === 'failed'
      ? 'AI enrichment failed'
      : 'Pending AI enrichment…';
  };

  return (
    <div className="clusters-view">
      <div className="subnav-row">
        <div className="segmented">
          <button
            type="button"
            className={`seg-btn ${mode === 'semantic' ? 'active' : ''}`}
            onClick={() => setMode('semantic')}
          >
            Semantic &amp; Contrast Clusters ({dataset.semanticClusters.length})
          </button>
          <button
            type="button"
            className={`seg-btn ${mode === 'morpheme' ? 'active' : ''}`}
            onClick={() => setMode('morpheme')}
          >
            Shared-Character Morphemes ({dataset.stats.contentMorphemeCount})
          </button>
        </div>

        {mode === 'morpheme' && (
          <label className="inline-toggle">
            <input
              type="checkbox"
              checked={includeFunctionChars}
              onChange={(e) => setIncludeFunctionChars(e.target.checked)}
            />
            <span>Include grammar chars (不, 一, 无…)</span>
          </label>
        )}
      </div>

      {mode === 'semantic' ? (
        <div className="cluster-layout">
          {/* Cluster Selector List */}
          <div className="cluster-list">
            {dataset.semanticClusters.map((c) => {
              const studied = countStudied(c.words);
              const pct = c.wordCount ? Math.round((studied / c.wordCount) * 100) : 0;
              const isSelected = activeSemantic?.id === c.id;
              return (
                <button
                  key={c.id}
                  type="button"
                  className={`cluster-list-item ${isSelected ? 'selected' : ''}`}
                  onClick={() => setSelectedSemanticId(c.id)}
                >
                  <div className="cluster-item-top">
                    <span className="cluster-zh">{c.zhName}</span>
                    <span className="badge neutral-badge">{c.wordCount}</span>
                  </div>
                  <div className="cluster-en">{c.name}</div>
                  <div className="cluster-meta-line">
                    Avg priority {c.avgPriority} · {c.contrastGuides.length} contrast guides · {pct}% studied
                  </div>
                </button>
              );
            })}
          </div>

          {/* Active Semantic Cluster Detail */}
          {activeSemantic && (
            <div className="card cluster-detail">
              <div className="cluster-detail-header">
                <div>
                  <h2 className="cluster-detail-title">
                    {activeSemantic.zhName}{' '}
                    <span className="muted-title">{activeSemantic.name}</span>
                  </h2>
                  <p className="muted">{activeSemantic.summary}</p>
                </div>
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={() => onStudySemantic(activeSemantic.id)}
                >
                  Study Cluster ({activeSemantic.wordCount})
                </button>
              </div>

              {/* Curated Near-Synonym Contrast Guides */}
              {activeSemantic.contrastGuides.length > 0 && (
                <div className="guides-section">
                  <div className="detail-label">
                    Key Contrast Guides (Study Together Without Mixing Up)
                  </div>
                  <div className="guides-grid">
                    {activeSemantic.contrastGuides.map((g, idx) => (
                      <div key={idx} className="contrast-guide-card">
                        <div className="chip-row">
                          {g.words.map((gw) => (
                            <button
                              key={gw}
                              type="button"
                              className="word-chip"
                              onClick={() => wordMap.has(gw) && onInspectWord(gw)}
                            >
                              {gw}
                            </button>
                          ))}
                        </div>
                        <p className="body-text">{g.note}</p>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Words in this Semantic Cluster */}
              <div className="cluster-words-section">
                <div className="detail-label">
                  Words Ranked by Priority ({activeSemantic.wordCount})
                </div>
                <div className="word-table">
                  {activeSemantic.words
                    .map((id) => wordMap.get(id))
                    .filter((w): w is VocabWord => Boolean(w))
                    .map((w) => (
                      <button
                        key={w.id}
                        type="button"
                        className="word-row"
                        onClick={() => onInspectWord(w.id)}
                      >
                        <div className="word-row-left">
                          <span className={`dot dot-${getCardStatus(srs[w.id])}`} />
                          <span className="zh-row-word">{w.word}</span>
                          <PinyinDisplay
                            syllables={w.syllables}
                            eink={eink}
                            className="row-pinyin"
                          />
                        </div>
                        <div className="word-row-mid">{getWordPreviewGloss(w)}</div>
                        <div className="word-row-right">
                          <span className={`badge tier-badge tier-${w.priorityTier}`}>
                            T{w.priorityTier}
                          </span>
                          <span className="score-num">{w.priorityScore}</span>
                        </div>
                      </button>
                    ))}
                </div>
              </div>
            </div>
          )}
        </div>
      ) : (
        <div className="morpheme-layout">
          <div className="morpheme-grid">
            {visibleMorphemes.map((m) => {
              const isSelected = activeMorphemeObj?.char === m.char;
              return (
                <button
                  key={m.char}
                  type="button"
                  className={`morpheme-tile ${isSelected ? 'selected' : ''}`}
                  onClick={() => setSelectedMorpheme(m.char)}
                >
                  <span className="morpheme-char">{m.char}</span>
                  <span className="morpheme-meta">
                    {m.pinyin} · {m.wordCount}
                  </span>
                </button>
              );
            })}
          </div>

          {activeMorphemeObj && (
            <div className="card cluster-detail">
              <div className="cluster-detail-header">
                <div>
                  <h2 className="cluster-detail-title">
                    Morpheme Family 「{activeMorphemeObj.char}」{' '}
                    <span className="muted-title">
                      {activeMorphemeObj.pinyin} · Char Zipf {activeMorphemeObj.charZipf.toFixed(2)}
                    </span>
                  </h2>
                  <p className="muted">
                    Learning this shared character unlocks {activeMorphemeObj.wordCount} words in
                    your deck.
                  </p>
                </div>
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={() => onStudyMorpheme(activeMorphemeObj.char)}
                >
                  Study 「{activeMorphemeObj.char}」 Family ({activeMorphemeObj.wordCount})
                </button>
              </div>

              <div className="word-table">
                {activeMorphemeObj.words
                  .map((id) => wordMap.get(id))
                  .filter((w): w is VocabWord => Boolean(w))
                  .map((w) => (
                    <button
                      key={w.id}
                      type="button"
                      className="word-row"
                      onClick={() => onInspectWord(w.id)}
                    >
                      <div className="word-row-left">
                        <span className={`dot dot-${getCardStatus(srs[w.id])}`} />
                        <span className="zh-row-word">{w.word}</span>
                        <PinyinDisplay
                          syllables={w.syllables}
                          eink={eink}
                          className="row-pinyin"
                        />
                      </div>
                      <div className="word-row-mid">{getWordPreviewGloss(w)}</div>
                      <div className="word-row-right">
                        <span className={`badge tier-badge tier-${w.priorityTier}`}>
                          T{w.priorityTier}
                        </span>
                        <span className="score-num">{w.priorityScore}</span>
                      </div>
                    </button>
                  ))}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
};
