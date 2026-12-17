import path from 'node:path';
import type { Dirent, Stats } from 'node:fs';
import type { PluginServerContext } from '@getpaseo/plugin/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import contribute from '../index.server';
import { AgentRootResolver, type RootResolution } from '../server/agent-root-resolver';
import {
  REQUEST_DEADLINE_MS,
  createArtifactHandlers,
  errorKindOf,
  type ArtifactHandlersOptions,
  type OpenArtifactFile,
  type RootResolverPort,
  type ShrinkImage,
} from '../server/artifact-handlers';
import { ImageCache, imageCacheKey } from '../server/image-cache';
import type { PngByteSource, PngShrinkResult } from '../server/png-stream';
import {
  SessionListing,
  type ListingDirectory,
  type ListingDirent,
  type ListingFileSystem,
  type ListingStats,
} from '../server/session-listing';
import { DEFAULT_ABSOLUTE_LIMIT_MS } from '../server/work-queue';
import { artifactClassify, artifactImage } from '../shared/contracts';

const ID_A = '0123456789ABCDEF0123456789ABCDEF';
const ID_B = 'FEDCBA9876543210FEDCBA9876543210';
const ID_DUMP = 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA';
const SESSION = 'MCP-0123456789abcdef0123456789abcdef';
const AGENT = 'agent-1';

const FAKE_ROOT = path.resolve('/fake-project');
const FAKE_BASE = path.join(FAKE_ROOT, 'Saved', 'UAIP');
const SESSION_PATH = path.join(FAKE_BASE, SESSION);
const CAPTURES = path.join(SESSION_PATH, 'Captures');
const DUMPS = path.join(SESSION_PATH, 'Dumps');

/** A secret-looking path and message that must never reach an answer. */
const PRIVATE_PATH = 'C:\\Users\\someone\\Secret\\Project\\Saved\\UAIP\\x.png';
const PRIVATE_MESSAGE = `EACCES: permission denied, open '${PRIVATE_PATH}'`;

const SMALL_PNG = Buffer.from([0x89, 0x50, 0x4e, 0x47, 1, 2, 3, 4]);

/** Lets the event loop run until `condition` holds, or fails after many turns. Needs a real setImmediate. */
async function waitFor(condition: () => boolean): Promise<void> {
  for (let turn = 0; turn < 1_000; turn += 1) {
    if (condition()) {
      return;
    }
    await new Promise<void>((resolve) => setImmediate(resolve));
  }
  throw new Error('The condition was not met.');
}

/** How a Promise has ended so far, observed without awaiting it. */
interface Tracked<T> {
  settled: boolean;
  value?: T;
}

function track<T>(promise: Promise<T>): Tracked<T> {
  const tracked: Tracked<T> = { settled: false };
  void promise.then((value) => {
    tracked.settled = true;
    tracked.value = value;
  });
  return tracked;
}

function fsError(code: string, message: string = code): Error {
  return Object.assign(new Error(message), { code });
}

// -----------------------------------------------------------------------------------------------------
// A session folder in memory whose reads the test can hold.
// -----------------------------------------------------------------------------------------------------

class FakeListingFileSystem implements ListingFileSystem {
  /** Every path `lstat` was called with, in order. */
  readonly lstatCalls: string[] = [];

  /** Reads currently waiting on a hold. */
  waitingReads = 0;

  private readonly folders = new Map<string, string[]>();
  private readonly holds = new Map<string, Promise<void>>();

  constructor() {
    this.folders.set(SESSION_PATH, ['Captures', 'Dumps']);
    this.folders.set(CAPTURES, []);
    this.folders.set(DUMPS, []);
  }

  addFile(folder: string, fileName: string): void {
    this.folders.get(folder)?.push(fileName);
  }

  removeFile(folder: string, fileName: string): void {
    const names = this.folders.get(folder);
    if (names !== undefined) {
      this.folders.set(
        folder,
        names.filter((name) => name !== fileName),
      );
    }
  }

  /** Holds every read of the folder until the returned function is called. */
  hold(folder: string): () => void {
    let release: () => void = () => undefined;
    this.holds.set(
      folder,
      new Promise<void>((resolve) => {
        release = resolve;
      }),
    );
    return () => {
      this.holds.delete(folder);
      release();
    };
  }

