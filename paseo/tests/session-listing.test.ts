import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  ARTIFACT_TYPE_FOLDERS,
  DEFAULT_LISTING_TIME_LIMIT_MS,
  DEFAULT_MAX_CACHED_ENTRIES,
  DEFAULT_MAX_CONCURRENT_LISTINGS,
  DEFAULT_MAX_LISTED_ITEMS,
  DEFAULT_MAX_UNRESOLVED_PER_SESSION,
  DEFAULT_TOO_MANY_TTL_MS,
  DEFAULT_UNRESOLVED_TTL_MS,
  IMAGE_TYPE_INDEX,
  ITEMS_PER_YIELD,
  SessionListing,
  entryPath,
  parseArtifactFileName,
  type ListingDirectory,
  type ListingDirent,
  type ListingFileSystem,
  type ListingStats,
} from '../server/session-listing';

const ID_A = '0123456789ABCDEF0123456789ABCDEF';
const ID_B = 'FEDCBA9876543210FEDCBA9876543210';
const ID_C = 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA';
const ID_D = 'BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB';
const SESSION = 'MCP-0123456789abcdef0123456789abcdef';
const OTHER_SESSION = 'MCP-ffffffffffffffffffffffffffffffff';

/** Makes the 32-digit id with the given number in its last digits. */
function numberedId(value: number): string {
  return value.toString(16).toUpperCase().padStart(32, '0');
}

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

// -----------------------------------------------------------------------------------------------------
// A file system in memory whose reads the test can hold, hang or fail.
// -----------------------------------------------------------------------------------------------------

type FakeKind = 'dir' | 'file' | 'link';

/** How a directory item reports itself, which may differ from what `lstat` says about it. */
type FakeDirentKind = 'file' | 'dir' | 'link' | 'unknown';

interface FakeChild {
  name: string;
  direntKind: FakeDirentKind;
}

function missingError(code: string): Error {
  return Object.assign(new Error(code), { code });
}

class FakeFileSystem implements ListingFileSystem {
  /** Every path `lstat` was called with, in order. */
  readonly lstatCalls: string[] = [];

  /** Every folder whose directory handle was closed, in order. */
  readonly closedFolders: string[] = [];

  /** Reads currently waiting on a hold or a hang. */
  waitingReads = 0;

  private readonly kinds = new Map<string, FakeKind>();
  private readonly children = new Map<string, FakeChild[]>();
  private readonly holds = new Map<string, Promise<void>>();
  private readonly hangingFolders = new Set<string>();
  private readonly opendirErrors = new Map<string, string>();

  addDir(dirPath: string): void {
    this.addNode(dirPath, 'dir', 'dir');
    if (!this.children.has(dirPath)) {
      this.children.set(dirPath, []);
    }
  }

  addFile(filePath: string, direntKind: FakeDirentKind = 'file'): void {
    this.addNode(filePath, 'file', direntKind);
  }

  addLink(linkPath: string): void {
    this.addNode(linkPath, 'link', 'link');
  }

  /** Adds many file names that only the folder knows about (for counting; `lstat` does not see them). */
  addNames(dirPath: string, names: string[]): void {
    const list = this.children.get(dirPath);
    if (list === undefined) {
      throw new Error(`No folder ${dirPath}`);
    }
    for (const name of names) {
      list.push({ name, direntKind: 'file' });
    }
  }

  /** Holds every read of the folder until the returned function is called. */
  hold(dirPath: string): () => void {
    let release: () => void = () => undefined;
    this.holds.set(
      dirPath,
      new Promise<void>((resolve) => {
        release = resolve;
      }),
    );
    return () => {
      this.holds.delete(dirPath);
      release();
    };
  }

  /** Makes every read of the folder never return, like a stuck network drive. */
  hang(dirPath: string): void {
    this.hangingFolders.add(dirPath);
  }

  failOpendir(dirPath: string, code: string): void {
    this.opendirErrors.set(dirPath, code);
  }

  /** How many listings of the session have started: each one begins with `lstat` of the session folder. */
  listingsOf(sessionPath: string): number {
    return this.lstatCalls.filter((calledPath) => calledPath === sessionPath).length;
  }

  async lstat(itemPath: string): Promise<ListingStats> {
    this.lstatCalls.push(itemPath);
    const kind = this.kinds.get(itemPath);
    if (kind === undefined) {
      throw missingError('ENOENT');
    }
    return {
      isSymbolicLink: () => kind === 'link',
      isDirectory: () => kind === 'dir',
    };
  }

