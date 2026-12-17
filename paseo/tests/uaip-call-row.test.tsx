import { describe, expect, it, vi } from 'vitest';

// The components are not rendered here; the host modules are replaced so the files can be imported.
// `useRpc` counts its calls, so a test can tell that a plan sent nothing.
const sentRequests = vi.hoisted(() => ({ count: 0 }));
vi.mock('react-native', () => ({ Image: 'Image', Pressable: 'Pressable', Text: 'Text', View: 'View' }));
vi.mock('@getpaseo/plugin/client/ui', () => ({ Modal: Object.assign(() => null, { Content: () => null }), ScrollView: 'ScrollView' }));
vi.mock('@getpaseo/plugin/client', () => ({
  useRpc: () => () => {
    sentRequests.count += 1;
    return Promise.resolve({ status: 'busy' });
  },
}));
vi.mock('@tanstack/react-query', () => ({ useQuery: () => ({}) }));

import type { PluginTheme } from '@getpaseo/plugin';

import { createRetryRegistry } from '../client/artifact-thumbnail';
import { BusyError, SlotAbortedError } from '../client/image-query';
import type { ArtifactClassifyOutput } from '../client/image-query';
import {
  CLASSIFY_CHUNK_SIZE,
  type ChunkState,
  type ClassifyQueryState,
  MAX_CLASSIFIED_CANDIDATES,
  MAX_THUMBNAILS,
  formatOverflowLabel,
  isChunkRetryable,
  planThumbnailStrip,
  resolveChunkState,
  resolveStripMode,
  splitCandidates,
  toneColor,
} from '../client/uaip-call-row';
import type { UaipImageEntry } from '../client/uaip-timeline-item';

/** A distinct 32-digit hexadecimal artifact id. */
function artifactId(n: number): string {
  return n.toString(16).toUpperCase().padStart(32, '0');
}

function images(count: number, start = 1): UaipImageEntry[] {
  return Array.from({ length: count }, (_unused, index) => ({
    artifactId: artifactId(start + index),
    kind: 'image' as const,
    fileName: `Capture-${start + index}.png`,
  }));
}

function candidates(count: number, start = 1): UaipImageEntry[] {
  return Array.from({ length: count }, (_unused, index) => ({
    artifactId: artifactId(start + index),
    kind: 'candidate' as const,
    fileName: null,
  }));
}

function classified(ids: readonly string[]): ChunkState {
  return { kind: 'classified', imageIds: [...ids] };
}

const PENDING: ChunkState = { kind: 'pending' };

function failed(key: Extract<ChunkState, { kind: 'failure' }>['key'], canRetry: boolean): ChunkState {
  return { kind: 'failure', key, canRetry };
}

function queryState(overrides: Partial<ClassifyQueryState>): ClassifyQueryState {
  return { data: undefined, isError: false, isFetching: false, ...overrides };
}

function ids(entries: readonly UaipImageEntry[]): string[] {
  return entries.map((entry) => entry.artifactId);
}

describe('resolveStripMode (no RPC without a session)', () => {
  it('has no strip when the row has no images', () => {
    expect(resolveStripMode({ images: [], sessionId: null, sessionIdIssue: 'absent' })).toEqual({ kind: 'none' });
    expect(resolveStripMode({ images: [], sessionId: 'MCP-1', sessionIdIssue: null })).toEqual({ kind: 'none' });
  });

  it('shows no-session without fetching when the response named no session', () => {
    const mode = resolveStripMode({ images: images(2), sessionId: null, sessionIdIssue: 'absent' });
    expect(mode).toEqual({ kind: 'session-missing', key: 'no-session' });
  });

  it('shows unsupported-session without fetching when UAIP stores the session under another name', () => {
    const mode = resolveStripMode({ images: candidates(3), sessionId: null, sessionIdIssue: 'unsupported' });
    expect(mode).toEqual({ kind: 'session-missing', key: 'unsupported-session' });
  });

  it('falls back to no-session when the session id is null without a reason', () => {
    expect(resolveStripMode({ images: images(1), sessionId: null, sessionIdIssue: null }))
      .toEqual({ kind: 'session-missing', key: 'no-session' });
  });

  it('fetches only when the session id is known', () => {
    expect(resolveStripMode({ images: images(1), sessionId: 'MCP-abc', sessionIdIssue: null }))
      .toEqual({ kind: 'fetch', sessionId: 'MCP-abc' });
  });

  it('sends no request while deciding the mode', () => {
    sentRequests.count = 0;
    resolveStripMode({ images: images(4), sessionId: null, sessionIdIssue: 'absent' });
    resolveStripMode({ images: candidates(70), sessionId: null, sessionIdIssue: 'unsupported' });
    expect(sentRequests.count).toBe(0);
  });
});

