import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { AuthState, TextCandidate } from '../types';
import { ApiError, captureText, fetchAuthMe } from '../lib/api';
import { countCjkChars, sanitizeHttpUrl } from '../lib/sourceUtils';
import { LoginView } from './LoginView';

interface CapturePopupViewProps {
  eink: boolean;
  theme: 'light' | 'dark';
  onToggleEink: () => void;
  onToggleTheme: () => void;
}

interface InitialParams {
  word: string;
  context: string;
  title: string;
  url: string;
  hadInvalidUrl: boolean;
}

function readCaptureQueryParams(): InitialParams {
  const params = new URLSearchParams(window.location.search);
  const rawWord = (params.get('word') || '').trim();
  const rawContext = (params.get('context') || '').trim();
  const rawTitle = (params.get('title') || '').trim();
  const rawUrl = (params.get('url') || '').trim();
  const safeUrl = sanitizeHttpUrl(rawUrl) ?? '';
  const hadInvalidUrl = Boolean(rawUrl && !safeUrl);

  // If bookmarklet selected a full sentence (>6 CJK chars) with empty context, populate context too
  const effectiveContext = rawContext || (countCjkChars(rawWord) > 6 ? rawWord : '');

  return {
    word: rawWord,
    context: effectiveContext,
    title: rawTitle,
    url: safeUrl,
    hadInvalidUrl,
  };
}

