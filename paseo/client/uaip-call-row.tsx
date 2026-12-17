// Draws one `uaip-call` row: the call line, the headline, the summary lines, the thumbnail strip and
// the Details toggle.
//
// The rules that decide what the strip shows (which ids are classified, which images are drawn, how
// the rest is counted, when a retry is offered, when nothing is fetched) are pure functions exported
// on their own, so they can be tested without rendering. The components below only wire them to the
// query hooks.

import type { PluginTheme } from '@getpaseo/plugin';
import type { PluginTimelineItemProps } from '@getpaseo/plugin/client';
import { type ReactElement, useCallback, useEffect, useMemo, useReducer, useState } from 'react';
import { Pressable, Text, View } from 'react-native';

import { type MessageKey, messageFor } from '../shared/status-messages';
import { ArtifactThumbnail, type RetryRegistry, createRetryRegistry } from './artifact-thumbnail';
import { detailsKey, isDetailsExpanded, toggleDetails } from './details-state';
import {
  type ArtifactClassifyOutput,
  BusyError,
  type HostLike,
  isTransientStatus,
  useArtifactClassify,
} from './image-query';
import type { UaipCallRow, UaipImageEntry } from './uaip-timeline-item';

/** Most scenario ids one classify request carries (the RPC's own limit). */
export const CLASSIFY_CHUNK_SIZE = 64;

/** Most scenario ids a row classifies; later ids are counted as not classified. */
export const MAX_CLASSIFIED_CANDIDATES = 256;

/** Most thumbnails a row draws; the rest are counted in `+N`. */
export const MAX_THUMBNAILS = 4;

/** Marks a count that may be incomplete because some ids could not be classified. */
const UNCLASSIFIED_MARK = '…';

// ---------------------------------------------------------------------------------------------------
// Pure rules
// ---------------------------------------------------------------------------------------------------

/** What the strip of a row does before anything is fetched. */
export type StripMode =
  | { kind: 'none' }
  | { kind: 'session-missing'; key: Extract<MessageKey, 'no-session' | 'unsupported-session'> }
  | { kind: 'fetch'; sessionId: string };

/**
 * Decides whether the strip fetches anything. A row without images has no strip. A row with images
 * but without a usable session id never sends an RPC: it shows one fixed line instead, which says
 * whether the response named no session or named one UAIP stores under another folder name.
 */
export function resolveStripMode(row: Pick<UaipCallRow, 'images' | 'sessionId' | 'sessionIdIssue'>): StripMode {
  if (row.images.length === 0) {
    return { kind: 'none' };
  }
  if (row.sessionId === null) {
    return { kind: 'session-missing', key: (row.sessionIdIssue === 'unsupported' ? 'unsupported-session' : 'no-session') };
  }
  return { kind: 'fetch', sessionId: row.sessionId };
}

/** How the scenario ids of a row are sent to classify. */
export interface CandidateSplit {
  /** The ids of each classify request, in candidate order; at most four chunks of 64. */
  chunks: string[][];

  /** Candidates past the classified limit; they are never classified and keep the count incomplete. */
  overflowCount: number;
}

/** Splits the first 256 scenario candidates into chunks of 64, keeping their order. */
export function splitCandidates(images: readonly UaipImageEntry[]): CandidateSplit {
  const candidateIds = images.filter((entry) => entry.kind === 'candidate').map((entry) => entry.artifactId);
  const classifiedIds = candidateIds.slice(0, MAX_CLASSIFIED_CANDIDATES);
  const chunks: string[][] = [];
  for (let start = 0; start < classifiedIds.length; start += CLASSIFY_CHUNK_SIZE) {
    chunks.push(classifiedIds.slice(start, start + CLASSIFY_CHUNK_SIZE));
  }
  return { chunks, overflowCount: candidateIds.length - classifiedIds.length };
}

/** What one classify chunk currently means for the strip. */
export type ChunkState =
  | { kind: 'pending' }
  | { kind: 'classified'; imageIds: string[] }
  | { kind: 'failure'; key: MessageKey; canRetry: boolean };

/** The part of a classify query result the strip depends on. */
export interface ClassifyQueryState {
  data: ArtifactClassifyOutput | undefined;
  isError: boolean;
  isFetching: boolean;

  /** The error the query holds, if any; a `BusyError` means every automatic resend answered busy. */
  error?: unknown;
}

/**
 * Decides what one classify chunk means. A classified answer wins; its image ids are listed in the
 * order the chunk sent them (the server echoes each id as it was sent), not in the answer's order.
 * While a request is in flight the chunk is pending. A thrown `BusyError` is a `busy` that outlasted
 * the automatic resends and any other thrown error is an RPC failure; both can be retried. A failure
 * status that came back as a value is retryable only when it is transient.
 */