describe('splitCandidates', () => {
  it('uses chunks of 64 and classifies at most 256 candidates', () => {
    expect(CLASSIFY_CHUNK_SIZE).toBe(64);
    expect(MAX_CLASSIFIED_CANDIDATES).toBe(256);
  });

  it('has no chunk for a row of confirmed images', () => {
    expect(splitCandidates(images(10))).toEqual({ chunks: [], overflowCount: 0 });
  });

  it('keeps one chunk for up to 64 candidates', () => {
    const split = splitCandidates(candidates(64));
    expect(split.chunks).toHaveLength(1);
    expect(split.chunks[0]).toHaveLength(64);
    expect(split.overflowCount).toBe(0);
  });

  it('starts a second chunk at the 65th candidate', () => {
    const split = splitCandidates(candidates(65));
    expect(split.chunks.map((chunk) => chunk.length)).toEqual([64, 1]);
  });

  it('splits 256 candidates into four full chunks without overflow', () => {
    const split = splitCandidates(candidates(256));
    expect(split.chunks.map((chunk) => chunk.length)).toEqual([64, 64, 64, 64]);
    expect(split.overflowCount).toBe(0);
  });

  it('counts the 257th candidate and later as overflow', () => {
    const split = splitCandidates(candidates(300));
    expect(split.chunks.map((chunk) => chunk.length)).toEqual([64, 64, 64, 64]);
    expect(split.overflowCount).toBe(44);
  });

  it('keeps the candidate order across chunks', () => {
    const entries = candidates(130);
    const split = splitCandidates(entries);
    expect(split.chunks.flat()).toEqual(ids(entries));
  });
});

describe('resolveChunkState', () => {
  const chunkIds = [artifactId(1), artifactId(2), artifactId(3), artifactId(4)];

  it('lists image ids in the order the chunk sent them, not the order of the answer', () => {
    const data: ArtifactClassifyOutput = {
      status: 'ok',
      entries: [
        { artifactId: artifactId(4), kind: 'image' },
        { artifactId: artifactId(3), kind: 'other' },
        { artifactId: artifactId(1), kind: 'image' },
        { artifactId: artifactId(2), kind: 'missing' },
      ],
    };
    expect(resolveChunkState(queryState({ data }), chunkIds)).toEqual(classified([artifactId(1), artifactId(4)]));
  });

  it('drops other, missing and ambiguous ids', () => {
    const data: ArtifactClassifyOutput = {
      status: 'ok',
      entries: [
        { artifactId: artifactId(1), kind: 'other' },
        { artifactId: artifactId(2), kind: 'missing' },
        { artifactId: artifactId(3), kind: 'ambiguous' },
        { artifactId: artifactId(4), kind: 'image' },
      ],
    };
    expect(resolveChunkState(queryState({ data }), chunkIds)).toEqual(classified([artifactId(4)]));
  });

  it('matches ids by the string the chunk sent', () => {
    const lower = artifactId(10).toLowerCase();
    const data: ArtifactClassifyOutput = { status: 'ok', entries: [{ artifactId: lower, kind: 'image' }] };
    expect(resolveChunkState(queryState({ data }), [lower])).toEqual(classified([lower]));
  });

  it('is pending before the first answer and while a request is in flight', () => {
    expect(resolveChunkState(queryState({}), chunkIds)).toEqual(PENDING);
    expect(resolveChunkState(queryState({ data: { status: 'unreadable' }, isFetching: true }), chunkIds)).toEqual(PENDING);
    expect(resolveChunkState(queryState({ isError: true, error: new Error('x'), isFetching: true }), chunkIds))
      .toEqual(PENDING);
  });

  it('offers a retry only for transient failure statuses', () => {
    expect(resolveChunkState(queryState({ data: { status: 'agent-unavailable' } }), chunkIds))
      .toEqual(failed('agent-unavailable', true));
    expect(resolveChunkState(queryState({ data: { status: 'timed-out' } }), chunkIds)).toEqual(failed('timed-out', true));
    expect(resolveChunkState(queryState({ data: { status: 'project-not-found' } }), chunkIds))
      .toEqual(failed('project-not-found', false));
    expect(resolveChunkState(queryState({ data: { status: 'not-found' } }), chunkIds)).toEqual(failed('not-found', false));
  });

  it('shows busy with a retry when every automatic resend answered busy', () => {
    expect(resolveChunkState(queryState({ isError: true, error: new BusyError() }), chunkIds)).toEqual(failed('busy', true));
  });

  it('shows rpc-failed with a retry for any other thrown error', () => {
    expect(resolveChunkState(queryState({ isError: true, error: new SlotAbortedError() }), chunkIds))
      .toEqual(failed('rpc-failed', true));
    expect(resolveChunkState(queryState({ isError: true, error: new Error('timeout') }), chunkIds))
      .toEqual(failed('rpc-failed', true));
  });
});

