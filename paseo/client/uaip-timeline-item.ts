// Turns a finished UAIP tool call in Claude's timeline into the data of one plugin row.
// Pure functions only: the registration with Paseo lives in index.client.tsx.

import { z } from 'zod';

import {
  describeResultState,
  matchUaipTool,
  summarizeCall,
  summarizeResult,
} from '../shared/vendored/summary';

/** The plugin row kind and version this transform produces and the renderer registers. */
export const UAIP_CALL_ROW_KIND = 'uaip-call';
export const UAIP_CALL_ROW_VERSION = 1;

// Artifact ids are 32 hexadecimal digits (a GUID without separators).
const ARTIFACT_ID_PATTERN = /^[0-9A-Fa-f]{32}$/;

/** The data of one `uaip-call` row. JSON-compatible; Paseo validates it before drawing. */
export const uaipCallRowSchema = z.object({
  callId: z.string(),
  call: z.object({
    title: z.string(),
    subject: z.string(),
    argumentsText: z.string(),
  }),
  result: z.object({
    state: z.enum(['success', 'failure', 'unknown']),
    headline: z.string(),
    lines: z.array(z.string()),
    details: z.array(z.string()),
  }),
  style: z.object({
    marker: z.string(),
    tone: z.enum(['success', 'danger', 'warning']),
    isDetailsExpandedByDefault: z.boolean(),
  }),
  sessionId: z.string().nullable(),
  sessionIdIssue: z.enum(['absent', 'unsupported']).nullable(),
  images: z.array(
    z.object({
      artifactId: z.string(),
      kind: z.enum(['image', 'candidate']),
      fileName: z.string().nullable(),
    }),
  ),
});

export type UaipCallRow = z.infer<typeof uaipCallRowSchema>;

/** One image the row may show: a confirmed image, or a scenario id whose kind is still unknown. */
export type UaipImageEntry = UaipCallRow['images'][number];

/**
 * The part of a Paseo `tool_call` timeline item this transform reads. It is looser than the real
 * type on purpose, so the real item is assignable and tests can build items without the host.
 */
export interface UaipTimelineItem {
  name: string;
  status: string;
  callId?: string;
  detail: { type: string; input?: unknown; output?: unknown };
  error?: unknown;
}

export interface UaipTransformInput {
  item: UaipTimelineItem;
  phase: 'streaming' | 'complete';
}

/** What the transform returns to Paseo. */
export interface UaipTransformResult {
  items: Array<{ type: 'plugin'; kind: string; version: number; data: UaipCallRow }>;
}

/** The raw text of a call's result and whether the host marked it as an error. */
export interface RawResult {
  raw: string;
  isErrored: boolean;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

/**
 * Extracts the result text from the item, or null when the item has none in a known shape.
 * A failed call keeps its text in `error.content`; a completed call keeps it in `detail.output.output`
 * as a string (already JSON) or an object (parsed by the bridge, so it is serialized again).
 */
export function toRawResult(item: UaipTimelineItem): RawResult | null {
  if (item.status === 'failed') {
    const errorContent = isRecord(item.error) ? item.error.content : undefined;
    return typeof errorContent === 'string' ? { raw: errorContent, isErrored: true } : null;
  }

  if (item.status !== 'completed' || !isRecord(item.detail.output)) {
    return null;
  }

  const inner = item.detail.output.output;
  if (typeof inner === 'string') {
    return { raw: inner, isErrored: false };
  }

  if (isRecord(inner)) {
    return { raw: JSON.stringify(inner), isErrored: false };
  }

  return null;
}

/** The part of a relative path after the last `/` or `\`, or null when there is no path. */
function toFileName(filePath: string | null): string | null {
  if (filePath === null) {
    return null;
  }

  const lastSeparator = Math.max(filePath.lastIndexOf('/'), filePath.lastIndexOf('\\'));
  return filePath.slice(lastSeparator + 1);
}

/**
 * Picks the artifacts the row may draw as thumbnails, in the response order. An `Artifacts[]` entry
 * counts only when its `Type` says Image (a missing `Type` is not a candidate); scenario ids carry no
 * type, so they are candidates until the server classifies them.
 */
export function extractImageCandidates(
  artifacts: ReadonlyArray<{
    artifactId: string;
    source: 'response' | 'scenario';
    type: string | null;
    filePath: string | null;
  }>,
): UaipImageEntry[] {
  const entries: UaipImageEntry[] = [];
  for (const artifact of artifacts) {
    if (!ARTIFACT_ID_PATTERN.test(artifact.artifactId)) {
      continue;
    }

    if (artifact.source === 'response' && artifact.type === 'Image') {
      entries.push({
        artifactId: artifact.artifactId,
        kind: 'image',
        fileName: toFileName(artifact.filePath),
      });
    } else if (artifact.source === 'scenario') {
      entries.push({
        artifactId: artifact.artifactId,
        kind: 'candidate',
        fileName: toFileName(artifact.filePath),
      });
    }
  }

  return entries;
}

/**
 * Builds the plugin row for one finished UAIP call. Returns undefined when the item is not one the
 * row replaces (not a UAIP tool, still running, canceled, streaming, an unknown shape) or when
 * anything throws, so Paseo keeps its own row.
 */
export function transformUaipItem({ item, phase }: UaipTransformInput): UaipTransformResult | undefined {
  try {
    const tool = matchUaipTool(item.name);
    if (tool === null) {
      return undefined;
    }

    if (phase !== 'complete' || (item.status !== 'completed' && item.status !== 'failed')) {
      return undefined;
    }

    if (item.detail.type !== 'unknown') {
      return undefined;
    }

    const rawResult = toRawResult(item);
    if (rawResult === null) {
      return undefined;
    }

    const call = summarizeCall(tool, item.detail.input);
    const result = summarizeResult(tool, rawResult.raw, rawResult.isErrored);
    const style = describeResultState(result.state);

    const data: UaipCallRow = {
      callId: item.callId ?? '',
      call: { title: call.title, subject: call.subject, argumentsText: call.argumentsText },
      result: {
        state: result.state,
        headline: result.headline,
        lines: result.lines,
        details: result.details,
      },
      style: { marker: style.marker, tone: style.tone, isDetailsExpandedByDefault: style.isDetailsExpandedByDefault },
      sessionId: result.sessionId,
      sessionIdIssue: result.sessionIdIssue,
      images: extractImageCandidates(result.artifacts),
    };

    return {
      items: [{ type: 'plugin', kind: UAIP_CALL_ROW_KIND, version: UAIP_CALL_ROW_VERSION, data }],
    };
  } catch {
    return undefined;
  }
}
