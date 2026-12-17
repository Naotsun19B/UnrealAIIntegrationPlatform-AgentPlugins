import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  AgentRootResolver,
  FAILURE_TTL_MS,
  MAX_ASCENT_LEVELS,
  MAX_DIRECTORY_ENTRIES,
  REFRESH_TIMEOUT_MS,
  SUCCESS_TTL_MS,
  isSearchBoundary,
  type AgentRootResolverDeps,
  type RefreshedAgent,
} from '../server/agent-root-resolver';

let scratch: string;

beforeEach(() => {
  scratch = fs.mkdtempSync(path.join(os.tmpdir(), 'uaip-root-resolver-'));
});

afterEach(() => {
  vi.useRealTimers();
  // rmSync removes a junction itself without following it into the target.
  fs.rmSync(scratch, { recursive: true, force: true });
});

/** Makes a project folder with `Saved/UAIP` (unless told otherwise) and returns its root. */
function makeProject(parent: string, name = 'Proj', withUaip = true): string {
  const root = path.join(parent, name);
  fs.mkdirSync(path.join(root, 'Saved', withUaip ? 'UAIP' : ''), { recursive: true });
  fs.writeFileSync(path.join(root, `${name}.uproject`), '{}');
  return root;
}

function makeResolver(cwd: string | null | undefined, overrides: Partial<AgentRootResolverDeps> = {}) {
  const refreshAgent = vi.fn(
    async (): Promise<RefreshedAgent | null> => (cwd === undefined ? null : { agent: { cwd } }),
  );
  const resolver = new AgentRootResolver({
    refreshAgent,
    homedir: () => path.join(scratch, 'home-that-does-not-matter'),
    ...overrides,
  });
  return { resolver, refreshAgent };
}

describe('resolve: finding the project', () => {
  it('resolves when the cwd is the project root', async () => {
    const root = makeProject(scratch);
    const { resolver } = makeResolver(root);
    const result = await resolver.resolve('agent');
    expect(result).toEqual({
      status: 'ok',
      root,
      base: fs.realpathSync.native(path.join(root, 'Saved', 'UAIP')),
    });
  });

  it('resolves from a folder below the project root', async () => {
    const root = makeProject(scratch);
    const deep = path.join(root, 'Source', 'Mod', 'Private');
    fs.mkdirSync(deep, { recursive: true });
    const { resolver } = makeResolver(deep);
    const result = await resolver.resolve('agent');
    expect(result.status).toBe('ok');
    expect(result.status === 'ok' ? result.root : '').toBe(root);
  });

  it('matches the .uproject extension without regard to case', async () => {
    const root = path.join(scratch, 'Upper');
    fs.mkdirSync(path.join(root, 'Saved', 'UAIP'), { recursive: true });
    fs.writeFileSync(path.join(root, 'Upper.UPROJECT'), '{}');
    const { resolver } = makeResolver(root);
    expect((await resolver.resolve('agent')).status).toBe('ok');
  });

  it('ignores a directory whose name ends with .uproject', async () => {
    const root = path.join(scratch, 'Fake');
    fs.mkdirSync(path.join(root, 'Saved', 'UAIP'), { recursive: true });
    fs.mkdirSync(path.join(root, 'Not.uproject'));
    const { resolver } = makeResolver(root);
    expect((await resolver.resolve('agent')).status).toBe('project-not-found');
  });

  it('finds a project exactly 8 levels above the cwd', async () => {
    const root = makeProject(scratch);
    let cwd = root;
    for (let level = 0; level < MAX_ASCENT_LEVELS; level += 1) {
      cwd = path.join(cwd, `d${level}`);
    }
    fs.mkdirSync(cwd, { recursive: true });
    const { resolver } = makeResolver(cwd);
    expect((await resolver.resolve('agent')).status).toBe('ok');
  });

  it('does not find a project 9 levels above the cwd', async () => {
    const root = makeProject(scratch);
    let cwd = root;
    for (let level = 0; level < MAX_ASCENT_LEVELS + 1; level += 1) {
      cwd = path.join(cwd, `d${level}`);
    }
    fs.mkdirSync(cwd, { recursive: true });
    const { resolver } = makeResolver(cwd);
    expect((await resolver.resolve('agent')).status).toBe('project-not-found');
  });

  it('stops at the home folder even when it holds a .uproject', async () => {
    const home = makeProject(scratch, 'HomeLike');
    const cwd = path.join(home, 'work');
    fs.mkdirSync(cwd);
    const { resolver } = makeResolver(cwd, { homedir: () => home });
    expect((await resolver.resolve('agent')).status).toBe('project-not-found');
  });

  it('still finds a project that lies below the home folder', async () => {
    const home = path.join(scratch, 'home');
    const root = makeProject(home);
    const { resolver } = makeResolver(path.join(root, 'Saved'), { homedir: () => home });
    expect((await resolver.resolve('agent')).status).toBe('ok');
  });

  it('gives up on a folder after reading 4,096 entries', async () => {
    const root = path.join(scratch, 'Crowded');
    fs.mkdirSync(path.join(root, 'Saved', 'UAIP'), { recursive: true });
    const entries: string[] = [];
    for (let index = 0; index < MAX_DIRECTORY_ENTRIES + 10; index += 1) {
      entries.push(`file-${index}.txt`);
    }
    // The .uproject comes after the cap, so it must not be seen.
    entries.push('Late.uproject');
    const dirent = (name: string) => ({ name, isDirectory: () => false });
    let closed = false;
    const opendir = vi.fn(async () => ({
      async *[Symbol.asyncIterator]() {
        for (const name of entries) {
          yield dirent(name) as unknown as fs.Dirent;
        }
      },
      async close() {
        closed = true;
      },
    }));
    const { resolver } = makeResolver(root, { opendir });
    expect((await resolver.resolve('agent')).status).toBe('project-not-found');
    expect(closed).toBe(true);
  });

  it('is project-not-found when there is no .uproject anywhere', async () => {
    const cwd = path.join(scratch, 'a', 'b');
    fs.mkdirSync(cwd, { recursive: true });
    const { resolver } = makeResolver(cwd);
    expect((await resolver.resolve('agent')).status).toBe('project-not-found');
  });

  it('is project-not-found when the cwd does not exist', async () => {
    const { resolver } = makeResolver(path.join(scratch, 'missing', 'dir'));
    expect((await resolver.resolve('agent')).status).toBe('project-not-found');
  });
});