describe('formatOverflowLabel', () => {
  it('shows +N when every candidate is classified', () => {
    expect(formatOverflowLabel(3, false)).toBe('+3');
  });

  it('shows nothing when nothing is hidden and nothing is unclassified', () => {
    expect(formatOverflowLabel(0, false)).toBeNull();
  });

  it('shows +N… when some candidates are not classified', () => {
    expect(formatOverflowLabel(5, true)).toBe('+5…');
  });

  it('shows … alone when N is zero but some candidates are not classified', () => {
    expect(formatOverflowLabel(0, true)).toBe('…');
  });
});

describe('planThumbnailStrip: confirmed images', () => {
  it('shows every image up to four without a label', () => {
    const plan = planThumbnailStrip(images(4), []);
    expect(MAX_THUMBNAILS).toBe(4);
    expect(ids(plan.shown)).toEqual(ids(images(4)));
    expect(plan.hiddenCount).toBe(0);
    expect(plan.overflowLabel).toBeNull();
    expect(plan.failure).toBeNull();
    expect(plan.hasSmallRetry).toBe(false);
    expect(plan.isWaiting).toBe(false);
  });

  it('counts the fifth image and later as +N', () => {
    const plan = planThumbnailStrip(images(7), []);
    expect(ids(plan.shown)).toEqual(ids(images(4)));
    expect(plan.hiddenCount).toBe(3);
    expect(plan.overflowLabel).toBe('+3');
  });

  it('keeps the file name for the enlarged view title', () => {
    expect(planThumbnailStrip(images(1), []).shown[0].fileName).toBe('Capture-1.png');
  });
});

