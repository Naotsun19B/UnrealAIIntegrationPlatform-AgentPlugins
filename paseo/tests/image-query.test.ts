import { describe, expect, it } from 'vitest';
import {
  BusyError,
  COMMON_QUERY_OPTIONS,
  MAX_CONCURRENT_REQUESTS,
  SlotAbortedError,
  SlotGate,
  classifyQueryKey,
  gcTimeFor,
  imageQueryKey,
  retryDelayMs,
  runInSlot,
  shouldRetry,
  throwOnBusy,
} from '../client/image-query';

/** One RPC whose end the test decides. */
interface ControlledCall {
  started: boolean;
  start(): Promise<string>;
  resolve(value: string): void;
  reject(error: unknown): void;
}

function makeCall(): ControlledCall {
  let resolveInner: (value: string) => void = () => {};
  let rejectInner: (error: unknown) => void = () => {};
  const promise = new Promise<string>((resolve, reject) => {
    resolveInner = resolve;
    rejectInner = reject;
  });
  const call: ControlledCall = {
    started: false,
    start: () => {
      call.started = true;
      return promise;
    },
    resolve: (value) => resolveInner(value),
    reject: (error) => rejectInner(error),
  };
  return call;
}

/** Lets pending Promise continuations run. */
async function flush(): Promise<void> {
  for (let i = 0; i < 5; i += 1) {
    await Promise.resolve();
  }
}

describe('retry rules', () => {
  it('resends only BusyError, and only for the first three failures', () => {
    expect(shouldRetry(0, new BusyError())).toBe(true);
    expect(shouldRetry(2, new BusyError())).toBe(true);
    expect(shouldRetry(3, new BusyError())).toBe(false);
    expect(shouldRetry(0, new Error('disconnected'))).toBe(false);
    expect(shouldRetry(0, new SlotAbortedError())).toBe(false);
    expect(shouldRetry(0, 'busy')).toBe(false);
  });

  it('waits 2, 4 and 8 seconds between resends', () => {
    expect([0, 1, 2].map(retryDelayMs)).toEqual([2000, 4000, 8000]);
  });

  it('is wired into the shared options and never refetches on its own', () => {
    expect(COMMON_QUERY_OPTIONS.retry).toBe(shouldRetry);
    expect(COMMON_QUERY_OPTIONS.retryDelay).toBe(retryDelayMs);
    expect(COMMON_QUERY_OPTIONS.retryOnMount).toBe(false);
    expect(COMMON_QUERY_OPTIONS.refetchOnMount).toBe(false);
    expect(COMMON_QUERY_OPTIONS.refetchOnWindowFocus).toBe(false);
    expect(COMMON_QUERY_OPTIONS.refetchOnReconnect).toBe(false);
    expect(COMMON_QUERY_OPTIONS.staleTime).toBe(Infinity);
  });
});

describe('throwOnBusy', () => {
  it('throws BusyError for busy and returns every other answer as a value', () => {
    expect(() => throwOnBusy({ status: 'busy' })).toThrow(BusyError);
    for (const status of ['ok', 'timed-out', 'not-found', 'unreadable', 'agent-unavailable']) {
      const answer = { status };
      expect(throwOnBusy(answer)).toBe(answer);
    }
  });
});

describe('cache lifetime and keys', () => {
  it('keeps thumbnails and classifications forever and previews for 60 seconds', () => {
    expect(gcTimeFor('thumbnail')).toBe(Infinity);
    expect(gcTimeFor('classify')).toBe(Infinity);
    expect(gcTimeFor('preview')).toBe(60_000);
  });

  it('puts the host id in every key so hosts do not mix', () => {
    const a = imageQueryKey({ id: 'host-a' }, 'agent', 'session', 'ID', 'thumbnail');
    const b = imageQueryKey({ id: 'host-b' }, 'agent', 'session', 'ID', 'thumbnail');
    expect(a).toEqual(['uaip.artifact-image', 'host-a', 'agent', 'session', 'ID', 'thumbnail']);
    expect(a).not.toEqual(b);
    const preview = imageQueryKey({ id: 'host-a' }, 'agent', 'session', 'ID', 'preview');
    expect(preview).not.toEqual(a);
    const classifyA = classifyQueryKey({ id: 'host-a' }, 'agent', 'session', ['X', 'Y']);
    const classifyB = classifyQueryKey({ id: 'host-b' }, 'agent', 'session', ['X', 'Y']);
    expect(classifyA).toEqual(['uaip.artifact-classify', 'host-a', 'agent', 'session', ['X', 'Y']]);
    expect(classifyA).not.toEqual(classifyB);
  });
});