  /** How many listings of the session have started: each one begins with `lstat` of the session folder. */
  get listingCount(): number {
    return this.lstatCalls.filter((calledPath) => calledPath === SESSION_PATH).length;
  }

  async lstat(itemPath: string): Promise<ListingStats> {
    this.lstatCalls.push(itemPath);
    const isFolder = this.folders.has(itemPath);
    const parent = this.folders.get(path.dirname(itemPath));
    if (!isFolder && !(parent?.includes(path.basename(itemPath)) ?? false)) {
      throw fsError('ENOENT');
    }
    return { isSymbolicLink: () => false, isDirectory: () => isFolder };
  }

  async opendir(folder: string): Promise<ListingDirectory> {
    const names = this.folders.get(folder);
    if (names === undefined) {
      throw fsError('ENOENT');
    }
    const snapshot = [...names];
    let index = 0;
    return {
      read: async (): Promise<ListingDirent | null> => {
        const gate = this.holds.get(folder);
        if (gate !== undefined) {
          this.waitingReads += 1;
          await gate;
          this.waitingReads -= 1;
        }
        if (index >= snapshot.length) {
          return null;
        }
        const name = snapshot[index];
        index += 1;
        return { name, isFile: () => true, isDirectory: () => false, isSymbolicLink: () => false };
      },
      close: async () => undefined,
    };
  }
}

// -----------------------------------------------------------------------------------------------------
// Opening and shrinking, replaced so the test decides what they return and when.
// -----------------------------------------------------------------------------------------------------

const FAKE_SOURCE: PngByteSource = {
  read: async () => ({ bytesRead: 0 }),
};

/** A replacement for opening a file: records the paths and hands the fake source to `use`. */
function fakeOpenFile(opened: string[]): OpenArtifactFile {
  return async (_base, filePath, use) => {
    opened.push(filePath);
    return { status: 'ok', value: await use(FAKE_SOURCE, SMALL_PNG.length) };
  };
}

/** A shrink whose result the test decides, either at once or later. */
interface ControlledShrink {
  fn: ShrinkImage;
  calls: number;
  signals: AbortSignal[];
  finish(result: PngShrinkResult): void;
  fail(error: unknown): void;
}

function controlledShrink(): ControlledShrink {
  let finishShrink: (result: PngShrinkResult) => void = () => undefined;
  let failShrink: (error: unknown) => void = () => undefined;
  const control: ControlledShrink = {
    calls: 0,
    signals: [],
    fn: (_source, _size, _variant, signal) => {
      control.calls += 1;
      control.signals.push(signal);
      return new Promise<PngShrinkResult>((resolve, reject) => {
        finishShrink = resolve;
        failShrink = reject;
        // A stop by the absolute limit ends the work the way the real decoder does.
        signal.addEventListener('abort', () => resolve({ status: 'aborted' }), { once: true });
      });
    },
    finish: (result) => finishShrink(result),
    fail: (error) => failShrink(error),
  };
  return control;
}

/** A shrink that answers at once. */
function immediateShrink(result: PngShrinkResult): ShrinkImage & { calls: number } {
  const shrink = Object.assign(
    async (): Promise<PngShrinkResult> => {
      shrink.calls += 1;
      return result;
    },
    { calls: 0 },
  );
  return shrink;
}

function okRoot(): RootResolverPort & { calls: number } {
  const resolver = {
    calls: 0,
    resolve: async (): Promise<RootResolution> => {
      resolver.calls += 1;
      return { status: 'ok', root: FAKE_ROOT, base: FAKE_BASE };
    },
  };
  return resolver;
}

/** The parts of one test's handlers, with the log lines they wrote. */
interface Harness {
  fake: FakeListingFileSystem;
  listing: SessionListing;
  cache: ImageCache;
  opened: string[];
  logLines: string[];
  handlers: ReturnType<typeof createArtifactHandlers>;
}