describe('planThumbnailStrip: scenario candidates', () => {
  it('waits while every chunk is in flight', () => {
    const plan = planThumbnailStrip(candidates(70), [PENDING, PENDING]);
    expect(plan.isWaiting).toBe(true);
    expect(plan.shown).toEqual([]);
    expect(plan.overflowLabel).toBe('…');
  });

  it('treats a missing chunk state as pending', () => {
    expect(planThumbnailStrip(candidates(3), []).isWaiting).toBe(true);
  });

  it('draws only ids classified as images, in candidate order', () => {
    const entries = candidates(6);
    const plan = planThumbnailStrip(entries, [classified([artifactId(2), artifactId(5)])]);
    expect(ids(plan.shown)).toEqual([artifactId(2), artifactId(5)]);
    expect(plan.hiddenCount).toBe(0);
    expect(plan.overflowLabel).toBeNull();
  });

  it('draws nothing and counts nothing when no candidate is an image', () => {
    const plan = planThumbnailStrip(candidates(3), [classified([])]);
    expect(plan.shown).toEqual([]);
    expect(plan.hiddenCount).toBe(0);
    expect(plan.overflowLabel).toBeNull();
    expect(plan.isWaiting).toBe(false);
  });

  it('keeps chunk order regardless of which chunk answered first', () => {
    const entries = candidates(130);
    const chunkIds = splitCandidates(entries).chunks;
    const first = classified([chunkIds[0][10]]);
    const second = classified([chunkIds[1][0], chunkIds[1][1]]);
    const third = classified([chunkIds[2][0]]);
    // The states are indexed by chunk, so the arrival order cannot change the plan.
    const plan = planThumbnailStrip(entries, [first, second, third]);
    expect(ids(plan.shown)).toEqual([chunkIds[0][10], chunkIds[1][0], chunkIds[1][1], chunkIds[2][0]]);
  });

  describe('draws only chunks settled one after another from the first', () => {
    const entries = candidates(192);
    const chunkIds = splitCandidates(entries).chunks;

    it('hides the images of a later chunk while the first is in flight, counting them in +N…', () => {
      const plan = planThumbnailStrip(entries, [PENDING, classified(chunkIds[1].slice(0, 3)), PENDING]);
      expect(plan.shown).toEqual([]);
      expect(plan.hiddenCount).toBe(3);
      expect(plan.overflowLabel).toBe('+3…');
      expect(plan.isWaiting).toBe(false);
    });

    it('stops at the first unsettled chunk even after earlier ones settled', () => {
      const plan = planThumbnailStrip(entries, [
        classified([chunkIds[0][0]]),
        PENDING,
        classified([chunkIds[2][0], chunkIds[2][1]]),
      ]);
      expect(ids(plan.shown)).toEqual([chunkIds[0][0]]);
      expect(plan.hiddenCount).toBe(2);
      expect(plan.overflowLabel).toBe('+2…');
    });

    it('does not let a late first chunk replace thumbnails already drawn', () => {
      // Before: only the first chunk's images are drawn.
      const before = planThumbnailStrip(entries, [classified([chunkIds[0][0], chunkIds[0][1]]), PENDING, PENDING]);
      // After: the later chunks arrive; the earlier thumbnails stay at the front.
      const after = planThumbnailStrip(entries, [
        classified([chunkIds[0][0], chunkIds[0][1]]),
        classified([chunkIds[1][0]]),
        classified([chunkIds[2][0], chunkIds[2][1]]),
      ]);
      expect(ids(before.shown)).toEqual([chunkIds[0][0], chunkIds[0][1]]);
      expect(ids(after.shown).slice(0, 2)).toEqual(ids(before.shown));
      expect(after.hiddenCount).toBe(1);
      expect(after.overflowLabel).toBe('+1');
    });

    it('hides everything behind a failed chunk until it is retried', () => {
      const plan = planThumbnailStrip(entries, [
        classified([chunkIds[0][0]]),
        failed('unreadable', true),
        classified([chunkIds[2][0]]),
      ]);
      expect(ids(plan.shown)).toEqual([chunkIds[0][0]]);
      expect(plan.hiddenCount).toBe(1);
      expect(plan.overflowLabel).toBe('+1…');
    });
  });

  it('counts candidates past 256 as not classified', () => {
    const entries = candidates(300);
    const chunkIds = splitCandidates(entries).chunks;
    const plan = planThumbnailStrip(entries, chunkIds.map((chunk) => classified(chunk)));
    expect(plan.shown).toHaveLength(4);
    expect(plan.hiddenCount).toBe(252);
    expect(plan.hasUnclassified).toBe(true);
    expect(plan.overflowLabel).toBe('+252…');
  });

  it('shows … alone when the classified images all fit and some candidates are past the limit', () => {
    const entries = candidates(257);
    const chunkIds = splitCandidates(entries).chunks;
    const plan = planThumbnailStrip(entries, [classified([chunkIds[0][0]]), classified([]), classified([]), classified([])]);
    expect(ids(plan.shown)).toEqual([chunkIds[0][0]]);
    expect(plan.overflowLabel).toBe('…');
  });
});

