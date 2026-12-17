import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ImageCache, imageCacheKey } from '../server/image-cache';
import {
  DEFAULT_ABSOLUTE_LIMIT_MS,
  DEFAULT_CONCURRENCY,
  DEFAULT_MAX_WAITING,
  WorkQueue,
  type WorkFunction,
  type WorkOutcome,
} from '../server/work-queue';

/** A piece of work whose end the test decides. Every call of `fn` shares the same ending. */
interface ControlledWork<T> {
  fn: WorkFunction<T>;
  calls: number;
  signals: AbortSignal[];
  resolve(value: T): void;
  reject(error: unknown): void;
}

function controlledWork<T>(): ControlledWork<T> {
  let resolveWork: (value: T) => void = () => undefined;
  let rejectWork: (error: unknown) => void = () => undefined;
  const ending = new Promise<T>((resolve, reject) => {
    resolveWork = resolve;
    rejectWork = reject;
  });
  const work: ControlledWork<T> = {
    calls: 0,
    signals: [],
    fn: (signal) => {
      work.calls += 1;
      work.signals.push(signal);
      return ending;
    },
    resolve: (value) => resolveWork(value),
    reject: (error) => rejectWork(error),
  };
  return work;
}

/** How a request has ended so far, observed without awaiting it. */
interface Tracked<T> {
  settled: boolean;
  outcome?: WorkOutcome<T>;
  error?: unknown;
}

function track<T>(promise: Promise<WorkOutcome<T>>): Tracked<T> {
  const tracked: Tracked<T> = { settled: false };
  promise.then(
    (outcome) => {
      tracked.settled = true;
      tracked.outcome = outcome;
    },
    (error: unknown) => {
      tracked.settled = true;
      tracked.error = error;
    },
  );
  return tracked;
}

/** A deadline signal that fires `ms` milliseconds from now on the fake clock. */
function deadlineAfter(ms: number): AbortSignal {
  const controller = new AbortController();
  setTimeout(() => controller.abort(), ms);
  return controller.signal;
}

/** Lets pending Promise callbacks run without moving the clock. */
async function flush(): Promise<void> {
  await vi.advanceTimersByTimeAsync(0);
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(0);
});

afterEach(() => {
  vi.useRealTimers();
});

describe('WorkQueue limits', () => {
  it('uses two slots, a line of 32 and an absolute limit of 45 seconds by default', () => {
    expect(DEFAULT_CONCURRENCY).toBe(2);
    expect(DEFAULT_MAX_WAITING).toBe(32);
    expect(DEFAULT_ABSOLUTE_LIMIT_MS).toBe(45_000);
  });

  it('runs at most two pieces of work at the same time and starts the next when one ends', async () => {
    const queue = new WorkQueue<string>();
    const first = controlledWork<string>();
    const second = controlledWork<string>();
    const third = controlledWork<string>();

    const firstRequest = track(queue.run('a', first.fn));
    track(queue.run('b', second.fn));
    track(queue.run('c', third.fn));
    await flush();

    expect(first.calls).toBe(1);
    expect(second.calls).toBe(1);
    expect(third.calls).toBe(0);
    expect(queue.runningCount).toBe(2);
    expect(queue.waitingCount).toBe(1);

    first.resolve('first');
    await flush();

    expect(firstRequest.outcome).toEqual({ status: 'done', value: 'first' });
    expect(third.calls).toBe(1);
    expect(queue.runningCount).toBe(2);
    expect(queue.waitingCount).toBe(0);
  });

  it('answers busy at once when 32 pieces of work already wait, without running the new work', async () => {
    const queue = new WorkQueue<string>();
    const blocking = controlledWork<string>();
    queue.run('running-0', blocking.fn);
    queue.run('running-1', blocking.fn);
    const waiting = controlledWork<string>();
    for (let index = 0; index < 32; index += 1) {
      queue.run(`waiting-${index}`, waiting.fn);
    }
    await flush();
    expect(queue.waitingCount).toBe(32);

    const extra = controlledWork<string>();
    const extraRequest = track(queue.run('extra', extra.fn));
    await flush();

    expect(extraRequest.outcome).toEqual({ status: 'busy' });
    expect(extra.calls).toBe(0);
    expect(queue.waitingCount).toBe(32);

    // A request for a key that is already waiting joins it instead of needing a place in the line.
    const joining = track(queue.run('waiting-5', extra.fn));
    await flush();
    expect(joining.settled).toBe(false);
    expect(queue.waitingCount).toBe(32);

    blocking.resolve('done');
    waiting.resolve('done');
    await flush();
  });

  it('answers busy at once for a request whose deadline has already passed', async () => {
    const queue = new WorkQueue<string>();
    const work = controlledWork<string>();
    const controller = new AbortController();
    controller.abort();

    const request = track(queue.run('a', work.fn, { deadline: controller.signal }));
    await flush();

    expect(request.outcome).toEqual({ status: 'busy' });
    expect(work.calls).toBe(0);
    expect(queue.runningCount).toBe(0);
  });
});

