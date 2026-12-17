import { expect, test } from 'claude-code/testing';

import {
  describeResultState,
  isReservedWindowsName,
  matchUaipTool,
  SESSION_ID_PATTERN,
  summarizeCall,
  summarizeResult,
} from '../hooks/helpers/summary';

// The stored result shape the engine keeps for an MCP call: the text blocks and their joined text.
function storedResult(response: unknown): unknown {
  const text = JSON.stringify(response);

  return { ref: 1, result: [{ type: 'text', text }], text };
}

test('matches UAIP bridge tools whatever the server is named, and nothing else', () => {
  expect(matchUaipTool('mcp__uaip-UAIPPlugin__uaip_execute')).toBe('uaip_execute');
  expect(matchUaipTool('mcp__uaip-Other__uaip_run_scenario')).toBe('uaip_run_scenario');
  expect(matchUaipTool('mcp__plantuml__encode_plantuml')).toBe(null);
  expect(matchUaipTool('Bash')).toBe(null);
});

test('a bare uaip server, an underscore separator and any letter case are matched as well', () => {
  expect(matchUaipTool('mcp__uaip__uaip_execute')).toBe('uaip_execute');
  expect(matchUaipTool('mcp__uaip_Other__uaip_get_editor_status')).toBe('uaip_get_editor_status');
  expect(matchUaipTool('mcp__UAIP__uaip_run_scenario')).toBe('uaip_run_scenario');
  expect(matchUaipTool('mcp__UAIP-Other__uaip_execute')).toBe('uaip_execute');
  expect(matchUaipTool('mcp__Uaip_Other__uaip_execute')).toBe('uaip_execute');
});

test('a server that only starts with the letters uaip, or a tool outside the bridge, is not matched', () => {
  expect(matchUaipTool('mcp__uaipx__uaip_execute')).toBe(null);
  expect(matchUaipTool('mcp__UAIPPlugin__uaip_execute')).toBe(null);
  expect(matchUaipTool('mcp__other__uaip_execute')).toBe(null);
  expect(matchUaipTool('mcp__xuaip__uaip_execute')).toBe(null);
  expect(matchUaipTool('mcp__uaip__execute')).toBe(null);
  expect(matchUaipTool('mcp__uaip__UAIP_EXECUTE')).toBe(null);
  expect(matchUaipTool('mcp____uaip_execute')).toBe(null);
});

test('the call line names the command and flattens its params', () => {
  const callSummary = summarizeCall('uaip_execute', {
    CommandName: 'UAIP.Editor.CaptureViewportImage',
    Params: { ViewportIndex: 0, Label: 'after' },
    TimeoutSeconds: 30,
  });

  expect(callSummary).toEqual({
    title: 'Execute',
    subject: 'UAIP.Editor.CaptureViewportImage',
    argumentsText: 'ViewportIndex=0, Label=after, TimeoutSeconds=30',
  });
});

test('a scenario call shows its name and the step count', () => {
  const callSummary = summarizeCall('uaip_run_scenario', { ScenarioName: 'Smoke', Steps: [{}, {}, {}] });

  expect(callSummary.title).toBe('Scenario');
  expect(callSummary.subject).toBe('Smoke');
  expect(callSummary.argumentsText).toBe('Steps=3');
});

test('a successful execute lists its artifacts and keeps the result fields as details', () => {
  const resultSummary = summarizeResult(
    'uaip_execute',
    storedResult({
      Success: true,
      Result: { Width: 1280, Height: 720 },
      Artifacts: [{ ArtifactId: 'AB', FilePath: 'Session/Captures/viewport.png', Type: 'Image' }],
    }),
    false,
  );

  expect(resultSummary.state).toBe('success');
  expect(resultSummary.headline).toBe('Success');
  expect(resultSummary.lines).toEqual(['📎 Image  Session/Captures/viewport.png']);
  expect(resultSummary.details).toEqual(['Width: 1280', 'Height: 720']);
});

test('a response the editor answered, wrapped in a second MCP result, is opened before it is read', () => {
  const innerResult = {
    content: [{ type: 'text', text: JSON.stringify({ Success: true, Result: { CapturedWindow: 'MainWindow' } }) }],
  };
  const resultSummary = summarizeResult('uaip_execute', storedResult(innerResult), false);

  expect(resultSummary.state).toBe('success');
  expect(resultSummary.details).toEqual(['CapturedWindow: MainWindow']);
});

