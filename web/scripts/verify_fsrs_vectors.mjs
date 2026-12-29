#!/usr/bin/env node
/**
 * Verifies byte-for-byte FSRS parity between web/src/lib/srs.ts and tests/fsrs_golden_vectors.json.
 * Compiles web/src/lib/srs.ts on the fly with the local TypeScript compiler so it tests the real TS code.
 */
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const webDir = path.resolve(__dirname, '..');
const repoRoot = path.resolve(webDir, '..');
const srsTsPath = path.join(webDir, 'src', 'lib', 'srs.ts');
const vectorsPath = path.join(repoRoot, 'tests', 'fsrs_golden_vectors.json');

if (!fs.existsSync(vectorsPath)) {
  console.error(`ERROR: Golden vectors file not found at ${vectorsPath}`);
  process.exit(1);
}

const srsSource = fs.readFileSync(srsTsPath, 'utf8');
const transpiled = ts.transpileModule(srsSource, {
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    target: ts.ScriptTarget.ES2020,
  },
});

const moduleExports = {};
const sandbox = {
  exports: moduleExports,
  module: { exports: moduleExports },
  Date,
  Math,
  Number,
  Object,
  JSON,
};
vm.runInNewContext(transpiled.outputText, sandbox, { filename: 'srs.ts' });
const { computeNextReview } = sandbox.module.exports;

if (typeof computeNextReview !== 'function') {
  console.error('ERROR: Failed to load computeNextReview from web/src/lib/srs.ts');
  process.exit(1);
}

const raw = JSON.parse(fs.readFileSync(vectorsPath, 'utf8'));
const vectors = Array.isArray(raw) ? raw : raw.vectors ?? raw.cases ?? [];

if (!Array.isArray(vectors) || vectors.length === 0) {
  console.error('ERROR: No test vectors found in tests/fsrs_golden_vectors.json');
  process.exit(1);
}

function normalizeState(s) {
  if (!s) return undefined;
  return {
    id: s.id ?? s.wordId ?? s.word_id ?? 'test',
    status: s.status,
    reps: s.reps,
    lapses: s.lapses,
    stability: s.stability,
    difficulty: s.difficulty,
    intervalDays: s.intervalDays ?? s.interval_days,
    dueAt: s.dueAt ?? s.due_at,
    lastReviewedAt: s.lastReviewedAt ?? s.last_reviewed_at,
  };
}

let passed = 0;
let failed = 0;

for (let i = 0; i < vectors.length; i++) {
  const vec = vectors[i];
  const label = vec.name ?? vec.description ?? `vector[${i}]`;

  // Support either single-step vectors or multi-step sequence vectors
  if (Array.isArray(vec.steps)) {
    let cur = normalizeState(vec.initial ?? vec.prev);
    const wordId = vec.wordId ?? vec.word_id ?? 'test-word';
    for (let sIdx = 0; sIdx < vec.steps.length; sIdx++) {
      const step = vec.steps[sIdx];
      const now = step.now ?? step.reviewedAt ?? step.reviewed_at;
      const actual = computeNextReview(wordId, cur, step.rating, now);
      const expected = normalizeState(step.expected);
      const fields = ['id', 'status', 'reps', 'lapses', 'stability', 'difficulty', 'intervalDays', 'dueAt', 'lastReviewedAt'];
      let stepOk = true;
      for (const f of fields) {
        if (expected[f] !== undefined && actual[f] !== expected[f]) {
          console.error(`FAIL ${label} step[${sIdx}] field "${f}": expected=${expected[f]}, actual=${actual[f]}`);
          stepOk = false;
        }
      }
      if (stepOk) {
        passed += 1;
      } else {
        failed += 1;
      }
      cur = actual;
    }
  } else {
    const input = vec.input ?? vec;
    const wordId = input.wordId ?? input.word_id ?? vec.expected?.id ?? 'test-word';
    const prev = normalizeState(input.prev ?? input.prevState ?? input.prev_state);
    const rating = input.rating;
    const now = input.now ?? input.reviewedAt ?? input.reviewed_at;
    const actual = computeNextReview(wordId, prev, rating, now);
    const expected = normalizeState(vec.expected ?? vec.output);

    const fields = ['id', 'status', 'reps', 'lapses', 'stability', 'difficulty', 'intervalDays', 'dueAt', 'lastReviewedAt'];
    let ok = true;
    for (const f of fields) {
      if (expected[f] !== undefined && actual[f] !== expected[f]) {
        console.error(`FAIL ${label} field "${f}": expected=${expected[f]}, actual=${actual[f]}`);
        ok = false;
      }
    }
    if (ok) {
      passed += 1;
    } else {
      failed += 1;
    }
  }
}

console.log(`FSRS golden vector check: ${passed} passed, ${failed} failed (${vectorsPath})`);
if (failed > 0) {
  process.exit(1);
}
