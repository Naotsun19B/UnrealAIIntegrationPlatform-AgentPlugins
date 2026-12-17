import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import {
  MAX_FILE_BYTES,
  isInsideBase,
  mapFsError,
  withArtifactFile,
} from '../server/artifact-file';

let root: string;
let base: string;
let outside: string;

beforeEach(() => {
  root = fs.realpathSync.native(fs.mkdtempSync(path.join(os.tmpdir(), 'uaip-artifact-file-')));
  base = path.join(root, 'Saved', 'UAIP');
  outside = path.join(root, 'Elsewhere');
  fs.mkdirSync(path.join(base, 'S1', 'Captures'), { recursive: true });
  fs.mkdirSync(outside, { recursive: true });
});

afterEach(() => {
  fs.rmSync(root, { recursive: true, force: true });
});

function captureFile(name = 'A-0123456789ABCDEF0123456789ABCDEF.png', content = 'hello'): string {
  const file = path.join(base, 'S1', 'Captures', name);
  fs.writeFileSync(file, content);
  return file;
}

/** Tries to create a file symlink; returns false when the OS refuses (no developer mode). */
function tryFileSymlink(target: string, link: string): boolean {
  try {
    fs.symlinkSync(target, link, 'file');
    return true;
  } catch {
    return false;
  }
}

describe('withArtifactFile', () => {
  it('hands the open handle and the fstat size to the callback, then closes it', async () => {
    const file = captureFile('A-0123456789ABCDEF0123456789ABCDEF.png', 'hello');
    let seen: { size: number; text: string; fd: number } | undefined;
    const outcome = await withArtifactFile(base, file, async (handle, size) => {
      const buffer = Buffer.alloc(size);
      await handle.read(buffer, 0, size, 0);
      seen = { size, text: buffer.toString(), fd: handle.fd };
      return 7;
    });
    expect(outcome).toEqual({ status: 'ok', value: 7 });
    expect(seen).toMatchObject({ size: 5, text: 'hello' });
  });

  it('accepts an upper-case extension', async () => {
    const file = captureFile('A-0123456789ABCDEF0123456789ABCDEF.PNG');
    const outcome = await withArtifactFile(base, file, async () => 1);
    expect(outcome).toEqual({ status: 'ok', value: 1 });
  });

  it('refuses an extension other than png without touching the file', async () => {
    const file = captureFile('A-0123456789ABCDEF0123456789ABCDEF.txt');
    expect(await withArtifactFile(base, file, async () => 1)).toEqual({ status: 'unsupported' });
    const missing = path.join(base, 'S1', 'Captures', 'X-0123456789ABCDEF0123456789ABCDEF.jpg');
    expect(await withArtifactFile(base, missing, async () => 1)).toEqual({ status: 'unsupported' });
  });

  it('closes the handle and rethrows when the callback throws', async () => {
    const file = captureFile();
    let captured: { close(): Promise<void>; fd: number } | undefined;
    const failure = new Error('callback failed');
    await expect(
      withArtifactFile(base, file, async (handle) => {
        captured = handle;
        throw failure;
      }),
    ).rejects.toBe(failure);
    // A closed handle reports fd -1.
    expect(captured?.fd).toBe(-1);
  });

  it('closes the handle after a successful callback', async () => {
    const file = captureFile();
    let captured: { fd: number } | undefined;
    await withArtifactFile(base, file, async (handle) => {
      captured = handle;
      expect(handle.fd).toBeGreaterThanOrEqual(0);
    });
    expect(captured?.fd).toBe(-1);
  });

  it('answers not-found for a missing file and a missing parent', async () => {
    const missing = path.join(base, 'S1', 'Captures', 'M-0123456789ABCDEF0123456789ABCDEF.png');
    expect(await withArtifactFile(base, missing, async () => 1)).toEqual({ status: 'not-found' });
    const noParent = path.join(base, 'Nope', 'Captures', 'M-0123456789ABCDEF0123456789ABCDEF.png');
    expect(await withArtifactFile(base, noParent, async () => 1)).toEqual({ status: 'not-found' });
  });

  it('answers not-found when the path is a directory', async () => {
    const dir = path.join(base, 'S1', 'Captures', 'D-0123456789ABCDEF0123456789ABCDEF.png');
    fs.mkdirSync(dir);
    expect(await withArtifactFile(base, dir, async () => 1)).toEqual({ status: 'not-found' });
  });

  it('refuses a hard link', async () => {
    const file = captureFile();
    fs.linkSync(file, path.join(outside, 'twin.png'));
    expect(await withArtifactFile(base, file, async () => 1)).toEqual({ status: 'link-refused' });
  });

  it('refuses a file larger than 64 MiB without reading it', async () => {
    const file = captureFile();
    fs.truncateSync(file, MAX_FILE_BYTES + 1);
    let called = false;
    const outcome = await withArtifactFile(base, file, async () => {
      called = true;
      return 1;
    });
    expect(outcome).toEqual({ status: 'too-large' });
    expect(called).toBe(false);
  });

  it('accepts a file of exactly 64 MiB', async () => {
    const file = captureFile();
    fs.truncateSync(file, MAX_FILE_BYTES);
    const outcome = await withArtifactFile(base, file, async (_handle, size) => size);
    expect(outcome).toEqual({ status: 'ok', value: MAX_FILE_BYTES });
  });

  it('refuses a file symlink (skipped only when the OS cannot create one)', async (context) => {
    const target = path.join(outside, 'real.png');
    fs.writeFileSync(target, 'x');
    const link = path.join(base, 'S1', 'Captures', 'L-0123456789ABCDEF0123456789ABCDEF.png');
    // Creating a file symlink on Windows needs developer mode or elevation; a junction does not.
    if (!tryFileSymlink(target, link)) {
      context.skip();
      return;
    }
    expect(await withArtifactFile(base, link, async () => 1)).toEqual({ status: 'link-refused' });
  });

  it('refuses a file reached through a junction to a folder outside base', async () => {
    fs.writeFileSync(path.join(outside, 'J-0123456789ABCDEF0123456789ABCDEF.png'), 'x');
    const junction = path.join(base, 'S1', 'Dumps');
    fs.symlinkSync(outside, junction, 'junction');
    const viaJunction = path.join(junction, 'J-0123456789ABCDEF0123456789ABCDEF.png');
    expect(await withArtifactFile(base, viaJunction, async () => 1)).toEqual({
      status: 'link-refused',
    });
  });

  it('refuses a file whose real path is not under the given base', async () => {
    const file = captureFile();
    const otherBase = path.join(root, 'Saved', 'Other');
    fs.mkdirSync(otherBase, { recursive: true });
    expect(await withArtifactFile(otherBase, file, async () => 1)).toEqual({
      status: 'link-refused',
    });
  });

  it('judges the inside check case-insensitively when asked', async () => {
    const file = captureFile();
    const swapped = base.toUpperCase();
    const insensitive = await withArtifactFile(swapped, file, async () => 1, {
      caseInsensitive: true,
    });
    expect(insensitive).toEqual({ status: 'ok', value: 1 });
    const sensitive = await withArtifactFile(swapped, file, async () => 1, {
      caseInsensitive: false,
    });
    // Skip the assertion on case-insensitive file systems where upper-casing changes nothing.
    if (swapped !== base) {
      expect(sensitive).toEqual({ status: 'link-refused' });
    }
  });

  it('never puts the path or an exception message into its outcome', async () => {
    const missing = path.join(base, 'S1', 'Captures', 'M-0123456789ABCDEF0123456789ABCDEF.png');
    const outcomes = [
      await withArtifactFile(base, missing, async () => 1),
      await withArtifactFile(base, captureFile('Z-0123456789ABCDEF0123456789ABCDEF.txt'), async () => 1),
    ];
    for (const outcome of outcomes) {
      expect(Object.keys(outcome)).toEqual(['status']);
      expect(JSON.stringify(outcome)).not.toContain(root);
    }
  });
});