function harness(overrides: Partial<ArtifactHandlersOptions> = {}): Harness {
  const fake = new FakeListingFileSystem();
  const listing = new SessionListing({ fs: fake });
  const cache = new ImageCache();
  const opened: string[] = [];
  const logLines: string[] = [];
  const handlers = createArtifactHandlers({
    resolver: okRoot(),
    listing,
    cache,
    openFile: fakeOpenFile(opened),
    shrink: immediateShrink({ status: 'ok', png: SMALL_PNG, width: 4, height: 2 }),
    log: (line) => logLines.push(line),
    ...overrides,
  });
  return { fake, listing, cache, opened, logLines, handlers };
}

function imageInput(artifactId: string, variant: 'thumbnail' | 'preview' = 'thumbnail') {
  return { agentId: AGENT, sessionId: SESSION, artifactId, variant } as const;
}

function classifyInput(artifactIds: string[]) {
  return { agentId: AGENT, sessionId: SESSION, artifactIds };
}

beforeEach(() => {
  // setImmediate stays real: the listing yields with it and `waitFor` turns the event loop with it.
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] });
  vi.setSystemTime(0);
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('the image handler', () => {
  it('answers a listed capture with the shrunk PNG as base64, in the shape of the contract', async () => {
    const { fake, opened, handlers } = harness();
    fake.addFile(CAPTURES, `CaptureActiveWindowImage-${ID_A}.png`);

    const output = await handlers.image(imageInput(ID_A));

    expect(output).toEqual({
      status: 'ok',
      mimeType: 'image/png',
      dataBase64: SMALL_PNG.toString('base64'),
      width: 4,
      height: 2,
    });
    expect(artifactImage.output.parse(output)).toEqual(output);
    expect(opened).toEqual([path.join(CAPTURES, `CaptureActiveWindowImage-${ID_A}.png`)]);
  });

  it('upper-cases the id, so a lower-case request and an upper-case one share the cached output', async () => {
    const shrink = immediateShrink({ status: 'ok', png: SMALL_PNG, width: 4, height: 2 });
    const { fake, cache, handlers } = harness({ shrink });
    fake.addFile(CAPTURES, `CaptureActiveWindowImage-${ID_A}.png`);

    expect((await handlers.image(imageInput(ID_A.toLowerCase()))).status).toBe('ok');
    expect((await handlers.image(imageInput(ID_A))).status).toBe('ok');

    expect(shrink.calls).toBe(1);
    expect(cache.get(imageCacheKey(FAKE_BASE, SESSION, ID_A, 'thumbnail'))).toBeDefined();
  });

  it('answers from the output cache without listing the session again', async () => {
    const { fake, handlers } = harness();
    fake.addFile(CAPTURES, `CaptureActiveWindowImage-${ID_A}.png`);
    await handlers.image(imageInput(ID_A));
    const listingsBefore = fake.lstatCalls.length;

    expect((await handlers.image(imageInput(ID_A))).status).toBe('ok');
    expect(fake.lstatCalls.length).toBe(listingsBefore);
  });

  it('keeps the two variants apart', async () => {
    const shrink = immediateShrink({ status: 'ok', png: SMALL_PNG, width: 4, height: 2 });
    const { fake, handlers } = harness({ shrink });
    fake.addFile(CAPTURES, `CaptureActiveWindowImage-${ID_A}.png`);

    await handlers.image(imageInput(ID_A, 'thumbnail'));
    await handlers.image(imageInput(ID_A, 'preview'));
    expect(shrink.calls).toBe(2);
  });

  it('answers not-image for an artifact stored outside Captures, without opening it', async () => {
    const { fake, opened, handlers } = harness();
    fake.addFile(DUMPS, `DumpWidgetTree-${ID_DUMP}.json`);

    expect(await handlers.image(imageInput(ID_DUMP))).toEqual({ status: 'not-image' });
    expect(opened).toEqual([]);
  });

  it('passes the status of opening the file through', async () => {
    const openFile: OpenArtifactFile = async () => ({ status: 'link-refused' });
    const { fake, handlers } = harness({ openFile });
    fake.addFile(CAPTURES, `CaptureActiveWindowImage-${ID_A}.png`);

    expect(await handlers.image(imageInput(ID_A))).toEqual({ status: 'link-refused' });
  });

  it('passes the status of the decoder through and maps a stop by the signal to timed-out', async () => {
    for (const [result, expected] of [
      [{ status: 'corrupt' }, 'corrupt'],
      [{ status: 'unsupported' }, 'unsupported'],
      [{ status: 'too-large' }, 'too-large'],
      [{ status: 'aborted' }, 'timed-out'],
    ] as const) {
      const { fake, handlers } = harness({ shrink: immediateShrink(result) });
      fake.addFile(CAPTURES, `CaptureActiveWindowImage-${ID_A}.png`);
      expect(await handlers.image(imageInput(ID_A))).toEqual({ status: expected });
    }
  });

  it('does not cache a failure, so the next request decodes again', async () => {
    const shrink = immediateShrink({ status: 'corrupt' });
    const { fake, cache, handlers } = harness({ shrink });
    fake.addFile(CAPTURES, `CaptureActiveWindowImage-${ID_A}.png`);

    await handlers.image(imageInput(ID_A));
    await handlers.image(imageInput(ID_A));
    expect(shrink.calls).toBe(2);
    expect(cache.cachedCount).toBe(0);
  });

  it('passes a failure of the root resolution through', async () => {
    const resolver: RootResolverPort = { resolve: async () => ({ status: 'project-not-found' }) };
    const { handlers } = harness({ resolver });
    expect(await handlers.image(imageInput(ID_A))).toEqual({ status: 'project-not-found' });
  });
});

