import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FAILURE_STATUSES } from '../shared/contracts';
import {
  DEFAULT_MAX_TIMED_OUT_ENTRIES,
  DEFAULT_MAX_TOTAL_BYTES,
  DEFAULT_TIMED_OUT_TTL_MS,
  ImageCache,
  imageCacheKey,
  type ImageWorkResult,
} from '../server/image-cache';

const BASE = 'C:/Project/Saved/UAIP';
const SESSION = 'session';
const ARTIFACT_ID = '0123456789ABCDEF0123456789ABCDEF';

/** A successful result whose PNG is `size` bytes long. */
function okResult(size: number, fill = 0): ImageWorkResult {
  return { status: 'ok', png: Buffer.alloc(size, fill), width: 2, height: 1 };
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(0);
});

afterEach(() => {
  vi.useRealTimers();
});

describe('imageCacheKey', () => {
  it('keeps the four parts apart whatever characters they contain', () => {
    expect(imageCacheKey('a,b', 'c', ARTIFACT_ID, 'thumbnail')).not.toBe(
      imageCacheKey('a', 'b,c', ARTIFACT_ID, 'thumbnail'),
    );
    expect(imageCacheKey('a"', 'b', ARTIFACT_ID, 'thumbnail')).not.toBe(
      imageCacheKey('a', '"b', ARTIFACT_ID, 'thumbnail'),
    );
    expect(imageCacheKey(BASE, SESSION, ARTIFACT_ID, 'thumbnail')).toBe(
      JSON.stringify([BASE, SESSION, ARTIFACT_ID, 'thumbnail']),
    );
  });

  it('gives the two variants of one artifact different keys', () => {
    expect(imageCacheKey(BASE, SESSION, ARTIFACT_ID, 'thumbnail')).not.toBe(
      imageCacheKey(BASE, SESSION, ARTIFACT_ID, 'preview'),
    );
  });
});

describe('ImageCache output table', () => {
  it('holds 32 MiB by default', () => {
    expect(DEFAULT_MAX_TOTAL_BYTES).toBe(32 * 1024 * 1024);
  });

  it('returns a stored success and nothing for an unknown key', () => {
    const cache = new ImageCache();
    const key = imageCacheKey(BASE, SESSION, ARTIFACT_ID, 'thumbnail');
    const png = Buffer.from('png bytes');

    expect(cache.store(key, { status: 'ok', png, width: 320, height: 180 })).toBe(true);
    expect(cache.get(key)).toEqual({ png, width: 320, height: 180 });
    expect(cache.get(imageCacheKey(BASE, SESSION, ARTIFACT_ID, 'preview'))).toBeUndefined();
  });

  it('stores only a success, never a failure', () => {
    const cache = new ImageCache();
    const key = imageCacheKey(BASE, SESSION, ARTIFACT_ID, 'thumbnail');
    const failures: ImageWorkResult[] = [
      ...FAILURE_STATUSES.map((status) => ({ status })),
      { status: 'aborted' },
    ];

    for (const failure of failures) {
      expect(cache.store(key, failure)).toBe(false);
      expect(cache.get(key)).toBeUndefined();
    }
    expect(cache.cachedCount).toBe(0);
    expect(cache.cachedBytes).toBe(0);
  });

  it('evicts the least recently stored image when the total goes over the budget', () => {
    const cache = new ImageCache({ maxTotalBytes: 100 });
    cache.store('a', okResult(40));
    cache.store('b', okResult(40));
    cache.store('c', okResult(40));

    expect(cache.get('a')).toBeUndefined();
    expect(cache.get('b')).toBeDefined();
    expect(cache.get('c')).toBeDefined();
    expect(cache.cachedBytes).toBe(80);
  });

  it('treats a hit as a use, so the least recently used image goes first', () => {
    const cache = new ImageCache({ maxTotalBytes: 100 });
    cache.store('a', okResult(40));
    cache.store('b', okResult(40));
    expect(cache.get('a')).toBeDefined();

    cache.store('c', okResult(40));

    expect(cache.get('a')).toBeDefined();
    expect(cache.get('b')).toBeUndefined();
    expect(cache.get('c')).toBeDefined();
  });

  it('evicts as many images as needed for a large one', () => {
    const cache = new ImageCache({ maxTotalBytes: 100 });
    cache.store('a', okResult(30));
    cache.store('b', okResult(30));
    cache.store('c', okResult(30));
    cache.store('large', okResult(80));

    expect(cache.get('a')).toBeUndefined();
    expect(cache.get('b')).toBeUndefined();
    expect(cache.get('c')).toBeUndefined();
    expect(cache.get('large')).toBeDefined();
    expect(cache.cachedBytes).toBe(80);
  });

  it('does not store one image larger than the whole budget and evicts nothing for it', () => {
    const cache = new ImageCache({ maxTotalBytes: 100 });
    cache.store('a', okResult(40));

    expect(cache.store('huge', okResult(101))).toBe(false);
    expect(cache.get('huge')).toBeUndefined();
    expect(cache.get('a')).toBeDefined();
    expect(cache.cachedBytes).toBe(40);

    expect(cache.store('exact', okResult(100))).toBe(true);
    expect(cache.get('exact')).toBeDefined();
    expect(cache.cachedBytes).toBe(100);
  });

  it('counts a replaced image once', () => {
    const cache = new ImageCache({ maxTotalBytes: 100 });
    cache.store('a', okResult(40, 1));
    cache.store('a', okResult(60, 2));

    expect(cache.cachedCount).toBe(1);
    expect(cache.cachedBytes).toBe(60);
    expect(cache.get('a')?.png[0]).toBe(2);
  });

  it('keeps the total within 32 MiB with the default budget', () => {
    const cache = new ImageCache();
    const twelveMiB = 12 * 1024 * 1024;
    cache.store('a', okResult(twelveMiB));
    cache.store('b', okResult(twelveMiB));
    cache.store('c', okResult(twelveMiB));

    expect(cache.get('a')).toBeUndefined();
    expect(cache.cachedBytes).toBe(2 * twelveMiB);
    expect(cache.store('over', okResult(DEFAULT_MAX_TOTAL_BYTES + 1))).toBe(false);
  });
});

