// Lists the artifact files of one UAIP session folder and tells which file an artifact id names.
//
// UAIP itself looks an artifact id up only inside the session folder that saved it, so this module
// reads `<base>/<sessionId>/<type folder>/` for the six searchable type folders and nothing else.
//
// - A listing reads the six type folders and maps each id to the files whose names carry it. It follows
//   no link: the session folder or a type folder being a link refuses the whole listing.
// - One session is listed by at most one listing at a time, and every request for it shares that one.
//   At most two listings run at the same time across all sessions; this is a pool of its own, apart from
//   the image work queue. A listing has an absolute time limit. When it runs out, the listing fails with
//   `timed-out` and gives its slot back at once, even if a file system call never returns.
// - A listing that has started runs to its end even after every request has left at its deadline, and
//   its result is cached, so the client's automatic retry finds it.
// - Listings are numbered by a counter that only grows. A clock is not used, because two listings can
//   start within the same millisecond and a clock can go backwards. A file written before a listing
//   started is always in that listing.
// - The answer for an id is taken from the newest listing at hand whenever it names exactly one file,
//   however old that listing is. Otherwise the id is remembered together with the number of the last
//   listing started at that moment, and "missing" or "ambiguous" is answered only from a listing
//   numbered after it. A file written before the request arrived is therefore always found, and a retry
//   of the same request waits for the listing the first request started instead of starting another.

import { promises as fsPromises } from 'node:fs';
import * as path from 'node:path';
import { setImmediate as setImmediatePromise } from 'node:timers/promises';

import type { FailureStatus } from '../shared/contracts';

/**
 * The type folders UAIP searches for an artifact id, in UAIP's own order. `Misc` is not searched by UAIP
 * and is not read here either.
 */
export const ARTIFACT_TYPE_FOLDERS = ['Captures', 'Dumps', 'Logs', 'Reports', 'Bundles', 'Traces'] as const;

/** Index in `ARTIFACT_TYPE_FOLDERS` of the folder that holds images. */
export const IMAGE_TYPE_INDEX = 0;

/** Directory items one listing may read in total (all six folders together, whatever their names). */
export const DEFAULT_MAX_LISTED_ITEMS = 20_000;

/** Absolute time limit of one listing, counted from the moment it took its slot. */
export const DEFAULT_LISTING_TIME_LIMIT_MS = 60_000;

/** Listings running at the same time across all sessions. */
export const DEFAULT_MAX_CONCURRENT_LISTINGS = 2;

/** Entries kept in the listing cache across all sessions; the least recently used session goes first. */
export const DEFAULT_MAX_CACHED_ENTRIES = 100_000;

/** Sessions kept in the listing cache, so that many empty sessions cannot grow it without bound. */
export const DEFAULT_MAX_CACHED_SESSIONS = 1_024;

/** How long an id that did not name exactly one file is remembered. */
export const DEFAULT_UNRESOLVED_TTL_MS = 2 * 60_000;

/** Unresolved ids remembered per session at most; the oldest is forgotten first. */
export const DEFAULT_MAX_UNRESOLVED_PER_SESSION = 1_024;

/** How long a session that had too many items is answered with `too-many-artifacts` without listing it. */
export const DEFAULT_TOO_MANY_TTL_MS = 30_000;

/** Directory items read between two yields to the event loop. */
export const ITEMS_PER_YIELD = 1_024;

/** One artifact file found by a listing. The path is assembled when the file is opened (see `entryPath`). */
export interface ListingEntry {
  /** The artifact id, in upper case. */
  id: string;

  /** Index of the type folder in `ARTIFACT_TYPE_FOLDERS`. */
  typeIndex: number;

  /** The file name as the folder reported it. */
  fileName: string;
}

/** The parts of a stored artifact file name, `<command>-<id>.<extension>`. */
export interface ParsedArtifactFileName {
  commandName: string;
  artifactId: string;
  extension: string;
}

/** What a listing needs from `lstat`. Node's `Stats` fits it. */
export interface ListingStats {
  isSymbolicLink(): boolean;
  isDirectory(): boolean;
}

