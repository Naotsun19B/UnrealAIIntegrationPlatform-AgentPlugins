import { atom, memberOf, read, update } from 'claude-code';
import type { ElementTable, Register } from 'claude-code';

import { describeResultState, matchUaipTool, summarizeCall, summarizeResult } from './helpers/summary';
import type { CallSummary, ResultSummary } from './helpers/summary';

// Redraws the transcript rows of UAIP MCP calls so a person following the session sees which
// command ran and how it ended, instead of the first characters of the raw response JSON.
// Only the drawing changes; the result the model reads is left as the bridge returned it.

// Per call: whether the person flipped the details block away from its default.
const IS_TOGGLED = atom({ plugin: 'uaip-result-view', key: 'isToggled' } as const, false);

// The terminal colour each headline tone is drawn in.
const TONE_COLORS = { success: 'green', danger: 'red', warning: 'yellow' } as const;

export const register: Register = (on) => {
  on('ui.render', { component: 'ToolUse' }, async ($, event, next) => {
    const uaipTool = matchUaipTool(event.props.tool);
    if (uaipTool === null) {
      return next(event);
    }

    const { Box, Text, Button } = $.ui.resolve(event);
    const callSummary = summarizeCall(uaipTool, event.props.input);
    const callLine = drawCallLine(Text, callSummary);

    // The terminal draws a standalone call's result in its own ToolResult row; the other
    // surfaces draw the result inside the call's row, so the whole summary goes here.
    if (event.surface === 'terminal') {
      return callLine;
    }

    if (event.props.isRunning) {
      return (
        <Box flexDirection="column">
          {callLine}
          <Text dimColor>  running…</Text>
        </Box>
      );
    }

    if (event.props.isInterrupted) {
      return (
        <Box flexDirection="column">
          {callLine}
          <Text color="yellow">  Interrupted</Text>
        </Box>
      );
    }

    const resultSummary = summarizeResult(uaipTool, event.props.output, event.props.isErrored);
    const isToggled = await read($, memberOf(IS_TOGGLED, event));

    return (
      <Box flexDirection="column">
        {callLine}
        {drawResult(
          { Box, Text, Button },
          resultSummary,
          isToggled,
          () => update($, memberOf(IS_TOGGLED, event), (value) => !value),
        )}
      </Box>
    );
  });

  on('ui.render', { component: 'ToolResult' }, async ($, event, next) => {
    const uaipTool = matchUaipTool(event.props.tool);
    if (uaipTool === null || event.surface !== 'terminal') {
      return next(event);
    }

    const { Box, Text, Button } = $.ui.resolve(event);
    const resultSummary = summarizeResult(uaipTool, event.props.output, event.props.isErrored);
    const isToggled = await read($, memberOf(IS_TOGGLED, event));

    return drawResult(
      { Box, Text, Button },
      resultSummary,
      isToggled,
      () => update($, memberOf(IS_TOGGLED, event), (value) => !value),
    );
  });
};

/** The elements the result block is drawn with; every surface's table carries them. */
interface ResultElements {
  /** Column container. */
  Box: ElementOf<'Box'>;

  /** Styled text run. */
  Text: ElementOf<'Text'>;

  /** The details toggle. */
  Button: ElementOf<'Button'>;
}

/** The constructor of one element the surface table provides. */
type ElementOf<TName extends 'Box' | 'Text' | 'Button'> = ElementTable[TName];

/** `UAIP ▸ Execute  UAIP.Editor.Foo  Key=Value` */
function drawCallLine(Text: ElementOf<'Text'>, callSummary: CallSummary): JSX.Element {
  return (
    <Text>
      <Text color="cyan" bold>UAIP ▸ {callSummary.title}</Text>
      {callSummary.subject === '' ? '' : `  ${callSummary.subject}`}
      {callSummary.argumentsText === '' ? '' : <Text dimColor>  {callSummary.argumentsText}</Text>}
    </Text>
  );
}

/**
 * The headline, the always-shown lines, and the details block with its toggle. Details start
 * expanded on failure and collapsed otherwise; the toggle flips that default for this call.
 */
function drawResult(
  elements: ResultElements,
  resultSummary: ResultSummary,
  isToggled: boolean,
  onToggle: () => unknown,
): JSX.Element {
  const { Box, Text, Button } = elements;
  const style = describeResultState(resultSummary.state);
  const isExpanded = (style.isDetailsExpandedByDefault !== isToggled);
  const hasDetails = (resultSummary.details.length > 0);
  const marker = style.marker;
  const headlineColor = TONE_COLORS[style.tone];

  return (
    <Box flexDirection="column">
      <Text color={headlineColor}>  {marker} {resultSummary.headline}</Text>
      {resultSummary.lines.map((line) => <Text dimColor>    {line}</Text>)}
      {hasDetails && isExpanded && resultSummary.details.map((line) => <Text>    {line}</Text>)}
      {hasDetails && (
        <Box>
          <Text>    </Text>
          <Button key="details" plain label={(isExpanded ? '▾ Hide details' : '▸ Details')} onPress={onToggle} />
        </Box>
      )}
    </Box>
  );
}
