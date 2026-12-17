// The bodies of the two RPCs: `uaip.artifact-image` and `uaip.artifact-classify`.
//
// The image handler runs the steps in this order:
//   1. Normalise the input and start the request's deadline.
//   2. Resolve the agent's project root (cached).
//   3. Answer from the output cache, or with `timed-out` when the key was recently stopped by the
//      absolute limit.
//   4. Find the file in the session listing.
//   5. Inside the work queue: open the file and shrink it, then cache the result before the work ends.
// Classify runs steps 1, 2 and 4 only; it reads no image.
//
// The deadline of a request only makes that request leave with `busy`. The shared work it waited for
// (the root resolution, the session listing, the shrinking) keeps running and is cached, so the
// client's automatic retry finds the result.
//
// Every failure, including an exception nobody expected, is answered with a status from the contract;
// the handlers never reject, so the only rejection the client can see is the input validation of the
// RPC itself. The exception text and every path stay on the server: a failure is written to the
// server's log as one line with the agent id, the artifact id, the status and the kind of exception.

import type { RpcInput, RpcOutput } from '@getpaseo/plugin';

import type { FailureStatus, artifactClassify, artifactImage } from '../shared/contracts';
import { AgentRootResolver, type AgentRootResolverDeps, type RootResolution } from './agent-root-resolver';
import { mapFsError, withArtifactFile, type ArtifactFileOutcome } from './artifact-file';
import { ImageCache, imageCacheKey, type CachedImage, type ImageWorkResult } from './image-cache';
import {
  shrinkPng,
  type PngByteSource,
  type PngFailureStatus,
  type PngShrinkResult,
  type PngVariant,
} from './png-stream';
import { SessionListing, type ClassifyLookup, type ImageLookup, type LookupOptions } from './session-listing';
import { WorkQueue } from './work-queue';

/** The input of the image RPC, after the contract validated it. */
export type ArtifactImageInput = RpcInput<typeof artifactImage>;

/** The output of the image RPC. */
export type ArtifactImageOutput = RpcOutput<typeof artifactImage>;

/** The input of the classify RPC, after the contract validated it. */
export type ArtifactClassifyInput = RpcInput<typeof artifactClassify>;

/** The output of the classify RPC. */
export type ArtifactClassifyOutput = RpcOutput<typeof artifactClassify>;

/** What the handlers need from the root resolver. `AgentRootResolver` fits it. */
export interface RootResolverPort {
  resolve(agentId: string, options?: { deadline?: AbortSignal }): Promise<RootResolution>;
}

/** What the handlers need from the session listing. `SessionListing` fits it. */
export interface SessionListingPort {
  findImage(base: string, sessionId: string, artifactId: string, options?: LookupOptions): Promise<ImageLookup>;
  classify(base: string, sessionId: string, artifactIds: readonly string[], options?: LookupOptions): Promise<ClassifyLookup>;
}

/** Opens a listed file and runs `use` with the handle; `withArtifactFile` is the production one. */
export type OpenArtifactFile = <T>(
  base: string,
  filePath: string,
  use: (handle: PngByteSource, size: number) => Promise<T>,
) => Promise<ArtifactFileOutcome<T>>;

/** Shrinks one opened PNG; `shrinkPng` is the production one. */
export type ShrinkImage = (
  handle: PngByteSource,
  size: number,
  variant: PngVariant,
  signal: AbortSignal,
) => Promise<PngShrinkResult>;

/**
 * What the handlers are built from. Production code passes `refreshAgent` only; tests replace the
 * parts that touch the file system or decide timing.
 */
export interface ArtifactHandlersOptions {
  /** `paseo.agents.ref(agentId).refresh()`. Used to build the root resolver when `resolver` is not given. */
  refreshAgent?: AgentRootResolverDeps['refreshAgent'];

  /** The root resolver. Defaults to an `AgentRootResolver` over `refreshAgent`. */
  resolver?: RootResolverPort;

  /** The session listing. Defaults to a `SessionListing` whose unexpected errors go to the log. */
  listing?: SessionListingPort;

  /** The output cache and the memory of timed-out keys. */
  cache?: ImageCache;

  /**
   * The image work queue. It must remember a timed-out key in `cache`; when it is not given, one is
   * built that does.
   */
  queue?: WorkQueue<ImageHandlerWorkResult>;

  /** Opens a listed file. Defaults to `withArtifactFile`. */
  openFile?: OpenArtifactFile;

  /** Shrinks an opened file. Defaults to `shrinkPng`. */
  shrink?: ShrinkImage;

  /** Writes one line to the server's log. Defaults to `console.warn`. */
  log?: (line: string) => void;
}

/** The two RPC handlers. Neither ever rejects. */
export interface ArtifactHandlers {
  image(input: ArtifactImageInput): Promise<ArtifactImageOutput>;
  classify(input: ArtifactClassifyInput): Promise<ArtifactClassifyOutput>;
}