  async opendir(dirPath: string): Promise<ListingDirectory> {
    const errorCode = this.opendirErrors.get(dirPath);
    if (errorCode !== undefined) {
      throw missingError(errorCode);
    }
    const list = this.children.get(dirPath);
    if (list === undefined) {
      throw missingError('ENOENT');
    }

    // Like a real directory, a file added after the folder was opened may be missed by this handle.
    const snapshot = [...list];
    let index = 0;
    return {
      read: async (): Promise<ListingDirent | null> => {
        if (this.hangingFolders.has(dirPath)) {
          this.waitingReads += 1;
          await new Promise<void>(() => undefined);
        }
        const gate = this.holds.get(dirPath);
        if (gate !== undefined) {
          this.waitingReads += 1;
          await gate;
          this.waitingReads -= 1;
        }
        if (index >= snapshot.length) {
          return null;
        }
        const child = snapshot[index];
        index += 1;
        return {
          name: child.name,
          isFile: () => child.direntKind === 'file',
          isDirectory: () => child.direntKind === 'dir',
          isSymbolicLink: () => child.direntKind === 'link',
        };
      },
      close: async () => {
        this.closedFolders.push(dirPath);
      },
    };
  }

  private addNode(itemPath: string, kind: FakeKind, direntKind: FakeDirentKind): void {
    this.kinds.set(itemPath, kind);
    const parent = path.dirname(itemPath);
    const list = this.children.get(parent);
    if (list !== undefined && !list.some((child) => child.name === path.basename(itemPath))) {
      list.push({ name: path.basename(itemPath), direntKind });
    }
  }
}

const FAKE_BASE = path.resolve('/fake-project/Saved/UAIP');

/** A fake session folder with the Captures and Dumps type folders. */
function fakeSession(fake: FakeFileSystem, sessionId = SESSION): { sessionPath: string; captures: string } {
  const sessionPath = path.join(FAKE_BASE, sessionId);
  fake.addDir(FAKE_BASE);
  fake.addDir(sessionPath);
  fake.addDir(path.join(sessionPath, 'Captures'));
  fake.addDir(path.join(sessionPath, 'Dumps'));
  return { sessionPath, captures: path.join(sessionPath, 'Captures') };
}

// -----------------------------------------------------------------------------------------------------
// A real folder tree in a temporary directory.
// -----------------------------------------------------------------------------------------------------

let scratch: string;
let base: string;

beforeEach(() => {
  scratch = fs.mkdtempSync(path.join(os.tmpdir(), 'uaip-session-listing-'));
  const uaip = path.join(scratch, 'Project', 'Saved', 'UAIP');
  fs.mkdirSync(uaip, { recursive: true });
  base = fs.realpathSync.native(uaip);
});

afterEach(() => {
  vi.useRealTimers();
  // rmSync removes a junction itself without following it into the target.
  fs.rmSync(scratch, { recursive: true, force: true });
});

/** Writes an artifact file under `<base>/<session>/<folder>/` and returns its path. */
function writeArtifact(folder: string, fileName: string, sessionId = SESSION): string {
  const folderPath = path.join(base, sessionId, folder);
  fs.mkdirSync(folderPath, { recursive: true });
  const filePath = path.join(folderPath, fileName);
  fs.writeFileSync(filePath, 'x');
  return filePath;
}

describe('limits and names', () => {
  it('uses the fixed limits by default', () => {
    expect(DEFAULT_MAX_LISTED_ITEMS).toBe(20_000);
    expect(DEFAULT_LISTING_TIME_LIMIT_MS).toBe(60_000);
    expect(DEFAULT_MAX_CONCURRENT_LISTINGS).toBe(2);
    expect(DEFAULT_MAX_CACHED_ENTRIES).toBe(100_000);
    expect(DEFAULT_UNRESOLVED_TTL_MS).toBe(120_000);
    expect(DEFAULT_MAX_UNRESOLVED_PER_SESSION).toBe(1_024);
    expect(DEFAULT_TOO_MANY_TTL_MS).toBe(30_000);
    expect(ITEMS_PER_YIELD).toBe(1_024);
  });

  it('searches the same six type folders as UAIP, in the same order, with images first', () => {
    expect([...ARTIFACT_TYPE_FOLDERS]).toEqual(['Captures', 'Dumps', 'Logs', 'Reports', 'Bundles', 'Traces']);
    expect(ARTIFACT_TYPE_FOLDERS[IMAGE_TYPE_INDEX]).toBe('Captures');
  });

  it('splits a stored file name the way UAIP does', () => {
    expect(parseArtifactFileName(`CaptureActiveWindowImage-${ID_A}.png`)).toEqual({
      commandName: 'CaptureActiveWindowImage',
      artifactId: ID_A,
      extension: 'png',
    });
    // The id is taken after the last '-', so a command name may contain '-' itself.
    expect(parseArtifactFileName(`My-Command_1-${ID_A}.json`)?.commandName).toBe('My-Command_1');
    expect(parseArtifactFileName(`Capture-${ID_A.toLowerCase()}.PNG`)?.extension).toBe('PNG');
  });

  it('refuses names UAIP would not parse', () => {
    // A second extension makes "bak" the extension and the id check fail.
    expect(parseArtifactFileName(`Capture-${ID_A}.png.bak`)).toBeNull();
    expect(parseArtifactFileName(`Capture-${ID_A}`)).toBeNull();
    expect(parseArtifactFileName(`Capture-${ID_A}.`)).toBeNull();
    expect(parseArtifactFileName(`${ID_A}.png`)).toBeNull();
    expect(parseArtifactFileName(`-${ID_A}.png`)).toBeNull();
    expect(parseArtifactFileName(`Capture-${ID_A.slice(1)}.png`)).toBeNull();
    expect(parseArtifactFileName(`Capture-${ID_A}0.png`)).toBeNull();
    expect(parseArtifactFileName(`Capture-${'G'.repeat(32)}.png`)).toBeNull();
    expect(parseArtifactFileName(`Cap ture-${ID_A}.png`)).toBeNull();
    expect(parseArtifactFileName(`Capture-${ID_A}.p g`)).toBeNull();
  });
});