/** What a listing needs from one directory item. Node's `Dirent` fits it. */
export interface ListingDirent {
  name: string;
  isFile(): boolean;
  isDirectory(): boolean;
  isSymbolicLink(): boolean;
}

/** What a listing needs from an open directory. Node's `Dir` fits it. */
export interface ListingDirectory {
  read(): Promise<ListingDirent | null>;
  close(): Promise<void>;
}

/** The file system calls a listing makes; tests replace them to hold or fail a listing. */
export interface ListingFileSystem {
  lstat(itemPath: string): Promise<ListingStats>;
  opendir(directoryPath: string): Promise<ListingDirectory>;
}

/** Why a listing of a whole session failed. */
export type ListingFailureStatus = Extract<
  FailureStatus,
  'not-found' | 'link-refused' | 'too-many-artifacts' | 'timed-out' | 'unreadable'
>;

/** Why a lookup failed for every id it asked about. `busy` means the request reached its deadline. */
export type LookupFailureStatus = ListingFailureStatus | Extract<FailureStatus, 'busy'>;

/** The answer for one image request. */
export type ImageLookup =
  | { status: 'ok'; entry: ListingEntry; path: string }
  | { status: LookupFailureStatus | Extract<FailureStatus, 'ambiguous' | 'not-image'> };

/** What a listing says about one id, for classify. */
export type ArtifactKind = 'image' | 'other' | 'missing' | 'ambiguous';

/** The answer for one classify request. `artifactId` is the id exactly as it was asked. */
export type ClassifyLookup =
  | { status: 'ok'; entries: Array<{ artifactId: string; kind: ArtifactKind }> }
  | { status: LookupFailureStatus };

/** Options of one lookup. */
export interface LookupOptions {
  /**
   * Fires when the request reaches its deadline. The lookup then answers `busy` and stops waiting;
   * the listing it waited for is not cancelled and is still cached when it ends.
   */
  deadline?: AbortSignal;
}

/** Knobs of the listings; production code passes only `onUnexpectedError` and gets the fixed limits. */
export interface SessionListingOptions {
  /** The file system. Defaults to Node's `fs.promises`. */
  fs?: ListingFileSystem;

  /** The clock, in milliseconds, used for the memories that expire. Defaults to `Date.now`. */
  now?: () => number;

  /** Gives the event loop a turn between batches of directory items. Defaults to `setImmediate`. */
  yieldToEventLoop?: () => Promise<void>;

  maxListedItems?: number;
  listingTimeLimitMs?: number;
  maxConcurrentListings?: number;
  maxCachedEntries?: number;
  maxCachedSessions?: number;
  unresolvedTtlMs?: number;
  maxUnresolvedPerSession?: number;
  tooManyTtlMs?: number;

  /**
   * Called with an exception the listing did not expect (it answers `unreadable` for it). Lets the
   * server log the kind of the exception; the exception itself never reaches the client.
   */
  onUnexpectedError?: (error: unknown) => void;
}

/** Counters of the listings, for diagnostics and tests. */
export interface SessionListingStats {
  /** Sessions whose latest listing is cached. */
  cachedSessions: number;

  /** Entries held by the cached listings. */
  cachedEntries: number;

  /** Listings holding a slot. */
  activeListings: number;

  /** Listings waiting for a slot. */
  queuedListings: number;
}

/**
 * Splits a stored artifact file name the way UAIP does: the extension after the last `.`, the id after
 * the last `-` before it, and the command name before that. The extension and the command name are made
 * of `[A-Za-z0-9_-]` only and the id is 32 hexadecimal digits. Returns null for any other name.
 */
export function parseArtifactFileName(fileName: string): ParsedArtifactFileName | null {
  const extensionSeparator = fileName.lastIndexOf('.');
  if (extensionSeparator < 0) {
    return null;
  }

  const extension = fileName.slice(extensionSeparator + 1);
  if (!SEGMENT_PATTERN.test(extension)) {
    return null;
  }

  // The id is searched from the right because a command name may contain '-' itself.
  const baseName = fileName.slice(0, extensionSeparator);
  const idSeparator = baseName.lastIndexOf('-');
  if (idSeparator < 0) {
    return null;
  }

  const artifactId = baseName.slice(idSeparator + 1);
  if (!ARTIFACT_ID_PATTERN.test(artifactId)) {
    return null;
  }

  const commandName = baseName.slice(0, idSeparator);
  if (!SEGMENT_PATTERN.test(commandName)) {
    return null;
  }
  return { commandName, artifactId, extension };
}

