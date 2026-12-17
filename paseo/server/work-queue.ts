// Runs the image work of the server (open, decode, shrink, compress) with a fixed number of slots,
// a bounded waiting line, and two kinds of time limit.
//
// - Requests for the same key share one piece of work and never take a second slot.
// - A full waiting line answers `busy` at once instead of growing.
// - Each request has its own deadline. A request that reaches it leaves with `busy`, but the shared
//   work is not cancelled: work that has started runs to the end so its result can still be cached,
//   and the client's automatic retry then finds it. Work that has not started yet is dropped from the
//   line once every request waiting for it has left, since nobody would use its result.
// - Work that has started is stopped after an absolute limit counted from the moment it took a slot.
//   Its signal is aborted and every request still waiting for it gets `timed-out`. The slot is given
//   back only when the work itself settles, after it has closed what it opened.
//
// A piece of work is removed from the sharing table as soon as it ends, whether it succeeded or
// failed, so a failure is never handed to a later request. Keeping a success is the job of the cache:
// the work function stores its own result before it resolves, so the result is already cached when
// the work leaves the table, even if every request has left at its deadline.

import type { FailureStatus } from '../shared/contracts';

/** How one request for a piece of work ended. */
export type WorkOutcome<T> =
  | { status: 'done'; value: T }
  | { status: Extract<FailureStatus, 'busy' | 'timed-out'> };

/**
 * The work itself. It must stop soon after `signal` fires, and it must close everything it opened
 * before its Promise settles, because the slot is given back only then.
 */
export type WorkFunction<T> = (signal: AbortSignal) => Promise<T>;

/** Knobs of a queue; production code passes only `onTimedOut` and gets the fixed limits. */
export interface WorkQueueOptions {
  /** How many pieces of work run at the same time. */
  concurrency?: number;

  /** How many pieces of work may wait for a slot; beyond this a new key is answered with `busy`. */
  maxWaiting?: number;

  /** How long a piece of work may run after taking its slot before it is stopped, in milliseconds. */
  absoluteLimitMs?: number;

  /**
   * Called with the key when the absolute limit stops a piece of work, before any request hears of it.
   * It runs even when every request has already left, so the caller can remember the key as timed out.
   */
  onTimedOut?: (key: string) => void;
}

/** Options of one request. */
export interface WorkRequestOptions {
  /**
   * Fires when the request reaches its deadline. The request then answers `busy` and stops waiting;
   * the shared work is not cancelled by it.
   */
  deadline?: AbortSignal;
}

/** Image work running at the same time. */
export const DEFAULT_CONCURRENCY = 2;

/** Pieces of image work allowed to wait for a slot. */
export const DEFAULT_MAX_WAITING = 32;

/** Absolute limit of one piece of image work, counted from the moment it took a slot. */
export const DEFAULT_ABSOLUTE_LIMIT_MS = 45_000;

const BUSY: WorkOutcome<never> = { status: 'busy' };
const TIMED_OUT: WorkOutcome<never> = { status: 'timed-out' };

// One request waiting for a piece of work. Exactly one of the two callbacks is called, once.
interface Waiter<T> {
  resolve: (outcome: WorkOutcome<T>) => void;
  reject: (error: unknown) => void;
}

// One piece of work and the requests waiting for it.
interface Job<T> {
  key: string;
  work: WorkFunction<T>;

  // Requests that still wait for the result. A request leaves this set when it is answered.
  waiters: Set<Waiter<T>>;

  // `waiting` until it takes a slot, `running` while the work runs, `finished` once it is answered
  // (the work itself may still be running after the absolute limit, holding its slot).
  state: 'waiting' | 'running' | 'finished';
}

/**
 * A work queue keyed by a string. The key identifies the work: two requests with the same key must
 * ask for the same result, because the second one is given the result of the first one's work.
 */
export class WorkQueue<T> {
  private readonly concurrency: number;
  private readonly maxWaiting: number;
  private readonly absoluteLimitMs: number;
  private readonly onTimedOut: ((key: string) => void) | undefined;

  // Work that is waiting or running and can still be shared, by key.
  private readonly jobsByKey = new Map<string, Job<T>>();

  // Work waiting for a slot, oldest first.
  private readonly waitingJobs: Job<T>[] = [];

  // Slots held by work that has not settled yet, including work stopped by the absolute limit.
  private heldSlots = 0;

  constructor(options: WorkQueueOptions = {}) {
    this.concurrency = options.concurrency ?? DEFAULT_CONCURRENCY;
    this.maxWaiting = options.maxWaiting ?? DEFAULT_MAX_WAITING;
    this.absoluteLimitMs = options.absoluteLimitMs ?? DEFAULT_ABSOLUTE_LIMIT_MS;
    this.onTimedOut = options.onTimedOut;
  }

  /** Slots currently held, including those of work stopped by the absolute limit but not yet settled. */
  get runningCount(): number {
    return this.heldSlots;
  }

  /** Pieces of work waiting for a slot. */
  get waitingCount(): number {
    return this.waitingJobs.length;
  }