/**
 * One finished piece of image work, as the work queue hands it to every request sharing it. A failure
 * caused by an exception carries the kind of the exception for the log line; never its text.
 */
export type ImageHandlerWorkResult = ImageWorkResult & { errorKind?: string };

/**
 * How long a request may take, counted from its arrival: the RPC timeout of 30 seconds minus the time
 * the answer needs on the wire. The preview answer is the larger one, so it gets less time here.
 */
export const REQUEST_DEADLINE_MS: Readonly<Record<PngVariant | 'classify', number>> = {
  thumbnail: 15_000,
  preview: 12_000,
  classify: 15_000,
};

/** Builds the handlers and the shared parts behind them (one per server process). */
export function createArtifactHandlers(options: ArtifactHandlersOptions = {}): ArtifactHandlers {
  const log = safeLog(options.log ?? ((line: string) => console.warn(line)));

  const resolver = options.resolver ?? createDefaultResolver(options.refreshAgent);
  const listing =
    options.listing ??
    new SessionListing({
      onUnexpectedError: (error) => log(`[uaip] session listing failed: status=unreadable error=${errorKindOf(error)}`),
    });
  const cache = options.cache ?? new ImageCache();
  const queue =
    options.queue ?? new WorkQueue<ImageHandlerWorkResult>({ onTimedOut: (key) => cache.rememberTimedOut(key) });
  const openFile: OpenArtifactFile = options.openFile ?? withArtifactFile;
  const shrink: ShrinkImage = options.shrink ?? shrinkPng;

  async function image(input: ArtifactImageInput): Promise<ArtifactImageOutput> {
    const artifactId = input.artifactId.toUpperCase();
    const deadline = startDeadline(REQUEST_DEADLINE_MS[input.variant]);
    let outcome: StatusWithCause<ArtifactImageOutput>;
    try {
      outcome = await answerImage(input.agentId, input.sessionId, artifactId, input.variant, deadline.signal);
    } catch (error) {
      outcome = { output: { status: 'unreadable' }, errorKind: errorKindOf(error) };
    } finally {
      deadline.dispose();
    }

    if (outcome.output.status !== 'ok') {
      log(
        `[uaip] artifact-image failed: agent=${input.agentId} id=${artifactId} variant=${input.variant} ` +
          `status=${outcome.output.status} error=${outcome.errorKind ?? 'none'}`,
      );
    }
    return outcome.output;
  }

  async function answerImage(
    agentId: string,
    sessionId: string,
    artifactId: string,
    variant: PngVariant,
    deadline: AbortSignal,
  ): Promise<StatusWithCause<ArtifactImageOutput>> {
    const root = await resolver.resolve(agentId, { deadline });
    if (root.status !== 'ok') {
      // A request that left the shared resolution at its deadline hears `agent-unavailable`; it is `busy`.
      return failure(deadline.aborted ? 'busy' : root.status);
    }

    const key = imageCacheKey(root.base, sessionId, artifactId, variant);
    const early = answerFromCache(cache, key);
    if (early !== undefined) {
      return { output: early };
    }

    const lookup = await listing.findImage(root.base, sessionId, artifactId, { deadline });
    if (lookup.status !== 'ok') {
      return failure(lookup.status);
    }

    // The listing may have taken a while: look again right before queueing, with no await in between,
    // so a key the absolute limit stopped meanwhile is not started again and a finished one is reused.
    const late = answerFromCache(cache, key);
    if (late !== undefined) {
      return { output: late };
    }

    const filePath = lookup.path;
    const result = await queue.run(
      key,
      async (signal) => {
        const shrunk = await shrinkFile(root.base, filePath, variant, signal);
        // Stored before the work ends, so the result is cached even when every request has left.
        cache.store(key, shrunk);
        return shrunk;
      },
      { deadline },
    );

    if (result.status !== 'done') {
      return failure(result.status);
    }
    const value = result.value;
    if (value.status !== 'ok') {
      return failure(toFailureStatus(value.status), value.errorKind);
    }
    return { output: okImage(value) };
  }

  // Opens the file and shrinks it. Never rejects: an exception of the file system becomes a status.
  async function shrinkFile(
    base: string,
    filePath: string,
    variant: PngVariant,
    signal: AbortSignal,
  ): Promise<ImageHandlerWorkResult> {
    try {
      const opened = await openFile(base, filePath, (handle, size) => shrink(handle, size, variant, signal));
      if (opened.status !== 'ok') {
        return { status: opened.status };
      }
      const shrunk = opened.value;
      if (shrunk.status === 'ok') {
        return shrunk;
      }
      return { status: toFailureStatus(shrunk.status) };
    } catch (error) {
      return { status: mapFsError(error), errorKind: errorKindOf(error) };
    }
  }

  async function classify(input: ArtifactClassifyInput): Promise<ArtifactClassifyOutput> {
    const deadline = startDeadline(REQUEST_DEADLINE_MS.classify);
    let outcome: StatusWithCause<ArtifactClassifyOutput>;
    try {
      outcome = await answerClassify(input.agentId, input.sessionId, input.artifactIds, deadline.signal);
    } catch (error) {
      outcome = { output: { status: 'unreadable' }, errorKind: errorKindOf(error) };
    } finally {
      deadline.dispose();
    }

    if (outcome.output.status !== 'ok') {
      const firstId = input.artifactIds[0]?.toUpperCase() ?? 'none';
      log(
        `[uaip] artifact-classify failed: agent=${input.agentId} id=${firstId} count=${input.artifactIds.length} ` +
          `status=${outcome.output.status} error=${outcome.errorKind ?? 'none'}`,
      );
    }
    return outcome.output;
  }

  async function answerClassify(
    agentId: string,
    sessionId: string,
    artifactIds: readonly string[],
    deadline: AbortSignal,
  ): Promise<StatusWithCause<ArtifactClassifyOutput>> {
    const root = await resolver.resolve(agentId, { deadline });
    if (root.status !== 'ok') {
      return failure(deadline.aborted ? 'busy' : root.status);
    }

    // The listing matches the ids without regard to case and answers each one with the id as it was asked.
    const lookup = await listing.classify(root.base, sessionId, artifactIds, { deadline });
    if (lookup.status !== 'ok') {
      return failure(lookup.status);
    }
    return { output: { status: 'ok', entries: lookup.entries } };
  }

  return { image, classify };
}