/** The path of a listed file: `<base>/<sessionId>/<type folder>/<file name>`. */
export function entryPath(base: string, sessionId: string, entry: ListingEntry): string {
  return path.join(base, sessionId, ARTIFACT_TYPE_FOLDERS[entry.typeIndex], entry.fileName);
}

const SEGMENT_PATTERN = /^[A-Za-z0-9_-]+$/;
const ARTIFACT_ID_PATTERN = /^[0-9A-Fa-f]{32}$/;

// One finished listing of a session.
interface CompletedListing {
  generation: number;
  entriesById: Map<string, ListingEntry[]>;
  entryCount: number;
}

type ListingOutcome = { status: 'ok'; listing: CompletedListing } | { status: ListingFailureStatus };

// A listing that is waiting for a slot or running. Its Promise never rejects.
interface ListingRun {
  // Undefined until it takes a slot. A run without a number yet will get one larger than any handed out.
  generation: number | undefined;
  promise: Promise<ListingOutcome>;
}

// An id that did not name exactly one file, with the number of the last listing started at that moment.
interface UnresolvedMark {
  generation: number;
  recordedAt: number;
}

// Everything kept per session except the cached listing.
interface SessionState {
  key: string;
  base: string;
  sessionId: string;

  // The listing of this session that is waiting for a slot or running, if any.
  running: ListingRun | undefined;

  // Unresolved ids by upper-case id, oldest first.
  unresolved: Map<string, UnresolvedMark>;

  // Until when the session is answered with `too-many-artifacts` without being listed.
  tooManyUntil: number | undefined;
}

// What one id resolved to.
type IdResolution =
  | { kind: 'found'; entry: ListingEntry }
  | { kind: 'missing' }
  | { kind: 'ambiguous' }
  | { kind: 'failed'; status: LookupFailureStatus };

// The directory a listing is reading, so the time limit can close it from outside.
interface OpenDirectoryHolder {
  current: ListingDirectory | undefined;
}

const DEADLINE_REACHED = Symbol('deadline-reached');

const NOT_FOUND: ListingOutcome = { status: 'not-found' };
const LINK_REFUSED: ListingOutcome = { status: 'link-refused' };
const TOO_MANY: ListingOutcome = { status: 'too-many-artifacts' };
const TIMED_OUT: ListingOutcome = { status: 'timed-out' };
const UNREADABLE: ListingOutcome = { status: 'unreadable' };

const nodeFileSystem: ListingFileSystem = {
  lstat: (itemPath) => fsPromises.lstat(itemPath),
  opendir: (directoryPath) => fsPromises.opendir(directoryPath),
};

/** The session listings of the server: listing, sharing, caching and the per-id rules on top of them. */
export class SessionListing {
  private readonly fs: ListingFileSystem;
  private readonly now: () => number;
  private readonly yieldToEventLoop: () => Promise<void>;
  private readonly maxListedItems: number;
  private readonly listingTimeLimitMs: number;
  private readonly maxConcurrentListings: number;
  private readonly maxCachedEntries: number;
  private readonly maxCachedSessions: number;
  private readonly unresolvedTtlMs: number;
  private readonly maxUnresolvedPerSession: number;
  private readonly tooManyTtlMs: number;
  private readonly onUnexpectedError: ((error: unknown) => void) | undefined;

  // Per-session state, by session key. Dropped once the session has nothing running and nothing to remember.
  private readonly states = new Map<string, SessionState>();

  // The latest successful listing per session key, least recently used first.
  private readonly cache = new Map<string, CompletedListing>();

  // Sum of `entryCount` over `cache`.
  private cachedEntryCount = 0;

  // The number of the last listing that took a slot, across all sessions. 0 before the first one.
  private lastGeneration = 0;

  // Slots held by listings, and the listings waiting for one (oldest first).
  private activeListings = 0;
  private readonly slotWaiters: Array<() => void> = [];

