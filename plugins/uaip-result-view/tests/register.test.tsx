import { expect, test } from 'claude-code/testing';

// The ToolUse props a finished call carries.
interface CallProps {
  // The call's id, shared with its ToolResult row.
  tool_use_id: string;

  // The full MCP tool name.
  tool: string;

  // The arguments the model sent.
  input: unknown;

  // Whether the call is still running.
  isRunning: boolean;

  // Whether the call ended in an error.
  isErrored: boolean;

  // Whether an abort ended the call.
  isInterrupted: boolean;

  // The stored MCP result.
  output: unknown;
}

// A finished uaip_execute call whose stored result holds the given UAIP response.
function executeCallProps(response: unknown): CallProps {
  const text = JSON.stringify(response);

  return {
    tool_use_id: 'toolu_test_1',
    tool: 'mcp__uaip-UAIPPlugin__uaip_execute',
    input: { CommandName: 'UAIP.Editor.DumpEditorState' },
    isRunning: false,
    isErrored: false,
    isInterrupted: false,
    output: { ref: 1, result: [{ type: 'text', text }], text },
  };
}

test('on vscode the call row carries the summary, and Details toggles the result fields', async ($) => {
  const ui = await $.ui.mount({
    plugin: 'uaip-result-view',
    surface: 'vscode',
    component: 'ToolUse',
    props: executeCallProps({ Success: true, Result: { MapName: 'Lvl_Test' } }),
  });

  expect(await ui.find({ type: 'Text', text: /UAIP\.Editor\.DumpEditorState/ })).toBeDefined();
  expect(await ui.find({ type: 'Text', text: /Success/ })).toBeDefined();
  expect(await ui.find({ type: 'Text', text: /MapName: Lvl_Test/ })).toBeUndefined();

  await ui.press({ key: 'details' });
  expect(await ui.find({ type: 'Text', text: /MapName: Lvl_Test/ })).toBeDefined();

  await ui.press({ key: 'details' });
  expect(await ui.find({ type: 'Text', text: /MapName: Lvl_Test/ })).toBeUndefined();
  await ui.unmount();
});

test('a failed call starts with its details expanded', async ($) => {
  const ui = await $.ui.mount({
    plugin: 'uaip-result-view',
    surface: 'vscode',
    component: 'ToolUse',
    props: executeCallProps({ Success: false, ErrorCode: 'NotFound', ErrorMessage: 'gone', Result: { Path: '/Game/X' } }),
  });

  expect(await ui.find({ type: 'Text', text: /NotFound: gone/ })).toBeDefined();
  expect(await ui.find({ type: 'Text', text: /Path: \/Game\/X/ })).toBeDefined();
  await ui.unmount();
});

test('on the terminal the call row is one line and the result row holds the summary', async ($) => {
  const props = executeCallProps({ Success: true, Result: { MapName: 'Lvl_Test' } });
  const callRow = await $.ui.mount({ plugin: 'uaip-result-view', surface: 'terminal', component: 'ToolUse', props });

  expect(await callRow.find({ type: 'Text', text: /UAIP ▸ Execute/ })).toBeDefined();
  expect(await callRow.find({ type: 'Text', text: /Success/ })).toBeUndefined();
  await callRow.unmount();

  const resultRow = await $.ui.mount({
    plugin: 'uaip-result-view',
    surface: 'terminal',
    component: 'ToolResult',
    props: { tool_use_id: props.tool_use_id, tool: props.tool, output: props.output, isErrored: false },
  });

  expect(await resultRow.find({ type: 'Text', text: /Success/ })).toBeDefined();
  await resultRow.unmount();
});
