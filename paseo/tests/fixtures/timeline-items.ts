// Timeline items in the shapes Paseo delivered when UAIP tools were called from Claude Code
// (recorded on a live daemon). Only the fields the transform reads are kept.

import type { UaipTimelineItem } from '../../client/uaip-timeline-item';

export const IMAGE_ID = '0123456789ABCDEF0123456789ABCDEF';
export const OTHER_IMAGE_ID = 'FEDCBA9876543210FEDCBA9876543210';
export const JSON_ID = 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA';
export const SESSION_ID = 'session-1';

const EXECUTE_TOOL = 'mcp__uaip__uaip_execute';

/** A UAIP response as the bridge returns it, serialized the way MCP carries it. */
export function uaipResponseText(response: Record<string, unknown>): string {
  return JSON.stringify(response);
}

export const successfulCaptureResponse = {
  Success: true,
  Result: { Width: 1920, Height: 1080 },
  SessionId: SESSION_ID,
  Artifacts: [
    { ArtifactId: IMAGE_ID, Type: 'Image', FilePath: 'Captures/shot-1.png' },
    { ArtifactId: JSON_ID, Type: 'Json', FilePath: 'Dumps\\dump-1.json' },
  ],
};

/** Shape 1: a successful `uaip_execute`; the output is an MCP content object. */
export function executeSuccessItem(response: Record<string, unknown> = successfulCaptureResponse): UaipTimelineItem {
  return {
    name: EXECUTE_TOOL,
    status: 'completed',
    callId: 'toolu_execute_1',
    detail: {
      type: 'unknown',
      input: { CommandName: 'CaptureViewportImage', Params: { Width: 1920 } },
      output: { output: { content: [{ type: 'text', text: uaipResponseText(response) }] } },
    },
  };
}

/** Shape 2: a tool the bridge answers itself; the output is the parsed response object. */
export function bridgeAnsweredItem(): UaipTimelineItem {
  return {
    name: 'mcp__uaip__uaip_get_editor_status',
    status: 'completed',
    callId: 'toolu_status_1',
    detail: {
      type: 'unknown',
      input: {},
      output: { output: { Success: true, Data: { IsConnected: true }, Artifacts: [] } },
    },
  };
}

/** Shape 3: `uaip_list_commands` / `uaip_describe_command`; the output is a command record. */
export function listCommandsItem(): UaipTimelineItem {
  return {
    name: 'mcp__uaip__uaip_list_commands',
    status: 'completed',
    callId: 'toolu_list_1',
    detail: {
      type: 'unknown',
      input: { KeywordFilter: 'Capture' },
      output: {
        type: 'command',
        command: 'command',
        output: JSON.stringify({
          content: [{ type: 'text', text: uaipResponseText({ Success: true, Data: { Commands: [] } }) }],
        }),
      },
    },
  };
}

/** Shape 4: UAIP returned a failure (MCP isError); the response text sits in `error.content`. */
export function uaipFailureItem(): UaipTimelineItem {
  return {
    name: EXECUTE_TOOL,
    status: 'failed',
    callId: 'toolu_fail_1',
    detail: { type: 'unknown', input: { CommandName: 'NoSuchCommand' }, output: null },
    error: {
      content: JSON.stringify({
        content: [
          { type: 'text', text: uaipResponseText({ Success: false, ErrorCode: 'UnknownCommand', Message: 'No such command' }) },
        ],
      }),
    },
  };
}

/** Shape 5: Claude Code or the bridge rejected the input; the error is plain text. */
export function inputValidationFailureItem(): UaipTimelineItem {
  return {
    name: EXECUTE_TOOL,
    status: 'failed',
    callId: 'toolu_fail_2',
    detail: { type: 'unknown', input: {}, output: null },
    error: { content: 'Input validation error: CommandName is required' },
  };
}

/** A successful `uaip_run_scenario` whose steps name artifacts. */
export function scenarioSuccessItem(): UaipTimelineItem {
  const response = {
    AllStepsSucceeded: true,
    SessionId: SESSION_ID,
    ArtifactIds: [IMAGE_ID],
    StepResults: [
      { Success: true, ArtifactIds: [OTHER_IMAGE_ID, IMAGE_ID] },
      { Success: true, ArtifactIds: ['not-an-id'] },
    ],
  };
  return {
    name: 'mcp__uaip__uaip_run_scenario',
    status: 'completed',
    callId: 'toolu_scenario_1',
    detail: {
      type: 'unknown',
      input: { ScenarioName: 'Smoke' },
      output: { output: { content: [{ type: 'text', text: uaipResponseText(response) }] } },
    },
  };
}

/** A row Paseo cut at 64 KB: the output string ends with a truncation marker and is not valid JSON. */
export function truncatedSuccessItem(): UaipTimelineItem {
  const body = `{"content":[{"type":"text","text":"{\\"Success\\":true,\\"Result\\":\\"${'x'.repeat(200)}`;
  return {
    name: EXECUTE_TOOL,
    status: 'completed',
    callId: 'toolu_trunc_1',
    detail: {
      type: 'unknown',
      input: { CommandName: 'DumpEverything' },
      output: { output: `${body}…[truncated 12 KB]` },
    },
  };
}

export function truncatedFailureItem(): UaipTimelineItem {
  return {
    name: EXECUTE_TOOL,
    status: 'failed',
    callId: 'toolu_trunc_2',
    detail: { type: 'unknown', input: { CommandName: 'DumpEverything' }, output: null },
    error: { content: `{"content":[{"type":"text","text":"${'y'.repeat(200)}…[truncated 5 KB]` },
  };
}
