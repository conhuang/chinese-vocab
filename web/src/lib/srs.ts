import type { Rating, SrsCardState, SrsStore } from '../types';

const STORAGE_KEY = 'moci_srs_v1';
const DAILY_NEW_CAP_KEY = 'moci_daily_new_cap_v1';
export const DEFAULT_DAILY_NEW_CAP = 15;

const DAY_MS = 24 * 60 * 60 * 1000;
const MINUTE_MS = 60 * 1000;

/**
 * Clean FSRS-inspired spaced repetition scheduler.
 * Tracks stability (days until ~90% recall), difficulty (1..10), reps, and lapses.
 * Must stay byte-for-byte aligned with Python backend/services/fsrs.py & tests/fsrs_golden_vectors.json.
 */
export function loadSrsStore(): SrsStore {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch {
    return {};
  }
}

export function saveSrsStore(store: SrsStore): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(store));
  } catch {
    // Ignore quota errors in restricted browsers
  }
}

export function loadDailyNewCap(): number {
  try {
    const raw = localStorage.getItem(DAILY_NEW_CAP_KEY);
    if (raw === null) return DEFAULT_DAILY_NEW_CAP;
    const parsed = Number(raw);
    if (Number.isFinite(parsed) && parsed >= 0) return Math.floor(parsed);
  } catch {
    // ignore
  }
  return DEFAULT_DAILY_NEW_CAP;
}

export function saveDailyNewCap(cap: number): void {
  try {
    localStorage.setItem(DAILY_NEW_CAP_KEY, String(Math.max(0, Math.floor(cap))));
  } catch {
    // ignore
  }
}

export function getCardStatus(state: SrsCardState | undefined): 'new' | 'learning' | 'review' | 'mastered' {
  if (!state) return 'new';
  return state.status;
}

export function isCardDue(state: SrsCardState | undefined, now = Date.now()): boolean {
  if (!state) return false;
  return state.dueAt <= now;
}

export function countReviewedToday(srs: SrsStore, now = Date.now()): number {
  const startOfToday = new Date(now);
  startOfToday.setHours(0, 0, 0, 0);
  const cutoff = startOfToday.getTime();
  return Object.values(srs).filter((st) => st.lastReviewedAt >= cutoff).length;
}

export function computeNextReview(
  wordId: string,
  prev: SrsCardState | undefined,
  rating: Rating,
  now = Date.now()
): SrsCardState {
  const isNew = !prev || prev.reps === 0;
  let difficulty = prev?.difficulty ?? 5.0;
  let stability = prev?.stability ?? 0;
  let reps = prev?.reps ?? 0;
  let lapses = prev?.lapses ?? 0;

  let nextIntervalMs = 0;
  let nextStatus: SrsCardState['status'] = 'learning';

  if (isNew) {
    if (rating === 'again') {
      difficulty = 7.0;
      stability = 0.25;
      lapses += 1;
      nextIntervalMs = 10 * MINUTE_MS;
      nextStatus = 'learning';
    } else if (rating === 'hard') {
      difficulty = 6.0;
      stability = 0.5;
      reps = 1;
      nextIntervalMs = 12 * 60 * MINUTE_MS;
      nextStatus = 'learning';
    } else if (rating === 'good') {
      difficulty = 5.0;
      stability = 1.5;
      reps = 1;
      nextIntervalMs = 1.5 * DAY_MS;
      nextStatus = 'review';
    } else {
      // easy
      difficulty = 3.5;
      stability = 4.0;
      reps = 1;
      nextIntervalMs = 4 * DAY_MS;
      nextStatus = 'review';
    }
  } else {
    const curStab = Math.max(0.5, stability);
    if (rating === 'again') {
      difficulty = Math.min(10, difficulty + 1.1);
      stability = Math.max(0.3, curStab * 0.3);
      lapses += 1;
      nextIntervalMs = 10 * MINUTE_MS;
      nextStatus = 'learning';
    } else if (rating === 'hard') {
      difficulty = Math.min(10, difficulty + 0.35);
      const factor = Math.max(1.15, 1.45 - difficulty * 0.03);
      stability = Math.max(0.75, curStab * factor);
      reps += 1;
      nextIntervalMs = stability * DAY_MS;
      nextStatus = stability >= 21 ? 'mastered' : 'review';
    } else if (rating === 'good') {
      difficulty = Math.max(1, difficulty - 0.15);
      const factor = Math.max(1.6, 2.55 - difficulty * 0.11);
      stability = Math.max(1.5, curStab * factor);
      reps += 1;
      nextIntervalMs = stability * DAY_MS;
      nextStatus = stability >= 21 ? 'mastered' : 'review';
    } else {
      // easy
      difficulty = Math.max(1, difficulty - 0.5);
      const factor = Math.max(2.2, 3.4 - difficulty * 0.12);
      stability = Math.max(4.0, curStab * factor);
      reps += 1;
      nextIntervalMs = stability * DAY_MS;
      nextStatus = stability >= 21 ? 'mastered' : 'review';
    }
  }

  return {
    id: wordId,
    status: nextStatus,
    reps,
    lapses,
    stability: Number(stability.toFixed(2)),
    difficulty: Number(difficulty.toFixed(2)),
    intervalDays: Number((nextIntervalMs / DAY_MS).toFixed(3)),
    dueAt: Math.round(now + nextIntervalMs),
    lastReviewedAt: now,
  };
}

export function formatInterval(days: number): string {
  const mins = Math.round(days * 24 * 60);
  if (mins < 60) return `${Math.max(1, mins)}m`;
  const hours = Math.round(days * 24);
  if (hours < 24) return `${hours}h`;
  if (days < 30) return `${Math.round(days)}d`;
  const months = days / 30;
  if (months < 12) return `${months.toFixed(1).replace(/\.0$/, '')}mo`;
  return `${(days / 365).toFixed(1).replace(/\.0$/, '')}y`;
}

export function previewIntervals(wordId: string, prev: SrsCardState | undefined): Record<Rating, string> {
  const now = Date.now();
  return {
    again: formatInterval(computeNextReview(wordId, prev, 'again', now).intervalDays),
    hard: formatInterval(computeNextReview(wordId, prev, 'hard', now).intervalDays),
    good: formatInterval(computeNextReview(wordId, prev, 'good', now).intervalDays),
    easy: formatInterval(computeNextReview(wordId, prev, 'easy', now).intervalDays),
  };
}