  /**
   * Runs `work` under `key`, or joins the work already waiting or running under that key
   * (then `work` is not used). The Promise rejects only when the work itself rejects.
   */
  run(key: string, work: WorkFunction<T>, options: WorkRequestOptions = {}): Promise<WorkOutcome<T>> {
    const deadline = options.deadline;
    if (deadline?.aborted) {
      return Promise.resolve(BUSY);
    }

    const sharedJob = this.jobsByKey.get(key);
    if (sharedJob !== undefined) {
      return this.addWaiter(sharedJob, deadline);
    }

    const canStartNow = this.heldSlots < this.concurrency && this.waitingJobs.length === 0;
    if (!canStartNow && this.waitingJobs.length >= this.maxWaiting) {
      return Promise.resolve(BUSY);
    }

    const job: Job<T> = { key, work, waiters: new Set(), state: 'waiting' };
    this.jobsByKey.set(key, job);

    // The waiter is added before the work starts so that no outcome can be delivered before it exists.
    const outcome = this.addWaiter(job, deadline);
    if (canStartNow) {
      this.start(job);
    } else {
      this.waitingJobs.push(job);
    }
    return outcome;
  }

  // Adds one request to a job and answers it with `busy` when its deadline fires first.
  private addWaiter(job: Job<T>, deadline: AbortSignal | undefined): Promise<WorkOutcome<T>> {
    return new Promise<WorkOutcome<T>>((resolve, reject) => {
      const onDeadline = (): void => {
        this.leave(job, waiter);
      };
      const waiter: Waiter<T> = {
        resolve: (outcome) => {
          deadline?.removeEventListener('abort', onDeadline);
          resolve(outcome);
        },
        reject: (error) => {
          deadline?.removeEventListener('abort', onDeadline);
          reject(error);
        },
      };

      job.waiters.add(waiter);
      deadline?.addEventListener('abort', onDeadline, { once: true });
    });
  }

  // A request reached its deadline: answer it with `busy`, and drop the job if it has not started
  // and nobody waits for it any more. Work that has started is left running.
  private leave(job: Job<T>, waiter: Waiter<T>): void {
    if (!job.waiters.delete(waiter)) {
      return;
    }
    waiter.resolve(BUSY);

    if (job.state === 'waiting' && job.waiters.size === 0) {
      const index = this.waitingJobs.indexOf(job);
      if (index >= 0) {
        this.waitingJobs.splice(index, 1);
      }
      this.finish(job);
    }
  }

  // Gives the job a slot and runs its work under the absolute limit.
  private start(job: Job<T>): void {
    job.state = 'running';
    this.heldSlots += 1;

    const controller = new AbortController();
    const limitTimer = setTimeout(() => {
      if (job.state === 'finished') {
        return;
      }
      controller.abort();

      // Remembered before the key leaves the sharing table, so a request arriving in between
      // is answered from the memory and does not start the same long work again.
      this.notifyTimedOut(job.key);
      this.deliver(job, (waiter) => waiter.resolve(TIMED_OUT));
    }, this.absoluteLimitMs);

    const release = (): void => {
      clearTimeout(limitTimer);
      this.heldSlots -= 1;
      this.startWaitingJobs();
    };

    let workPromise: Promise<T>;
    try {
      workPromise = Promise.resolve(job.work(controller.signal));
    } catch (error) {
      workPromise = Promise.reject(error);
    }

    // Both branches handle the outcome, so a rejection after the absolute limit (or with no request
    // left) is consumed here and never becomes an unhandled rejection.
    workPromise.then(
      (value) => {
        this.deliver(job, (waiter) => waiter.resolve({ status: 'done', value }));
        release();
      },
      (error: unknown) => {
        this.deliver(job, (waiter) => waiter.reject(error));
        release();
      },
    );
  }

  // Answers every request still waiting for the job, once; later calls do nothing.
  private deliver(job: Job<T>, answer: (waiter: Waiter<T>) => void): void {
    if (job.state === 'finished') {
      return;
    }
    this.finish(job);

    const waiters = [...job.waiters];
    job.waiters.clear();
    for (const waiter of waiters) {
      answer(waiter);
    }
  }

  // Marks the job as ended and removes it from the sharing table, so the next request starts afresh.
  private finish(job: Job<T>): void {
    job.state = 'finished';
    if (this.jobsByKey.get(job.key) === job) {
      this.jobsByKey.delete(job.key);
    }
  }

  // Starts waiting work, oldest first, while slots are free.
  private startWaitingJobs(): void {
    while (this.heldSlots < this.concurrency && this.waitingJobs.length > 0) {
      const job = this.waitingJobs.shift();
      if (job !== undefined) {
        this.start(job);
      }
    }
  }

  // Reports a stopped key to the owner. A throwing callback must not break the queue's own state,
  // which runs inside a timer callback where an exception would take down the server process.
  private notifyTimedOut(key: string): void {
    try {
      this.onTimedOut?.(key);
    } catch {
      // The memory of the timed-out key is only an optimisation; losing one entry is harmless.
    }
  }
}
