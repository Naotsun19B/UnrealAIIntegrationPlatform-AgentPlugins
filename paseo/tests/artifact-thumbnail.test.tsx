import { describe, expect, it, vi } from 'vitest';

// The components are not rendered here; the host modules are replaced so the files can be imported.
vi.mock('react-native', () => ({ Image: 'Image', Pressable: 'Pressable', Text: 'Text', View: 'View' }));
vi.mock('@getpaseo/plugin/client/ui', () => ({ Modal: Object.assign(() => null, { Content: () => null }), ScrollView: 'ScrollView' }));
vi.mock('@getpaseo/plugin/client', () => ({ useRpc: () => () => Promise.resolve({ status: 'busy' }) }));
vi.mock('@tanstack/react-query', () => ({ useQuery: () => ({}) }));

import { aspectRatioOf, previewTitle, resolveImageView } from '../client/artifact-preview';
import type { ImageQueryState } from '../client/artifact-preview';
import { BusyError, SlotAbortedError } from '../client/image-query';
import {
  THUMBNAIL_WIDTH_COMPACT,
  THUMBNAIL_WIDTH_WIDE,
  createRetryRegistry,
  placeholderBox,
  thumbnailBox,
} from '../client/artifact-thumbnail';
import { FAILURE_STATUSES } from '../shared/contracts';
import { messageFor } from '../shared/status-messages';

const OK_DATA = { status: 'ok', mimeType: 'image/png', dataBase64: 'AAAA', width: 320, height: 180 } as const;

function state(overrides: Partial<ImageQueryState>): ImageQueryState {
  return { data: undefined, isError: false, isFetching: false, ...overrides };
}

describe('thumbnailBox', () => {
  it('uses width 160 on a compact layout and 240 otherwise', () => {
    expect(thumbnailBox(true, 100, 100).width).toBe(THUMBNAIL_WIDTH_COMPACT);
    expect(thumbnailBox(false, 100, 100).width).toBe(THUMBNAIL_WIDTH_WIDE);
    expect(THUMBNAIL_WIDTH_COMPACT).toBe(160);
    expect(THUMBNAIL_WIDTH_WIDE).toBe(240);
  });

  it('keeps the shape of a wide picture', () => {
    const box = thumbnailBox(false, 320, 180);
    expect(box).toEqual({ width: 240, height: 135, isHeightClamped: false });
  });

  it('allows a height of exactly twice the width without clamping', () => {
    const box = thumbnailBox(true, 100, 200);
    expect(box.height).toBe(320);
    expect(box.isHeightClamped).toBe(false);
  });

  it('clamps a taller picture to twice the width', () => {
    const box = thumbnailBox(true, 100, 201);
    expect(box.height).toBe(320);
    expect(box.isHeightClamped).toBe(true);
    expect(thumbnailBox(false, 10, 1000)).toEqual({ width: 240, height: 480, isHeightClamped: true });
  });

  it('never returns a height of zero for an extremely wide picture', () => {
    expect(thumbnailBox(true, 100000, 1).height).toBe(1);
  });

  it('falls back to a square for an unusable size', () => {
    expect(thumbnailBox(true, 0, 100)).toEqual({ width: 160, height: 160, isHeightClamped: false });
    expect(thumbnailBox(false, 100, -1)).toEqual({ width: 240, height: 240, isHeightClamped: false });
    expect(thumbnailBox(false, Number.NaN, 5).height).toBe(240);
  });
});

describe('placeholderBox', () => {
  it('has the width of the thumbnail it stands for', () => {
    expect(placeholderBox(true).width).toBe(160);
    expect(placeholderBox(false).width).toBe(240);
    expect(placeholderBox(false).height).toBe(135);
  });
});

describe('aspectRatioOf and previewTitle', () => {
  it('computes width over height and falls back to 1', () => {
    expect(aspectRatioOf(200, 100)).toBe(2);
    expect(aspectRatioOf(0, 100)).toBe(1);
    expect(aspectRatioOf(100, 0)).toBe(1);
  });

  it('titles with the file name, or the artifact id when there is none', () => {
    expect(previewTitle('Shot-ABC.png', 'ID')).toBe('Shot-ABC.png');
    expect(previewTitle(undefined, 'ID')).toBe('ID');
    expect(previewTitle('', 'ID')).toBe('ID');
  });
});