// An answer and, when an exception caused it, the kind of that exception for the log line.
interface StatusWithCause<Output> {
  output: Output;
  errorKind?: string;
}

function failure(status: FailureStatus, errorKind?: string): StatusWithCause<{ status: FailureStatus }> {
  return errorKind === undefined ? { output: { status } } : { output: { status }, errorKind };
}

// The answer known before any work: a cached image, or `timed-out` for a key recently stopped by the
// absolute limit. Undefined when the work is needed.
function answerFromCache(cache: ImageCache, key: string): ArtifactImageOutput | undefined {
  const cached = cache.get(key);
  if (cached !== undefined) {
    return okImage(cached);
  }
  if (cache.isTimedOut(key)) {
    return { status: 'timed-out' };
  }
  return undefined;
}

function okImage(image: CachedImage): ArtifactImageOutput {
  return {
    status: 'ok',
    mimeType: 'image/png',
    dataBase64: image.png.toString('base64'),
    width: image.width,
    height: image.height,
  };
}

// The PNG decoder reports a stop by its signal as `aborted`; the only signal it is given is the absolute
// limit of the work queue, so the request hears `timed-out`.
function toFailureStatus(status: FailureStatus | PngFailureStatus): FailureStatus {
  return status === 'aborted' ? 'timed-out' : status;
}

function createDefaultResolver(refreshAgent: AgentRootResolverDeps['refreshAgent'] | undefined): RootResolverPort {
  if (refreshAgent === undefined) {
    throw new Error('createArtifactHandlers needs refreshAgent or resolver.');
  }
  return new AgentRootResolver({ refreshAgent });
}

// The request's deadline: a signal that fires after `ms`, and a way to stop its timer once answered.
function startDeadline(ms: number): { signal: AbortSignal; dispose(): void } {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), ms);
  return {
    signal: controller.signal,
    dispose: () => clearTimeout(timer),
  };
}

/**
 * The kind of an exception, safe to write to the log: its class name and, for a file system error, its
 * code. Never the message, which may hold a path.
 */
export function errorKindOf(error: unknown): string {
  if (error === null || typeof error !== 'object') {
    return typeof error;
  }
  const rawName = (error as { name?: unknown }).name ?? (error as object).constructor?.name;
  const name = typeof rawName === 'string' ? sanitizeToken(rawName) : '';
  const rawCode = (error as { code?: unknown }).code;
  const code = typeof rawCode === 'string' || typeof rawCode === 'number' ? sanitizeToken(String(rawCode)) : '';
  const kind = [name, code].filter((part) => part.length > 0).join(':');
  return kind.length > 0 ? kind : 'object';
}

// Keeps a token to the characters of an identifier or an error code, so nothing else reaches the log.
function sanitizeToken(value: string): string {
  return value.replace(/[^A-Za-z0-9_]/g, '').slice(0, 64);
}

// A log line must never turn an answer into a rejection.
function safeLog(log: (line: string) => void): (line: string) => void {
  return (line) => {
    try {
      log(line);
    } catch {
      // Losing one log line is better than failing the request.
    }
  };
}
