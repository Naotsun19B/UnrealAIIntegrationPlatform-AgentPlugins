// The client side of fetching images: query keys, shared query options, the client-wide limit on
// requests in flight, and the automatic resend of `busy` answers.
//
// The pure parts (keys, options, the slot gate, the retry rules, the call wrapper) are exported on
// their own so they can be tested without rendering. The two hooks at the bottom only wire them to
// `useRpc` and `useQuery`.
//
// Every image request of the whole client goes through one gate with three slots. A long timeline
// would otherwise send dozens of requests at once and overflow the server's waiting line. A slot is
// held for one RPC only: the wait before an automatic resend does not hold one.

import { useRpc } from '@getpaseo/plugin/client';
import { useQuery } from '@tanstack/react-query';
import type { UseQueryResult } from '@tanstack/react-query';
import type { z } from 'zod';

import { artifactClassify, artifactImage } from '../shared/contracts';

/** Output of the image RPC: the picture, or the reason there is none. */
export type ArtifactImageOutput = z.output<typeof artifactImage.output>;

/** Output of the classify RPC: the kind of every id, or the reason there is none. */
export type ArtifactClassifyOutput = z.output<typeof artifactClassify.output>;

/** Which size of the image a request asks for. */
export type ImageVariant = 'thumbnail' | 'preview';

/** Requests in flight at the same time across the whole client. */
export const MAX_CONCURRENT_REQUESTS = 3;

/** Automatic resends after a `busy` answer, so a request is sent at most four times in total. */
export const MAX_BUSY_RETRIES = 3;

/** Longest time a decoded preview stays in the cache after its modal closes, in milliseconds. */
export const PREVIEW_GC_TIME_MS = 60_000;

/** The host that serves the plugin; only its id is used, to keep the keys of different hosts apart. */
export interface HostLike {
  id: string;
}

/** Thrown from a query function when the server answered `busy`; it is the only error that is resent. */
export class BusyError extends Error {
  constructor() {
    super('busy');
    this.name = 'BusyError';
  }
}

/** Thrown into a request that left the line before it got a slot. */
export class SlotAbortedError extends Error {
  constructor() {
    super('aborted while waiting for a slot');
    this.name = 'SlotAbortedError';
  }
}

/** Whether a failed query is resent by itself: only `busy` answers are, and only a few times. */
export function shouldRetry(failureCount: number, error: unknown): boolean {
  return (error instanceof BusyError && failureCount < MAX_BUSY_RETRIES);
}

/** Wait before the automatic resend number `attempt` (zero-based): 2, 4, then 8 seconds. */
export function retryDelayMs(attempt: number): number {
  return 2000 * 2 ** attempt;
}

/** Options every artifact query shares: nothing is fetched again unless the user asks. */
export const COMMON_QUERY_OPTIONS = {
  retryOnMount: false,
  refetchOnMount: false,
  refetchOnWindowFocus: false,
  refetchOnReconnect: false,
  staleTime: Infinity,
  retry: shouldRetry,
  retryDelay: retryDelayMs,
} as const;

/** How long a finished query is kept after nothing uses it. Thumbnails and classifications live until the app restarts. */
export function gcTimeFor(variant: ImageVariant | 'classify'): number {
  return (variant === 'preview' ? PREVIEW_GC_TIME_MS : Infinity);
}

/** Query key of one image. The host id keeps the entries of different daemons apart. */
export function imageQueryKey(
  host: HostLike,
  agentId: string,
  sessionId: string,
  artifactId: string,
  variant: ImageVariant,
): readonly unknown[] {
  return ['uaip.artifact-image', host.id, agentId, sessionId, artifactId, variant];
}

/** Query key of one classify request; the ids are the whole chunk, in order. */
export function classifyQueryKey(
  host: HostLike,
  agentId: string,
  sessionId: string,
  artifactIds: readonly string[],
): readonly unknown[] {
  return ['uaip.artifact-classify', host.id, agentId, sessionId, artifactIds];
}

/** Hands a slot back. Calling it more than once does nothing. */
export type ReleaseSlot = () => void;

interface SlotWaiter {
  resolve: (release: ReleaseSlot) => void;
  reject: (error: Error) => void;
  signal: AbortSignal | undefined;
  onAbort: () => void;
}

/**
 * A fixed number of slots with a waiting line. Urgent requests (a preview someone is waiting for)
 * go to the front of the line; the rest keep their arrival order.
 */
export class SlotGate {
  private readonly capacity: number;
  private inUse = 0;
  private readonly line: SlotWaiter[] = [];

  constructor(capacity: number) {
    this.capacity = capacity;
  }

  /** Slots taken right now. */
  get activeCount(): number {
    return this.inUse;
  }

  /** Requests still waiting for a slot. */
  get waitingCount(): number {
    return this.line.length;
  }