describe('isInsideBase', () => {
  const sep = path.sep;
  const join = (...parts: string[]): string => parts.join(sep);

  it('accepts a descendant and refuses base itself and a sibling with the same prefix', () => {
    const b = join('C:', 'p', 'Saved', 'UAIP');
    expect(isInsideBase(b, join(b, 'S1', 'a.png'), false)).toBe(true);
    expect(isInsideBase(b, b, false)).toBe(false);
    expect(isInsideBase(b, join('C:', 'p', 'Saved', 'UAIP2', 'a.png'), false)).toBe(false);
    expect(isInsideBase(b, join('C:', 'p', 'Saved', 'a.png'), false)).toBe(false);
  });

  it('ignores case only when asked', () => {
    const b = join('C:', 'p', 'Saved', 'UAIP');
    const f = join('c:', 'P', 'saved', 'uaip', 'S1', 'a.png');
    expect(isInsideBase(b, f, true)).toBe(true);
    expect(isInsideBase(b, f, false)).toBe(false);
  });

  it('treats a trailing separator on base like none', () => {
    const b = join('C:', 'p', 'UAIP') + sep;
    expect(isInsideBase(b, join('C:', 'p', 'UAIP', 'a.png'), false)).toBe(true);
  });
});

describe('mapFsError', () => {
  it('maps ENOENT and ENOTDIR to not-found', () => {
    expect(mapFsError({ code: 'ENOENT' })).toBe('not-found');
    expect(mapFsError({ code: 'ENOTDIR' })).toBe('not-found');
  });

  it('maps EACCES, EPERM, EBUSY and everything else to unreadable', () => {
    for (const code of ['EACCES', 'EPERM', 'EBUSY', 'EMFILE', 'EIO', undefined]) {
      expect(mapFsError({ code })).toBe('unreadable');
    }
    expect(mapFsError(new Error('boom'))).toBe('unreadable');
    expect(mapFsError(null)).toBe('unreadable');
    expect(mapFsError('text')).toBe('unreadable');
  });
});
