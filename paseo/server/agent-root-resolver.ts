// Finds the `Saved/UAIP` folder of the Unreal project an agent works in.
//
// The steps, per agent id:
//   1. Ask Paseo for the agent's current working directory (`refresh()`), waiting a short time at most.
//   2. Walk up from that directory, at most 8 levels, to the first folder that directly holds a
//      `*.uproject`. The walk never looks at the user's home folder, a drive root or a UNC share root.
//   3. `lstat` `<root>/Saved` and `<root>/Saved/UAIP`; a link in either place is refused.
//   4. Take `realpath(<root>/Saved/UAIP)` as the base every later path check is measured against.
//
// A link is decided by `lstat(...).isSymbolicLink()` only. That covers symlinks and junctions alike
// and is the same rule the file-opening code uses.
//
// Results are cached (a success for 5 minutes, a definite failure for 30 seconds, `agent-unavailable`
// not at all), and callers asking about the same agent while a resolution runs share one Promise.
// A failed Promise is dropped from the sharing table at once, so a failure is never handed to a later
// request.

import { promises as fsPromises } from 'node:fs';
import type { Dirent, Stats } from 'node:fs';
import os from 'node:os';
import path from 'node:path';

import type { FailureStatus } from '../shared/contracts';

/** The failures the resolver itself can report. */
export type RootFailureStatus = Extract<FailureStatus, 'agent-unavailable' | 'project-not-found' | 'link-refused'>;

/** A resolved project: its root folder and the real path of its `Saved/UAIP` folder. */
export interface ResolvedRoot {
  status: 'ok';
  root: string;
  base: string;
}

/** The outcome of resolving one agent. */
export type RootResolution = ResolvedRoot | { status: RootFailureStatus };

/** The part of the Paseo `refresh()` result the resolver reads. */
export interface RefreshedAgent {
  agent: { cwd?: string | null };
}

/** What the resolver needs from the outside. Production code builds this from the server's `paseo`. */
export interface AgentRootResolverDeps {
  /** `paseo.agents.ref(agentId).refresh()`: resolves null when the agent is unknown. */
  refreshAgent(agentId: string): Promise<RefreshedAgent | null>;

  /** The user's home folder; the upward walk stops there. Defaults to `os.homedir`. */
  homedir?: () => string;

  /** The clock, in milliseconds, for the cache lifetimes. Defaults to `Date.now`. */
  now?: () => number;

  /**
   * The realpath function. Defaults to `fs.promises.realpath` (not the `.native` variant), the same
   * function the file-opening code must use, so both sides spell paths the same way on Windows.
   */
  realpath?: (target: string) => Promise<string>;

  /** `fs.promises.lstat`. */
  lstat?: (target: string) => Promise<Stats>;

  /** `fs.promises.opendir`. */
  opendir?: (target: string) => Promise<AsyncIterable<Dirent> & { close(): Promise<void> }>;
}

/** Options of one resolution request. */
export interface ResolveOptions {
  /**
   * Fires when the request reaches its deadline. The caller then stops waiting and hears
   * `agent-unavailable`; the shared resolution is not cancelled by it.
   */
  deadline?: AbortSignal;
}

/** How many parent levels above the working directory are searched. */
export const MAX_ASCENT_LEVELS = 8;

/** Entries read from one folder while looking for a `.uproject` before giving up on that folder. */
export const MAX_DIRECTORY_ENTRIES = 4096;

/** The longest wait for `refresh()`, in milliseconds. */
export const REFRESH_TIMEOUT_MS = 10_000;

/** How long a resolved root is kept. */
export const SUCCESS_TTL_MS = 5 * 60_000;

/** How long `project-not-found` and `link-refused` are kept. */
export const FAILURE_TTL_MS = 30_000;

interface CacheEntry {
  resolution: RootResolution;
  expiresAt: number;
}

/**
 * Whether the upward walk must not look at `directory`: the home folder, a drive root, or the root of
 * a UNC share (`\\server\share`). Paths are compared without regard to case and trailing separators on Windows.
 */
export function isSearchBoundary(directory: string, homeDirectory: string): boolean {
  const normalized = normalizeForCompare(directory);
  if (normalized === normalizeForCompare(homeDirectory)) {
    return true;
  }
  if (path.parse(directory).root === directory) {
    return true;
  }
  if (process.platform === 'win32') {
    return /^\\\\[^\\]+\\[^\\]+\\?$/.test(directory);
  }
  return false;
}

function normalizeForCompare(target: string): string {
  const resolved = path.resolve(target);
  const trimmed = resolved.length > path.parse(resolved).root.length ? resolved.replace(/[\\/]+$/, '') : resolved;
  return process.platform === 'win32' ? trimmed.toLowerCase() : trimmed;
}

/** Resolves and caches the project root of agents. */
export class AgentRootResolver {
  private readonly refreshAgent: AgentRootResolverDeps['refreshAgent'];
  private readonly homedir: () => string;
  private readonly now: () => number;
  private readonly realpath: (target: string) => Promise<string>;
  private readonly lstat: (target: string) => Promise<Stats>;
  private readonly opendir: NonNullable<AgentRootResolverDeps['opendir']>;

  // Finished resolutions by agent id; an expired entry is deleted when it is next looked at.
  private readonly cache = new Map<string, CacheEntry>();

  // Resolutions in progress by agent id, shared by every caller asking in the meantime.
  private readonly inFlight = new Map<string, Promise<RootResolution>>();