  /**
   * Waits for a slot. If `signal` aborts first, the request leaves the line and the returned Promise
   * rejects with {@link SlotAbortedError}, so the caller never sends its RPC.
   */
  acquire(options: { urgent?: boolean; signal?: AbortSignal } = {}): Promise<ReleaseSlot> {
    const { urgent = false, signal } = options;
    if (signal?.aborted) {
      return Promise.reject(new SlotAbortedError());
    }
    if (this.inUse < this.capacity) {
      this.inUse += 1;
      return Promise.resolve(this.makeRelease());
    }
    return new Promise<ReleaseSlot>((resolve, reject) => {
      const waiter: SlotWaiter = {
        resolve,
        reject,
        signal,
        onAbort: () => {
          const index = this.line.indexOf(waiter);
          if (index >= 0) {
            this.line.splice(index, 1);
          }
          reject(new SlotAbortedError());
        },
      };
      signal?.addEventListener('abort', waiter.onAbort, { once: true });
      if (urgent) {
        // Behind earlier urgent requests, ahead of every ordinary one.
        let position = 0;
        while (position < this.line.length && this.urgentWaiters.has(this.line[position])) {
          position += 1;
        }
        this.line.splice(position, 0, waiter);
        this.urgentWaiters.add(waiter);
      } else {
        this.line.push(waiter);
      }
    });
  }

  // Waiters that asked to be served first, so a later urgent request queues behind them.
  private readonly urgentWaiters = new WeakSet<SlotWaiter>();

  private makeRelease(): ReleaseSlot {
    let isReleased = false;
    return () => {
      if (isReleased) {
        return;
      }
      isReleased = true;
      this.inUse -= 1;
      this.serveNext();
    };
  }

  private serveNext(): void {
    while (this.inUse < this.capacity && this.line.length > 0) {
      const waiter = this.line.shift()!;
      waiter.signal?.removeEventListener('abort', waiter.onAbort);
      if (waiter.signal?.aborted) {
        waiter.reject(new SlotAbortedError());
        continue;
      }
      this.inUse += 1;
      waiter.resolve(this.makeRelease());
    }
  }
}

/** The one gate of the client. */
export const clientSlotGate = new SlotGate(MAX_CONCURRENT_REQUESTS);

/**
 * Runs one RPC inside a slot of `gate`. The slot is taken before the RPC is sent and handed back in
 * `finally`, whether the RPC answers, rejects, or times out. A request aborted while it waits for
 * a slot rejects without sending anything.
 */
export async function runInSlot<T>(
  gate: SlotGate,
  send: () => Promise<T>,
  options: { urgent?: boolean; signal?: AbortSignal } = {},
): Promise<T> {
  const release = await gate.acquire(options);
  try {
    return await send();
  } finally {
    release();
  }
}

/**
 * Turns an answer into what the query stores: `busy` becomes a {@link BusyError} (and is resent by
 * `retry`), every other answer, failures included, is returned as a normal value.
 */
export function throwOnBusy<T extends { status: string }>(answer: T): T {
  if (answer.status === 'busy') {
    throw new BusyError();
  }
  return answer;
}

/** Whether a stored failure offers a manual retry (the answer is a transient failure status). */
export { isTransientStatus } from '../shared/contracts';

/**
 * Fetches one image through the client-wide gate. Previews go to the front of the line, since the
 * user pressed a thumbnail and is waiting.
 */
export function useArtifactImage(
  host: HostLike,
  agentId: string,
  sessionId: string,
  artifactId: string,
  variant: ImageVariant,
): UseQueryResult<ArtifactImageOutput, Error> {
  const send = useRpc(artifactImage);
  return useQuery<ArtifactImageOutput, Error>({
    ...COMMON_QUERY_OPTIONS,
    queryKey: imageQueryKey(host, agentId, sessionId, artifactId, variant),
    gcTime: gcTimeFor(variant),
    queryFn: async ({ signal }) => {
      const answer = await runInSlot(
        clientSlotGate,
        () => send({ agentId, sessionId, artifactId, variant }),
        { urgent: (variant === 'preview'), signal },
      );
      return throwOnBusy(answer);
    },
  });
}

/** Asks which of up to 64 ids are images, through the client-wide gate. */
export function useArtifactClassify(
  host: HostLike,
  agentId: string,
  sessionId: string,
  artifactIds: readonly string[],
): UseQueryResult<ArtifactClassifyOutput, Error> {
  const send = useRpc(artifactClassify);
  return useQuery<ArtifactClassifyOutput, Error>({
    ...COMMON_QUERY_OPTIONS,
    queryKey: classifyQueryKey(host, agentId, sessionId, artifactIds),
    gcTime: gcTimeFor('classify'),
    queryFn: async ({ signal }) => {
      const answer = await runInSlot(
        clientSlotGate,
        () => send({ agentId, sessionId, artifactIds: [...artifactIds] }),
        { signal },
      );
      return throwOnBusy(answer);
    },
  });
}