describe('WorkQueue sharing', () => {
  it('shares the work of a running key and takes no second slot', async () => {
    const queue = new WorkQueue<string>();
    const work = controlledWork<string>();
    const unused = controlledWork<string>();

    const firstRequest = track(queue.run('same', work.fn));
    const secondRequest = track(queue.run('same', unused.fn));
    await flush();

    expect(work.calls).toBe(1);
    expect(unused.calls).toBe(0);
    expect(queue.runningCount).toBe(1);

    work.resolve('image');
    await flush();

    expect(firstRequest.outcome).toEqual({ status: 'done', value: 'image' });
    expect(secondRequest.outcome).toEqual({ status: 'done', value: 'image' });
  });

  it('shares the work of a waiting key and keeps one place in the line', async () => {
    const queue = new WorkQueue<string>({ concurrency: 1 });
    const blocking = controlledWork<string>();
    const work = controlledWork<string>();
    queue.run('blocking', blocking.fn);

    const firstRequest = track(queue.run('same', work.fn));
    const secondRequest = track(queue.run('same', work.fn));
    await flush();
    expect(queue.waitingCount).toBe(1);

    blocking.resolve('done');
    await flush();
    work.resolve('image');
    await flush();

    expect(work.calls).toBe(1);
    expect(firstRequest.outcome).toEqual({ status: 'done', value: 'image' });
    expect(secondRequest.outcome).toEqual({ status: 'done', value: 'image' });
  });

  it('does not keep a failure: every waiter gets the error and the next request runs the work again', async () => {
    const queue = new WorkQueue<string>();
    const failing = controlledWork<string>();
    const error = new Error('read failed');

    const firstRequest = track(queue.run('same', failing.fn));
    const secondRequest = track(queue.run('same', failing.fn));
    await flush();
    failing.reject(error);
    await flush();

    expect(firstRequest.error).toBe(error);
    expect(secondRequest.error).toBe(error);
    expect(queue.runningCount).toBe(0);

    const retry = controlledWork<string>();
    const retryRequest = track(queue.run('same', retry.fn));
    await flush();
    expect(retry.calls).toBe(1);

    retry.resolve('image');
    await flush();
    expect(retryRequest.outcome).toEqual({ status: 'done', value: 'image' });
  });

  it('turns a synchronous throw of the work into a rejection and gives the slot back', async () => {
    const queue = new WorkQueue<string>();
    const error = new Error('thrown');
    const request = track(
      queue.run('a', () => {
        throw error;
      }),
    );
    await flush();

    expect(request.error).toBe(error);
    expect(queue.runningCount).toBe(0);
  });

  it('does not keep a success in the sharing table once the work has ended', async () => {
    const queue = new WorkQueue<string>();
    const first = controlledWork<string>();
    queue.run('same', first.fn);
    await flush();
    first.resolve('first');
    await flush();

    const second = controlledWork<string>();
    queue.run('same', second.fn);
    await flush();

    expect(second.calls).toBe(1);
    second.resolve('second');
    await flush();
  });
});