describe('the request deadline', () => {
  it('uses 15 seconds for a thumbnail and classify and 12 seconds for a preview', () => {
    expect(REQUEST_DEADLINE_MS).toEqual({ thumbnail: 15_000, preview: 12_000, classify: 15_000 });
  });

  it('answers busy at the deadline, finishes the work anyway, and the next request hits the cache', async () => {
    const shrink = controlledShrink();
    const { fake, cache, handlers } = harness({ shrink: shrink.fn });
    fake.addFile(CAPTURES, `CaptureActiveWindowImage-${ID_A}.png`);

    const first = track(handlers.image(imageInput(ID_A)));
    await waitFor(() => shrink.calls === 1);

    await vi.advanceTimersByTimeAsync(REQUEST_DEADLINE_MS.thumbnail - 1);
    expect(first.settled).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    await waitFor(() => first.settled);
    expect(first.value).toEqual({ status: 'busy' });

    // Nobody waits any more, yet the work ends and its result is stored.
    shrink.finish({ status: 'ok', png: SMALL_PNG, width: 4, height: 2 });
    await waitFor(() => cache.cachedCount === 1);

    const listingsBefore = fake.listingCount;
    const retry = await handlers.image(imageInput(ID_A));
    expect(retry.status).toBe('ok');
    expect(shrink.calls).toBe(1);
    expect(fake.listingCount).toBe(listingsBefore);
  });

  it('gives a preview request 12 seconds', async () => {
    const shrink = controlledShrink();
    const { fake, handlers } = harness({ shrink: shrink.fn });
    fake.addFile(CAPTURES, `CaptureActiveWindowImage-${ID_A}.png`);

    const request = track(handlers.image(imageInput(ID_A, 'preview')));
    await waitFor(() => shrink.calls === 1);
    await vi.advanceTimersByTimeAsync(REQUEST_DEADLINE_MS.preview - 1);
    expect(request.settled).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    await waitFor(() => request.settled);
    expect(request.value).toEqual({ status: 'busy' });
    shrink.finish({ status: 'corrupt' });
  });

  it('settles a deleted id as not-found within the retries of a slow listing, without listing again', async () => {
    const { fake, listing, handlers } = harness();
    const release = fake.hold(CAPTURES);

    // The first request reaches its deadline while the listing it started is still running.
    const first = track(handlers.image(imageInput(ID_B)));
    await waitFor(() => fake.waitingReads > 0);
    await vi.advanceTimersByTimeAsync(REQUEST_DEADLINE_MS.thumbnail);
    await waitFor(() => first.settled);
    expect(first.value).toEqual({ status: 'busy' });

    // The automatic retry joins the same listing instead of starting another one.
    const retry = track(handlers.image(imageInput(ID_B)));
    await vi.advanceTimersByTimeAsync(REQUEST_DEADLINE_MS.thumbnail);
    await waitFor(() => retry.settled);
    expect(retry.value).toEqual({ status: 'busy' });
    expect(fake.listingCount).toBe(1);

    // The listing ends with nobody waiting and is cached; the next retry settles the id from it.
    release();
    await waitFor(() => listing.getStats().cachedSessions === 1);
    expect(await handlers.image(imageInput(ID_B))).toEqual({ status: 'not-found' });
    expect(fake.listingCount).toBe(1);
  });

  it('answers busy, not agent-unavailable, when the shared root resolution outlasts the deadline', async () => {
    const resolver = new AgentRootResolver({
      refreshAgent: async () => ({ agent: { cwd: path.join(FAKE_ROOT, 'Source') } }),
      homedir: () => path.resolve('/home-of-nobody'),
      // The walk up the folders never ends, like a stuck network drive.
      opendir: () => new Promise<AsyncIterable<Dirent> & { close(): Promise<void> }>(() => undefined),
      lstat: () => Promise.reject(fsError('ENOENT')) as Promise<Stats>,
    });
    const { handlers, logLines } = harness({ resolver });

    const image = track(handlers.image(imageInput(ID_A)));
    const classify = track(handlers.classify(classifyInput([ID_A])));
    await vi.advanceTimersByTimeAsync(REQUEST_DEADLINE_MS.thumbnail);
    await waitFor(() => image.settled && classify.settled);

    expect(image.value).toEqual({ status: 'busy' });
    expect(classify.value).toEqual({ status: 'busy' });
    expect(logLines.some((line) => line.includes('status=busy'))).toBe(true);
  });
});