describe('SlotGate', () => {
  it('allows at most three requests in flight and starts the next as one ends', async () => {
    expect(MAX_CONCURRENT_REQUESTS).toBe(3);
    const gate = new SlotGate(MAX_CONCURRENT_REQUESTS);
    const calls = Array.from({ length: 5 }, makeCall);
    const results = calls.map((call) => runInSlot(gate, call.start));
    await flush();
    expect(calls.map((call) => call.started)).toEqual([true, true, true, false, false]);
    expect(gate.activeCount).toBe(3);
    expect(gate.waitingCount).toBe(2);

    calls[0].resolve('a');
    await flush();
    expect(calls.map((call) => call.started)).toEqual([true, true, true, true, false]);
    expect(gate.activeCount).toBe(3);

    calls[1].resolve('b');
    calls[2].resolve('c');
    calls[3].resolve('d');
    calls[4].resolve('e');
    expect(await Promise.all(results)).toEqual(['a', 'b', 'c', 'd', 'e']);
    expect(gate.activeCount).toBe(0);
    expect(gate.waitingCount).toBe(0);
  });

  it('gives the slot back when the RPC rejects', async () => {
    const gate = new SlotGate(1);
    const failing = makeCall();
    const failed = runInSlot(gate, failing.start);
    await flush();
    expect(gate.activeCount).toBe(1);
    failing.reject(new Error('disconnected'));
    await expect(failed).rejects.toThrow('disconnected');
    expect(gate.activeCount).toBe(0);
  });

  it('gives the slot back when the RPC never answers and the caller times it out', async () => {
    const gate = new SlotGate(1);
    const hung = new Promise<string>(() => {});
    // The timeout lives around the RPC; the slot is still returned in finally when it rejects.
    const withTimeout = runInSlot(gate, () =>
      Promise.race([hung, Promise.reject(new Error('timeout'))]),
    );
    await expect(withTimeout).rejects.toThrow('timeout');
    expect(gate.activeCount).toBe(0);
  });

  it('serves a preview before the ordinary requests that are already waiting', async () => {
    const gate = new SlotGate(1);
    const order: string[] = [];
    const first = makeCall();
    const running = runInSlot(gate, first.start);
    await flush();
    const ordinary = ['t1', 't2'].map((name) => {
      const call = makeCall();
      const result = runInSlot(gate, () => {
        order.push(name);
        return call.start();
      });
      return { call, result };
    });
    const previewCall = makeCall();
    const preview = runInSlot(
      gate,
      () => {
        order.push('preview');
        return previewCall.start();
      },
      { urgent: true },
    );
    const secondPreviewCall = makeCall();
    const secondPreview = runInSlot(
      gate,
      () => {
        order.push('preview2');
        return secondPreviewCall.start();
      },
      { urgent: true },
    );

    first.resolve('x');
    await running;
    await flush();
    previewCall.resolve('p');
    await preview;
    await flush();
    secondPreviewCall.resolve('p2');
    await secondPreview;
    await flush();
    for (const entry of ordinary) {
      entry.call.resolve('t');
      await entry.result;
      await flush();
    }
    expect(order).toEqual(['preview', 'preview2', 't1', 't2']);
  });

  it('does not hold a slot while waiting and never sends an RPC that was aborted in line', async () => {
    const gate = new SlotGate(1);
    const blocker = makeCall();
    const blocked = runInSlot(gate, blocker.start);
    await flush();

    const controller = new AbortController();
    const waiting = makeCall();
    const aborted = runInSlot(gate, waiting.start, { signal: controller.signal });
    await flush();
    expect(gate.waitingCount).toBe(1);

    controller.abort();
    await expect(aborted).rejects.toBeInstanceOf(SlotAbortedError);
    expect(gate.waitingCount).toBe(0);

    blocker.resolve('done');
    await blocked;
    await flush();
    expect(waiting.started).toBe(false);
    expect(gate.activeCount).toBe(0);
  });

  it('rejects at once without taking a slot when the signal is already aborted', async () => {
    const gate = new SlotGate(3);
    const controller = new AbortController();
    controller.abort();
    const call = makeCall();
    await expect(runInSlot(gate, call.start, { signal: controller.signal })).rejects.toBeInstanceOf(
      SlotAbortedError,
    );
    expect(call.started).toBe(false);
    expect(gate.activeCount).toBe(0);
  });

  it('does not hold a slot between a busy answer and its automatic resend', async () => {
    const gate = new SlotGate(1);
    const attempts: string[] = [];
    const send = async (): Promise<{ status: string }> => ({ status: 'busy' });
    await expect(
      runInSlot(gate, async () => {
        attempts.push('sent');
        return throwOnBusy(await send());
      }),
    ).rejects.toBeInstanceOf(BusyError);
    // The slot was returned when the RPC ended, before the retry delay starts.
    expect(gate.activeCount).toBe(0);
    expect(attempts).toEqual(['sent']);
  });

  it('keeps timed-out as a value so it is not resent', async () => {
    const gate = new SlotGate(1);
    const answer = await runInSlot(gate, async () => throwOnBusy({ status: 'timed-out' }));
    expect(answer).toEqual({ status: 'timed-out' });
    expect(shouldRetry(0, answer)).toBe(false);
  });
});