describe('finding a file in one session', () => {
  it('finds an image in Captures and builds its path from the parts', async () => {
    const filePath = writeArtifact('Captures', `CaptureActiveWindowImage-${ID_A}.png`);
    const listing = new SessionListing();
    const result = await listing.findImage(base, SESSION, ID_A);
    expect(result.status).toBe('ok');
    if (result.status === 'ok') {
      expect(result.entry).toEqual({
        id: ID_A,
        typeIndex: IMAGE_TYPE_INDEX,
        fileName: `CaptureActiveWindowImage-${ID_A}.png`,
      });
      expect(result.path).toBe(filePath);
      expect(entryPath(base, SESSION, result.entry)).toBe(filePath);
    }
  });

  it('matches the id without regard to case', async () => {
    writeArtifact('Captures', `Capture-${ID_A.toLowerCase()}.png`);
    const listing = new SessionListing();
    expect((await listing.findImage(base, SESSION, ID_A)).status).toBe('ok');
    expect((await listing.findImage(base, SESSION, ID_A.toLowerCase())).status).toBe('ok');
  });

  it('answers not-found when the session has no file with the id', async () => {
    writeArtifact('Captures', `Capture-${ID_B}.png`);
    const listing = new SessionListing();
    expect(await listing.findImage(base, SESSION, ID_A)).toEqual({ status: 'not-found' });
  });

  it('answers ambiguous when two files in the session carry the same id', async () => {
    writeArtifact('Captures', `Capture-${ID_A}.png`);
    writeArtifact('Dumps', `Dump-${ID_A}.json`);
    const listing = new SessionListing();
    expect(await listing.findImage(base, SESSION, ID_A)).toEqual({ status: 'ambiguous' });
    expect(await listing.classify(base, SESSION, [ID_A])).toEqual({
      status: 'ok',
      entries: [{ artifactId: ID_A, kind: 'ambiguous' }],
    });
  });

  it('answers not-image for a file outside Captures', async () => {
    writeArtifact('Dumps', `DumpWidgetTree-${ID_A}.png`);
    const listing = new SessionListing();
    expect(await listing.findImage(base, SESSION, ID_A)).toEqual({ status: 'not-image' });
  });

  it('lists a .PNG file with an upper-case extension (the open step decides it is a PNG)', async () => {
    writeArtifact('Captures', `Capture-${ID_A}.PNG`);
    const listing = new SessionListing();
    const result = await listing.findImage(base, SESSION, ID_A);
    expect(result.status).toBe('ok');
    expect(result.status === 'ok' ? result.entry.fileName : '').toBe(`Capture-${ID_A}.PNG`);
  });

  it('skips files whose names do not follow the artifact naming rule', async () => {
    writeArtifact('Captures', `Capture-${ID_A}.png.bak`);
    writeArtifact('Captures', `${ID_A}.png`);
    writeArtifact('Captures', `Cap ture-${ID_A}.png`);
    const listing = new SessionListing();
    expect(await listing.findImage(base, SESSION, ID_A)).toEqual({ status: 'not-found' });
  });

  it('does not look in Misc', async () => {
    writeArtifact('Misc', `Something-${ID_A}.png`);
    writeArtifact('Captures', `Capture-${ID_B}.png`);
    const listing = new SessionListing();
    expect(await listing.findImage(base, SESSION, ID_A)).toEqual({ status: 'not-found' });
  });

  it('does not see the same id in another session', async () => {
    writeArtifact('Captures', `Capture-${ID_A}.png`, OTHER_SESSION);
    writeArtifact('Captures', `Capture-${ID_B}.png`);
    const listing = new SessionListing();
    expect(await listing.findImage(base, SESSION, ID_A)).toEqual({ status: 'not-found' });
    expect((await listing.findImage(base, OTHER_SESSION, ID_A)).status).toBe('ok');
  });

  it('answers not-found for the whole request when the session folder does not exist', async () => {
    const listing = new SessionListing();
    expect(await listing.findImage(base, SESSION, ID_A)).toEqual({ status: 'not-found' });
    expect(await listing.classify(base, SESSION, [ID_A, ID_B])).toEqual({ status: 'not-found' });
  });

  it('answers not-found when the session path is a file', async () => {
    fs.writeFileSync(path.join(base, SESSION), 'x');
    const listing = new SessionListing();
    expect(await listing.findImage(base, SESSION, ID_A)).toEqual({ status: 'not-found' });
  });

  it('treats a type folder that is a file as empty and still reads the others', async () => {
    fs.mkdirSync(path.join(base, SESSION), { recursive: true });
    fs.writeFileSync(path.join(base, SESSION, 'Dumps'), 'x');
    writeArtifact('Captures', `Capture-${ID_A}.png`);
    const listing = new SessionListing();
    expect((await listing.findImage(base, SESSION, ID_A)).status).toBe('ok');
  });
});