export function resolveChunkState(state: ClassifyQueryState, chunkIds: readonly string[]): ChunkState {
  const { data } = state;
  if (data !== undefined && data.status === 'ok') {
    const kindById = new Map(data.entries.map((entry) => [entry.artifactId, entry.kind]));
    return { kind: 'classified', imageIds: chunkIds.filter((id) => kindById.get(id) === 'image') };
  }
  if (state.isFetching || (data === undefined && !state.isError)) {
    return { kind: 'pending' };
  }
  if (data !== undefined) {
    return { kind: 'failure', key: data.status, canRetry: isTransientStatus(data.status) };
  }
  if (state.error instanceof BusyError) {
    return { kind: 'failure', key: 'busy', canRetry: true };
  }
  return { kind: 'failure', key: 'rpc-failed', canRetry: true };
}

/** Whether a chunk lists its refetch for the row's `[Retry]`: only while it shows a transient failure. */
export function isChunkRetryable(state: ChunkState): boolean {
  return (state.kind === 'failure' && state.canRetry);
}

/** What the strip of a fetching row draws. */
export interface StripPlan {
  /** Images drawn as thumbnails, at most four, in candidate order. */
  shown: UaipImageEntry[];

  /** Known images not drawn: the rest of the drawable ones, and images of chunks behind an unsettled one. */
  hiddenCount: number;

  /** Some candidates are not classified yet, could not be, or are past the limit. */
  hasUnclassified: boolean;

  /** `+N`, `+N…`, `…`, or null when there is nothing to add after the thumbnails. */
  overflowLabel: string | null;

  /** Set when every chunk failed: the strip shows this one reason instead of thumbnails. */
  failure: { key: MessageKey; canRetry: boolean } | null;

  /** Some chunks (not all) failed and one of them is transient: a small `[Retry]` ends the strip. */
  hasSmallRetry: boolean;

  /** There is nothing to draw yet: no image is known and every chunk is still in flight. */
  isWaiting: boolean;
}

/** The text after the thumbnails: `+N`, `+N…`, or `…` alone when N is zero. */
export function formatOverflowLabel(hiddenCount: number, hasUnclassified: boolean): string | null {
  if (hasUnclassified) {
    return (hiddenCount > 0 ? `+${hiddenCount}${UNCLASSIFIED_MARK}` : UNCLASSIFIED_MARK);
  }
  return (hiddenCount > 0 ? `+${hiddenCount}` : null);
}

/**
 * Plans the strip from the row's images and the state of each classify chunk (index for index with
 * `splitCandidates(images).chunks`; a missing state is pending).
 *
 * Confirmed images (`kind: 'image'`) are always drawable. Scenario candidates become drawable only
 * from the chunks that settled as classified one after another from the first chunk: once a chunk is
 * pending or failed, the images of later chunks are not drawn yet but are counted in `+N…`. This
 * keeps an earlier chunk that answers late from pushing thumbnails already on screen out of the
 * first four. `other`, `missing` and `ambiguous` ids are neither drawn nor counted.
 */
export function planThumbnailStrip(images: readonly UaipImageEntry[], chunkStates: readonly ChunkState[]): StripPlan {
  const { chunks, overflowCount } = splitCandidates(images);
  const entryById = new Map<string, UaipImageEntry>();
  for (const entry of images) {
    if (!entryById.has(entry.artifactId)) {
      entryById.set(entry.artifactId, entry);
    }
  }

  const drawable: UaipImageEntry[] = images.filter((entry) => entry.kind === 'image');
  let behindUnsettledCount = 0;
  let isPrefixSettled = true;
  let hasUnclassified = (overflowCount > 0);
  const states = chunks.map((_ids, index): ChunkState => (chunkStates[index] ?? { kind: 'pending' }));

  for (const state of states) {
    if (state.kind !== 'classified') {
      isPrefixSettled = false;
      hasUnclassified = true;
      continue;
    }
    const entries = state.imageIds
      .map((id) => entryById.get(id))
      .filter((entry): entry is UaipImageEntry => entry !== undefined);
    if (isPrefixSettled) {
      drawable.push(...entries);
    } else {
      behindUnsettledCount += entries.length;
    }
  }

  const shown = drawable.slice(0, MAX_THUMBNAILS);
  const hiddenCount = (drawable.length - shown.length) + behindUnsettledCount;
  const failures = states.filter((state): state is Extract<ChunkState, { kind: 'failure' }> => state.kind === 'failure');
  const isEveryChunkFailed = (states.length > 0 && failures.length === states.length);
  const hasTransientFailure = failures.some((failure) => failure.canRetry);

  return {
    shown,
    hiddenCount,
    hasUnclassified,
    overflowLabel: formatOverflowLabel(hiddenCount, hasUnclassified),
    failure: (isEveryChunkFailed ? { key: failures[0].key, canRetry: hasTransientFailure } : null),
    hasSmallRetry: (!isEveryChunkFailed && hasTransientFailure),
    isWaiting: (
      shown.length === 0 &&
      behindUnsettledCount === 0 &&
      states.length > 0 &&
      states.every((state) => state.kind === 'pending')
    ),
  };
}

