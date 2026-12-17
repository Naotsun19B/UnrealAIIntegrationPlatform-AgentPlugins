// Keeps the shrunk images the server has made, and remembers the images whose shrinking ran out of time.
//
// - The output table holds successful results only, up to a total size, and drops the least recently
//   used entries first. An entry larger than the whole budget is not stored at all.
// - The timed-out table is separate: it remembers for a short time that shrinking a key was stopped
//   by the absolute time limit, so the same long work is not started again right away.
//
// Both tables use the same key, made by `imageCacheKey`. Neither looks at the file again: an artifact
// does not change after UAIP writes it, so a cached image stays valid until it is evicted, even when
// the file has been deleted in the meantime.

import type { FailureStatus } from '../shared/contracts';
import type { PngFailureStatus, PngVariant } from './png-stream';

/** One shrunk image as it is cached and sent back. */
export interface CachedImage {
  png: Buffer;
  width: number;
  height: number;
}

/** A finished piece of image work: the image, or why there is none. Only the image is cached. */
export type ImageWorkResult = ({ status: 'ok' } & CachedImage) | { status: FailureStatus | PngFailureStatus };

/** Knobs of a cache; production code passes none and gets the fixed limits. */
export interface ImageCacheOptions {
  /** Total size of the cached PNG data, in bytes. */
  maxTotalBytes?: number;

  /** How long a timed-out key is remembered, in milliseconds. */
  timedOutTtlMs?: number;

  /** How many timed-out keys are remembered at most. */
  maxTimedOutEntries?: number;

  /** The clock, in milliseconds. Defaults to `Date.now`. */
  now?: () => number;
}

/** Total size of the cached PNG data. */
export const DEFAULT_MAX_TOTAL_BYTES = 32 * 1024 * 1024;

/** How long a key whose shrinking was stopped by the absolute limit is answered with `timed-out`. */
export const DEFAULT_TIMED_OUT_TTL_MS = 60_000;

/** Timed-out keys remembered at most; the oldest is forgotten first. */
export const DEFAULT_MAX_TIMED_OUT_ENTRIES = 256;

/**
 * The key of one output: the agent's `Saved/UAIP` folder, the session, the artifact id and the variant
 * (the two variants are different images). JSON keeps the parts apart whatever characters they contain,
 * so two different tuples never collide.
 */
export function imageCacheKey(base: string, sessionId: string, artifactId: string, variant: PngVariant): string {
  return JSON.stringify([base, sessionId, artifactId, variant]);
}

/** The output cache and the timed-out memory of the image work. */
export class ImageCache {
  private readonly maxTotalBytes: number;
  private readonly timedOutTtlMs: number;
  private readonly maxTimedOutEntries: number;
  private readonly now: () => number;

  // Cached images, least recently used first (a Map keeps insertion order; a hit moves the entry last).
  private readonly images = new Map<string, CachedImage>();

  // Sum of the PNG sizes in `images`.
  private totalBytes = 0;

  // When each timed-out key was remembered, oldest first.
  private readonly timedOutAt = new Map<string, number>();

  constructor(options: ImageCacheOptions = {}) {
    this.maxTotalBytes = options.maxTotalBytes ?? DEFAULT_MAX_TOTAL_BYTES;
    this.timedOutTtlMs = options.timedOutTtlMs ?? DEFAULT_TIMED_OUT_TTL_MS;
    this.maxTimedOutEntries = options.maxTimedOutEntries ?? DEFAULT_MAX_TIMED_OUT_ENTRIES;
    this.now = options.now ?? Date.now;
  }

  /** Size of the cached PNG data, in bytes. */
  get cachedBytes(): number {
    return this.totalBytes;
  }

  /** Number of cached images. */
  get cachedCount(): number {
    return this.images.size;
  }

  /** The cached image for `key`, which then counts as the most recently used. */
  get(key: string): CachedImage | undefined {
    const image = this.images.get(key);
    if (image === undefined) {
      return undefined;
    }
    this.images.delete(key);
    this.images.set(key, image);
    return image;
  }

  /**
   * Stores a finished result when it is a success; a failure is never stored, so the next request
   * tries again. Returns whether the image was stored (false for a failure and for an image larger
   * than the whole budget, which would otherwise evict everything and still not fit).
   */
  store(key: string, result: ImageWorkResult): boolean {
    if (result.status !== 'ok') {
      return false;
    }

    const image: CachedImage = { png: result.png, width: result.width, height: result.height };
    if (image.png.length > this.maxTotalBytes) {
      return false;
    }

    this.remove(key);
    this.images.set(key, image);
    this.totalBytes += image.png.length;
    this.evictUntilWithinBudget();
    return true;
  }

  /** Remembers that shrinking `key` was stopped by the absolute limit; renews the time if already remembered. */
  rememberTimedOut(key: string): void {
    this.timedOutAt.delete(key);
    this.forgetExpiredTimedOut();
    while (this.timedOutAt.size >= this.maxTimedOutEntries) {
      const oldestKey = this.timedOutAt.keys().next().value;
      if (oldestKey === undefined) {
        break;
      }
      this.timedOutAt.delete(oldestKey);
    }
    this.timedOutAt.set(key, this.now());
  }

  /** Whether `key` was stopped by the absolute limit recently enough to answer `timed-out` without work. */
  isTimedOut(key: string): boolean {
    const rememberedAt = this.timedOutAt.get(key);
    if (rememberedAt === undefined) {
      return false;
    }
    if (this.now() - rememberedAt >= this.timedOutTtlMs) {
      this.timedOutAt.delete(key);
      return false;
    }
    return true;
  }

  // Removes one cached image and its size from the total.
  private remove(key: string): void {
    const existing = this.images.get(key);
    if (existing === undefined) {
      return;
    }
    this.images.delete(key);
    this.totalBytes -= existing.png.length;
  }

  // Drops the least recently used images until the total fits the budget.
  private evictUntilWithinBudget(): void {
    while (this.totalBytes > this.maxTotalBytes) {
      const oldestKey = this.images.keys().next().value;
      if (oldestKey === undefined) {
        break;
      }
      this.remove(oldestKey);
    }
  }

  // Drops the timed-out keys whose time is over; they are stored oldest first, so this stops early.
  private forgetExpiredTimedOut(): void {
    const now = this.now();
    for (const [key, rememberedAt] of this.timedOutAt) {
      if (now - rememberedAt < this.timedOutTtlMs) {
        break;
      }
      this.timedOutAt.delete(key);
    }
  }
}