test('a scenario wrapped in a second MCP result still lists its steps', () => {
  const scenarioResponse = {
    Status: 'Completed',
    AllStepsSucceeded: true,
    StepResults: [{ StepName: 'Health', Success: true }],
  };
  const innerResult = { content: [{ type: 'text', text: JSON.stringify(scenarioResponse) }] };
  const resultSummary = summarizeResult('uaip_run_scenario', storedResult(innerResult), false);

  expect(resultSummary.headline).toBe('Completed (1/1 steps)');
  expect(resultSummary.lines).toEqual(['✓ Health']);
});

test('a failed execute leads with the error code and message', () => {
  const resultSummary = summarizeResult(
    'uaip_execute',
    storedResult({ Success: false, ErrorCode: 'NotFound', ErrorMessage: "Asset '/Game/BP_Foo' was not found" }),
    false,
  );

  expect(resultSummary.state).toBe('failure');
  expect(resultSummary.headline).toBe("NotFound: Asset '/Game/BP_Foo' was not found");
});

test('editor status shows the state and the recommended action', () => {
  const resultSummary = summarizeResult(
    'uaip_get_editor_status',
    storedResult({ Success: true, Data: { State: 'STOPPED', RecommendedAction: 'PROCEED: no editor is running.' } }),
    false,
  );

  expect(resultSummary.headline).toBe('Success · STOPPED');
  expect(resultSummary.lines).toEqual(['PROCEED: no editor is running.']);
  expect(resultSummary.details).toEqual(['State: STOPPED']);
});

test('nested objects open one level in the details, deeper values stay compact', () => {
  const resultSummary = summarizeResult(
    'uaip_get_editor_status',
    storedResult({
      Success: true,
      Data: { Lock: { Present: false, Recorded: { Port: 8765 } }, Keys: ['a', 'b'], Empty: {} },
    }),
    false,
  );

  expect(resultSummary.details).toEqual([
    'Lock.Present: false',
    'Lock.Recorded: {"Port":8765}',
    'Keys: [2 items]',
    'Empty: {}',
  ]);
});

test('a scenario lists each step and counts the passed ones', () => {
  const resultSummary = summarizeResult(
    'uaip_run_scenario',
    storedResult({
      Status: 'Failed',
      AllStepsSucceeded: false,
      StepResults: [
        { StepName: 'Load', Success: true, ErrorCode: 'Success', ErrorMessage: '' },
        { StepName: 'Cap', Success: false, ErrorCode: 'Timeout', ErrorMessage: 'took too long' },
      ],
      ArtifactIds: ['AB', 'CD'],
    }),
    false,
  );

  expect(resultSummary.state).toBe('failure');
  expect(resultSummary.headline).toBe('Failed (1/2 steps)');
  expect(resultSummary.lines).toEqual(['✓ Load', '✗ Cap — Timeout: took too long', 'Artifacts: 2']);
  expect(resultSummary.details).toEqual([]);
});

test('text that is not JSON is shown as its first line, and an errored call counts as failed', () => {
  const resultSummary = summarizeResult('uaip_execute', 'MCP error -32000: Connection closed\nmore', true);

  expect(resultSummary.state).toBe('failure');
  expect(resultSummary.headline).toBe('MCP error -32000: Connection closed');
  expect(resultSummary.details).toEqual([]);
});

test('an execute names every artifact beyond the display limit, keeps a missing Type as null and skips ids that are not text', () => {
  const artifacts: unknown[] = [
    { ArtifactId: 'AB', FilePath: 'Session/Captures/a.png', Type: 'Image' },
    { ArtifactId: 'CD' },
    { ArtifactId: 7, Type: 'Image' },
    { ArtifactId: 'AB', Type: 'Json' },
  ];
  for (let index = 0; index < 10; ++index) {
    artifacts.push({ ArtifactId: `X${index}`, Type: 'Json' });
  }

  const resultSummary = summarizeResult('uaip_execute', storedResult({ Success: true, Artifacts: artifacts }), false);

  expect(resultSummary.artifacts.length).toBe(12);
  expect(resultSummary.artifacts[0]).toEqual({
    artifactId: 'AB',
    source: 'response',
    type: 'Image',
    filePath: 'Session/Captures/a.png',
  });
  expect(resultSummary.artifacts[1]).toEqual({ artifactId: 'CD', source: 'response', type: null, filePath: null });
  expect(resultSummary.artifacts.map((artifact) => artifact.artifactId).slice(2)).toEqual(
    Array.from({ length: 10 }, (_, index) => `X${index}`),
  );
  // The displayed lines stay limited; the artifact list does not.
  expect(resultSummary.lines.length).toBeLessThan(resultSummary.artifacts.length);
});