describe('resolveImageView', () => {
  it('is loading before any answer', () => {
    expect(resolveImageView(state({}))).toEqual({ kind: 'loading' });
    expect(resolveImageView(state({ isFetching: true }))).toEqual({ kind: 'loading' });
  });

  it('turns an ok answer into a data URI', () => {
    expect(resolveImageView(state({ data: OK_DATA }))).toEqual({
      kind: 'image',
      dataUri: 'data:image/png;base64,AAAA',
      width: 320,
      height: 180,
    });
  });

  it('keeps showing the picture while it is fetched again', () => {
    expect(resolveImageView(state({ data: OK_DATA, isFetching: true })).kind).toBe('image');
  });

  it('shows loading again while a failure is being retried', () => {
    const view = resolveImageView(state({ data: { status: 'unreadable' }, isFetching: true }));
    expect(view).toEqual({ kind: 'loading' });
    expect(resolveImageView(state({ isError: true, isFetching: true }))).toEqual({ kind: 'loading' });
  });

  it('offers a retry for exactly the transient failure statuses', () => {
    const retryable = FAILURE_STATUSES.filter((status) => {
      const view = resolveImageView(state({ data: { status } }));
      return (view.kind === 'failure' && view.canRetry);
    });
    expect(retryable).toEqual(['agent-unavailable', 'unreadable', 'busy', 'timed-out']);
  });

  it('keeps the status as the message key of a failure', () => {
    expect(resolveImageView(state({ data: { status: 'not-found' } }))).toEqual({
      kind: 'failure',
      key: 'not-found',
      canRetry: false,
    });
  });

  it('treats a thrown error as a retryable RPC failure', () => {
    expect(resolveImageView(state({ isError: true }))).toEqual({
      kind: 'failure',
      key: 'rpc-failed',
      canRetry: true,
    });
  });
});

describe('resolveImageView with a thrown error', () => {
  it('shows the busy text with a retry when every automatic resend was busy', () => {
    const view = resolveImageView(state({ isError: true, error: new BusyError() }));
    expect(view).toEqual({ kind: 'failure', key: 'busy', canRetry: true });
    expect(messageFor('busy')).toBe('The plugin is busy.');
  });

  it('keeps rpc-failed for an aborted slot wait and for any other error', () => {
    expect(resolveImageView(state({ isError: true, error: new SlotAbortedError() }))).toEqual({
      kind: 'failure',
      key: 'rpc-failed',
      canRetry: true,
    });
    expect(resolveImageView(state({ isError: true, error: new Error('timeout') })).kind).toBe('failure');
    expect(resolveImageView(state({ isError: true, error: new Error('timeout') }))).toMatchObject({ key: 'rpc-failed' });
  });
});

describe('createRetryRegistry', () => {
  it('runs every registered action once on retryAll', () => {
    const registry = createRetryRegistry();
    const first = vi.fn();
    const second = vi.fn();
    registry.register(first);
    registry.register(second);
    expect(registry.size).toBe(2);
    registry.retryAll();
    expect(first).toHaveBeenCalledTimes(1);
    expect(second).toHaveBeenCalledTimes(1);
  });

  it('does not run an action after it is removed', () => {
    const registry = createRetryRegistry();
    const action = vi.fn();
    const remove = registry.register(action);
    remove();
    registry.retryAll();
    expect(action).not.toHaveBeenCalled();
    expect(registry.size).toBe(0);
  });

  it('keeps two registrations of the same function apart', () => {
    const registry = createRetryRegistry();
    const action = vi.fn();
    const removeFirst = registry.register(action);
    registry.register(action);
    removeFirst();
    expect(registry.size).toBe(1);
    registry.retryAll();
    expect(action).toHaveBeenCalledTimes(1);
  });

  it('survives an action that removes itself while running', () => {
    const registry = createRetryRegistry();
    const second = vi.fn();
    const removeFirst = registry.register(() => removeFirst());
    registry.register(second);
    registry.retryAll();
    expect(second).toHaveBeenCalledTimes(1);
    expect(registry.size).toBe(1);
  });
});
