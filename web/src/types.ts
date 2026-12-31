export interface PinyinSyllable {
  text: string;
  tone: number; // 1..5
}

export interface WordContext {
  prev: string;
  next: string;
  full: string;
}

export type SourceType = 'kobo' | 'text' | 'video' | 'manual';
export type EnrichmentStatus = 'pending' | 'enriching' | 'ready' | 'failed';
export type ClientSurface = 'ios' | 'desktop' | 'kobo' | 'unknown';

export interface WordEncounter {
  id: number;
  sourceType: SourceType;
  sourceTitle: string;
  sourceAuthor?: string | null;
  sourceUrl?: string | null;
  prev: string;
  matchedText: string;
  next: string;
  full: string;
  contextMeaning?: string | null;
  pinyin?: string | null;
  syllables?: PinyinSyllable[] | null;
  contextEnrichmentStatus?: EnrichmentStatus;
  videoPlatform?: 'youtube' | null;
  videoTimestampSec?: number | null;
  captionSource?: 'manual_cc' | 'auto_cc' | 'manual_fallback' | null;
  capturedAt: number;
}

export interface ScoreBreakdown {
  frequency: number;
  utility: number;
  morphemeLeverage: number;
}

export interface KoreaderMeta {
  createTime: number;
  reviewTime: number | null;
  dueTime: number;
  reviewCount: number;
  streakCount: number;
}

export interface DictEntry {
  headword: string;
  traditional: string | null;
  pinyin: string;
  definitions: string[];
  classifiers: string[];
}

export interface DictionaryInfo {
  source: string;
  exactMatch: boolean;
  entries: DictEntry[];
}

export interface VocabWord {
  id: string;
  seq: number;
  word: string;
  pinyin: string;
  syllables: PinyinSyllable[];
  pos: string;
  dictionary?: DictionaryInfo;
  meaning: string;
  contextMeaning: string;
  usageNote: string;
  fullExpression: string | null;
  hsk: number;
  usefulness: number;
  register: 'spoken' | 'general' | 'written' | 'literary' | 'technical' | 'idiom' | string;
  zipf: number;
  charZipf: number;
  priorityScore: number;
  priorityTier: 1 | 2 | 3 | 4;
  priorityRank: number;
  studyOrder: number;
  scoreBreakdown: ScoreBreakdown;
  clusterId: string;
  contrastWords: string[];
  contrastNote: string;
  morphemes: string[];
  allSharedMorphemes: string[];
  morphemePeers: string[];
  book: string;
  context: WordContext;
  koreader: KoreaderMeta;
  // Phase 2+ extensions (backward compatible with Phase 1 static JSON)
  contexts?: WordEncounter[];
  encounterCount?: number;
  sourceTypes?: SourceType[];
  enrichmentStatus?: EnrichmentStatus;
  enrichmentError?: string | null;
  primaryContextId?: number | null;
  createdAt?: number;
  pinyinOverride?: string | null;
}

export interface ContrastGuide {
  words: string[];
  note: string;
}

export interface SemanticCluster {
  id: string;
  name: string;
  zhName: string;
  summary: string;
  wordCount: number;
  avgPriority: number;
  tier1Count: number;
  words: string[];
  contrastGuides: ContrastGuide[];
}

export interface MorphemeCluster {
  char: string;
  pinyin: string;
  charZipf: number;
  isFunctionChar: boolean;
  wordCount: number;
  avgPriority: number;
  words: string[];
}

export interface TierMeta {
  tier: 1 | 2 | 3 | 4;
  label: string;
  zhLabel: string;
  description: string;
}

export interface BookMeta {
  name: string;
  count: number;
}

export interface SourceMeta {
  sourceType: SourceType;
  name: string;
  count: number;
}