test('a scenario lists its own ids first, then each step in order, without repeats', () => {
  const resultSummary = summarizeResult(
    'uaip_run_scenario',
    storedResult({
      Status: 'Completed',
      AllStepsSucceeded: true,
      ArtifactIds: ['B1', 'A1'],
      StepResults: [
        { StepName: 'One', Success: true, ArtifactIds: ['A1', 'C1'] },
        { StepName: 'Two', Success: true },
        { StepName: 'Three', Success: true, ArtifactIds: ['D1', 5, 'B1'] },
      ],
    }),
    false,
  );

  expect(resultSummary.artifacts.map((artifact) => artifact.artifactId)).toEqual(['B1', 'A1', 'C1', 'D1']);
  expect(resultSummary.artifacts.every((artifact) => artifact.source === 'scenario')).toBe(true);
  expect(resultSummary.artifacts[0]).toEqual({ artifactId: 'B1', source: 'scenario', type: null, filePath: null });
});

test('an unreadable response has no artifacts and no session id', () => {
  const resultSummary = summarizeResult('uaip_execute', 'not json', false);

  expect(resultSummary.state).toBe('unknown');
  expect(resultSummary.artifacts).toEqual([]);
  expect(resultSummary.sessionId).toBe(null);
  expect(resultSummary.sessionIdIssue).toBe('absent');
});

test('a usable SessionId is returned as it is', () => {
  const resultSummary = summarizeResult('uaip_execute', storedResult({ Success: true, SessionId: 'Session_1-a' }), false);

  expect(resultSummary.sessionId).toBe('Session_1-a');
  expect(resultSummary.sessionIdIssue).toBe(null);
});

test('a missing, empty or non-text SessionId is absent', () => {
  for (const sessionId of [undefined, '', 5, null]) {
    const resultSummary = summarizeResult('uaip_execute', storedResult({ Success: true, SessionId: sessionId }), false);

    expect(resultSummary.sessionId).toBe(null);
    expect(resultSummary.sessionIdIssue).toBe('absent');
  }
});

test('a SessionId UAIP would store under another folder name is unsupported', () => {
  const unusableIds = ['a b', 'a.b', 'a/b', '..', 'セッション', 'CON', 'nul', 'Com1', 'LPT9', 'a'.repeat(129)];

  for (const sessionId of unusableIds) {
    const resultSummary = summarizeResult('uaip_execute', storedResult({ Success: true, SessionId: sessionId }), false);

    expect(resultSummary.sessionId).toBe(null);
    expect(resultSummary.sessionIdIssue).toBe('unsupported');
  }
});

test('a SessionId of 128 characters is still usable', () => {
  const sessionId = 'a'.repeat(128);
  const resultSummary = summarizeResult('uaip_execute', storedResult({ Success: true, SessionId: sessionId }), false);

  expect(resultSummary.sessionId).toBe(sessionId);
  expect(resultSummary.sessionIdIssue).toBe(null);
});

test('a scenario reads its SessionId the same way', () => {
  const resultSummary = summarizeResult(
    'uaip_run_scenario',
    storedResult({ Status: 'Completed', AllStepsSucceeded: true, SessionId: 'S1' }),
    false,
  );

  expect(resultSummary.sessionId).toBe('S1');
});

test('the session id pattern and the reserved names match the folder rules', () => {
  expect(SESSION_ID_PATTERN.test('abc_DEF-123')).toBe(true);
  expect(SESSION_ID_PATTERN.test('')).toBe(false);
  expect(SESSION_ID_PATTERN.test('a.b')).toBe(false);
  expect(isReservedWindowsName('con')).toBe(true);
  expect(isReservedWindowsName('COM9')).toBe(true);
  expect(isReservedWindowsName('COM0')).toBe(false);
  expect(isReservedWindowsName('LPT10')).toBe(false);
  expect(isReservedWindowsName('console')).toBe(false);
});

test('each result state has one marker, tone and default for its details', () => {
  expect(describeResultState('failure')).toEqual({ marker: '✗', tone: 'danger', isDetailsExpandedByDefault: true });
  expect(describeResultState('success')).toEqual({ marker: '✓', tone: 'success', isDetailsExpandedByDefault: false });
  expect(describeResultState('unknown')).toEqual({ marker: '?', tone: 'warning', isDetailsExpandedByDefault: false });
});