export const CapturePopupView: React.FC<CapturePopupViewProps> = ({
  eink,
  theme,
  onToggleEink,
  onToggleTheme,
}) => {
  const initial = useMemo(() => readCaptureQueryParams(), []);

  const [authState, setAuthState] = useState<AuthState>({
    authenticated: true,
    authRequired: false,
  });
  const [authChecked, setAuthChecked] = useState(false);

  const [word, setWord] = useState(initial.word);
  const [context, setContext] = useState(initial.context);
  const [sourceTitle, setSourceTitle] = useState(initial.title);
  const [sourceUrl, setSourceUrl] = useState(initial.url);

  const [extracting, setExtracting] = useState(false);
  const [cleanedContext, setCleanedContext] = useState<string | null>(null);
  const [candidates, setCandidates] = useState<TextCandidate[]>([]);
  const [selectedWords, setSelectedWords] = useState<string[]>([]);
  const [extractedDone, setExtractedDone] = useState(false);

  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(
    initial.hadInvalidUrl
      ? 'Ignored non-http(s) URL from query parameter.'
      : null
  );
  const [savedNotice, setSavedNotice] = useState<string | null>(null);

  const closeTimerRef = useRef<number | null>(null);

  // Check authentication status on mount (NEVER mutates on GET!)
  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const auth = await fetchAuthMe();
        if (active) {
          setAuthState(auth);
          setAuthChecked(true);
        }
      } catch (err) {
        if (!active) return;
        if (err instanceof ApiError && err.status === 401) {
          setAuthState({ authenticated: false, authRequired: true });
        }
        setAuthChecked(true);
      }
    })();
    return () => {
      active = false;
      if (closeTimerRef.current !== null) {
        window.clearTimeout(closeTimerRef.current);
      }
    };
  }, []);

  const shouldOfferExtraction = useMemo(() => {
    const hasSentence = Boolean(context.trim() || word.trim());
    if (!hasSentence) return false;
    return !word.trim() || countCjkChars(word) > 6;
  }, [word, context]);

  const scheduleAutoClose = useCallback(() => {
    if (closeTimerRef.current !== null) {
      window.clearTimeout(closeTimerRef.current);
    }
    closeTimerRef.current = window.setTimeout(() => {
      try {
        window.close();
      } catch {
        // Fallback Close button remains visible if browser blocks window.close()
      }
    }, 900);
  }, []);

  const handleExtract = useCallback(async () => {
    if (extracting) return;
    const rawSentence = (context.trim() || word.trim());
    if (!rawSentence || countCjkChars(rawSentence) === 0) {
      setError('Enter a Chinese sentence to extract candidate words.');
      return;
    }

    const trimmedUrl = sourceUrl.trim();
    const safeUrl = trimmedUrl ? sanitizeHttpUrl(trimmedUrl) : null;
    if (trimmedUrl && !safeUrl) {
      setError('Source URL must start with http:// or https://');
      return;
    }

    setError(null);
    setExtracting(true);
    try {
      const res = await captureText({
        context: rawSentence,
        sourceType: 'text',
        sourceTitle: sourceTitle.trim() || null,
        sourceUrl: safeUrl,
        extractCandidates: true,
      });
      const cleaned = res.cleanedContext ?? rawSentence;
      setCleanedContext(cleaned);
      setContext(cleaned);
      if (res.extractedTitle && !sourceTitle.trim()) {
        setSourceTitle(res.extractedTitle);
      }
      setCandidates(res.candidates ?? []);
      setSelectedWords([]);
      setExtractedDone(true);
      if (countCjkChars(word) > 6) {
        setWord('');
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setAuthState({ authenticated: false, authRequired: true });
      } else {
        setError(err instanceof Error ? err.message : 'Failed to extract candidate words.');
      }
    } finally {
      setExtracting(false);
    }
  }, [extracting, context, word, sourceTitle, sourceUrl]);

  const handleSave = useCallback(async () => {
    if (saving) return;
    setError(null);

    const trimmedUrl = sourceUrl.trim();
    const safeUrl = trimmedUrl ? sanitizeHttpUrl(trimmedUrl) : null;
    if (trimmedUrl && !safeUrl) {
      setError('Source URL must start with http:// or https://');
      return;
    }

    const wordsToSave = [...selectedWords];
    const trimmedWord = word.trim();
    if (trimmedWord && !wordsToSave.includes(trimmedWord)) {
      wordsToSave.push(trimmedWord);
    }

    if (wordsToSave.length === 0 || wordsToSave.every((w) => countCjkChars(w) === 0)) {
      setError('Please enter or select a Chinese word to save.');
      return;
    }

    const validWords = wordsToSave.filter((w) => countCjkChars(w) > 0);
    const effectiveContext = (cleanedContext ?? context).trim() || null;

    setSaving(true);
    try {
      const messages: string[] = [];
      for (const w of validWords) {
        const res = await captureText({
          word: w,
          context: effectiveContext,
          sourceType: safeUrl || effectiveContext ? 'text' : 'manual',
          sourceTitle: sourceTitle.trim() || null,
          sourceUrl: safeUrl,
        });
        messages.push(
          res.notificationText || `Saved ${res.word?.id ?? w}`
        );
      }

      const finalMsg =
        messages.length === 1
          ? messages[0]
          : `Saved ${messages.length} words: ${validWords.join('、')}`;
      setSavedNotice(finalMsg);
      scheduleAutoClose();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setAuthState({ authenticated: false, authRequired: true });
      } else {
        setError(err instanceof Error ? err.message : 'Failed to save word.');
      }
    } finally {
      setSaving(false);
    }
  }, [saving, sourceUrl, selectedWords, word, cleanedContext, context, sourceTitle, scheduleAutoClose]);

  const handleFormSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    void handleSave();
  };

  // Pressing Enter (when not inside textarea, or Cmd/Ctrl+Enter inside textarea) submits cleanly
  useEffect(() => {
    if (!authChecked || (authState.authRequired && !authState.authenticated) || savedNotice) {
      return;
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Enter') return;
      const target = e.target as HTMLElement | null;
      const tag = target?.tagName;
      if (tag === 'TEXTAREA') {
        if (e.metaKey || e.ctrlKey) {
          e.preventDefault();
          void handleSave();
        }
        return;
      }
      if (tag === 'BUTTON' || tag === 'A') return;
      if (tag === 'INPUT') {
        // Handled natively by form onSubmit
        return;
      }
      e.preventDefault();
      void handleSave();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [authChecked, authState, savedNotice, handleSave]);

  const toggleCandidate = (w: string) => {
    setSelectedWords((prev) =>
      prev.includes(w) ? prev.filter((x) => x !== w) : [...prev, w]
    );
  };

  if (authChecked && authState.authRequired && !authState.authenticated) {
    return (
      <LoginView
        eink={eink}
        theme={theme}
        onToggleEink={onToggleEink}
        onToggleTheme={onToggleTheme}
        onAuthenticated={() => setAuthState({ authenticated: true, authRequired: true })}
      />
    );
  }

  return (
    <div className="capture-popup-shell">
      <div className="card capture-popup-card">
        <div className="capture-popup-header">
          <div className="brand">
            <span className="brand-seal" aria-hidden="true">墨</span>
            <div>
              <div className="brand-title">Save to MoCi</div>
              <div className="brand-sub">Quick Text Capture</div>
            </div>
          </div>
          <a href="/" className="btn btn-ghost btn-xs">
            Open App
          </a>
        </div>

        {!authChecked ? (
          <div className="muted-sm">Checking session…</div>
        ) : savedNotice ? (
          <div className="capture-saved-state" role="status" aria-live="polite">
            <div className="alert-banner alert-success">{savedNotice}</div>
            <p className="muted-sm">Closing popup automatically…</p>
            <div className="capture-form-actions">
              <button
                type="button"
                className="btn btn-primary btn-sm"
                onClick={() => window.close()}
              >
                Close Window
              </button>
              <button
                type="button"
                className="btn btn-outline btn-sm"
                onClick={() => {
                  if (closeTimerRef.current !== null) {
                    window.clearTimeout(closeTimerRef.current);
                  }
                  setSavedNotice(null);
                  setWord('');
                  setSelectedWords([]);
                }}
              >
                Add Another
              </button>
            </div>
          </div>
        ) : (
          <form className="capture-form" onSubmit={handleFormSubmit}>
            {error && (
              <div className="alert-banner alert-danger" role="alert">
                {error}
              </div>
            )}

            {shouldOfferExtraction && (
              <div className="capture-extract-callout">
                <div className="muted-sm">
                  {word.trim()
                    ? 'Long selection detected — extract unfamiliar words from this sentence?'
                    : 'No single word selected — extract words from the context sentence?'}
                </div>
                <button
                  type="button"
                  className="btn btn-outline btn-sm"
                  onClick={() => void handleExtract()}
                  disabled={extracting}
                >
                  {extracting ? 'Extracting…' : 'Extract Words from Sentence'}
                </button>
              </div>
            )}

            {extractedDone && (
              <div className="candidate-results">
                <div className="detail-label">
                  Pick Words to Save ({candidates.length})
                </div>
                {candidates.length > 0 ? (
                  <div className="candidate-list">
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
                              {isSelected ? '✓' : '+'}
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
                    No automatic candidates found — type the Chinese word below.
                  </p>
                )}
              </div>
            )}

            <div className="form-field">
              <label className="form-label" htmlFor="popup-word">
                Chinese Word
              </label>
              <input
                id="popup-word"
                type="text"
                className="text-input zh-input"
                value={word}
                onChange={(e) => setWord(e.target.value)}
                placeholder="e.g. 内耗, 犀利"
                autoFocus={!eink}
              />
            </div>

            <div className="form-field">
              <label className="form-label" htmlFor="popup-context">
                Context Sentence <span className="muted-sm">(⌘/Ctrl+Enter to save)</span>
              </label>
              <textarea
                id="popup-context"
                className="textarea-input zh-input"
                rows={3}
                value={context}
                onChange={(e) => {
                  setContext(e.target.value);
                  setCleanedContext(null);
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
                    e.preventDefault();
                    void handleSave();
                  }
                }}
                placeholder="Surrounding sentence…"
              />
            </div>

            <div className="form-field">
              <label className="form-label" htmlFor="popup-title">
                Source Title
              </label>
              <input
                id="popup-title"
                type="text"
                className="text-input"
                value={sourceTitle}
                onChange={(e) => setSourceTitle(e.target.value)}
                placeholder="Page or book title"
              />
            </div>

            <div className="form-field">
              <label className="form-label" htmlFor="popup-url">
                Source URL
              </label>
              <input
                id="popup-url"
                type="url"
                className="text-input"
                value={sourceUrl}
                onChange={(e) => setSourceUrl(e.target.value)}
                placeholder="https://..."
              />
            </div>

            <div className="capture-form-actions">
              <button
                type="submit"
                className="btn btn-primary capture-save-btn"
                disabled={saving || (!word.trim() && selectedWords.length === 0)}
              >
                {saving
                  ? 'Saving…'
                  : selectedWords.length > 0 && !word.trim()
                    ? `Save Selected (${selectedWords.length}) to MoCi`
                    : 'Save to MoCi'}
              </button>
              <button
                type="button"
                className="btn btn-outline btn-sm"
                onClick={() => window.close()}
              >
                Close
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
};