export interface VocabDataset {
  generatedAt: string;
  sourceDb: string;
  datasetVersion?: number;
  stats: {
    totalWords: number;
    enrichedWords: number;
    cedictExactMatches?: number;
    semanticClusterCount: number;
    contentMorphemeCount: number;
    tierCounts: Record<string, number>;
    koreaderReviewed: number;
    pendingWords?: number;
    failedWords?: number;
    pendingEnrichments?: number;
    failedEnrichments?: number;
  };
  tiers: TierMeta[];
  books: BookMeta[];
  sources?: SourceMeta[];
  semanticClusters: SemanticCluster[];
  morphemeClusters: MorphemeCluster[];
  words: VocabWord[];
}

export type Rating = 'again' | 'hard' | 'good' | 'easy';

export interface SrsCardState {
  id: string;
  status: 'new' | 'learning' | 'review' | 'mastered';
  reps: number;
  lapses: number;
  stability: number; // days
  difficulty: number; // 1..10
  intervalDays: number;
  dueAt: number; // epoch ms
  lastReviewedAt: number;
}

export type SrsStore = Record<string, SrsCardState>;

export interface PendingReview {
  clientReviewId: string;
  wordId: string;
  rating: Rating;
  clientReviewedAt: number;
  surface: ClientSurface;
}

export interface LastReviewRecord {
  wordId: string;
  wordText: string;
  rating: Rating;
  clientReviewId: string;
  reviewLogId?: number | null;
  prevState?: SrsCardState;
  reviewedAt: number;
  wasOffline?: boolean;
}

export interface AuthState {
  authenticated: boolean;
  authRequired: boolean;
}

export interface SyncRun {
  id?: number | null;
  source?: string;
  status: 'running' | 'skipped' | 'success' | 'failed' | 'idle';
  wordsAdded: number;
  contextsAdded: number;
  errorMessage?: string | null;
  startedAt?: number | null;
  finishedAt?: number | null;
}

export interface SyncStatus {
  configured: boolean;
  running: boolean;
  activeRunId?: number | null;
  authRevoked: boolean;
  pendingEnrichments: number;
  enrichingCount: number;
  failedEnrichments: number;
  lastRun: SyncRun | null;
  recentRuns?: SyncRun[];
}

export type StudyScope =
  | { type: 'recommended' }
  | { type: 'recent7d' }
  | { type: 'seen2x' }
  | { type: 'tier'; tier: 1 | 2 | 3 | 4 }
  | { type: 'semantic'; clusterId: string }
  | { type: 'morpheme'; char: string }
  | { type: 'book'; book: string }
  | { type: 'sourceType'; sourceType: SourceType };

export interface TextCandidate {
  word: string;
  pinyin: string;
  gloss: string;
  inDeck: boolean;
  zipf?: number;
  hsk?: number;
}

export interface CaptureTextRequest {
  word?: string | null;
  context?: string | null;
  sourceType?: 'text' | 'manual';
  sourceTitle?: string | null;
  sourceAuthor?: string | null;
  sourceUrl?: string | null;
  extractCandidates?: boolean;
  waitForEnrichment?: boolean;
}

export interface CaptureTextWordSummary {
  id: string;
  word?: string;
  pinyin: string;
  syllables?: PinyinSyllable[];
  dictionary?: DictionaryInfo;
  meaning?: string;
  contextMeaning?: string;
  priorityTier?: 1 | 2 | 3 | 4;
  priorityScore?: number;
  enrichmentStatus?: EnrichmentStatus;
  encounterCount?: number;
}

export interface CaptureTextResponse {
  needsWordSelection?: boolean;
  cleanedContext?: string;
  extractedTitle?: string | null;
  candidates?: TextCandidate[];
  created?: boolean;
  duplicateContext?: boolean;
  word?: CaptureTextWordSummary;
  contextId?: number;
  notificationText?: string;
}

export interface ContextPatchRequest {
  sourceTitle?: string;
  sourceAuthor?: string | null;
  sourceUrl?: string | null;
  prev?: string;
  next?: string;
  full?: string;
  fullContext?: string;
  contextMeaning?: string | null;
  pinyinOverride?: string | null;
  videoTimestampSec?: number | null;
}