describe('the absolute limit of the work', () => {
  it('remembers a key stopped by the absolute limit and answers timed-out for it for 60 seconds', async () => {
    const shrink = controlledShrink();
    const { fake, handlers } = harness({ shrink: shrink.fn });
    fake.addFile(CAPTURES, `CaptureActiveWindowImage-${ID_A}.png`);

    const first = track(handlers.image(imageInput(ID_A)));
    await waitFor(() => shrink.calls === 1);
    await vi.advanceTimersByTimeAsync(REQUEST_DEADLINE_MS.thumbnail);
    await waitFor(() => first.settled);
    expect(first.value).toEqual({ status: 'busy' });

    // The default queue stops the work at its absolute limit and records the key in the cache's memory.
    await vi.advanceTimersByTimeAsync(DEFAULT_ABSOLUTE_LIMIT_MS - REQUEST_DEADLINE_MS.thumbnail);
    expect(shrink.signals[0].aborted).toBe(true);

    const listingsBefore = fake.listingCount;
    expect(await handlers.image(imageInput(ID_A))).toEqual({ status: 'timed-out' });
    expect(shrink.calls).toBe(1);
    expect(fake.listingCount).toBe(listingsBefore);

    // Once the memory has expired the work is tried again.
    await vi.advanceTimersByTimeAsync(60_000);
    const again = track(handlers.image(imageInput(ID_A)));
    await waitFor(() => shrink.calls === 2);
    shrink.finish({ status: 'ok', png: SMALL_PNG, width: 4, height: 2 });
    await waitFor(() => again.settled);
    expect(again.value?.status).toBe('ok');
  });

  it('looks at the timed-out memory again after a slow lookup, right before queueing', async () => {
    const shrink = controlledShrink();
    const filePath = path.join(CAPTURES, `CaptureActiveWindowImage-${ID_A}.png`);
    let lookups = 0;
    let releaseSecondLookup: () => void = () => undefined;
    const secondLookupGate = new Promise<void>((resolve) => {
      releaseSecondLookup = resolve;
    });
    const listing = {
      findImage: async () => {
        lookups += 1;
        if (lookups > 1) {
          await secondLookupGate;
        }
        return { status: 'ok' as const, entry: { id: ID_A, typeIndex: 0, fileName: path.basename(filePath) }, path: filePath };
      },
      classify: async () => ({ status: 'not-found' as const }),
    };
    const { handlers } = harness({ shrink: shrink.fn, listing });

    const first = track(handlers.image(imageInput(ID_A)));
    await waitFor(() => shrink.calls === 1);
    await vi.advanceTimersByTimeAsync(REQUEST_DEADLINE_MS.thumbnail);
    await waitFor(() => first.settled);

    // A second request passes the early check, then waits in its lookup while the absolute limit stops the work.
    await vi.advanceTimersByTimeAsync(DEFAULT_ABSOLUTE_LIMIT_MS - REQUEST_DEADLINE_MS.thumbnail - 5_000);
    const second = track(handlers.image(imageInput(ID_A)));
    await waitFor(() => lookups === 2);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(shrink.signals[0].aborted).toBe(true);

    releaseSecondLookup();
    await waitFor(() => second.settled);
    expect(second.value).toEqual({ status: 'timed-out' });
    expect(shrink.calls).toBe(1);
  });
});