describe('WorkQueue deadlines', () => {
  it('answers busy at the deadline, lets the started work finish, and the next request hits the cache', async () => {
    const cache = new ImageCache();
    const queue = new WorkQueue<string>();
    const key = imageCacheKey('C:/Project/Saved/UAIP', 'session', '0123456789abcdef0123456789abcdef', 'thumbnail');
    const png = Buffer.from('shrunk image');

    // The work stores its own result before it resolves, as the server's work does.
    let signal: AbortSignal | undefined;
    const work: WorkFunction<string> = (workSignal) => {
      signal = workSignal;
      return new Promise<string>((resolve) => {
        setTimeout(() => {
          cache.store(key, { status: 'ok', png, width: 4, height: 3 });
          resolve('ok');
        }, 20_000);
      });
    };

    const request = track(queue.run(key, work, { deadline: deadlineAfter(15_000) }));
    await vi.advanceTimersByTimeAsync(14_999);
    expect(request.settled).toBe(false);

    await vi.advanceTimersByTimeAsync(1);
    expect(request.outcome).toEqual({ status: 'busy' });
    expect(signal?.aborted).toBe(false);
    expect(queue.runningCount).toBe(1);
    expect(cache.get(key)).toBeUndefined();

    await vi.advanceTimersByTimeAsync(5_000);
    expect(queue.runningCount).toBe(0);
    expect(cache.get(key)?.png).toBe(png);
  });

  it('keeps waiting work while one request still waits, and drops it when the last one leaves', async () => {
    const queue = new WorkQueue<string>();
    const blocking = controlledWork<string>();
    queue.run('running-0', blocking.fn);
    queue.run('running-1', blocking.fn);
    const waiting = controlledWork<string>();

    const earlyRequest = track(queue.run('waiting', waiting.fn, { deadline: deadlineAfter(10_000) }));
    const lateRequest = track(queue.run('waiting', waiting.fn, { deadline: deadlineAfter(15_000) }));
    await flush();
    expect(queue.waitingCount).toBe(1);

    await vi.advanceTimersByTimeAsync(10_000);
    expect(earlyRequest.outcome).toEqual({ status: 'busy' });
    expect(lateRequest.settled).toBe(false);
    expect(queue.waitingCount).toBe(1);

    await vi.advanceTimersByTimeAsync(5_000);
    expect(lateRequest.outcome).toEqual({ status: 'busy' });
    expect(queue.waitingCount).toBe(0);

    blocking.resolve('done');
    await flush();
    expect(waiting.calls).toBe(0);
    expect(queue.runningCount).toBe(0);

    // The dropped key is not shared any more: a new request runs its own work.
    const fresh = controlledWork<string>();
    queue.run('waiting', fresh.fn);
    await flush();
    expect(fresh.calls).toBe(1);
    fresh.resolve('done');
    await flush();
  });

  it('frees the place in the line of dropped work for a new key', async () => {
    const queue = new WorkQueue<string>({ concurrency: 1, maxWaiting: 1 });
    const blocking = controlledWork<string>();
    queue.run('running', blocking.fn);
    const leaving = controlledWork<string>();
    queue.run('leaving', leaving.fn, { deadline: deadlineAfter(1_000) });
    await flush();

    const refused = track(queue.run('refused', leaving.fn));
    await flush();
    expect(refused.outcome).toEqual({ status: 'busy' });

    await vi.advanceTimersByTimeAsync(1_000);
    const accepted = track(queue.run('accepted', leaving.fn));
    await flush();
    expect(accepted.settled).toBe(false);
    expect(queue.waitingCount).toBe(1);

    blocking.resolve('done');
    leaving.resolve('done');
    await flush();
  });
});

