import type { SrsStore, StudyScope, VocabDataset, VocabWord } from '../types';
import { isCardDue } from './srs';

const SEVEN_DAYS_MS = 7 * 24 * 60 * 60 * 1000;
const ANTI_INTERFERENCE_WINDOW = 3;

export interface QueueOptions {
  now?: number;
  dailyNewCap?: number; // 0 means unlimited
  newStudiedToday?: number;
  extraNewAllowed?: number;
}

export interface QueueResult {
  dueWords: VocabWord[];
  newWords: VocabWord[];
  cappedNewWords: VocabWord[];
  queue: VocabWord[];
  totalInScope: number;
  masteredInScope: number;
  scopeLabel: string;
  dailyNewCap: number;
  newStudiedToday: number;
  remainingNewBudget: number | null; // null when unlimited
  newCapReached: boolean;
}

const SOURCE_TYPE_LABELS: Record<string, string> = {
  kobo: 'Kobo Books',
  text: 'Web / Text',
  video: 'YouTube',
  manual: 'Manual',
};

export function filterWordsByScope(
  dataset: VocabDataset,
  scope: StudyScope,
  now = Date.now()
): {
  words: VocabWord[];
  label: string;
} {
  if (scope.type === 'recommended') {
    return {
      words: [...dataset.words].sort((a, b) => a.studyOrder - b.studyOrder),
      label: `Priority → Cluster Queue (All ${dataset.words.length})`,
    };
  }
  if (scope.type === 'recent7d') {
    const cutoff = now - SEVEN_DAYS_MS;
    const recent = dataset.words
      .filter((w) => {
        const ts = w.createdAt ?? (w.koreader?.createTime ? w.koreader.createTime * 1000 : 0);
        return ts >= cutoff;
      })
      .sort((a, b) => (b.createdAt ?? 0) - (a.createdAt ?? 0) || a.studyOrder - b.studyOrder);
    return {
      words: recent,
      label: 'Recently Captured (7d)',
    };
  }
  if (scope.type === 'seen2x') {
    return {
      words: dataset.words
        .filter((w) => Math.max(w.encounterCount ?? 1, w.contexts?.length ?? 1) >= 2)
        .sort((a, b) => a.studyOrder - b.studyOrder),
      label: 'Seen 2+× Across Sources',
    };
  }
  if (scope.type === 'tier') {
    const tierMeta = dataset.tiers.find((t) => t.tier === scope.tier);
    return {
      words: dataset.words
        .filter((w) => w.priorityTier === scope.tier)
        .sort((a, b) => a.studyOrder - b.studyOrder),
      label: `Tier ${scope.tier}: ${tierMeta?.label ?? ''}`,
    };
  }
  if (scope.type === 'semantic') {
    const cluster = dataset.semanticClusters.find((c) => c.id === scope.clusterId);
    return {
      words: dataset.words
        .filter((w) => w.clusterId === scope.clusterId)
        .sort((a, b) => b.priorityScore - a.priorityScore),
      label: cluster ? `${cluster.zhName} · ${cluster.name}` : scope.clusterId,
    };
  }
  if (scope.type === 'morpheme') {
    return {
      words: dataset.words
        .filter((w) => w.allSharedMorphemes.includes(scope.char))
        .sort((a, b) => b.priorityScore - a.priorityScore),
      label: `Morpheme Family 「${scope.char}」`,
    };
  }
  if (scope.type === 'sourceType') {
    return {
      words: dataset.words
        .filter((w) => {
          const types =
            w.sourceTypes && w.sourceTypes.length > 0
              ? w.sourceTypes
              : w.contexts && w.contexts.length > 0
                ? w.contexts.map((c) => c.sourceType)
                : ['kobo'];
          return types.includes(scope.sourceType);
        })
        .sort((a, b) => a.studyOrder - b.studyOrder),
      label: SOURCE_TYPE_LABELS[scope.sourceType] ?? scope.sourceType,
    };
  }
  return {
    words: dataset.words
      .filter(
        (w) =>
          w.book === scope.book ||
          (w.contexts ? w.contexts.some((c) => c.sourceTitle === scope.book) : false)
      )
      .sort((a, b) => a.studyOrder - b.studyOrder),
    label: scope.book,
  };
}

/**
 * Builds a symmetric conflict map for directly contrasting near-synonyms
 * (from both per-word contrastWords and semanticClusters[].contrastGuides).
 */