describe('isSearchBoundary', () => {
  it('treats the home folder as a boundary, ignoring a trailing separator', () => {
    const home = path.join(scratch, 'home');
    expect(isSearchBoundary(home, home)).toBe(true);
    expect(isSearchBoundary(home + path.sep, home)).toBe(true);
    expect(isSearchBoundary(path.join(home, 'child'), home)).toBe(false);
  });

  it('treats a filesystem root as a boundary', () => {
    const root = path.parse(scratch).root;
    expect(isSearchBoundary(root, path.join(scratch, 'home'))).toBe(true);
  });

  it.skipIf(process.platform !== 'win32')('treats a UNC share root as a boundary', () => {
    const home = path.join(scratch, 'home');
    expect(isSearchBoundary('\\\\server\\share', home)).toBe(true);
    expect(isSearchBoundary('\\\\server\\share\\', home)).toBe(true);
    expect(isSearchBoundary('\\\\server\\share\\folder', home)).toBe(false);
  });

  it.skipIf(process.platform !== 'win32')('compares the home folder without regard to case on Windows', () => {
    const home = path.join(scratch, 'Home');
    expect(isSearchBoundary(home.toUpperCase(), home.toLowerCase())).toBe(true);
  });
});

describe('resolve: Saved and Saved/UAIP', () => {
  it('is project-not-found when Saved is missing', async () => {
    const root = path.join(scratch, 'NoSaved');
    fs.mkdirSync(root);
    fs.writeFileSync(path.join(root, 'NoSaved.uproject'), '{}');
    const { resolver } = makeResolver(root);
    expect((await resolver.resolve('agent')).status).toBe('project-not-found');
  });

  it('is project-not-found when Saved/UAIP is missing', async () => {
    const root = makeProject(scratch, 'NoUaip', false);
    const { resolver } = makeResolver(root);
    expect((await resolver.resolve('agent')).status).toBe('project-not-found');
  });

  it('is project-not-found when Saved/UAIP is a file', async () => {
    const root = makeProject(scratch, 'FileUaip', false);
    fs.writeFileSync(path.join(root, 'Saved', 'UAIP'), 'x');
    const { resolver } = makeResolver(root);
    expect((await resolver.resolve('agent')).status).toBe('project-not-found');
  });

  it('refuses a Saved that is a junction', async () => {
    const root = path.join(scratch, 'JunctionSaved');
    fs.mkdirSync(root);
    fs.writeFileSync(path.join(root, 'JunctionSaved.uproject'), '{}');
    const elsewhere = path.join(scratch, 'elsewhere');
    fs.mkdirSync(path.join(elsewhere, 'UAIP'), { recursive: true });
    fs.symlinkSync(elsewhere, path.join(root, 'Saved'), 'junction');
    const { resolver } = makeResolver(root);
    expect((await resolver.resolve('agent')).status).toBe('link-refused');
  });

  it('refuses a Saved/UAIP that is a junction', async () => {
    const root = makeProject(scratch, 'JunctionUaip', false);
    const elsewhere = path.join(scratch, 'elsewhere2');
    fs.mkdirSync(elsewhere);
    fs.symlinkSync(elsewhere, path.join(root, 'Saved', 'UAIP'), 'junction');
    const { resolver } = makeResolver(root);
    expect((await resolver.resolve('agent')).status).toBe('link-refused');
  });

  it('uses the realpath function it was given for the base', async () => {
    const root = makeProject(scratch);
    const realpath = vi.fn(async (target: string) => `${target}-real`);
    const { resolver } = makeResolver(root, { realpath });
    const result = await resolver.resolve('agent');
    expect(realpath).toHaveBeenCalledWith(path.join(root, 'Saved', 'UAIP'));
    expect(result.status === 'ok' ? result.base : '').toBe(`${path.join(root, 'Saved', 'UAIP')}-real`);
  });

  it('is project-not-found when the realpath fails', async () => {
    const root = makeProject(scratch);
    const { resolver } = makeResolver(root, {
      realpath: async () => {
        throw new Error('boom');
      },
    });
    expect((await resolver.resolve('agent')).status).toBe('project-not-found');
  });
});