describe('links', () => {
  it('refuses a session folder that is a junction', async () => {
    const target = path.join(scratch, 'elsewhere', SESSION);
    fs.mkdirSync(path.join(target, 'Captures'), { recursive: true });
    fs.writeFileSync(path.join(target, 'Captures', `Capture-${ID_A}.png`), 'x');
    fs.symlinkSync(target, path.join(base, SESSION), 'junction');

    const listing = new SessionListing();
    expect(await listing.findImage(base, SESSION, ID_A)).toEqual({ status: 'link-refused' });
    expect(await listing.classify(base, SESSION, [ID_A])).toEqual({ status: 'link-refused' });
  });

  it('refuses the whole listing when any type folder is a junction', async () => {
    writeArtifact('Captures', `Capture-${ID_A}.png`);
    const target = path.join(scratch, 'elsewhere-traces');
    fs.mkdirSync(target, { recursive: true });
    fs.symlinkSync(target, path.join(base, SESSION, 'Traces'), 'junction');

    const listing = new SessionListing();
    expect(await listing.findImage(base, SESSION, ID_A)).toEqual({ status: 'link-refused' });
  });

  it('lists an item with an artifact name that is a junction, so opening it can refuse it', async () => {
    fs.mkdirSync(path.join(base, SESSION, 'Captures'), { recursive: true });
    const target = path.join(scratch, 'elsewhere-file-target');
    fs.mkdirSync(target, { recursive: true });
    const linkPath = path.join(base, SESSION, 'Captures', `Capture-${ID_A}.png`);
    fs.symlinkSync(target, linkPath, 'junction');

    const listing = new SessionListing();
    const result = await listing.findImage(base, SESSION, ID_A);
    expect(result.status).toBe('ok');
    expect(result.status === 'ok' ? result.path : '').toBe(linkPath);
  });

  it('keeps an item the directory reports as a link when lstat says it is a plain file', async () => {
    // On Windows a directory item reports every reparse point (cloud files and the like) as a link.
    const fake = new FakeFileSystem();
    const { captures } = fakeSession(fake);
    fake.addFile(path.join(captures, `Capture-${ID_A}.png`), 'link');
    const listing = new SessionListing({ fs: fake });
    expect((await listing.findImage(FAKE_BASE, SESSION, ID_A)).status).toBe('ok');
  });

  it('skips a plain directory with an artifact name', async () => {
    const fake = new FakeFileSystem();
    const { captures } = fakeSession(fake);
    fake.addDir(path.join(captures, `Capture-${ID_A}.png`));
    const listing = new SessionListing({ fs: fake });
    expect(await listing.findImage(FAKE_BASE, SESSION, ID_A)).toEqual({ status: 'not-found' });
  });
});

describe('classify', () => {
  it('answers each id in the order asked, with the id exactly as it was asked', async () => {
    writeArtifact('Captures', `Capture-${ID_A}.png`);
    writeArtifact('Dumps', `Dump-${ID_B}.json`);
    writeArtifact('Captures', `Capture-${ID_D}.png`);
    writeArtifact('Logs', `Log-${ID_D}.txt`);
    const listing = new SessionListing();
    const result = await listing.classify(base, SESSION, [ID_A.toLowerCase(), ID_B, ID_C, ID_D]);
    expect(result).toEqual({
      status: 'ok',
      entries: [
        { artifactId: ID_A.toLowerCase(), kind: 'image' },
        { artifactId: ID_B, kind: 'other' },
        { artifactId: ID_C, kind: 'missing' },
        { artifactId: ID_D, kind: 'ambiguous' },
      ],
    });
  });

  it('answers image for a scenario id written after the session was cached', async () => {
    writeArtifact('Captures', `Capture-${ID_A}.png`);
    const listing = new SessionListing();
    expect(await listing.classify(base, SESSION, [ID_A])).toEqual({
      status: 'ok',
      entries: [{ artifactId: ID_A, kind: 'image' }],
    });

    writeArtifact('Captures', `Capture-${ID_B}.png`);
    expect(await listing.classify(base, SESSION, [ID_A, ID_B])).toEqual({
      status: 'ok',
      entries: [
        { artifactId: ID_A, kind: 'image' },
        { artifactId: ID_B, kind: 'image' },
      ],
    });
  });
});

