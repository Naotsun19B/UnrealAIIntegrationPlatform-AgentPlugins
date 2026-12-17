// Opens one artifact file for reading, after the checks that keep the plugin inside the project's
// `Saved/UAIP` folder.
//
// The caller gets the open handle only inside a callback, so this module owns closing it. A failure is
// reported as a status only; the exception text and the path never leave this module.
//
// Link detection uses `lstat` alone (symbolic links and junctions). Other reparse points are treated as
// ordinary files, and the guarantee that the file stays inside `base` comes from the realpath check
// and from comparing `dev` / `ino` between the check and the open.

import { promises as fsPromises } from 'node:fs';
import type { FileHandle } from 'node:fs/promises';
import * as path from 'node:path';
import type { FailureStatus } from '../shared/contracts';

/** The largest file this module opens, in bytes. */
export const MAX_FILE_BYTES = 64 * 1024 * 1024;

/** The result of opening a file: the callback's value, or the reason the file was not used. */
export type ArtifactFileOutcome<T> = { status: 'ok'; value: T } | { status: FailureStatus };

/** Knobs for tests; production code passes none. */
export interface ArtifactFileOptions {
  /** Overrides whether paths are compared without regard to case. Defaults to true on Windows. */
  caseInsensitive?: boolean;
}

/**
 * Maps an exception thrown by a file system call to a failure status. Anything not known to mean
 * "gone" is reported as `unreadable`, which the client treats as retryable.
 */
export function mapFsError(error: unknown): FailureStatus {
  const code = (error as { code?: unknown } | null | undefined)?.code;
  if (code === 'ENOENT' || code === 'ENOTDIR') {
    return 'not-found';
  }
  return 'unreadable';
}

/**
 * Whether `file` lies strictly inside `base`. Both must come from the same realpath function.
 * Separators are normalized and, when `caseInsensitive` is set, case is ignored; the comparison is
 * "prefix + separator" so that `Saved/UAIP2` is not inside `Saved/UAIP`.
 */
export function isInsideBase(
  base: string,
  file: string,
  caseInsensitive: boolean = process.platform === 'win32',
): boolean {
  const normalize = (value: string): string => {
    let result = path.normalize(value).replace(/[\\/]+/g, path.sep);
    if (caseInsensitive) {
      result = result.toLowerCase();
    }
    return result;
  };
  let normalizedBase = normalize(base);
  const normalizedFile = normalize(file);
  if (!normalizedBase.endsWith(path.sep)) {
    normalizedBase += path.sep;
  }
  return normalizedFile.length > normalizedBase.length && normalizedFile.startsWith(normalizedBase);
}

/**
 * Checks the file and opens it, runs `use` with the handle and the size from `fstat`, and always
 * closes the handle. Exceptions thrown by `use` propagate after the handle is closed; map them with
 * `mapFsError`. The caller is expected to call this only while it holds a slot of the work queue.
 */
export async function withArtifactFile<T>(
  base: string,
  filePath: string,
  use: (handle: FileHandle, size: number) => Promise<T>,
  options?: ArtifactFileOptions,
): Promise<ArtifactFileOutcome<T>> {
  if (path.extname(filePath).toLowerCase() !== '.png') {
    return { status: 'unsupported' };
  }

  let before;
  try {
    before = await fsPromises.lstat(filePath, { bigint: true });
  } catch (error) {
    return { status: mapFsError(error) };
  }
  if (before.isSymbolicLink() || before.nlink > 1n) {
    return { status: 'link-refused' };
  }
  if (!before.isFile()) {
    return { status: 'not-found' };
  }
  if (before.size > BigInt(MAX_FILE_BYTES)) {
    return { status: 'too-large' };
  }

  let real: string;
  try {
    real = await fsPromises.realpath(filePath);
  } catch (error) {
    return { status: mapFsError(error) };
  }
  if (!isInsideBase(base, real, options?.caseInsensitive)) {
    return { status: 'link-refused' };
  }

  let handle: FileHandle;
  try {
    handle = await fsPromises.open(filePath, 'r');
  } catch (error) {
    return { status: mapFsError(error) };
  }
  try {
    let after;
    try {
      after = await handle.stat({ bigint: true });
    } catch (error) {
      return { status: mapFsError(error) };
    }
    if (after.dev !== before.dev || after.ino !== before.ino || after.nlink > 1n) {
      return { status: 'link-refused' };
    }
    if (after.size > BigInt(MAX_FILE_BYTES)) {
      return { status: 'too-large' };
    }
    return { status: 'ok', value: await use(handle, Number(after.size)) };
  } finally {
    await handle.close().catch(() => undefined);
  }
}