describe('resolve: the agent', () => {
  it('is agent-unavailable when refresh resolves null', async () => {
    const { resolver } = makeResolver(undefined);
    expect((await resolver.resolve('agent')).status).toBe('agent-unavailable');
  });

  it('is agent-unavailable when the cwd is null', async () => {
    const { resolver } = makeResolver(null);
    expect((await resolver.resolve('agent')).status).toBe('agent-unavailable');
  });

  it('is agent-unavailable when the cwd is empty', async () => {
    const { resolver } = makeResolver('');
    expect((await resolver.resolve('agent')).status).toBe('agent-unavailable');
  });

  it('is agent-unavailable when refresh rejects', async () => {
    const { resolver } = makeResolver(scratch, {
      refreshAgent: async () => {
        throw new Error('gone');
      },
    });
    expect((await resolver.resolve('agent')).status).toBe('agent-unavailable');
  });

  it('is agent-unavailable when refresh does not answer within 10 seconds', async () => {
    vi.useFakeTimers();
    const { resolver } = makeResolver(scratch, { refreshAgent: () => new Promise(() => undefined) });
    const pending = resolver.resolve('agent');
    await vi.advanceTimersByTimeAsync(REFRESH_TIMEOUT_MS + 1);
    expect((await pending).status).toBe('agent-unavailable');
  });

  it('stops waiting when the request deadline fires, before the 10 seconds', async () => {
    vi.useFakeTimers();
    const { resolver } = makeResolver(scratch, { refreshAgent: () => new Promise(() => undefined) });
    const deadline = new AbortController();
    const pending = resolver.resolve('agent', { deadline: deadline.signal });
    await vi.advanceTimersByTimeAsync(1000);
    deadline.abort();
    expect((await pending).status).toBe('agent-unavailable');
  });

  it('answers at once when the deadline has already fired', async () => {
    const { resolver } = makeResolver(scratch, { refreshAgent: () => new Promise(() => undefined) });
    const deadline = new AbortController();
    deadline.abort();
    expect((await resolver.resolve('agent', { deadline: deadline.signal })).status).toBe('agent-unavailable');
  });
});