/** The theme color of a headline tone. */
export function toneColor(colors: PluginTheme['colors'], tone: UaipCallRow['style']['tone']): string {
  switch (tone) {
    case 'success':
      return colors.statusSuccess;
    case 'danger':
      return colors.statusDanger;
    case 'warning':
      return colors.statusWarning;
  }
}

// ---------------------------------------------------------------------------------------------------
// Components
// ---------------------------------------------------------------------------------------------------

/** Draws a finished UAIP call; registered for `kind: 'uaip-call'`, `version: 1`. */
export function UaipCallRowView(props: PluginTimelineItemProps<UaipCallRow>): ReactElement {
  const { agentId, item, theme, host, layout } = props;
  const { call, result, style, callId } = item.data;
  const { colors } = theme;
  const [, rerender] = useReducer((count: number) => count + 1, 0);

  const rowKey = detailsKey(agentId, callId);
  const isExpanded = isDetailsExpanded(rowKey, style.isDetailsExpandedByDefault);
  const hasDetails = (result.details.length > 0);

  return (
    <View style={{ gap: 2, paddingVertical: 4 }}>
      <Text style={{ color: colors.foreground }}>
        <Text style={{ color: colors.accent, fontWeight: '600' }}>{`UAIP ▸ ${call.title}`}</Text>
        {(call.subject === '' ? null : <Text style={{ color: colors.foreground }}>{`  ${call.subject}`}</Text>)}
        {(call.argumentsText === '' ?
          null :
          <Text style={{ color: colors.foregroundMuted }}>{`  ${call.argumentsText}`}</Text>
        )}
      </Text>
      <Text selectable style={{ color: toneColor(colors, style.tone), paddingLeft: 16 }}>
        {`${style.marker} ${result.headline}`}
      </Text>
      {result.lines.map((line, index) => (
        <Text key={index} selectable style={{ color: colors.foregroundMuted, paddingLeft: 32 }}>
          {(line === '' ? ' ' : line)}
        </Text>
      ))}
      <ThumbnailStrip
        // A recycled row view gets a fresh strip, so no chunk state or retry leaks between rows.
        key={JSON.stringify([host.id, agentId, callId, item.data.sessionId])}
        row={item.data}
        host={host}
        agentId={agentId}
        theme={theme}
        isCompact={layout.compact}
      />
      {(hasDetails && isExpanded ?
        result.details.map((line, index) => (
          <Text key={index} selectable style={{ color: colors.foreground, paddingLeft: 32 }}>
            {(line === '' ? ' ' : line)}
          </Text>
        )) :
        null
      )}
      {(hasDetails ?
        (
          <Pressable
            accessibilityRole="button"
            onPress={() => {
              toggleDetails(rowKey, style.isDetailsExpandedByDefault);
              rerender();
            }}
            style={{ paddingLeft: 32 }}
          >
            <Text style={{ color: colors.accent }}>{(isExpanded ? '▾ Hide details' : '▸ Details')}</Text>
          </Pressable>
        ) :
        null
      )}
    </View>
  );
}

/** Props of {@link ThumbnailStrip}. */
interface ThumbnailStripProps {
  row: UaipCallRow;
  host: HostLike;
  agentId: string;
  theme: PluginTheme;
  isCompact: boolean;
}

/** The thumbnails of a row, or the one line that says why there are none. */
function ThumbnailStrip({ row, host, agentId, theme, isCompact }: ThumbnailStripProps): ReactElement | null {
  const mode = resolveStripMode(row);
  const { colors } = theme;

  if (mode.kind === 'none') {
    return null;
  }

  if (mode.kind === 'session-missing') {
    return (
      <Text style={{ color: colors.foregroundMuted, paddingLeft: 32 }}>{messageFor(mode.key)}</Text>
    );
  }

  return (
    <FetchingStrip
      images={row.images}
      sessionId={mode.sessionId}
      host={host}
      agentId={agentId}
      theme={theme}
      isCompact={isCompact}
    />
  );
}