  constructor(options: SessionListingOptions = {}) {
    this.fs = options.fs ?? nodeFileSystem;
    this.now = options.now ?? (() => Date.now());
    this.yieldToEventLoop = options.yieldToEventLoop ?? (() => setImmediatePromise());
    this.maxListedItems = options.maxListedItems ?? DEFAULT_MAX_LISTED_ITEMS;
    this.listingTimeLimitMs = options.listingTimeLimitMs ?? DEFAULT_LISTING_TIME_LIMIT_MS;
    this.maxConcurrentListings = options.maxConcurrentListings ?? DEFAULT_MAX_CONCURRENT_LISTINGS;
    this.maxCachedEntries = options.maxCachedEntries ?? DEFAULT_MAX_CACHED_ENTRIES;
    this.maxCachedSessions = options.maxCachedSessions ?? DEFAULT_MAX_CACHED_SESSIONS;
    this.unresolvedTtlMs = options.unresolvedTtlMs ?? DEFAULT_UNRESOLVED_TTL_MS;
    this.maxUnresolvedPerSession = options.maxUnresolvedPerSession ?? DEFAULT_MAX_UNRESOLVED_PER_SESSION;
    this.tooManyTtlMs = options.tooManyTtlMs ?? DEFAULT_TOO_MANY_TTL_MS;
    this.onUnexpectedError = options.onUnexpectedError;
  }

  /**
   * Finds the file of one image artifact. `base` is the real path of the agent's `Saved/UAIP` folder and
   * `sessionId` one validated path segment. The id is matched without regard to case.
   */
  async findImage(
    base: string,
    sessionId: string,
    artifactId: string,
    options: LookupOptions = {},
  ): Promise<ImageLookup> {
    const resolved = await this.resolveIds(base, sessionId, [artifactId], options.deadline);
    if (resolved.status !== 'ok') {
      return { status: resolved.status };
    }

    const resolution = resolved.resolutions[0];
    switch (resolution.kind) {
      case 'found':
        if (resolution.entry.typeIndex !== IMAGE_TYPE_INDEX) {
          return { status: 'not-image' };
        }
        return { status: 'ok', entry: resolution.entry, path: entryPath(base, sessionId, resolution.entry) };
      case 'missing':
        return { status: 'not-found' };
      case 'ambiguous':
        return { status: 'ambiguous' };
      case 'failed':
        return { status: resolution.status };
    }
  }

  /**
   * Tells for each id whether it is an image, from the listing alone. Answers once every id is settled;
   * a failure of the listing itself (or the deadline) answers the whole request with that status.
   */
  async classify(
    base: string,
    sessionId: string,
    artifactIds: readonly string[],
    options: LookupOptions = {},
  ): Promise<ClassifyLookup> {
    const resolved = await this.resolveIds(base, sessionId, artifactIds, options.deadline);
    if (resolved.status !== 'ok') {
      return { status: resolved.status };
    }

    const entries = resolved.resolutions.map((resolution, index) => ({
      artifactId: artifactIds[index],
      kind: kindOf(resolution),
    }));
    return { status: 'ok', entries };
  }

  /** Counters of the cache and the slots. */
  getStats(): SessionListingStats {
    return {
      cachedSessions: this.cache.size,
      cachedEntries: this.cachedEntryCount,
      activeListings: this.activeListings,
      queuedListings: this.slotWaiters.length,
    };
  }

  /** The ids of a session currently remembered as unresolved, oldest first. For diagnostics and tests. */
  getUnresolvedIds(base: string, sessionId: string): string[] {
    const state = this.states.get(sessionKey(base, sessionId));
    if (state === undefined) {
      return [];
    }
    this.forgetExpiredMarks(state);
    return [...state.unresolved.keys()];
  }

