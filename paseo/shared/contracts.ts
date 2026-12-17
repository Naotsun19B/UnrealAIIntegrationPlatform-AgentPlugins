import { defineRpc } from '@getpaseo/plugin';
import { z } from 'zod';

import { SESSION_ID_PATTERN, isReservedWindowsName } from './vendored/summary';

/** The agent id is a UUID in practice; the character set keeps it safe to use as a cache key and in logs. */
export const agentIdSchema = z
  .string()
  .min(1)
  .max(128)
  .regex(/^[A-Za-z0-9_-]+$/);

/** An artifact id is the 32 hexadecimal digits UAIP puts in the stored file name. */
export const artifactIdSchema = z.string().regex(/^[0-9A-Fa-f]{32}$/);

/**
 * One path segment: no separators and no dots, so it cannot leave Saved/UAIP.
 * The pattern and the reserved-name check come from the vendored summary.ts.
 */
export const sessionIdSchema = z
  .string()
  .regex(SESSION_ID_PATTERN)
  .refine((sessionId) => !isReservedWindowsName(sessionId));

/** Every reason an image request can fail. The server returns only this status, never a message. */
export const FAILURE_STATUSES = [
  'not-found',
  'project-not-found',
  'agent-unavailable',
  'link-refused',
  'too-many-artifacts',
  'ambiguous',
  'not-image',
  'too-large',
  'unsupported',
  'corrupt',
  'unreadable',
  'busy',
  'timed-out',
] as const;

export type FailureStatus = (typeof FAILURE_STATUSES)[number];

export const failureStatusSchema = z.enum(FAILURE_STATUSES);

const TRANSIENT_STATUSES: ReadonlySet<FailureStatus> = new Set<FailureStatus>([
  'agent-unavailable',
  'unreadable',
  'busy',
  'timed-out',
]);

/** Whether a failure may go away by itself, so the client offers a retry for it. */
export function isTransientStatus(status: FailureStatus): boolean {
  return TRANSIENT_STATUSES.has(status);
}

/** Decodes and shrinks one image artifact. */
export const artifactImage = defineRpc({
  name: 'uaip.artifact-image',
  input: z.object({
    agentId: agentIdSchema,
    sessionId: sessionIdSchema,
    artifactId: artifactIdSchema,
    variant: z.enum(['thumbnail', 'preview']),
  }),
  output: z.discriminatedUnion('status', [
    z.object({
      status: z.literal('ok'),
      mimeType: z.literal('image/png'),
      dataBase64: z.string(),
      width: z.number().int(),
      height: z.number().int(),
    }),
    z.object({ status: failureStatusSchema }),
  ]),
});

/** Tells which ids are images, from the session listing alone; reads no image. */
export const artifactClassify = defineRpc({
  name: 'uaip.artifact-classify',
  input: z.object({
    agentId: agentIdSchema,
    sessionId: sessionIdSchema,
    artifactIds: z.array(artifactIdSchema).min(1).max(64),
  }),
  output: z.discriminatedUnion('status', [
    z.object({
      status: z.literal('ok'),
      entries: z.array(
        z.object({
          artifactId: z.string(),
          kind: z.enum(['image', 'other', 'missing', 'ambiguous']),
        }),
      ),
    }),
    z.object({ status: failureStatusSchema }),
  ]),
});
