import { describe, expect, it } from 'vitest';

import {
  FAILURE_STATUSES,
  agentIdSchema,
  artifactClassify,
  artifactIdSchema,
  artifactImage,
  isTransientStatus,
  sessionIdSchema,
} from '../shared/contracts';
import { STATUS_MESSAGES } from '../shared/status-messages';

const VALID_ID = '0123456789ABCDEFabcdef0123456789';

describe('agentIdSchema', () => {
  it('accepts a UUID and the allowed characters', () => {
    expect(agentIdSchema.safeParse('a255f25d-1111-4222-8333-444455556666').success).toBe(true);
    expect(agentIdSchema.safeParse('agent_1-A').success).toBe(true);
  });

  it('rejects an empty string, separators, dots, spaces and non-ASCII', () => {
    for (const value of ['', 'a/b', 'a\\b', 'a.b', 'a b', '日本語', 'a\u0000b']) {
      expect(agentIdSchema.safeParse(value).success, value).toBe(false);
    }
  });

  it('accepts 128 characters and rejects 129', () => {
    expect(agentIdSchema.safeParse('a'.repeat(128)).success).toBe(true);
    expect(agentIdSchema.safeParse('a'.repeat(129)).success).toBe(false);
  });
});

describe('sessionIdSchema', () => {
  it('accepts one path segment of allowed characters', () => {
    expect(sessionIdSchema.safeParse('Session_01-abc').success).toBe(true);
  });

  it('rejects separators, dots and traversal', () => {
    for (const value of ['', '.', '..', 'a/b', 'a\\b', 'a.b', '../x', 'a:b']) {
      expect(sessionIdSchema.safeParse(value).success, value).toBe(false);
    }
  });

  it('rejects Windows reserved names in any case', () => {
    for (const value of ['CON', 'con', 'NUL', 'Aux', 'COM1', 'lpt9']) {
      expect(sessionIdSchema.safeParse(value).success, value).toBe(false);
    }
  });

  it('accepts 128 characters and rejects 129', () => {
    expect(sessionIdSchema.safeParse('a'.repeat(128)).success).toBe(true);
    expect(sessionIdSchema.safeParse('a'.repeat(129)).success).toBe(false);
  });
});

describe('artifactIdSchema', () => {
  it('accepts 32 hexadecimal digits in either case', () => {
    expect(artifactIdSchema.safeParse(VALID_ID).success).toBe(true);
  });

  it('rejects 31 and 33 digits', () => {
    expect(artifactIdSchema.safeParse(VALID_ID.slice(1)).success).toBe(false);
    expect(artifactIdSchema.safeParse(`${VALID_ID}0`).success).toBe(false);
  });

  it('rejects non-hexadecimal characters, braces and whitespace', () => {
    expect(artifactIdSchema.safeParse('g'.repeat(32)).success).toBe(false);
    expect(artifactIdSchema.safeParse(`{${VALID_ID.slice(1)}`).success).toBe(false);
    expect(artifactIdSchema.safeParse(`${VALID_ID.slice(1)} `).success).toBe(false);
  });
});

describe('artifactImage input', () => {
  const base = { agentId: 'agent-1', sessionId: 'session1', artifactId: VALID_ID };

  it('accepts both variants and rejects others', () => {
    expect(artifactImage.input.safeParse({ ...base, variant: 'thumbnail' }).success).toBe(true);
    expect(artifactImage.input.safeParse({ ...base, variant: 'preview' }).success).toBe(true);
    expect(artifactImage.input.safeParse({ ...base, variant: 'full' }).success).toBe(false);
  });

  it('rejects a missing field', () => {
    expect(artifactImage.input.safeParse({ agentId: 'agent-1', variant: 'thumbnail' }).success).toBe(false);
  });
});

describe('artifactClassify input', () => {
  const base = { agentId: 'agent-1', sessionId: 'session1' };

  it('accepts 1 to 64 ids', () => {
    expect(artifactClassify.input.safeParse({ ...base, artifactIds: [VALID_ID] }).success).toBe(true);
    expect(
      artifactClassify.input.safeParse({ ...base, artifactIds: Array(64).fill(VALID_ID) }).success,
    ).toBe(true);
  });

  it('rejects zero, 65 ids and a malformed id', () => {
    expect(artifactClassify.input.safeParse({ ...base, artifactIds: [] }).success).toBe(false);
    expect(
      artifactClassify.input.safeParse({ ...base, artifactIds: Array(65).fill(VALID_ID) }).success,
    ).toBe(false);
    expect(artifactClassify.input.safeParse({ ...base, artifactIds: ['xyz'] }).success).toBe(false);
  });
});

describe('outputs', () => {
  it('accepts every failure status and rejects an unknown one', () => {
    for (const status of FAILURE_STATUSES) {
      expect(artifactImage.output.safeParse({ status }).success, status).toBe(true);
      expect(artifactClassify.output.safeParse({ status }).success, status).toBe(true);
    }
    expect(artifactImage.output.safeParse({ status: 'nope' }).success).toBe(false);
  });

  it('accepts an ok image output', () => {
    const parsed = artifactImage.output.safeParse({
      status: 'ok',
      mimeType: 'image/png',
      dataBase64: 'AAAA',
      width: 1,
      height: 2,
    });
    expect(parsed.success).toBe(true);
  });
});

describe('isTransientStatus', () => {
  it('is true only for the four temporary statuses', () => {
    const transient = FAILURE_STATUSES.filter((status) => isTransientStatus(status));
    expect([...transient].sort()).toEqual(['agent-unavailable', 'busy', 'timed-out', 'unreadable']);
  });
});

describe('STATUS_MESSAGES', () => {
  it('has a non-empty message for every failure status and the client-only keys', () => {
    for (const status of FAILURE_STATUSES) {
      expect(STATUS_MESSAGES[status].length, status).toBeGreaterThan(0);
    }
    for (const key of ['rpc-failed', 'no-session', 'unsupported-session'] as const) {
      expect(STATUS_MESSAGES[key].length, key).toBeGreaterThan(0);
    }
  });

  it('keeps the exact texts of the design table', () => {
    expect(STATUS_MESSAGES['not-found']).toBe(
      'Image not found. It may have been removed by artifact cleanup, or saved where this plugin does not look.',
    );
    expect(STATUS_MESSAGES['timed-out']).toBe('Processing this image took too long. Try again later.');
    expect(STATUS_MESSAGES.busy).toBe('The plugin is busy.');
  });
});