  // Resolves every id against the same session. A failure of any id fails the whole lookup, because
  // every id waits for the same listings and the same deadline.
  private async resolveIds(
    base: string,
    sessionId: string,
    artifactIds: readonly string[],
    deadline: AbortSignal | undefined,
  ): Promise<{ status: 'ok'; resolutions: IdResolution[] } | { status: LookupFailureStatus }> {
    if (deadline?.aborted) {
      return { status: 'busy' };
    }

    const key = sessionKey(base, sessionId);
    try {
      const resolutions = await Promise.all(
        artifactIds.map((artifactId) => this.resolveId(key, base, sessionId, artifactId.toUpperCase(), deadline)),
      );
      for (const resolution of resolutions) {
        if (resolution.kind === 'failed') {
          return { status: resolution.status };
        }
      }
      return { status: 'ok', resolutions };
    } finally {
      this.dropIfIdle(key);
    }
  }

  // The per-id rules: the newest listing at hand when it names one file; otherwise a listing numbered
  // after the moment the id first failed to resolve.
  private async resolveId(
    key: string,
    base: string,
    sessionId: string,
    id: string,
    deadline: AbortSignal | undefined,
  ): Promise<IdResolution> {
    const state = this.stateFor(key, base, sessionId);
    if (this.isTooMany(state)) {
      return { kind: 'failed', status: 'too-many-artifacts' };
    }

    const latest = this.getCachedListing(key);
    if (latest !== undefined) {
      const resolution = lookUp(latest, id);
      if (resolution.kind === 'found') {
        return resolution;
      }
    }

    const mark = this.markUnresolved(state, id);
    if (latest !== undefined && latest.generation > mark) {
      // A listing that started after the id first failed to resolve has already answered it.
      this.forgetMark(key, id);
      return lookUp(latest, id);
    }

    for (;;) {
      const run = this.runningOrNewListing(key, base, sessionId);

      // Decided before waiting: a run that has no number yet gets one larger than `mark`.
      const isAfterMark = run.generation === undefined || run.generation > mark;
      const outcome = await untilDeadline(run.promise, deadline);
      if (outcome === DEADLINE_REACHED) {
        return { kind: 'failed', status: 'busy' };
      }

      if (isAfterMark) {
        this.forgetMark(key, id);
        if (outcome.status !== 'ok') {
          return { kind: 'failed', status: outcome.status };
        }
        return lookUp(outcome.listing, id);
      }

      // An earlier listing cannot prove the id missing, but a file written just before it started may be
      // in it, so it is checked before waiting for the next one.
      if (outcome.status === 'ok') {
        const resolution = lookUp(outcome.listing, id);
        if (resolution.kind === 'found') {
          return resolution;
        }
      }
    }
  }

  // The listing of the session that is waiting or running, or a new one. Every request that needs a
  // listing while one is running shares it; a request that needs a later one waits for this one to end
  // and then shares the single next one, which the first of them starts.
  private runningOrNewListing(key: string, base: string, sessionId: string): ListingRun {
    const state = this.stateFor(key, base, sessionId);
    if (state.running !== undefined) {
      return state.running;
    }

    const run: ListingRun = { generation: undefined, promise: Promise.resolve(NOT_FOUND) };
    state.running = run;
    run.promise = this.executeListing(state, run);
    return run;
  }

  // Takes a slot, lists the session under the time limit, caches the result, and clears the session's
  // running listing. Never rejects.
  private async executeListing(state: SessionState, run: ListingRun): Promise<ListingOutcome> {
    let outcome: ListingOutcome;
    try {
      if (this.isTooMany(state)) {
        outcome = TOO_MANY;
      } else {
        await this.acquireSlot();
        try {
          this.lastGeneration += 1;
          run.generation = this.lastGeneration;
          outcome = await this.listWithTimeLimit(state.base, state.sessionId, run.generation);
        } finally {
          this.releaseSlot();
        }
        this.keepOutcome(state, outcome);
      }
    } catch (error) {
      this.reportUnexpectedError(error);
      outcome = UNREADABLE;
    }

    // The failed or finished run leaves the session, so the next request starts afresh.
    if (state.running === run) {
      state.running = undefined;
    }
    this.dropIfIdle(state.key);
    return outcome;
  }