describe('generations and the memory of unresolved ids', () => {
  it('does not stay ambiguous after one of the duplicates is deleted', async () => {
    writeArtifact('Captures', `Capture-${ID_A}.png`);
    const duplicate = writeArtifact('Captures', `CaptureAgain-${ID_A}.png`);
    const listing = new SessionListing();
    expect(await listing.findImage(base, SESSION, ID_A)).toEqual({ status: 'ambiguous' });

    fs.rmSync(duplicate);
    expect((await listing.findImage(base, SESSION, ID_A)).status).toBe('ok');
  });

  it('answers from the newest listing at hand when it names one file, without listing again', async () => {
    const fake = new FakeFileSystem();
    const { sessionPath, captures } = fakeSession(fake);
    fake.addFile(path.join(captures, `Capture-${ID_A}.png`));
    const listing = new SessionListing({ fs: fake });
    expect((await listing.findImage(FAKE_BASE, SESSION, ID_A)).status).toBe('ok');
    expect((await listing.findImage(FAKE_BASE, SESSION, ID_A)).status).toBe('ok');
    expect(fake.listingsOf(sessionPath)).toBe(1);
  });

  it('picks up a file written during a listing from the next listing', async () => {
    const fake = new FakeFileSystem();
    const { sessionPath, captures } = fakeSession(fake);
    fake.addFile(path.join(captures, `Capture-${ID_A}.png`));
    const listing = new SessionListing({ fs: fake });

    const release = fake.hold(captures);
    const first = listing.findImage(FAKE_BASE, SESSION, ID_A);
    await waitFor(() => fake.waitingReads > 0);

    // Written after the running listing opened the folder, so that listing does not see it.
    fake.addFile(path.join(captures, `Capture-${ID_B}.png`));
    const second = track(listing.findImage(FAKE_BASE, SESSION, ID_B));
    release();

    expect((await first).status).toBe('ok');
    await waitFor(() => second.settled);
    expect(second.value?.status).toBe('ok');
    expect(fake.listingsOf(sessionPath)).toBe(2);
  });

  it('checks the running listing first even though it started before the request', async () => {
    const fake = new FakeFileSystem();
    const { sessionPath, captures } = fakeSession(fake);
    fake.addFile(path.join(captures, `Capture-${ID_A}.png`));
    fake.addFile(path.join(captures, `Capture-${ID_B}.png`));
    const listing = new SessionListing({ fs: fake });

    const release = fake.hold(captures);
    const first = listing.findImage(FAKE_BASE, SESSION, ID_A);
    await waitFor(() => fake.waitingReads > 0);

    // The running listing already has the file, so no second listing is needed.
    const second = listing.findImage(FAKE_BASE, SESSION, ID_B);
    release();
    expect((await first).status).toBe('ok');
    expect((await second).status).toBe('ok');
    expect(fake.listingsOf(sessionPath)).toBe(1);
  });

  it('gathers every unresolved request that arrives during a listing into the single next listing', async () => {
    const fake = new FakeFileSystem();
    const { sessionPath, captures } = fakeSession(fake);
    const listing = new SessionListing({ fs: fake });

    const release = fake.hold(captures);
    const first = listing.findImage(FAKE_BASE, SESSION, ID_A);
    await waitFor(() => fake.waitingReads > 0);

    fake.addFile(path.join(captures, `Capture-${ID_B}.png`));
    fake.addFile(path.join(captures, `Capture-${ID_C}.png`));
    const later = [
      listing.findImage(FAKE_BASE, SESSION, ID_B),
      listing.findImage(FAKE_BASE, SESSION, ID_C),
      listing.classify(FAKE_BASE, SESSION, [ID_B, ID_D]),
    ];
    release();

    expect(await first).toEqual({ status: 'not-found' });
    const [secondB, secondC, classified] = await Promise.all(later);
    expect(secondB.status).toBe('ok');
    expect(secondC.status).toBe('ok');
    expect(classified).toEqual({
      status: 'ok',
      entries: [
        { artifactId: ID_B, kind: 'image' },
        { artifactId: ID_D, kind: 'missing' },
      ],
    });
    expect(fake.listingsOf(sessionPath)).toBe(2);
  });

  it('settles a missing id within the automatic retries of a slow listing, without listing again', async () => {
    const fake = new FakeFileSystem();
    const { sessionPath, captures } = fakeSession(fake);
    const listing = new SessionListing({ fs: fake });
    const release = fake.hold(captures);

    // The first request reaches its deadline while the listing it started is still running.
    const firstDeadline = new AbortController();
    const first = listing.findImage(FAKE_BASE, SESSION, ID_A, { deadline: firstDeadline.signal });
    await waitFor(() => fake.waitingReads > 0);
    firstDeadline.abort();
    expect(await first).toEqual({ status: 'busy' });

    // A retry joins the same listing instead of starting another one.
    const retryDeadline = new AbortController();
    const retry = listing.findImage(FAKE_BASE, SESSION, ID_A, { deadline: retryDeadline.signal });
    await waitFor(() => fake.waitingReads > 0);
    retryDeadline.abort();
    expect(await retry).toEqual({ status: 'busy' });
    expect(fake.listingsOf(sessionPath)).toBe(1);

    // The listing ends with nobody waiting; it is still cached, and the next retry is answered from it.
    release();
    await waitFor(() => listing.getStats().cachedSessions === 1);
    expect(await listing.findImage(FAKE_BASE, SESSION, ID_A)).toEqual({ status: 'not-found' });
    expect(fake.listingsOf(sessionPath)).toBe(1);
  });

  it('answers a retry that joins the running listing from that listing', async () => {
    const fake = new FakeFileSystem();
    const { sessionPath, captures } = fakeSession(fake);
    const listing = new SessionListing({ fs: fake });
    const release = fake.hold(captures);

    const firstDeadline = new AbortController();
    const first = listing.findImage(FAKE_BASE, SESSION, ID_A, { deadline: firstDeadline.signal });
    await waitFor(() => fake.waitingReads > 0);
    firstDeadline.abort();
    expect(await first).toEqual({ status: 'busy' });

    const retry = listing.findImage(FAKE_BASE, SESSION, ID_A);
    release();
    expect(await retry).toEqual({ status: 'not-found' });
    expect(fake.listingsOf(sessionPath)).toBe(1);
  });

  it('forgets an unresolved id after two minutes', async () => {
    let now = 0;
    const fake = new FakeFileSystem();
    const { captures } = fakeSession(fake);
    const listing = new SessionListing({ fs: fake, now: () => now });
    const release = fake.hold(captures);

    const deadline = new AbortController();
    const request = listing.findImage(FAKE_BASE, SESSION, ID_A, { deadline: deadline.signal });
    await waitFor(() => fake.waitingReads > 0);
    deadline.abort();
    expect(await request).toEqual({ status: 'busy' });
    release();
    await waitFor(() => listing.getStats().activeListings === 0);

    expect(listing.getUnresolvedIds(FAKE_BASE, SESSION)).toEqual([ID_A]);
    now = DEFAULT_UNRESOLVED_TTL_MS - 1;
    expect(listing.getUnresolvedIds(FAKE_BASE, SESSION)).toEqual([ID_A]);
    now = DEFAULT_UNRESOLVED_TTL_MS;
    expect(listing.getUnresolvedIds(FAKE_BASE, SESSION)).toEqual([]);
  });

  it('remembers at most 1,024 unresolved ids per session and forgets the oldest first', async () => {
    const fake = new FakeFileSystem();
    const { captures } = fakeSession(fake);
    const listing = new SessionListing({ fs: fake });
    const release = fake.hold(captures);

    const ids = Array.from({ length: DEFAULT_MAX_UNRESOLVED_PER_SESSION + 1 }, (_, index) =>
      numberedId(index + 1),
    );
    const deadline = new AbortController();
    const request = listing.classify(FAKE_BASE, SESSION, ids, { deadline: deadline.signal });
    await waitFor(() => fake.waitingReads > 0);
    deadline.abort();
    expect(await request).toEqual({ status: 'busy' });

    const remembered = listing.getUnresolvedIds(FAKE_BASE, SESSION);
    expect(remembered).toHaveLength(DEFAULT_MAX_UNRESOLVED_PER_SESSION);
    expect(remembered).not.toContain(ids[0]);
    expect(remembered[0]).toBe(ids[1]);
    release();
    await waitFor(() => listing.getStats().activeListings === 0);
  });

  it('forgets an id once a later listing has answered it', async () => {
    const listing = new SessionListing();
    fs.mkdirSync(path.join(base, SESSION, 'Captures'), { recursive: true });
    expect(await listing.findImage(base, SESSION, ID_A)).toEqual({ status: 'not-found' });
    expect(listing.getUnresolvedIds(base, SESSION)).toEqual([]);
  });
});