describe('resolve: caching and sharing', () => {
  it('caches a success for 5 minutes', async () => {
    const root = makeProject(scratch);
    let now = 1_000;
    const { resolver, refreshAgent } = makeResolver(root, { now: () => now });
    await resolver.resolve('agent');
    now += SUCCESS_TTL_MS - 1;
    await resolver.resolve('agent');
    expect(refreshAgent).toHaveBeenCalledTimes(1);
    now += 2;
    await resolver.resolve('agent');
    expect(refreshAgent).toHaveBeenCalledTimes(2);
  });

  it('caches project-not-found for 30 seconds', async () => {
    const cwd = path.join(scratch, 'plain');
    fs.mkdirSync(cwd);
    let now = 1_000;
    const { resolver, refreshAgent } = makeResolver(cwd, { now: () => now });
    await resolver.resolve('agent');
    now += FAILURE_TTL_MS - 1;
    expect((await resolver.resolve('agent')).status).toBe('project-not-found');
    expect(refreshAgent).toHaveBeenCalledTimes(1);
    now += 2;
    await resolver.resolve('agent');
    expect(refreshAgent).toHaveBeenCalledTimes(2);
  });

  it('caches link-refused for 30 seconds', async () => {
    const root = makeProject(scratch, 'Linked', false);
    const elsewhere = path.join(scratch, 'elsewhere3');
    fs.mkdirSync(elsewhere);
    fs.symlinkSync(elsewhere, path.join(root, 'Saved', 'UAIP'), 'junction');
    let now = 1_000;
    const { resolver, refreshAgent } = makeResolver(root, { now: () => now });
    await resolver.resolve('agent');
    now += FAILURE_TTL_MS - 1;
    expect((await resolver.resolve('agent')).status).toBe('link-refused');
    expect(refreshAgent).toHaveBeenCalledTimes(1);
  });

  it('does not cache agent-unavailable', async () => {
    const { resolver, refreshAgent } = makeResolver(null);
    await resolver.resolve('agent');
    await resolver.resolve('agent');
    expect(refreshAgent).toHaveBeenCalledTimes(2);
  });

  it('keeps the agents apart', async () => {
    const root = makeProject(scratch);
    const { resolver, refreshAgent } = makeResolver(root);
    await resolver.resolve('one');
    await resolver.resolve('two');
    expect(refreshAgent).toHaveBeenCalledTimes(2);
  });

  it('shares one resolution between callers asking at the same time', async () => {
    const root = makeProject(scratch);
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const refreshAgent = vi.fn(async (): Promise<RefreshedAgent | null> => {
      await gate;
      return { agent: { cwd: root } };
    });
    const resolver = new AgentRootResolver({ refreshAgent, homedir: () => path.join(scratch, 'h') });
    const first = resolver.resolve('agent');
    const second = resolver.resolve('agent');
    release();
    expect((await first).status).toBe('ok');
    expect((await second).status).toBe('ok');
    expect(refreshAgent).toHaveBeenCalledTimes(1);
  });

  it('does not keep a failed resolution for the next caller', async () => {
    const root = makeProject(scratch);
    let calls = 0;
    const refreshAgent = vi.fn(async (): Promise<RefreshedAgent | null> => {
      calls += 1;
      if (calls === 1) {
        throw new Error('first fails');
      }
      return { agent: { cwd: root } };
    });
    const resolver = new AgentRootResolver({ refreshAgent, homedir: () => path.join(scratch, 'h') });
    expect((await resolver.resolve('agent')).status).toBe('agent-unavailable');
    expect((await resolver.resolve('agent')).status).toBe('ok');
  });

  it('lets the shared resolution finish for the next caller after one caller leaves at its deadline', async () => {
    const root = makeProject(scratch);
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const refreshAgent = vi.fn(async (): Promise<RefreshedAgent | null> => {
      await gate;
      return { agent: { cwd: root } };
    });
    const resolver = new AgentRootResolver({ refreshAgent, homedir: () => path.join(scratch, 'h') });
    const deadline = new AbortController();
    const leaving = resolver.resolve('agent', { deadline: deadline.signal });
    deadline.abort();
    expect((await leaving).status).toBe('agent-unavailable');
    release();
    // The shared resolution finished in the background and was cached.
    await vi.waitFor(async () => {
      expect((await resolver.resolve('agent')).status).toBe('ok');
    });
    expect(refreshAgent).toHaveBeenCalledTimes(1);
  });
});