  // Runs one listing and stops waiting for it when the time limit runs out. A file system call that
  // never returns cannot be cancelled in Node; the directory is closed and the result is `timed-out`,
  // so the caller gives the slot back while the abandoned call keeps its thread.
  private async listWithTimeLimit(base: string, sessionId: string, generation: number): Promise<ListingOutcome> {
    const controller = new AbortController();
    const openDirectory: OpenDirectoryHolder = { current: undefined };
    let limitTimer: ReturnType<typeof setTimeout> | undefined;
    const limit = new Promise<ListingOutcome>((resolve) => {
      limitTimer = setTimeout(() => {
        controller.abort();
        void closeQuietly(openDirectory.current);
        resolve(TIMED_OUT);
      }, this.listingTimeLimitMs);
    });

    const reading = this.readSession(base, sessionId, generation, controller.signal, openDirectory).catch(
      (error: unknown): ListingOutcome => {
        this.reportUnexpectedError(error);
        return UNREADABLE;
      },
    );

    try {
      return await Promise.race([reading, limit]);
    } finally {
      clearTimeout(limitTimer);
    }
  }

  // Reads the session folder. Returns `timed-out` as soon as it notices the time limit has run out;
  // that value is never seen by anyone, because the limit has already answered.
  private async readSession(
    base: string,
    sessionId: string,
    generation: number,
    signal: AbortSignal,
    openDirectory: OpenDirectoryHolder,
  ): Promise<ListingOutcome> {
    const sessionPath = path.join(base, sessionId);
    const sessionStats = await this.lstatIfPresent(sessionPath);
    if (signal.aborted) {
      return TIMED_OUT;
    }
    if (sessionStats === undefined || (!sessionStats.isSymbolicLink() && !sessionStats.isDirectory())) {
      return NOT_FOUND;
    }
    if (sessionStats.isSymbolicLink()) {
      return LINK_REFUSED;
    }

    // Every type folder is checked before any is read, so a link anywhere refuses the listing before
    // any work is spent on it. A missing folder, or one that is not a directory, is simply empty.
    const folderIndexes: number[] = [];
    for (let typeIndex = 0; typeIndex < ARTIFACT_TYPE_FOLDERS.length; typeIndex += 1) {
      const folderStats = await this.lstatIfPresent(path.join(sessionPath, ARTIFACT_TYPE_FOLDERS[typeIndex]));
      if (signal.aborted) {
        return TIMED_OUT;
      }
      if (folderStats === undefined) {
        continue;
      }
      if (folderStats.isSymbolicLink()) {
        return LINK_REFUSED;
      }
      if (folderStats.isDirectory()) {
        folderIndexes.push(typeIndex);
      }
    }

    const entriesById = new Map<string, ListingEntry[]>();
    let entryCount = 0;
    let itemCount = 0;
    for (const typeIndex of folderIndexes) {
      // An abandoned listing must not open the next folder once the time limit has answered for it.
      if (signal.aborted) {
        return TIMED_OUT;
      }

      const folderPath = path.join(sessionPath, ARTIFACT_TYPE_FOLDERS[typeIndex]);
      let directory: ListingDirectory;
      try {
        directory = await this.fs.opendir(folderPath);
      } catch (error) {
        if (isMissingError(error)) {
          continue;
        }
        throw error;
      }

      openDirectory.current = directory;
      try {
        for (;;) {
          if (signal.aborted) {
            return TIMED_OUT;
          }
          const item = await directory.read();
          if (signal.aborted) {
            return TIMED_OUT;
          }
          if (item === null) {
            break;
          }

          // Every item counts, whatever its name, so a folder full of foreign files is bounded too.
          itemCount += 1;
          if (itemCount > this.maxListedItems) {
            return TOO_MANY;
          }
          if (itemCount % ITEMS_PER_YIELD === 0) {
            await this.yieldToEventLoop();
          }

          const parsed = parseArtifactFileName(item.name);
          if (parsed === null) {
            continue;
          }
          if (!(await this.isListableItem(path.join(folderPath, item.name), item))) {
            continue;
          }

          const entry: ListingEntry = { id: parsed.artifactId.toUpperCase(), typeIndex, fileName: item.name };
          const sameId = entriesById.get(entry.id);
          if (sameId === undefined) {
            entriesById.set(entry.id, [entry]);
          } else {
            sameId.push(entry);
          }
          entryCount += 1;
        }
      } finally {
        openDirectory.current = undefined;
        await closeQuietly(directory);
      }
    }

    return { status: 'ok', listing: { generation, entriesById, entryCount } };
  }