describe('sharing and slots', () => {
  it('shares one listing among requests for the same session', async () => {
    const fake = new FakeFileSystem();
    const { sessionPath, captures } = fakeSession(fake);
    fake.addFile(path.join(captures, `Capture-${ID_A}.png`));
    const listing = new SessionListing({ fs: fake });

    const results = await Promise.all([
      listing.findImage(FAKE_BASE, SESSION, ID_A),
      listing.findImage(FAKE_BASE, SESSION, ID_B),
      listing.classify(FAKE_BASE, SESSION, [ID_A, ID_B]),
    ]);
    expect(results[0].status).toBe('ok');
    expect(results[1]).toEqual({ status: 'not-found' });
    expect(results[2]).toEqual({
      status: 'ok',
      entries: [
        { artifactId: ID_A, kind: 'image' },
        { artifactId: ID_B, kind: 'missing' },
      ],
    });
    expect(fake.listingsOf(sessionPath)).toBe(1);
  });

  it('runs at most two listings at the same time across sessions', async () => {
    const fake = new FakeFileSystem();
    const sessions = ['S1', 'S2', 'S3'].map((sessionId) => ({ sessionId, ...fakeSession(fake, sessionId) }));
    const releases = sessions.map((session) => fake.hold(session.captures));
    const listing = new SessionListing({ fs: fake });

    const requests = sessions.map((session) => listing.findImage(FAKE_BASE, session.sessionId, ID_A));
    await waitFor(() => fake.waitingReads === 2);
    expect(listing.getStats().activeListings).toBe(2);
    expect(listing.getStats().queuedListings).toBe(1);
    expect(fake.listingsOf(sessions[2].sessionPath)).toBe(0);

    releases[0]();
    await waitFor(() => fake.listingsOf(sessions[2].sessionPath) === 1);
    releases[1]();
    releases[2]();
    const results = await Promise.all(requests);
    expect(results.every((result) => result.status === 'not-found')).toBe(true);
    expect(listing.getStats().activeListings).toBe(0);
  });

  it('finishes and caches a listing after every request has left at its deadline', async () => {
    const fake = new FakeFileSystem();
    const { sessionPath, captures } = fakeSession(fake);
    fake.addFile(path.join(captures, `Capture-${ID_A}.png`));
    const listing = new SessionListing({ fs: fake });
    const release = fake.hold(captures);

    const deadline = new AbortController();
    const request = listing.findImage(FAKE_BASE, SESSION, ID_A, { deadline: deadline.signal });
    await waitFor(() => fake.waitingReads > 0);
    deadline.abort();
    expect(await request).toEqual({ status: 'busy' });

    release();
    await waitFor(() => listing.getStats().cachedSessions === 1);
    expect((await listing.findImage(FAKE_BASE, SESSION, ID_A)).status).toBe('ok');
    expect(fake.listingsOf(sessionPath)).toBe(1);
  });

  it('answers busy at once when the deadline has already passed, without listing', async () => {
    const fake = new FakeFileSystem();
    const { sessionPath } = fakeSession(fake);
    const listing = new SessionListing({ fs: fake });
    const deadline = new AbortController();
    deadline.abort();
    expect(await listing.findImage(FAKE_BASE, SESSION, ID_A, { deadline: deadline.signal })).toEqual({
      status: 'busy',
    });
    expect(await listing.classify(FAKE_BASE, SESSION, [ID_A], { deadline: deadline.signal })).toEqual({
      status: 'busy',
    });
    expect(fake.listingsOf(sessionPath)).toBe(0);
  });

  it('answers unreadable for an unexpected file system error, reports it, and does not keep it', async () => {
    const fake = new FakeFileSystem();
    const { sessionPath, captures } = fakeSession(fake);
    fake.failOpendir(captures, 'EACCES');
    const errors: unknown[] = [];
    const listing = new SessionListing({ fs: fake, onUnexpectedError: (error) => errors.push(error) });

    expect(await listing.findImage(FAKE_BASE, SESSION, ID_A)).toEqual({ status: 'unreadable' });
    expect(errors).toHaveLength(1);
    expect(await listing.findImage(FAKE_BASE, SESSION, ID_A)).toEqual({ status: 'unreadable' });
    expect(fake.listingsOf(sessionPath)).toBe(2);
    expect(listing.getStats().cachedSessions).toBe(0);
  });
});