describe('planThumbnailStrip: classify failures', () => {
  const entries = candidates(192);
  const chunkIds = splitCandidates(entries).chunks;

  it('shows one reason instead of thumbnails when every chunk failed', () => {
    const plan = planThumbnailStrip(entries, [
      failed('project-not-found', false),
      failed('project-not-found', false),
      failed('project-not-found', false),
    ]);
    expect(plan.failure).toEqual({ key: 'project-not-found', canRetry: false });
    expect(plan.hasSmallRetry).toBe(false);
    expect(plan.shown).toEqual([]);
  });

  it('offers the retry of an all-failed strip when one failure is transient', () => {
    const plan = planThumbnailStrip(candidates(10), [failed('busy', true)]);
    expect(plan.failure).toEqual({ key: 'busy', canRetry: true });
    expect(plan.hasSmallRetry).toBe(false);
  });

  it('names the first chunk\'s reason when the chunks failed differently', () => {
    const plan = planThumbnailStrip(entries, [failed('not-found', false), failed('busy', true), failed('rpc-failed', true)]);
    expect(plan.failure).toEqual({ key: 'not-found', canRetry: true });
  });

  it('ends the strip with a small retry when some chunks failed transiently', () => {
    const plan = planThumbnailStrip(entries, [classified([chunkIds[0][0]]), classified([]), failed('timed-out', true)]);
    expect(plan.failure).toBeNull();
    expect(plan.hasSmallRetry).toBe(true);
    expect(ids(plan.shown)).toEqual([chunkIds[0][0]]);
    expect(plan.overflowLabel).toBe('…');
  });

  it('has no small retry when the partial failures are all permanent', () => {
    const plan = planThumbnailStrip(entries, [classified([chunkIds[0][0]]), failed('too-many-artifacts', false), PENDING]);
    expect(plan.failure).toBeNull();
    expect(plan.hasSmallRetry).toBe(false);
    expect(plan.overflowLabel).toBe('…');
  });

  it('is not all-failed while another chunk is still in flight', () => {
    const plan = planThumbnailStrip(entries, [failed('unreadable', true), PENDING, failed('unreadable', true)]);
    expect(plan.failure).toBeNull();
    expect(plan.hasSmallRetry).toBe(true);
    expect(plan.isWaiting).toBe(false);
  });
});

describe('row retry scope', () => {
  it('lists a chunk only while it shows a transient failure', () => {
    expect(isChunkRetryable(failed('busy', true))).toBe(true);
    expect(isChunkRetryable(failed('rpc-failed', true))).toBe(true);
    expect(isChunkRetryable(failed('not-found', false))).toBe(false);
    expect(isChunkRetryable(PENDING)).toBe(false);
    expect(isChunkRetryable(classified([artifactId(1)]))).toBe(false);
  });

  it('retries every transient chunk and thumbnail of the row with one press', () => {
    // The row registers the chunks and the thumbnails in one registry; any [Retry] calls retryAll.
    const registry = createRetryRegistry();
    const refetched: string[] = [];
    const chunkStates: ChunkState[] = [failed('busy', true), failed('not-found', false), failed('unreadable', true)];
    chunkStates.forEach((state, index) => {
      if (isChunkRetryable(state)) {
        registry.register(() => refetched.push(`chunk-${index}`));
      }
    });
    registry.register(() => refetched.push('thumbnail-a'));
    registry.register(() => refetched.push('thumbnail-b'));

    registry.retryAll();

    expect(refetched.sort()).toEqual(['chunk-0', 'chunk-2', 'thumbnail-a', 'thumbnail-b']);
  });

  it('stops retrying a chunk after its failure goes away', () => {
    const registry = createRetryRegistry();
    let count = 0;
    const unregister = registry.register(() => {
      count += 1;
    });
    unregister();
    registry.retryAll();
    expect(count).toBe(0);
  });
});

describe('toneColor', () => {
  const colors = {
    surface0: 's0',
    surface1: 's1',
    surface2: 's2',
    border: 'border',
    foreground: 'fg',
    foregroundMuted: 'muted',
    accent: 'accent',
    accentForeground: 'accent-fg',
    statusSuccess: 'green',
    statusWarning: 'yellow',
    statusDanger: 'red',
  } satisfies PluginTheme['colors'];

  it('maps each tone to its status color', () => {
    expect(toneColor(colors, 'success')).toBe('green');
    expect(toneColor(colors, 'danger')).toBe('red');
    expect(toneColor(colors, 'warning')).toBe('yellow');
  });
});