  // Whether a directory item with an artifact name is kept. A plain file is kept and a plain directory
  // is not. Anything else the directory item reports (a link, or a type it could not tell) is decided by
  // `lstat`, because on Windows the directory item reports every reparse point as a link while `lstat`
  // reports only symbolic links and junctions. Links are kept so that opening them is refused with
  // `link-refused` instead of the id silently reading as missing.
  private async isListableItem(itemPath: string, item: ListingDirent): Promise<boolean> {
    if (!item.isSymbolicLink()) {
      if (item.isFile()) {
        return true;
      }
      if (item.isDirectory()) {
        return false;
      }
    }

    const stats = await this.lstatIfPresent(itemPath);
    if (stats === undefined) {
      return false;
    }
    return stats.isSymbolicLink() || !stats.isDirectory();
  }

  // `lstat`, with a missing item (or a missing parent) answered as undefined.
  private async lstatIfPresent(itemPath: string): Promise<ListingStats | undefined> {
    try {
      return await this.fs.lstat(itemPath);
    } catch (error) {
      if (isMissingError(error)) {
        return undefined;
      }
      throw error;
    }
  }

  // Keeps what a finished listing tells about later requests: a success goes into the cache, and too many
  // items are remembered for a while. Other failures are not kept, so the next request lists again.
  private keepOutcome(state: SessionState, outcome: ListingOutcome): void {
    if (outcome.status === 'ok') {
      this.storeListing(state.key, outcome.listing);
    } else if (outcome.status === 'too-many-artifacts') {
      state.tooManyUntil = this.now() + this.tooManyTtlMs;
    }
  }

  // The cached listing of a session, marked as the most recently used.
  private getCachedListing(key: string): CompletedListing | undefined {
    const listing = this.cache.get(key);
    if (listing !== undefined) {
      this.cache.delete(key);
      this.cache.set(key, listing);
    }
    return listing;
  }

  // Replaces the cached listing of a session and evicts the least recently used sessions over the limits.
  private storeListing(key: string, listing: CompletedListing): void {
    const previous = this.cache.get(key);
    if (previous !== undefined) {
      if (previous.generation > listing.generation) {
        return;
      }
      this.cache.delete(key);
      this.cachedEntryCount -= previous.entryCount;
    }

    // A listing larger than the whole budget is not stored; the requests waiting for it still get it.
    if (listing.entryCount > this.maxCachedEntries) {
      return;
    }
    this.cache.set(key, listing);
    this.cachedEntryCount += listing.entryCount;

    for (const [oldKey, oldListing] of this.cache) {
      if (this.cachedEntryCount <= this.maxCachedEntries && this.cache.size <= this.maxCachedSessions) {
        break;
      }
      this.cache.delete(oldKey);
      this.cachedEntryCount -= oldListing.entryCount;
    }
  }

  // Remembers that an id did not resolve, unless it already is, and returns the number it is bound to.
  private markUnresolved(state: SessionState, id: string): number {
    this.forgetExpiredMarks(state);
    const existing = state.unresolved.get(id);
    if (existing !== undefined) {
      return existing.generation;
    }

    state.unresolved.set(id, { generation: this.lastGeneration, recordedAt: this.now() });
    while (state.unresolved.size > this.maxUnresolvedPerSession) {
      const oldest = state.unresolved.keys().next();
      if (oldest.done === true) {
        break;
      }
      state.unresolved.delete(oldest.value);
    }
    return this.lastGeneration;
  }

  // Forgets an id once a listing numbered after its mark has answered it.
  private forgetMark(key: string, id: string): void {
    this.states.get(key)?.unresolved.delete(id);
  }

  private forgetExpiredMarks(state: SessionState): void {
    const now = this.now();
    for (const [id, mark] of state.unresolved) {
      if (now - mark.recordedAt >= this.unresolvedTtlMs) {
        state.unresolved.delete(id);
      }
    }
  }