  constructor(deps: AgentRootResolverDeps) {
    this.refreshAgent = deps.refreshAgent;
    this.homedir = deps.homedir ?? (() => os.homedir());
    this.now = deps.now ?? (() => Date.now());
    this.realpath = deps.realpath ?? ((target) => fsPromises.realpath(target));
    this.lstat = deps.lstat ?? ((target) => fsPromises.lstat(target));
    this.opendir = deps.opendir ?? ((target) => fsPromises.opendir(target));
  }

  /** Resolves the project root of `agentId`, from the cache when it is still valid. */
  async resolve(agentId: string, options: ResolveOptions = {}): Promise<RootResolution> {
    const cached = this.cache.get(agentId);
    if (cached !== undefined) {
      if (cached.expiresAt > this.now()) {
        return cached.resolution;
      }
      this.cache.delete(agentId);
    }

    let pending = this.inFlight.get(agentId);
    if (pending === undefined) {
      pending = this.resolveUncached(agentId).finally(() => {
        this.inFlight.delete(agentId);
      });
      this.inFlight.set(agentId, pending);
    }

    return await raceWithDeadline<RootResolution, RootResolution>(pending, options.deadline, {
      status: 'agent-unavailable',
    });
  }

  private async resolveUncached(agentId: string): Promise<RootResolution> {
    const resolution = await this.resolveWithoutCache(agentId);
    if (resolution.status === 'ok') {
      this.cache.set(agentId, { resolution, expiresAt: this.now() + SUCCESS_TTL_MS });
    } else if (resolution.status !== 'agent-unavailable') {
      this.cache.set(agentId, { resolution, expiresAt: this.now() + FAILURE_TTL_MS });
    }
    return resolution;
  }

  private async resolveWithoutCache(agentId: string): Promise<RootResolution> {
    const cwd = await this.readWorkingDirectory(agentId);
    if (cwd === null) {
      return { status: 'agent-unavailable' };
    }

    const root = await this.findProjectRoot(cwd);
    if (root === null) {
      return { status: 'project-not-found' };
    }

    const savedDirectory = path.join(root, 'Saved');
    const uaipDirectory = path.join(savedDirectory, 'UAIP');
    const savedKind = await this.classifyDirectory(savedDirectory);
    if (savedKind === 'link') {
      return { status: 'link-refused' };
    }
    if (savedKind === 'missing') {
      return { status: 'project-not-found' };
    }
    const uaipKind = await this.classifyDirectory(uaipDirectory);
    if (uaipKind === 'link') {
      return { status: 'link-refused' };
    }
    if (uaipKind === 'missing') {
      return { status: 'project-not-found' };
    }

    try {
      const base = await this.realpath(uaipDirectory);
      return { status: 'ok', root, base };
    } catch {
      return { status: 'project-not-found' };
    }
  }

  /** The agent's working directory, or null when Paseo has none, fails, or does not answer in time. */
  private async readWorkingDirectory(agentId: string): Promise<string | null> {
    const timeout = new AbortController();
    const timer = setTimeout(() => timeout.abort(), REFRESH_TIMEOUT_MS);
    try {
      const refreshed = await raceWithDeadline(this.refreshAgent(agentId), timeout.signal, null);
      if (refreshed === null) {
        return null;
      }
      const cwd = refreshed.agent.cwd;
      return typeof cwd === 'string' && cwd.length > 0 ? cwd : null;
    } catch {
      return null;
    } finally {
      clearTimeout(timer);
    }
  }

  /** The first folder from `cwd` upward that directly holds a `*.uproject`, or null. */
  private async findProjectRoot(cwd: string): Promise<string | null> {
    const home = this.homedir();
    let directory = path.resolve(cwd);
    for (let level = 0; level <= MAX_ASCENT_LEVELS; level += 1) {
      if (isSearchBoundary(directory, home)) {
        return null;
      }
      if (await this.holdsUproject(directory)) {
        return directory;
      }
      const parent = path.dirname(directory);
      if (parent === directory) {
        return null;
      }
      directory = parent;
    }
    return null;
  }

  private async holdsUproject(directory: string): Promise<boolean> {
    let handle: Awaited<ReturnType<NonNullable<AgentRootResolverDeps['opendir']>>>;
    try {
      handle = await this.opendir(directory);
    } catch {
      return false;
    }
    try {
      let seen = 0;
      for await (const entry of handle) {
        seen += 1;
        if (entry.name.toLowerCase().endsWith('.uproject') && !entry.isDirectory()) {
          return true;
        }
        if (seen >= MAX_DIRECTORY_ENTRIES) {
          return false;
        }
      }
      return false;
    } catch {
      return false;
    } finally {
      try {
        await handle.close();
      } catch {
        // Already closed by the iterator running to its end.
      }
    }
  }

  private async classifyDirectory(target: string): Promise<'directory' | 'link' | 'missing'> {
    try {
      const stats = await this.lstat(target);
      if (stats.isSymbolicLink()) {
        return 'link';
      }
      return stats.isDirectory() ? 'directory' : 'missing';
    } catch {
      return 'missing';
    }
  }
}

/**
 * Waits for `promise`, or answers `whenAborted` as soon as `signal` fires. The promise itself is not
 * cancelled; a rejection after the early answer is swallowed.
 */
async function raceWithDeadline<T, U>(promise: Promise<T>, signal: AbortSignal | undefined, whenAborted: U): Promise<T | U> {
  if (signal === undefined) {
    return await promise;
  }
  if (signal.aborted) {
    promise.catch(() => undefined);
    return whenAborted;
  }
  let onAbort: () => void = () => undefined;
  const aborted = new Promise<U>((resolve) => {
    onAbort = () => resolve(whenAborted);
    signal.addEventListener('abort', onAbort, { once: true });
  });
  try {
    return await Promise.race([promise, aborted]);
  } finally {
    signal.removeEventListener('abort', onAbort);
  }
}
