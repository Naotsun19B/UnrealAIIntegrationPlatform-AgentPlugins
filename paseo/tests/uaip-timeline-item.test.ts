import { describe, expect, it } from 'vitest';

import {
  UAIP_CALL_ROW_KIND,
  UAIP_CALL_ROW_VERSION,
  extractImageCandidates,
  toRawResult,
  transformUaipItem,
  uaipCallRowSchema,
  type UaipTimelineItem,
} from '../client/uaip-timeline-item';
import {
  IMAGE_ID,
  JSON_ID,
  OTHER_IMAGE_ID,
  SESSION_ID,
  bridgeAnsweredItem,
  executeSuccessItem,
  inputValidationFailureItem,
  listCommandsItem,
  scenarioSuccessItem,
  truncatedFailureItem,
  truncatedSuccessItem,
  uaipFailureItem,
} from './fixtures/timeline-items';

function transform(item: UaipTimelineItem, phase: 'streaming' | 'complete' = 'complete') {
  return transformUaipItem({ item, phase });
}

function dataOf(item: UaipTimelineItem) {
  const result = transform(item);
  expect(result).toBeDefined();
  return result!.items[0].data;
}

describe('toRawResult', () => {
  it('serializes an MCP content object', () => {
    const raw = toRawResult(executeSuccessItem());
    expect(raw?.isErrored).toBe(false);
    expect(JSON.parse(raw!.raw).content[0].type).toBe('text');
  });

  it('serializes a response object the bridge answered itself', () => {
    const raw = toRawResult(bridgeAnsweredItem());
    expect(JSON.parse(raw!.raw).Success).toBe(true);
  });

  it('passes through the string of a command record', () => {
    const raw = toRawResult(listCommandsItem());
    expect(typeof raw!.raw).toBe('string');
    expect(JSON.parse(raw!.raw).content).toBeDefined();
  });

  it('reads error.content of a failed call as errored text', () => {
    expect(toRawResult(uaipFailureItem())?.isErrored).toBe(true);
    expect(toRawResult(inputValidationFailureItem())).toEqual({
      raw: 'Input validation error: CommandName is required',
      isErrored: true,
    });
  });

  it('returns null when there is no readable result', () => {
    expect(toRawResult({ ...executeSuccessItem(), detail: { type: 'unknown', output: null } })).toBeNull();
    expect(toRawResult({ ...executeSuccessItem(), detail: { type: 'unknown', output: { output: 5 } } })).toBeNull();
    expect(toRawResult({ ...uaipFailureItem(), error: { content: 5 } })).toBeNull();
    expect(toRawResult({ ...uaipFailureItem(), error: undefined })).toBeNull();
    expect(toRawResult({ ...executeSuccessItem(), status: 'running' })).toBeNull();
  });
});