describe('the classify handler', () => {
  it('answers each id in the order asked, with the id exactly as it was asked, in the shape of the contract', async () => {
    const shrink = immediateShrink({ status: 'ok', png: SMALL_PNG, width: 4, height: 2 });
    const { fake, opened, handlers } = harness({ shrink });
    fake.addFile(CAPTURES, `CaptureActiveWindowImage-${ID_A}.png`);
    fake.addFile(DUMPS, `DumpWidgetTree-${ID_DUMP}.json`);

    const asked = [ID_A.toLowerCase(), ID_DUMP, ID_B];
    const output = await handlers.classify(classifyInput(asked));

    expect(output).toEqual({
      status: 'ok',
      entries: [
        { artifactId: ID_A.toLowerCase(), kind: 'image' },
        { artifactId: ID_DUMP, kind: 'other' },
        { artifactId: ID_B, kind: 'missing' },
      ],
    });
    expect(artifactClassify.output.parse(output)).toEqual(output);
    expect(opened).toEqual([]);
    expect(shrink.calls).toBe(0);
  });

  it('answers the failure of the whole listing as one status', async () => {
    const { handlers } = harness();
    const input = { agentId: AGENT, sessionId: 'MCP-no-such-session', artifactIds: [ID_A] };
    expect(await handlers.classify(input)).toEqual({ status: 'not-found' });
  });

  it('answers busy at the deadline while the listing runs on', async () => {
    const { fake, listing, handlers } = harness();
    fake.addFile(CAPTURES, `CaptureActiveWindowImage-${ID_A}.png`);
    const release = fake.hold(CAPTURES);

    const request = track(handlers.classify(classifyInput([ID_A])));
    await waitFor(() => fake.waitingReads > 0);
    await vi.advanceTimersByTimeAsync(REQUEST_DEADLINE_MS.classify);
    await waitFor(() => request.settled);
    expect(request.value).toEqual({ status: 'busy' });

    release();
    await waitFor(() => listing.getStats().cachedSessions === 1);
    expect(await handlers.classify(classifyInput([ID_A]))).toEqual({
      status: 'ok',
      entries: [{ artifactId: ID_A, kind: 'image' }],
    });
    expect(fake.listingCount).toBe(1);
  });
});