describe('WorkQueue absolute limit', () => {
  it('aborts the work 45 s after it took a slot, answers timed-out, frees the slot once the work closed', async () => {
    const timedOutKeys: string[] = [];
    const queue = new WorkQueue<string>({ concurrency: 1, onTimedOut: (key) => timedOutKeys.push(key) });

    // The work stops at the signal like the PNG shrinker: it closes its file, then reports the abort.
    let signal: AbortSignal | undefined;
    let fileClosed = false;
    const work: WorkFunction<string> = (workSignal) => {
      signal = workSignal;
      return new Promise<string>((resolve) => {
        workSignal.addEventListener('abort', () => {
          setTimeout(() => {
            fileClosed = true;
            resolve('aborted');
          }, 100);
        });
      });
    };
    const request = track(queue.run('slow', work));
    const next = controlledWork<string>();
    track(queue.run('next', next.fn));

    await vi.advanceTimersByTimeAsync(44_999);
    expect(request.settled).toBe(false);
    expect(signal?.aborted).toBe(false);

    await vi.advanceTimersByTimeAsync(1);
    expect(signal?.aborted).toBe(true);
    expect(request.outcome).toEqual({ status: 'timed-out' });
    expect(timedOutKeys).toEqual(['slow']);

    // The slot is still held while the work closes its file.
    expect(fileClosed).toBe(false);
    expect(queue.runningCount).toBe(1);
    expect(next.calls).toBe(0);

    await vi.advanceTimersByTimeAsync(100);
    expect(fileClosed).toBe(true);
    expect(next.calls).toBe(1);

    // The late result of the stopped work does not change the answer.
    expect(request.outcome).toEqual({ status: 'timed-out' });
    next.resolve('done');
    await flush();
  });

  it('leaves no limit timer behind once the work has ended in time', async () => {
    const timedOutKeys: string[] = [];
    const queue = new WorkQueue<string>({ onTimedOut: (key) => timedOutKeys.push(key) });
    const work = controlledWork<string>();
    const request = track(queue.run('a', work.fn));
    await flush();
    expect(vi.getTimerCount()).toBe(1);

    work.resolve('image');
    await flush();
    expect(request.outcome).toEqual({ status: 'done', value: 'image' });
    expect(vi.getTimerCount()).toBe(0);

    await vi.advanceTimersByTimeAsync(DEFAULT_ABSOLUTE_LIMIT_MS);
    expect(work.signals[0]?.aborted).toBe(false);
    expect(timedOutKeys).toEqual([]);
  });

  it('counts the absolute limit from taking a slot, not from the request', async () => {
    const queue = new WorkQueue<string>({ concurrency: 1 });
    const blocking = controlledWork<string>();
    queue.run('running', blocking.fn);
    const waiting = controlledWork<string>();
    const request = track(queue.run('waiting', waiting.fn));
    await flush();

    await vi.advanceTimersByTimeAsync(30_000);
    blocking.resolve('done');
    await flush();
    expect(waiting.calls).toBe(1);

    await vi.advanceTimersByTimeAsync(44_999);
    expect(request.settled).toBe(false);

    await vi.advanceTimersByTimeAsync(1);
    expect(request.outcome).toEqual({ status: 'timed-out' });
    expect(waiting.signals[0]?.aborted).toBe(true);

    waiting.resolve('aborted');
    await flush();
    expect(queue.runningCount).toBe(0);
  });

  it('remembers a timed-out key for 60 seconds even when every request has already left', async () => {
    const cache = new ImageCache();
    const queue = new WorkQueue<string>({ onTimedOut: (key) => cache.rememberTimedOut(key) });
    const key = imageCacheKey('C:/Project/Saved/UAIP', 'session', '0123456789abcdef0123456789abcdef', 'preview');
    const work = controlledWork<string>();

    const request = track(queue.run(key, work.fn, { deadline: deadlineAfter(12_000) }));
    await vi.advanceTimersByTimeAsync(12_000);
    expect(request.outcome).toEqual({ status: 'busy' });
    expect(cache.isTimedOut(key)).toBe(false);

    await vi.advanceTimersByTimeAsync(33_000);
    expect(work.signals[0]?.aborted).toBe(true);
    expect(cache.isTimedOut(key)).toBe(true);

    // The memory says timed-out, never too-large, and nothing was cached as an image.
    expect(cache.get(key)).toBeUndefined();

    work.resolve('aborted');
    await vi.advanceTimersByTimeAsync(59_999);
    expect(cache.isTimedOut(key)).toBe(true);
    await vi.advanceTimersByTimeAsync(1);
    expect(cache.isTimedOut(key)).toBe(false);
  });

  it('consumes a rejection of work that was already stopped', async () => {
    const queue = new WorkQueue<string>();
    const work = controlledWork<string>();
    const request = track(queue.run('a', work.fn));

    await vi.advanceTimersByTimeAsync(45_000);
    expect(request.outcome).toEqual({ status: 'timed-out' });

    work.reject(new Error('stream destroyed'));
    await flush();
    expect(request.error).toBeUndefined();
    expect(queue.runningCount).toBe(0);
  });

  it('keeps the queue working when the timed-out callback throws', async () => {
    const queue = new WorkQueue<string>({
      onTimedOut: () => {
        throw new Error('callback failed');
      },
    });
    const work = controlledWork<string>();
    const request = track(queue.run('a', work.fn));

    await vi.advanceTimersByTimeAsync(45_000);
    expect(request.outcome).toEqual({ status: 'timed-out' });

    work.resolve('aborted');
    await flush();
    expect(queue.runningCount).toBe(0);
  });
});