describe('transformUaipItem', () => {
  it('builds a uaip-call row for a successful execute', () => {
    const result = transform(executeSuccessItem());
    expect(result?.items).toHaveLength(1);
    expect(result!.items[0]).toMatchObject({ type: 'plugin', kind: UAIP_CALL_ROW_KIND, version: UAIP_CALL_ROW_VERSION });

    const data = result!.items[0].data;
    expect(uaipCallRowSchema.safeParse(data).success).toBe(true);
    expect(data.callId).toBe('toolu_execute_1');
    expect(data.call.title).toBe('Execute');
    expect(data.result.state).toBe('success');
    expect(data.style).toMatchObject({ marker: '✓', tone: 'success', isDetailsExpandedByDefault: false });
    expect(data.sessionId).toBe(SESSION_ID);
    expect(data.sessionIdIssue).toBeNull();
  });

  it('lists only Image artifacts of an execute, with the file name after the last separator', () => {
    const data = dataOf(executeSuccessItem());
    expect(data.images).toEqual([{ artifactId: IMAGE_ID, kind: 'image', fileName: 'shot-1.png' }]);
  });

  it('reads a response the bridge answered itself', () => {
    const data = dataOf(bridgeAnsweredItem());
    expect(data.call.title).toBe('EditorStatus');
    expect(data.result.state).toBe('success');
    expect(data.images).toEqual([]);
    expect(data.sessionIdIssue).toBe('absent');
  });

  it('reads a list_commands command record', () => {
    const data = dataOf(listCommandsItem());
    expect(data.call.title).toBe('ListCommands');
    expect(data.result.state).toBe('success');
  });

  it('marks a UAIP failure as failure with details expanded', () => {
    const data = dataOf(uaipFailureItem());
    expect(data.result.state).toBe('failure');
    expect(data.result.headline).toContain('UnknownCommand');
    expect(data.style).toMatchObject({ marker: '✗', tone: 'danger', isDetailsExpandedByDefault: true });
  });

  it('marks an input validation error as failure with the plain text in the headline', () => {
    const data = dataOf(inputValidationFailureItem());
    expect(data.result.state).toBe('failure');
    expect(data.result.headline).toContain('Input validation error');
    expect(data.images).toEqual([]);
  });

  it('lists scenario ids as candidates in order without duplicates and drops malformed ids', () => {
    const data = dataOf(scenarioSuccessItem());
    expect(data.images).toEqual([
      { artifactId: IMAGE_ID, kind: 'candidate', fileName: null },
      { artifactId: OTHER_IMAGE_ID, kind: 'candidate', fileName: null },
    ]);
  });

  it('returns undefined while the call is running', () => {
    expect(transform({ ...executeSuccessItem(), status: 'running' })).toBeUndefined();
  });

  it('returns undefined for a canceled call', () => {
    expect(transform({ ...executeSuccessItem(), status: 'canceled' })).toBeUndefined();
  });

  it('returns undefined while the item is streaming', () => {
    expect(transform(executeSuccessItem(), 'streaming')).toBeUndefined();
  });

  it('returns undefined for a tool that is not UAIP', () => {
    expect(transform({ ...executeSuccessItem(), name: 'Bash' })).toBeUndefined();
    expect(transform({ ...executeSuccessItem(), name: 'mcp__other__uaip_execute' })).toBeUndefined();
    expect(transform({ ...executeSuccessItem(), name: 'mcp__uaip__not_a_bridge_tool' })).toBeUndefined();
  });

  it('returns undefined when detail.type is not unknown', () => {
    const item = executeSuccessItem();
    expect(transform({ ...item, detail: { ...item.detail, type: 'shell' } })).toBeUndefined();
  });

  it('returns undefined when the result cannot be extracted', () => {
    expect(transform({ ...executeSuccessItem(), detail: { type: 'unknown', input: {}, output: null } })).toBeUndefined();
  });

  it('returns undefined instead of throwing when the item is malformed', () => {
    const broken = { name: 'mcp__uaip__uaip_execute', status: 'completed', detail: null } as unknown as UaipTimelineItem;
    expect(transform(broken)).toBeUndefined();
  });

  it('accepts a success row cut at 64 KB as unknown with no images', () => {
    const data = dataOf(truncatedSuccessItem());
    expect(data.result.state).toBe('unknown');
    expect(data.result.headline).toContain('{"content"');
    expect(data.images).toEqual([]);
    expect(data.style.marker).toBe('?');
  });

  it('accepts a failure row cut at 64 KB as failure with the raw head in the headline', () => {
    const data = dataOf(truncatedFailureItem());
    expect(data.result.state).toBe('failure');
    expect(data.result.headline).toContain('{"content"');
    expect(data.images).toEqual([]);
  });
});

describe('extractImageCandidates', () => {
  const base = { source: 'response' as const, filePath: null };

  it('does not take an entry whose Type is missing', () => {
    expect(extractImageCandidates([{ ...base, artifactId: IMAGE_ID, type: null }])).toEqual([]);
  });

  it('does not take non-image types', () => {
    expect(extractImageCandidates([{ ...base, artifactId: JSON_ID, type: 'Json' }])).toEqual([]);
  });

  it('drops ids that are not 32 hexadecimal digits', () => {
    expect(extractImageCandidates([{ ...base, artifactId: 'abc', type: 'Image' }])).toEqual([]);
    expect(extractImageCandidates([{ ...base, artifactId: `${IMAGE_ID}0`, type: 'Image' }])).toEqual([]);
    expect(extractImageCandidates([{ ...base, artifactId: `${'G'.repeat(32)}`, type: 'Image' }])).toEqual([]);
  });

  it('splits the file name at either separator and gives null without a path', () => {
    const names = extractImageCandidates([
      { ...base, artifactId: IMAGE_ID, type: 'Image', filePath: 'a\\b\\c.png' },
      { ...base, artifactId: OTHER_IMAGE_ID, type: 'Image', filePath: 'a/b/d.png' },
      { ...base, artifactId: JSON_ID, type: 'Image', filePath: 'plain.png' },
      { ...base, artifactId: 'BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB', type: 'Image', filePath: null },
    ]).map((entry) => entry.fileName);
    expect(names).toEqual(['c.png', 'd.png', 'plain.png', null]);
  });

  it('keeps the order it was given', () => {
    const ids = extractImageCandidates([
      { ...base, artifactId: OTHER_IMAGE_ID, type: 'Image' },
      { artifactId: IMAGE_ID, source: 'scenario', type: null, filePath: null },
    ]).map((entry) => entry.artifactId);
    expect(ids).toEqual([OTHER_IMAGE_ID, IMAGE_ID]);
  });
});