describe('the item limit', () => {
  function sessionWithItems(fake: FakeFileSystem, capturesItems: number, dumpsItems: number): string {
    const { sessionPath, captures } = fakeSession(fake);
    // Names that do not follow the artifact naming rule still count.
    fake.addNames(
      captures,
      Array.from({ length: capturesItems }, (_, index) => `foreign-${index}.txt`),
    );
    fake.addNames(
      path.join(sessionPath, 'Dumps'),
      Array.from({ length: dumpsItems }, (_, index) => `foreign-${index}.txt`),
    );
    return sessionPath;
  }

  it('reads up to 20,000 items across the type folders', async () => {
    const fake = new FakeFileSystem();
    sessionWithItems(fake, 15_000, 5_000);
    const listing = new SessionListing({ fs: fake });
    expect(await listing.findImage(FAKE_BASE, SESSION, ID_A)).toEqual({ status: 'not-found' });
  });

  it('answers too-many-artifacts past 20,000 items and keeps that answer for 30 seconds', async () => {
    let now = 0;
    const fake = new FakeFileSystem();
    const sessionPath = sessionWithItems(fake, 15_000, 5_001);
    const listing = new SessionListing({ fs: fake, now: () => now });

    expect(await listing.findImage(FAKE_BASE, SESSION, ID_A)).toEqual({ status: 'too-many-artifacts' });
    expect(await listing.classify(FAKE_BASE, SESSION, [ID_A])).toEqual({ status: 'too-many-artifacts' });
    now = DEFAULT_TOO_MANY_TTL_MS - 1;
    expect(await listing.findImage(FAKE_BASE, SESSION, ID_B)).toEqual({ status: 'too-many-artifacts' });
    expect(fake.listingsOf(sessionPath)).toBe(1);

    now = DEFAULT_TOO_MANY_TTL_MS;
    expect(await listing.findImage(FAKE_BASE, SESSION, ID_A)).toEqual({ status: 'too-many-artifacts' });
    expect(fake.listingsOf(sessionPath)).toBe(2);
  });

  it('yields to the event loop every 1,024 items', async () => {
    const fake = new FakeFileSystem();
    sessionWithItems(fake, 2_500, 0);
    const yieldToEventLoop = vi.fn(async () => undefined);
    const listing = new SessionListing({ fs: fake, yieldToEventLoop });
    await listing.findImage(FAKE_BASE, SESSION, ID_A);
    expect(yieldToEventLoop).toHaveBeenCalledTimes(2);
  });
});