  private isTooMany(state: SessionState): boolean {
    if (state.tooManyUntil === undefined) {
      return false;
    }
    if (this.now() < state.tooManyUntil) {
      return true;
    }
    state.tooManyUntil = undefined;
    return false;
  }

  private stateFor(key: string, base: string, sessionId: string): SessionState {
    let state = this.states.get(key);
    if (state === undefined) {
      state = { key, base, sessionId, running: undefined, unresolved: new Map(), tooManyUntil: undefined };
      this.states.set(key, state);
    }
    return state;
  }

  // Drops the state of a session that has no listing running and nothing left to remember. The marks
  // need no number of their own to survive this: they are compared with the counter shared by all
  // sessions, so a session that comes back starts from correct numbers.
  private dropIfIdle(key: string): void {
    const state = this.states.get(key);
    if (state === undefined || state.running !== undefined) {
      return;
    }
    this.forgetExpiredMarks(state);
    if (state.unresolved.size > 0 || this.isTooMany(state)) {
      return;
    }
    this.states.delete(key);
  }

  // Waits for a listing slot. A released slot passes straight to the oldest waiter.
  private acquireSlot(): Promise<void> {
    if (this.activeListings < this.maxConcurrentListings) {
      this.activeListings += 1;
      return Promise.resolve();
    }
    return new Promise<void>((resolve) => {
      this.slotWaiters.push(resolve);
    });
  }

  private releaseSlot(): void {
    const nextWaiter = this.slotWaiters.shift();
    if (nextWaiter !== undefined) {
      nextWaiter();
      return;
    }
    this.activeListings -= 1;
  }

  // Reports an unexpected exception to the owner. A throwing callback must not turn a listing into a
  // rejection, which every request sharing it would then see.
  private reportUnexpectedError(error: unknown): void {
    try {
      this.onUnexpectedError?.(error);
    } catch {
      // Logging is best effort; the listing has already been answered with `unreadable`.
    }
  }
}

// The key of a session. JSON keeps the parts apart whatever characters they contain.
function sessionKey(base: string, sessionId: string): string {
  return JSON.stringify([base, sessionId]);
}

function lookUp(listing: CompletedListing, id: string): IdResolution {
  const entries = listing.entriesById.get(id);
  if (entries === undefined || entries.length === 0) {
    return { kind: 'missing' };
  }
  if (entries.length > 1) {
    return { kind: 'ambiguous' };
  }
  return { kind: 'found', entry: entries[0] };
}

function kindOf(resolution: IdResolution): ArtifactKind {
  switch (resolution.kind) {
    case 'found':
      return resolution.entry.typeIndex === IMAGE_TYPE_INDEX ? 'image' : 'other';
    case 'missing':
      return 'missing';
    case 'ambiguous':
      return 'ambiguous';
    case 'failed':
      // Not reached: a failed id fails the whole classify before kinds are taken.
      return 'missing';
  }
}

// Waits for a Promise that never rejects, or for the deadline, whichever comes first. Leaving at the
// deadline does not cancel what the Promise stands for.
function untilDeadline<T>(
  promise: Promise<T>,
  deadline: AbortSignal | undefined,
): Promise<T | typeof DEADLINE_REACHED> {
  if (deadline === undefined) {
    return promise;
  }
  if (deadline.aborted) {
    return Promise.resolve(DEADLINE_REACHED);
  }

  return new Promise<T | typeof DEADLINE_REACHED>((resolve) => {
    const onDeadline = (): void => {
      resolve(DEADLINE_REACHED);
    };
    deadline.addEventListener('abort', onDeadline, { once: true });
    void promise.then((value) => {
      deadline.removeEventListener('abort', onDeadline);
      resolve(value);
    });
  });
}

// Closes a directory and ignores the failure of doing so (it may already be closed, or closing may fail
// on a broken file system; either way nothing more can be done about it).
async function closeQuietly(directory: ListingDirectory | undefined): Promise<void> {
  if (directory === undefined) {
    return;
  }
  try {
    await directory.close();
  } catch {
    // See above.
  }
}

function isMissingError(error: unknown): boolean {
  const code = (error as { code?: unknown } | null)?.code;
  return code === 'ENOENT' || code === 'ENOTDIR';
}