export function buildContrastConflictMap(dataset: VocabDataset): Map<string, Set<string>> {
  const conflicts = new Map<string, Set<string>>();
  const addPair = (a: string, b: string) => {
    if (!a || !b || a === b) return;
    let sa = conflicts.get(a);
    if (!sa) {
      sa = new Set<string>();
      conflicts.set(a, sa);
    }
    sa.add(b);
    let sb = conflicts.get(b);
    if (!sb) {
      sb = new Set<string>();
      conflicts.set(b, sb);
    }
    sb.add(a);
  };

  for (const w of dataset.words) {
    for (const cw of w.contrastWords || []) {
      addPair(w.id, cw);
    }
  }

  for (const cluster of dataset.semanticClusters) {
    for (const guide of cluster.contrastGuides || []) {
      const words = guide.words || [];
      for (let i = 0; i < words.length; i++) {
        for (let j = i + 1; j < words.length; j++) {
          addPair(words[i], words[j]);
        }
      }
    }
  }

  return conflicts;
}

/**
 * Anti-interference spacing for new cards (SPEC §6.2):
 * Avoid introducing two directly contrasting near-synonyms within `windowSize` slots
 * when other unseen words are available.
 */
export function applyAntiInterferenceSpacing(
  newWords: VocabWord[],
  dataset: VocabDataset,
  windowSize = ANTI_INTERFERENCE_WINDOW
): VocabWord[] {
  if (newWords.length <= 2) return newWords;
  const conflicts = buildContrastConflictMap(dataset);
  const remaining = [...newWords];
  const scheduled: VocabWord[] = [];

  while (remaining.length > 0) {
    const recentIds = scheduled.slice(-windowSize).map((w) => w.id);
    let pickIdx = 0;

    if (recentIds.length > 0) {
      const firstNonConflicting = remaining.findIndex((candidate) => {
        const peerSet = conflicts.get(candidate.id);
        if (!peerSet || peerSet.size === 0) return true;
        return !recentIds.some((rid) => peerSet.has(rid));
      });
      if (firstNonConflicting !== -1) {
        pickIdx = firstNonConflicting;
      }
    }

    const [picked] = remaining.splice(pickIdx, 1);
    scheduled.push(picked);
  }

  return scheduled;
}

/**
 * Builds the active study queue for a scope:
 * 1. Due SRS reviews first (ordered by earliest dueAt)
 * 2. Unseen words next (ordered by studyOrder + anti-interference spacing, bounded by dailyNewCap)
 */
export function buildStudyQueue(
  dataset: VocabDataset,
  srs: SrsStore,
  scope: StudyScope,
  options: QueueOptions | number = {}
): QueueResult {
  const opts: QueueOptions = typeof options === 'number' ? { now: options } : options;
  const now = opts.now ?? Date.now();
  const dailyNewCap = opts.dailyNewCap ?? 0;
  const newStudiedToday = opts.newStudiedToday ?? 0;
  const extraNewAllowed = opts.extraNewAllowed ?? 0;

  const { words, label } = filterWordsByScope(dataset, scope, now);

  const dueWords: VocabWord[] = [];
  const rawNewWords: VocabWord[] = [];
  let masteredInScope = 0;

  for (const w of words) {
    const st = srs[w.id];
    if (!st) {
      rawNewWords.push(w);
    } else {
      if (st.status === 'mastered') masteredInScope += 1;
      if (isCardDue(st, now)) {
        dueWords.push(w);
      }
    }
  }

  dueWords.sort((a, b) => (srs[a.id]?.dueAt ?? 0) - (srs[b.id]?.dueAt ?? 0));

  const newWords = applyAntiInterferenceSpacing(rawNewWords, dataset);

  let remainingNewBudget: number | null = null;
  let cappedNewWords = newWords;
  let newCapReached = false;

  if (dailyNewCap > 0) {
    remainingNewBudget = Math.max(0, dailyNewCap + extraNewAllowed - newStudiedToday);
    cappedNewWords = newWords.slice(0, remainingNewBudget);
    newCapReached = remainingNewBudget === 0 && newWords.length > 0;
  }

  return {
    dueWords,
    newWords,
    cappedNewWords,
    queue: [...dueWords, ...cappedNewWords],
    totalInScope: words.length,
    masteredInScope,
    scopeLabel: label,
    dailyNewCap,
    newStudiedToday,
    remainingNewBudget,
    newCapReached,
  };
}