describe('the time limit', () => {
  it('fails a stuck listing with timed-out after 60 seconds, closes it and gives its slot back', async () => {
    // Only the timers are faked; setImmediate stays real so the test can let the event loop run.
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] });
    const fake = new FakeFileSystem();
    const stuck = ['S1', 'S2'].map((sessionId) => ({ sessionId, ...fakeSession(fake, sessionId) }));
    const queued = { sessionId: 'S3', ...fakeSession(fake, 'S3') };
    for (const session of stuck) {
      fake.hang(session.captures);
    }
    const listing = new SessionListing({ fs: fake });

    const stuckRequests = stuck.map((session) => track(listing.findImage(FAKE_BASE, session.sessionId, ID_A)));
    const queuedRequest = track(listing.findImage(FAKE_BASE, queued.sessionId, ID_A));
    await waitFor(() => fake.waitingReads === 2);
    expect(fake.listingsOf(queued.sessionPath)).toBe(0);

    await vi.advanceTimersByTimeAsync(DEFAULT_LISTING_TIME_LIMIT_MS - 1);
    expect(stuckRequests.some((request) => request.settled)).toBe(false);

    await vi.advanceTimersByTimeAsync(1);
    await waitFor(() => stuckRequests.every((request) => request.settled));
    expect(stuckRequests.map((request) => request.value)).toEqual([
      { status: 'timed-out' },
      { status: 'timed-out' },
    ]);
    expect(fake.closedFolders).toEqual(expect.arrayContaining(stuck.map((session) => session.captures)));

    // The slots came back although the stuck reads never returned, so the queued listing ran.
    await waitFor(() => queuedRequest.settled);
    expect(queuedRequest.value).toEqual({ status: 'not-found' });
    expect(listing.getStats().activeListings).toBe(0);

    // A timed-out listing is not cached: the next request lists the session again.
    expect(listing.getStats().cachedSessions).toBe(1);
    const again = track(listing.findImage(FAKE_BASE, 'S1', ID_A));
    await waitFor(() => fake.listingsOf(stuck[0].sessionPath) === 2);
    await vi.advanceTimersByTimeAsync(DEFAULT_LISTING_TIME_LIMIT_MS);
    await waitFor(() => again.settled);
    expect(again.value).toEqual({ status: 'timed-out' });
  });
});

describe('the listing cache', () => {
  it('evicts the least recently used session when the entries go over the limit', async () => {
    writeArtifact('Captures', `Capture-${ID_A}.png`, 'S1');
    writeArtifact('Captures', `Capture-${ID_B}.png`, 'S1');
    writeArtifact('Captures', `Capture-${ID_A}.png`, 'S2');
    writeArtifact('Captures', `Capture-${ID_A}.png`, 'S3');
    writeArtifact('Captures', `Capture-${ID_B}.png`, 'S3');
    const listing = new SessionListing({ maxCachedEntries: 4 });

    await listing.findImage(base, 'S1', ID_A);
    await listing.findImage(base, 'S2', ID_A);
    expect(listing.getStats()).toMatchObject({ cachedSessions: 2, cachedEntries: 3 });

    // S1 is used again, so S2 becomes the least recently used one. Adding S3 (2) makes 5, over the
    // limit of 4, and dropping S2 (1) is enough.
    await listing.findImage(base, 'S1', ID_A);
    await listing.findImage(base, 'S3', ID_A);
    expect(listing.getStats()).toMatchObject({ cachedSessions: 2, cachedEntries: 4 });

    // A cached session keeps answering from its listing after its file is deleted; an evicted one is
    // listed again and no longer finds the file.
    fs.rmSync(path.join(base, 'S1', 'Captures', `Capture-${ID_A}.png`));
    fs.rmSync(path.join(base, 'S2', 'Captures', `Capture-${ID_A}.png`));
    expect((await listing.findImage(base, 'S1', ID_A)).status).toBe('ok');
    expect(await listing.findImage(base, 'S2', ID_A)).toEqual({ status: 'not-found' });
  });

  it('does not store a listing larger than the whole budget, but still answers from it', async () => {
    writeArtifact('Captures', `Capture-${ID_A}.png`);
    writeArtifact('Captures', `Capture-${ID_B}.png`);
    const listing = new SessionListing({ maxCachedEntries: 1 });
    expect((await listing.findImage(base, SESSION, ID_A)).status).toBe('ok');
    expect(listing.getStats()).toMatchObject({ cachedSessions: 0, cachedEntries: 0 });
  });
});