describe('exceptions', () => {
  /** Neither the exception text nor any path may appear anywhere in an answer. */
  function expectNothingPrivate(output: unknown): void {
    const text = JSON.stringify(output);
    expect(text).not.toContain(PRIVATE_PATH);
    expect(text).not.toContain('Secret');
    expect(text).not.toContain('permission denied');
    expect(text).not.toContain(FAKE_BASE.replace(/\\/g, '\\\\'));
    expect(Object.keys(output as object)).toEqual(['status']);
  }

  it('maps a read error while decoding to unreadable, and keeps its text and path out of the answer and the log', async () => {
    const shrink: ShrinkImage = async () => {
      throw fsError('EACCES', PRIVATE_MESSAGE);
    };
    const { fake, handlers, logLines } = harness({ shrink });
    fake.addFile(CAPTURES, `CaptureActiveWindowImage-${ID_A}.png`);

    const output = await handlers.image(imageInput(ID_A));
    expect(output).toEqual({ status: 'unreadable' });
    expectNothingPrivate(output);

    expect(logLines).toHaveLength(1);
    expect(logLines[0]).toContain(`agent=${AGENT}`);
    expect(logLines[0]).toContain(`id=${ID_A}`);
    expect(logLines[0]).toContain('status=unreadable');
    expect(logLines[0]).toContain('error=Error:EACCES');
    expect(logLines[0]).not.toContain(PRIVATE_PATH);
    expect(logLines[0]).not.toContain('permission denied');
    expect(logLines[0]).not.toContain(FAKE_BASE);
  });

  it('maps a file that disappeared while decoding to not-found', async () => {
    const shrink: ShrinkImage = async () => {
      throw fsError('ENOENT', `ENOENT: no such file or directory, open '${PRIVATE_PATH}'`);
    };
    const { fake, handlers } = harness({ shrink });
    fake.addFile(CAPTURES, `CaptureActiveWindowImage-${ID_A}.png`);

    const output = await handlers.image(imageInput(ID_A));
    expect(output).toEqual({ status: 'not-found' });
    expectNothingPrivate(output);
  });

  it('answers unreadable instead of rejecting when any step throws unexpectedly', async () => {
    const throwingResolver: RootResolverPort = {
      resolve: async () => {
        throw new TypeError(PRIVATE_MESSAGE);
      },
    };
    const throwingListing = {
      findImage: async () => {
        throw new RangeError(PRIVATE_MESSAGE);
      },
      classify: async () => {
        throw new RangeError(PRIVATE_MESSAGE);
      },
    };
    const throwingOpen: OpenArtifactFile = async () => {
      throw new Error(PRIVATE_MESSAGE);
    };

    const cases: Array<Partial<ArtifactHandlersOptions>> = [
      { resolver: throwingResolver },
      { listing: throwingListing },
      { openFile: throwingOpen },
    ];
    for (const overrides of cases) {
      const { fake, handlers, logLines } = harness(overrides);
      fake.addFile(CAPTURES, `CaptureActiveWindowImage-${ID_A}.png`);

      const image = await handlers.image(imageInput(ID_A));
      const classify = await handlers.classify(classifyInput([ID_A]));
      for (const output of [image, classify]) {
        if (output.status !== 'ok') {
          expect(output).toEqual({ status: 'unreadable' });
          expectNothingPrivate(output);
        }
      }
      for (const line of logLines) {
        expect(line).not.toContain(PRIVATE_PATH);
        expect(line).not.toContain('permission denied');
      }
    }
  });

  it('answers even when writing the log line throws', async () => {
    const { handlers } = harness({
      resolver: { resolve: async () => ({ status: 'project-not-found' }) },
      log: () => {
        throw new Error('the log is gone');
      },
    });
    expect(await handlers.image(imageInput(ID_A))).toEqual({ status: 'project-not-found' });
  });

  it('describes an exception by its class name and code only', () => {
    expect(errorKindOf(fsError('EPERM', PRIVATE_MESSAGE))).toBe('Error:EPERM');
    expect(errorKindOf(new TypeError(PRIVATE_MESSAGE))).toBe('TypeError');
    expect(errorKindOf(PRIVATE_MESSAGE)).toBe('string');
    expect(errorKindOf(undefined)).toBe('undefined');
    expect(errorKindOf(Object.assign(new Error('x'), { name: `Bad ${PRIVATE_PATH}` }))).not.toContain('\\');
  });
});

describe('the server registration', () => {
  it('registers both RPCs and asks Paseo for the agent through the API of the call', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => undefined);
    const registered = new Map<string, (input: unknown, context: unknown) => unknown>();
    const server = {
      handle: (contract: { name: string }, handler: (input: unknown, context: unknown) => unknown) => {
        registered.set(contract.name, handler);
      },
    } as unknown as PluginServerContext;

    const cleanup = contribute(server);
    expect([...registered.keys()].sort()).toEqual([artifactClassify.name, artifactImage.name].sort());

    const refreshed: string[] = [];
    const context = {
      paseo: {
        agents: {
          ref: (agentId: string) => ({
            refresh: async () => {
              refreshed.push(agentId);
              return { agent: { cwd: null } };
            },
          }),
        },
      },
    };

    const image = registered.get(artifactImage.name);
    const classify = registered.get(artifactClassify.name);
    expect(await image?.(imageInput(ID_A), context)).toEqual({ status: 'agent-unavailable' });
    expect(await classify?.(classifyInput([ID_A]), context)).toEqual({ status: 'agent-unavailable' });
    expect(refreshed).toEqual([AGENT, AGENT]);
    cleanup();
  });
});
