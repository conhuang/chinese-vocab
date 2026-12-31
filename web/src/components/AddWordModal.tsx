import React, { useEffect, useState } from 'react';
import type { TextCandidate } from '../types';
import { ApiError, captureText } from '../lib/api';
import { countCjkChars, sanitizeHttpUrl } from '../lib/sourceUtils';

interface AddWordModalProps {
  eink: boolean;
  isStaticFallback: boolean;
  onClose: () => void;
  onCaptured: (notificationText: string) => void;
  onAuthRequired?: () => void;
}

type AddMode = 'direct' | 'sentence';

export const AddWordModal: React.FC<AddWordModalProps> = ({
  eink,
  isStaticFallback,
  onClose,
  onCaptured,
  onAuthRequired,
}) => {
  const [mode, setMode] = useState<AddMode>('direct');

  // Mode 1: Direct Word + Context
  const [word, setWord] = useState('');
  const [context, setContext] = useState('');
  const [sourceTitle, setSourceTitle] = useState('');
  const [sourceUrl, setSourceUrl] = useState('');
  const [sourceType, setSourceType] = useState<'text' | 'manual'>('manual');
  const [sourceTypeTouched, setSourceTypeTouched] = useState(false);

  // Mode 2: Paste Sentence -> Pick Words
  const [sentenceInput, setSentenceInput] = useState('');
  const [sentenceTitle, setSentenceTitle] = useState('');
  const [sentenceUrl, setSentenceUrl] = useState('');
  const [extracting, setExtracting] = useState(false);
  const [extractedDone, setExtractedDone] = useState(false);
  const [cleanedContext, setCleanedContext] = useState('');
  const [extractedTitle, setExtractedTitle] = useState<string | null>(null);
  const [candidates, setCandidates] = useState<TextCandidate[]>([]);
  const [selectedWords, setSelectedWords] = useState<string[]>([]);
  const [customWord, setCustomWord] = useState('');

  // Shared feedback state
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmation, setConfirmation] = useState<string | null>(null);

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

  const handleDirectUrlChange = (val: string) => {
    setSourceUrl(val);
    if (!sourceTypeTouched) {
      setSourceType(val.trim() ? 'text' : 'manual');
    }
  };

  const validateOptionalUrl = (raw: string): string | null | undefined => {
    const trimmed = raw.trim();
    if (!trimmed) return null;
    const safe = sanitizeHttpUrl(trimmed);
    if (!safe) {
      setError('Source URL must start with http:// or https://');
      return undefined;
    }
    return safe;
  };

  const handleApiFailure = (err: unknown, fallback: string) => {
    if (err instanceof ApiError && err.status === 401) {
      onAuthRequired?.();
      return;
    }
    setError(err instanceof Error ? err.message : fallback);
  };

  const handleDirectSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (saving || isStaticFallback) return;
    setError(null);
    setConfirmation(null);

    const trimmedWord = word.trim();
    if (!trimmedWord || countCjkChars(trimmedWord) === 0) {
      setError('Please enter a Chinese word (Simplified or Traditional).');
      return;
    }

    const validUrl = validateOptionalUrl(sourceUrl);
    if (validUrl === undefined) return;

    const resolvedType: 'text' | 'manual' = validUrl ? 'text' : sourceType;

    setSaving(true);
    try {
      const res = await captureText({
        word: trimmedWord,
        context: context.trim() || null,
        sourceType: resolvedType,
        sourceTitle: sourceTitle.trim() || null,
        sourceUrl: validUrl,
      });

      const msg =
        res.notificationText ||
        (res.word
          ? `Saved ${res.word.id}${res.word.pinyin ? ` (${res.word.pinyin})` : ''}`
          : `Saved ${trimmedWord}`);

      setConfirmation(msg);
      setWord('');
      setContext('');
      onCaptured(msg);
    } catch (err) {
      handleApiFailure(err, 'Failed to save word.');
    } finally {
      setSaving(false);
    }
  };

  const handleExtractCandidates = async () => {
    if (extracting || isStaticFallback) return;
    setError(null);
    setConfirmation(null);

    const rawSentence = sentenceInput.trim();
    if (!rawSentence || countCjkChars(rawSentence) === 0) {
      setError('Paste a Chinese sentence to extract candidate words.');
      return;
    }

    const validUrl = validateOptionalUrl(sentenceUrl);
    if (validUrl === undefined) return;

    setExtracting(true);
    try {
      const res = await captureText({
        context: rawSentence,
        sourceType: 'text',
        sourceTitle: sentenceTitle.trim() || null,
        sourceUrl: validUrl,
        extractCandidates: true,
      });

      const cleaned = res.cleanedContext ?? rawSentence;
      setCleanedContext(cleaned);
      setExtractedTitle(res.extractedTitle ?? null);
      if (res.extractedTitle && !sentenceTitle.trim()) {
        setSentenceTitle(res.extractedTitle);
      }
      setCandidates(res.candidates ?? []);
      setSelectedWords([]);
      setCustomWord('');
      setExtractedDone(true);
    } catch (err) {
      handleApiFailure(err, 'Could not extract words from sentence.');
    } finally {
      setExtracting(false);
    }
  };

  const toggleCandidate = (w: string) => {
    setSelectedWords((prev) =>
      prev.includes(w) ? prev.filter((item) => item !== w) : [...prev, w]
    );
  };

  const handleSaveSelectedCandidates = async () => {
    if (saving || isStaticFallback) return;
    setError(null);
    setConfirmation(null);

    const wordsToSave = [...selectedWords];
    const trimmedCustom = customWord.trim();
    if (trimmedCustom && countCjkChars(trimmedCustom) > 0 && !wordsToSave.includes(trimmedCustom)) {
      wordsToSave.push(trimmedCustom);
    }

    if (wordsToSave.length === 0) {
      setError('Select at least one candidate word or type a custom Chinese word.');
      return;
    }

    const validUrl = validateOptionalUrl(sentenceUrl);
    if (validUrl === undefined) return;

    const finalContext = cleanedContext || sentenceInput.trim();
    const finalTitle = sentenceTitle.trim() || extractedTitle || null;

    setSaving(true);
    try {
      const notifications: string[] = [];
      for (const w of wordsToSave) {
        const res = await captureText({
          word: w,
          context: finalContext,
          sourceType: 'text',
          sourceTitle: finalTitle,
          sourceUrl: validUrl,
        });
        notifications.push(
          res.notificationText || `Saved ${res.word?.id ?? w}`
        );
      }

      const summary =
        notifications.length === 1
          ? notifications[0]
          : `Saved ${notifications.length} words: ${wordsToSave.join('、')}`;
      setConfirmation(summary);
      // Mark saved candidates as inDeck locally for crisp UI feedback
      setCandidates((prev) =>
        prev.map((c) => (wordsToSave.includes(c.word) ? { ...c, inDeck: true } : c))
      );
      setSelectedWords([]);
      setCustomWord('');
      onCaptured(summary);
    } catch (err) {
      handleApiFailure(err, 'Failed to save selected words.');
    } finally {
      setSaving(false);
    }
  };

  const selectedTotal =
    selectedWords.length +
    (customWord.trim() && countCjkChars(customWord.trim()) > 0 && !selectedWords.includes(customWord.trim())
      ? 1
      : 0);

  const bodyContent = (
    <>
      <div className="modal-header">
        {eink ? (
          <button type="button" className="btn btn-outline btn-sm" onClick={onClose}>
            ← Back
          </button>
        ) : null}
        <div className="add-modal-title-row">
          <h2 className="add-modal-title">Add Word</h2>
          <span className="badge neutral-badge">Text / Manual</span>
        </div>
        {!eink && (
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={onClose}
            aria-label="Close"
          >
            ✕ Close
          </button>
        )}
      </div>

      <div className="modal-body">
        {isStaticFallback && (
          <div className="alert-banner alert-danger" role="alert">
            MoCi backend API is unavailable in static preview mode. Connect to your MoCi server to add words.
          </div>
        )}

        <div className="segmented add-mode-tabs" role="tablist" aria-label="Capture mode">
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'direct'}
            className={`seg-btn ${mode === 'direct' ? 'active' : ''}`}
            onClick={() => {
              setMode('direct');
              setError(null);
            }}
          >
            Direct Word + Context
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'sentence'}
            className={`seg-btn ${mode === 'sentence' ? 'active' : ''}`}
            onClick={() => {
              setMode('sentence');
              setError(null);
            }}
          >
            Paste Sentence → Pick Words
          </button>
        </div>

        {error && (
          <div className="alert-banner alert-danger" role="alert">
            {error}
          </div>
        )}

        {confirmation && (
          <div className="alert-banner alert-success" role="status" aria-live="polite">
            {confirmation}
          </div>
        )}

        {mode === 'direct' ? (
          <form className="capture-form" onSubmit={handleDirectSubmit}>
            <div className="form-field">
              <label className="form-label" htmlFor="add-word-input">
                Chinese Word <span className="muted-sm">(Simplified or Traditional)</span>
              </label>
              <input
                id="add-word-input"
                type="text"
                className="text-input zh-input"
                value={word}
                onChange={(e) => setWord(e.target.value)}
                placeholder="e.g. 内耗, 犀利, 鋒利"
                autoFocus={!eink}
                required
              />
            </div>

            <div className="form-field">
              <label className="form-label" htmlFor="add-context-input">
                Context Sentence <span className="muted-sm">(optional)</span>
              </label>
              <textarea
                id="add-context-input"
                className="textarea-input zh-input"
                rows={3}
                value={context}
                onChange={(e) => setContext(e.target.value)}
                placeholder="Paste the sentence where you saw this word…"
              />
            </div>

            <div className="form-row-2">
              <div className="form-field">
                <label className="form-label" htmlFor="add-source-title">
                  Source Title <span className="muted-sm">(optional)</span>
                </label>
                <input
                  id="add-source-title"
                  type="text"
                  className="text-input"
                  value={sourceTitle}
                  onChange={(e) => setSourceTitle(e.target.value)}
                  placeholder="e.g. BBC 中文, WeChat Read"
                />
              </div>

              <div className="form-field">
                <label className="form-label" htmlFor="add-source-type">
                  Source Type
                </label>
                <select
                  id="add-source-type"
                  className="select-input"
                  value={sourceUrl.trim() ? 'text' : sourceType}
                  onChange={(e) => {
                    setSourceType(e.target.value as 'text' | 'manual');
                    setSourceTypeTouched(true);
                  }}
                >
                  <option value="manual">Manual</option>
                  <option value="text">Web / Text</option>
                </select>
              </div>
            </div>

            <div className="form-field">
              <label className="form-label" htmlFor="add-source-url">
                Source URL <span className="muted-sm">(optional, http:// or https://)</span>
              </label>
              <input
                id="add-source-url"
                type="url"
                className="text-input"
                value={sourceUrl}
                onChange={(e) => handleDirectUrlChange(e.target.value)}
                placeholder="https://example.com/article"
              />
            </div>

            <div className="capture-form-actions">
              <button
                type="submit"
                className="btn btn-primary"
                disabled={saving || isStaticFallback || !word.trim()}
              >
                {saving ? 'Saving…' : 'Save to MoCi'}
              </button>
              <button type="button" className="btn btn-outline" onClick={onClose}>
                Done
              </button>
            </div>
          </form>
        ) : (
          <div className="capture-form">
            <div className="form-field">
              <label className="form-label" htmlFor="add-sentence-input">
                Chinese Sentence or App Quote
              </label>
              <textarea
                id="add-sentence-input"
                className="textarea-input zh-input"
                rows={3}
                value={sentenceInput}
                onChange={(e) => setSentenceInput(e.target.value)}
                placeholder="Paste any sentence (WeChat Read / Kindle quote wrappers like 「…」——摘自《书名》 are cleaned automatically)"
                autoFocus={!eink}
              />
            </div>

            <div className="form-row-2">
              <div className="form-field">
                <label className="form-label" htmlFor="add-sentence-title">
                  Source Title <span className="muted-sm">(auto-extracted if in 《书名》)</span>
                </label>
                <input
                  id="add-sentence-title"
                  type="text"
                  className="text-input"
                  value={sentenceTitle}
                  onChange={(e) => setSentenceTitle(e.target.value)}
                  placeholder="Optional title"
                />
              </div>

              <div className="form-field">
                <label className="form-label" htmlFor="add-sentence-url">
                  Source URL <span className="muted-sm">(optional)</span>
                </label>
                <input
                  id="add-sentence-url"
                  type="url"
                  className="text-input"
                  value={sentenceUrl}
                  onChange={(e) => setSentenceUrl(e.target.value)}
                  placeholder="https://..."
                />
              </div>
            </div>

            <div className="capture-form-actions">
              <button
                type="button"
                className="btn btn-primary"
                onClick={handleExtractCandidates}
                disabled={extracting || isStaticFallback || !sentenceInput.trim()}
              >
                {extracting ? 'Extracting…' : 'Extract Words from Sentence'}
              </button>
            </div>

            {extractedDone && (
              <div className="candidate-results">
                {cleanedContext && (
                  <div className="cleaned-context-preview">
                    <div className="detail-label">
                      Cleaned Context Sentence
                      {extractedTitle ? ` · 《${extractedTitle}》` : ''}
                    </div>
                    <blockquote className="context-quote">{cleanedContext}</blockquote>
                  </div>
                )}

                <div className="detail-label">
                  Ranked Unfamiliar Candidates ({candidates.length})
                </div>

                {candidates.length > 0 ? (
                  <div className="candidate-list" role="group" aria-label="Candidate words">
                    {candidates.map((cand) => {
                      const isSelected = selectedWords.includes(cand.word);
                      return (
                        <button
                          key={cand.word}
                          type="button"
                          className={`candidate-item ${isSelected ? 'selected' : ''}`}
                          onClick={() => toggleCandidate(cand.word)}
                          aria-pressed={isSelected}
                        >
                          <div className="candidate-item-top">
                            <span className="candidate-word">{cand.word}</span>
                            {cand.pinyin && (
                              <span className="candidate-pinyin">{cand.pinyin}</span>
                            )}
                            {cand.inDeck && (
                              <span className="badge neutral-badge in-deck-badge">[in deck]</span>
                            )}
                            <span className="candidate-check" aria-hidden="true">
                              {isSelected ? '✓ Selected' : '+ Select'}
                            </span>
                          </div>
                          {cand.gloss && (
                            <div className="candidate-gloss">{cand.gloss}</div>
                          )}
                        </button>
                      );
                    })}
                  </div>
                ) : (
                  <p className="muted-sm">
                    No unfamiliar dictionary compounds found automatically. Type a custom Chinese word below to save it with this sentence.
                  </p>
                )}

                <div className="form-field">
                  <label className="form-label" htmlFor="add-custom-word">
                    Custom Word <span className="muted-sm">(optional fallback)</span>
                  </label>
                  <input
                    id="add-custom-word"
                    type="text"
                    className="text-input zh-input"
                    value={customWord}
                    onChange={(e) => setCustomWord(e.target.value)}
                    placeholder="Type any word from the sentence…"
                  />
                </div>

                <div className="capture-form-actions">
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={handleSaveSelectedCandidates}
                    disabled={saving || isStaticFallback || selectedTotal === 0}
                  >
                    {saving
                      ? 'Saving…'
                      : selectedTotal > 0
                        ? `Save Selected (${selectedTotal})`
                        : 'Save Selected'}
                  </button>
                  <button type="button" className="btn btn-outline" onClick={onClose}>
                    Done
                  </button>
                </div>
              </div>
            )}
          </div>
        )}
      </div>
    </>
  );

  if (eink) {
    return (
      <section className="card eink-detail-panel" aria-label="Add Word">
        {bodyContent}
      </section>
    );
  }

  return (
    <div className="modal-backdrop" onClick={onClose} role="dialog" aria-modal="true" aria-label="Add Word">
      <div className="modal-sheet" onClick={(e) => e.stopPropagation()}>
        {bodyContent}
      </div>
    </div>
  );
};