/** Props of {@link FetchingStrip}. */
interface FetchingStripProps {
  images: UaipCallRow['images'];
  sessionId: string;
  host: HostLike;
  agentId: string;
  theme: PluginTheme;
  isCompact: boolean;
}

/** The strip of a row whose session is known: classifies the candidates and draws the thumbnails. */
function FetchingStrip({ images, sessionId, host, agentId, theme, isCompact }: FetchingStripProps): ReactElement | null {
  const { colors } = theme;
  const { chunks } = useMemo(() => splitCandidates(images), [images]);
  const [retryRegistry] = useState<RetryRegistry>(() => createRetryRegistry());
  const [chunkStates, setChunkStates] = useState<ChunkState[]>(() => chunks.map((): ChunkState => ({ kind: 'pending' })));

  const onChunkState = useCallback((index: number, state: ChunkState) => {
    setChunkStates((previous) => {
      const next = [...previous];
      next[index] = state;
      return next;
    });
  }, []);

  const retryRow = useCallback(() => retryRegistry.retryAll(), [retryRegistry]);
  const plan = planThumbnailStrip(images, chunkStates);

  const retryButton = (fontSize: number | undefined) => (
    <Pressable accessibilityRole="button" onPress={retryRow}>
      <Text style={{ color: colors.accent, fontSize }}>[Retry]</Text>
    </Pressable>
  );

  let body: ReactElement | null;
  if (plan.failure !== null) {
    body = (
      <View style={{ gap: 2 }}>
        <Text style={{ color: colors.foregroundMuted }}>{messageFor(plan.failure.key)}</Text>
        {(plan.failure.canRetry ? retryButton(undefined) : null)}
      </View>
    );
  } else if (plan.isWaiting) {
    body = <Text style={{ color: colors.foregroundMuted }}>Loading…</Text>;
  } else if (plan.shown.length === 0 && plan.overflowLabel === null && !plan.hasSmallRetry) {
    body = null;
  } else {
    body = (
      <View style={{ flexDirection: 'row', flexWrap: 'wrap', alignItems: 'flex-end', gap: 8 }}>
        {plan.shown.map((entry) => (
          <ArtifactThumbnail
            key={entry.artifactId}
            host={host}
            agentId={agentId}
            sessionId={sessionId}
            artifactId={entry.artifactId}
            fileName={entry.fileName ?? undefined}
            theme={theme}
            isCompact={isCompact}
            retryRegistry={retryRegistry}
            onRetry={retryRow}
          />
        ))}
        {(plan.overflowLabel !== null ?
          <Text style={{ color: colors.foregroundMuted }}>{plan.overflowLabel}</Text> :
          null
        )}
        {(plan.hasSmallRetry ? retryButton(12) : null)}
      </View>
    );
  }

  return (
    <View style={{ paddingLeft: 32 }}>
      {chunks.map((ids, index) => (
        <ClassifyChunk
          key={ids.join(',')}
          index={index}
          artifactIds={ids}
          sessionId={sessionId}
          host={host}
          agentId={agentId}
          retryRegistry={retryRegistry}
          onState={onChunkState}
        />
      ))}
      {body}
    </View>
  );
}

/** Props of {@link ClassifyChunk}. */
interface ClassifyChunkProps {
  index: number;
  artifactIds: string[];
  sessionId: string;
  host: HostLike;
  agentId: string;
  retryRegistry: RetryRegistry;
  onState(index: number, state: ChunkState): void;
}

/**
 * One classify request. It draws nothing: it reports its state to the strip and lists its refetch in
 * the row's retry registry while it shows a transient failure. Every chunk of a row is its own query,
 * so the requests go out in parallel (still bounded by the client-wide gate).
 */
function ClassifyChunk(props: ClassifyChunkProps): null {
  const { index, artifactIds, sessionId, host, agentId, retryRegistry, onState } = props;
  const query = useArtifactClassify(host, agentId, sessionId, artifactIds);
  const state = resolveChunkState(
    { data: query.data, isError: query.isError, isFetching: query.isFetching, error: query.error },
    artifactIds,
  );
  const { refetch } = query;
  const isRetryable = isChunkRetryable(state);

  // The state object is rebuilt on every render; its JSON is what tells a real change.
  const stateText = JSON.stringify(state);
  useEffect(() => {
    onState(index, JSON.parse(stateText) as ChunkState);
  }, [onState, index, stateText]);

  useEffect(() => {
    if (!isRetryable) {
      return undefined;
    }
    return retryRegistry.register(() => {
      void refetch();
    });
  }, [retryRegistry, isRetryable, refetch]);

  return null;
}