describe('ImageCache timed-out memory', () => {
  it('remembers 256 keys for 60 seconds by default', () => {
    expect(DEFAULT_TIMED_OUT_TTL_MS).toBe(60_000);
    expect(DEFAULT_MAX_TIMED_OUT_ENTRIES).toBe(256);
  });

  it('answers timed-out for 60 seconds and then forgets the key', () => {
    const cache = new ImageCache();
    const key = imageCacheKey(BASE, SESSION, ARTIFACT_ID, 'preview');
    expect(cache.isTimedOut(key)).toBe(false);

    cache.rememberTimedOut(key);
    vi.advanceTimersByTime(59_999);
    expect(cache.isTimedOut(key)).toBe(true);

    vi.advanceTimersByTime(1);
    expect(cache.isTimedOut(key)).toBe(false);
  });

  it('uses the same key function as the output table, so the other variant is not remembered', () => {
    const cache = new ImageCache();
    cache.rememberTimedOut(imageCacheKey(BASE, SESSION, ARTIFACT_ID, 'preview'));

    expect(cache.isTimedOut(imageCacheKey(BASE, SESSION, ARTIFACT_ID, 'preview'))).toBe(true);
    expect(cache.isTimedOut(imageCacheKey(BASE, SESSION, ARTIFACT_ID, 'thumbnail'))).toBe(false);
  });

  it('is a table separate from the images', () => {
    const cache = new ImageCache();
    const key = imageCacheKey(BASE, SESSION, ARTIFACT_ID, 'thumbnail');
    cache.rememberTimedOut(key);

    expect(cache.get(key)).toBeUndefined();
    expect(cache.cachedCount).toBe(0);

    cache.store(key, okResult(10));
    expect(cache.get(key)).toBeDefined();
    expect(cache.isTimedOut(key)).toBe(true);
  });

  it('forgets the oldest key when 256 are remembered', () => {
    const cache = new ImageCache();
    for (let index = 0; index <= 256; index += 1) {
      cache.rememberTimedOut(`key-${index}`);
    }

    expect(cache.isTimedOut('key-0')).toBe(false);
    expect(cache.isTimedOut('key-1')).toBe(true);
    expect(cache.isTimedOut('key-256')).toBe(true);
  });

  it('renews a key remembered again, both its time and its place', () => {
    const cache = new ImageCache();
    for (let index = 0; index < 256; index += 1) {
      cache.rememberTimedOut(`key-${index}`);
    }
    vi.advanceTimersByTime(30_000);
    cache.rememberTimedOut('key-0');
    cache.rememberTimedOut('key-256');

    expect(cache.isTimedOut('key-0')).toBe(true);
    expect(cache.isTimedOut('key-1')).toBe(false);

    vi.advanceTimersByTime(30_000);
    expect(cache.isTimedOut('key-2')).toBe(false);
    expect(cache.isTimedOut('key-0')).toBe(true);
  });

  it('drops expired keys before forgetting a live one', () => {
    const cache = new ImageCache();
    for (let index = 0; index < 255; index += 1) {
      cache.rememberTimedOut(`old-${index}`);
    }
    vi.advanceTimersByTime(30_000);
    cache.rememberTimedOut('live');
    vi.advanceTimersByTime(30_000);
    cache.rememberTimedOut('new');

    expect(cache.isTimedOut('live')).toBe(true);
    expect(cache.isTimedOut('new')).toBe(true);
    expect(cache.isTimedOut('old-0')).toBe(false);
  });
});
