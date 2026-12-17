// Turns the arguments and the raw MCP result of a UAIP tool call into short, human-readable
// lines. Pure functions only, so the drawing hooks stay thin and the parsing is testable.
//
// This file must keep no import: it is copied byte for byte into the Paseo plugin
// (paseo/shared/vendored/summary.ts), which has no access to this Mod's modules.
// This file is the source of truth. Never edit the copy; change this file and copy it again.

/**
 * Splits an MCP tool name (`mcp__<server>__<tool>`) into the server, as named in the client config,
 * and a bridge tool (`uaip_execute`, ...). The tool part is fixed by the bridge, so it stays exact.
 */
const MCP_TOOL_NAME_PATTERN = /^mcp__(.+?)__(uaip_[a-z_]+)$/;

/**
 * Matches the server part of a UAIP bridge: `uaip` alone, or `uaip` followed by `-` or `_` and any
 * name, in any letter case. Claude Code turns the other characters of a server name into `_`, so a
 * server named with spaces or dots reaches the tool name in the `_` form.
 */
const UAIP_SERVER_PATTERN = /^uaip(?:[-_].*)?$/i;

// Longest text kept for one argument or detail value before it is cut with an ellipsis.
const MAX_VALUE_LENGTH = 120;

// Longest text kept for the whole argument summary on the call line.
const MAX_ARGUMENTS_LENGTH = 160;

// Most top-level result fields listed in the details block.
const MAX_DETAIL_FIELDS = 16;

// Most artifacts or scenario steps listed before the rest are counted in one line.
const MAX_LISTED_ENTRIES = 8;

// Display names for the bridge tools, keyed by the tool part of the MCP name.
const TOOL_TITLES: Readonly<Record<string, string>> = {
  uaip_execute: 'Execute',
  uaip_run_scenario: 'Scenario',
  uaip_list_commands: 'ListCommands',
  uaip_describe_command: 'DescribeCommand',
  uaip_query_capabilities: 'QueryCapabilities',
  uaip_get_editor_status: 'EditorStatus',
  uaip_reload_config: 'ReloadConfig',
  uaip_read_guide: 'ReadGuide',
} as const;

/** What the call line shows: which bridge tool, which command, and the notable arguments. */
export interface CallSummary {
  /** The bridge tool's display name (`Execute`, `Scenario`, ...). */
  title: string;

  /** The command or scenario the call targets; empty when the tool has none. */
  subject: string;

  /** The remaining arguments as `Key=Value` pairs, cut to one line. */
  argumentsText: string;
}

/** The outcome of a call as the result block draws it. */
export type ResultState = 'success' | 'failure' | 'unknown';

/** One artifact a result refers to. */
export interface ArtifactReference {
  /** The artifact id as the response gave it. */
  artifactId: string;

  /** `response`: an `Artifacts[]` entry; `scenario`: an id only. */
  source: 'response' | 'scenario';

  /** `Image`, `Json`, ...; null when the response omits it, and for scenario ids. */
  type: string | null;

  /** Relative to the artifact root; null when absent, and for scenario ids. */
  filePath: string | null;
}

/** Why a session id cannot be named: it is absent, or UAIP stores it under a rewritten folder name. */
export type SessionIdIssue = 'absent' | 'unsupported';

/**
 * Folder-safe SessionId: the same charset and length the editor's session manager accepts.
 * Anything else is rewritten by UAIP into another folder name, which cannot be reproduced here.
 */
export const SESSION_ID_PATTERN = /^[A-Za-z0-9_-]{1,128}$/;

// CON, PRN, AUX, NUL, COM1-9 and LPT1-9: names Windows refuses as a file or folder name.
const RESERVED_WINDOWS_NAME_PATTERN = /^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$/i;

/** What the result block shows. */
export interface ResultSummary {
  /** Whether the call succeeded, failed, or could not be read. */
  state: ResultState;

  /** One line: `Success`, or the error code and message. */
  headline: string;

  /** Lines always shown under the headline (artifacts, scenario steps, the recommended action). */
  lines: string[];

  /** `Key: value` lines of the main result fields, shown expanded. */
  details: string[];

  /** Every artifact the response names, deduplicated by id, in response order; no display limit. */
  artifacts: ArtifactReference[];

  /** The UAIP session folder the artifacts were saved under; null when it cannot be named. */
  sessionId: string | null;

  /** Why `sessionId` is null: no SessionId (`absent`) or one UAIP rewrites (`unsupported`); else null. */
  sessionIdIssue: SessionIdIssue | null;
}

/** How a result state is drawn on every surface. */
export interface ResultStyle {
  /** The mark in front of the headline. */
  marker: '✓' | '✗' | '?';

  /** The colour role of the headline. */
  tone: 'success' | 'danger' | 'warning';

  /** Whether the details block starts expanded. */
  isDetailsExpandedByDefault: boolean;
}

/** True for CON, PRN, AUX, NUL, COM1-9 and LPT1-9, case-insensitively. */
export function isReservedWindowsName(segment: string): boolean {
  return RESERVED_WINDOWS_NAME_PATTERN.test(segment);
}

/** How a result state is drawn: failure opens its details, the other states keep them closed. */
export function describeResultState(state: ResultState): ResultStyle {
  switch (state) {
    case 'failure':
      return { marker: '✗', tone: 'danger', isDetailsExpandedByDefault: true };
    case 'success':
      return { marker: '✓', tone: 'success', isDetailsExpandedByDefault: false };
    default:
      return { marker: '?', tone: 'warning', isDetailsExpandedByDefault: false };
  }
}

/** Returns the tool part (`uaip_execute`) of a UAIP MCP tool name, or null for any other tool. */
export function matchUaipTool(toolName: string): string | null {
  const toolMatch = MCP_TOOL_NAME_PATTERN.exec(toolName);
  if (toolMatch === null || !UAIP_SERVER_PATTERN.test(toolMatch[1])) {
    return null;
  }

  return toolMatch[2];
}

/** Builds the call line from the bridge tool name and the arguments the model sent. */
export function summarizeCall(uaipTool: string, input: unknown): CallSummary {
  const title = TOOL_TITLES[uaipTool] ?? uaipTool;
  const toolArguments = asRecord(input) ?? {};
  let subject = '';
  const shownArguments: Record<string, unknown> = {};

  for (const [key, value] of Object.entries(toolArguments)) {
    if (key === 'CommandName' || key === 'ScenarioName') {
      subject = String(value);
      continue;
    }

    // Execute nests the command's own parameters; show them flat, they are what a reader looks for.
    if (key === 'Params' && asRecord(value) !== null) {
      Object.assign(shownArguments, asRecord(value));
      continue;
    }

    if (key === 'Steps' && Array.isArray(value)) {
      shownArguments.Steps = value.length;
      continue;
    }

    shownArguments[key] = value;
  }

  const pairs = Object.entries(shownArguments).map(([key, value]) => `${key}=${formatValue(value)}`);

  return { title, subject, argumentsText: truncate(pairs.join(', '), MAX_ARGUMENTS_LENGTH) };
}

/**
 * Builds the result block from the stored MCP result: the bridge returns one text block
 * holding the UAIP response JSON (`{ Success, Data | Result, Artifacts, ErrorCode, ... }`).
 */
export function summarizeResult(uaipTool: string, output: unknown, isErrored: boolean): ResultSummary {
  const responseText = extractText(output);
  const response = unwrapNestedResult(parseJson(responseText));

  if (response === null) {
    const firstLine = responseText.split(/\r?\n/, 1)[0] ?? '';

    return {
      state: (isErrored ? 'failure' : 'unknown'),
      headline: truncate(firstLine === '' ? 'No readable result' : firstLine, MAX_VALUE_LENGTH),
      lines: [],
      details: [],
      artifacts: [],
      sessionId: null,
      sessionIdIssue: 'absent',
    };
  }

  if (uaipTool === 'uaip_run_scenario') {
    return summarizeScenario(response, isErrored);
  }

  const body = asRecord(response.Result) ?? asRecord(response.Data) ?? {};
  const isSuccess = (response.Success === true && !isErrored);
  const lines: string[] = [];

  if (typeof body.RecommendedAction === 'string') {
    lines.push(truncate(body.RecommendedAction, MAX_VALUE_LENGTH));
  }

  lines.push(...listArtifacts(response.Artifacts));

  return {
    state: (isSuccess ? 'success' : 'failure'),
    headline: (isSuccess ? successHeadline(body) : failureHeadline(response)),
    lines,
    details: listDetails(body, ['RecommendedAction']),
    artifacts: collectResponseArtifacts(response.Artifacts),
    ...readSessionId(response),
  };
}

/** Every `Artifacts[]` entry with a string `ArtifactId`, deduplicated by id, in response order. */
function collectResponseArtifacts(artifacts: unknown): ArtifactReference[] {
  if (!Array.isArray(artifacts)) {
    return [];
  }

  const references: ArtifactReference[] = [];
  const seenIds = new Set<string>();

  for (const artifact of artifacts) {
    const artifactRecord = asRecord(artifact);
    if (artifactRecord === null || typeof artifactRecord.ArtifactId !== 'string' || seenIds.has(artifactRecord.ArtifactId)) {
      continue;
    }

    seenIds.add(artifactRecord.ArtifactId);
    references.push({
      artifactId: artifactRecord.ArtifactId,
      source: 'response',
      type: (typeof artifactRecord.Type === 'string' ? artifactRecord.Type : null),
      filePath: (typeof artifactRecord.FilePath === 'string' ? artifactRecord.FilePath : null),
    });
  }

  return references;
}

/**
 * The scenario's artifact ids: the top-level `ArtifactIds` first, then each step's in step order,
 * deduplicated with the first position kept.
 */
function collectScenarioArtifacts(response: Record<string, unknown>): ArtifactReference[] {
  const idLists: unknown[] = [response.ArtifactIds];
  if (Array.isArray(response.StepResults)) {
    idLists.push(...response.StepResults.map((step) => asRecord(step)?.ArtifactIds));
  }

  const references: ArtifactReference[] = [];
  const seenIds = new Set<string>();

  for (const idList of idLists) {
    if (!Array.isArray(idList)) {
      continue;
    }

    for (const artifactId of idList) {
      if (typeof artifactId !== 'string' || seenIds.has(artifactId)) {
        continue;
      }

      seenIds.add(artifactId);
      references.push({ artifactId, source: 'scenario', type: null, filePath: null });
    }
  }

  return references;
}

/** The session id of a response, or why it cannot be named. */
function readSessionId(response: Record<string, unknown>): Pick<ResultSummary, 'sessionId' | 'sessionIdIssue'> {
  const sessionId = response.SessionId;
  if (typeof sessionId !== 'string' || sessionId === '') {
    return { sessionId: null, sessionIdIssue: 'absent' };
  }

  if (!SESSION_ID_PATTERN.test(sessionId) || isReservedWindowsName(sessionId)) {
    return { sessionId: null, sessionIdIssue: 'unsupported' };
  }

  return { sessionId, sessionIdIssue: null };
}

/** Summarizes a scenario response, one line per step. */
function summarizeScenario(response: Record<string, unknown>, isErrored: boolean): ResultSummary {
  const steps = (Array.isArray(response.StepResults) ? response.StepResults : []);
  const passedCount = steps.filter((step) => asRecord(step)?.Success === true).length;
  const isSuccess = (response.AllStepsSucceeded === true && !isErrored);
  const status = (typeof response.Status === 'string' ? response.Status : '');
  const lines = steps.slice(0, MAX_LISTED_ENTRIES).map((step) => describeStep(asRecord(step) ?? {}));

  if (steps.length > MAX_LISTED_ENTRIES) {
    lines.push(`… ${steps.length - MAX_LISTED_ENTRIES} more steps`);
  }

  const artifactIds = (Array.isArray(response.ArtifactIds) ? response.ArtifactIds : []);
  if (artifactIds.length > 0) {
    lines.push(`Artifacts: ${artifactIds.length}`);
  }

  const stepCount = `${passedCount}/${steps.length} steps`;
  const headline = (
    isSuccess ?
    `${status === '' ? 'Completed' : status} (${stepCount})` :
    `${failureHeadline(response, status === '' ? 'Failed' : status)} (${stepCount})`
  );

  return {
    state: (isSuccess ? 'success' : 'failure'),
    headline,
    lines,
    // Status and AllStepsSucceeded are already the headline; StepResults and ArtifactIds are the lines.
    details: listDetails(response, ['Status', 'AllStepsSucceeded', 'StepResults', 'ArtifactIds']),
    artifacts: collectScenarioArtifacts(response),
    ...readSessionId(response),
  };
}

/** One scenario step as `✓ Name` or `✗ Name — Code: message`. */
function describeStep(step: Record<string, unknown>): string {
  const name = String(step.StepName ?? '?');
  if (step.Success === true) {
    return `✓ ${name}`;
  }

  return `✗ ${name} — ${failureHeadline(step)}`;
}

/** The success line: `Success`, plus the editor state when the body carries one. */
function successHeadline(body: Record<string, unknown>): string {
  return (typeof body.State === 'string' ? `Success · ${body.State}` : 'Success');
}

/** The failure line: the error code and message, or the fallback when neither is present. */
function failureHeadline(response: Record<string, unknown>, fallback = 'Failed'): string {
  const errorCode = (typeof response.ErrorCode === 'string' ? response.ErrorCode : '');
  const errorMessage = (typeof response.ErrorMessage === 'string' ? response.ErrorMessage : '');
  const code = (errorCode === '' || errorCode === 'Success' ? fallback : errorCode);

  return truncate(errorMessage === '' ? code : `${code}: ${errorMessage}`, MAX_VALUE_LENGTH * 2);
}

/** `Type  FilePath` lines for the artifacts of an execute response. */
function listArtifacts(artifacts: unknown): string[] {
  if (!Array.isArray(artifacts) || artifacts.length === 0) {
    return [];
  }

  const lines = artifacts.slice(0, MAX_LISTED_ENTRIES).map((artifact) => {
    const artifactRecord = asRecord(artifact) ?? {};
    const type = String(artifactRecord.Type ?? '?');
    const location = String(artifactRecord.FilePath ?? artifactRecord.ArtifactId ?? '');

    return `📎 ${type}  ${location}`;
  });

  if (artifacts.length > MAX_LISTED_ENTRIES) {
    lines.push(`… ${artifacts.length - MAX_LISTED_ENTRIES} more artifacts`);
  }

  return lines;
}

/**
 * `Key: value` lines for the fields of a result body, skipping the excluded keys. A nested object
 * is opened one level (`Lock.Present: false`) because one line of its JSON is cut before the
 * fields a reader looks for; anything deeper stays compact JSON.
 */
function listDetails(body: Record<string, unknown>, excludedKeys: readonly string[]): string[] {
  const entries: Array<[string, unknown]> = [];

  for (const [key, value] of Object.entries(body)) {
    if (excludedKeys.includes(key)) {
      continue;
    }

    const nestedRecord = asRecord(value);
    if (nestedRecord === null || Object.keys(nestedRecord).length === 0) {
      entries.push([key, value]);
      continue;
    }

    for (const [nestedKey, nestedValue] of Object.entries(nestedRecord)) {
      entries.push([`${key}.${nestedKey}`, nestedValue]);
    }
  }

  const lines = entries.slice(0, MAX_DETAIL_FIELDS).map(([key, value]) => `${key}: ${formatValue(value)}`);

  if (entries.length > MAX_DETAIL_FIELDS) {
    lines.push(`… ${entries.length - MAX_DETAIL_FIELDS} more fields`);
  }

  return lines;
}

/** A value on one line: strings as they are, arrays by count, other values as compact JSON. */
function formatValue(value: unknown): string {
  if (typeof value === 'string') {
    return truncate(value, MAX_VALUE_LENGTH);
  }

  if (Array.isArray(value)) {
    return `[${value.length} items]`;
  }

  try {
    return truncate(JSON.stringify(value) ?? String(value), MAX_VALUE_LENGTH);
  } catch {
    return String(value);
  }
}

/**
 * The text of a stored MCP result. The engine keeps it as `{ result: [blocks], text }`;
 * a plain string or an SDK-shaped `{ content: [blocks] }` is accepted as well.
 */
function extractText(output: unknown): string {
  if (typeof output === 'string') {
    return output;
  }

  const outputRecord = asRecord(output);
  if (outputRecord === null) {
    return '';
  }

  if (typeof outputRecord.text === 'string') {
    return outputRecord.text;
  }

  const blocks = outputRecord.result ?? outputRecord.content;
  if (!Array.isArray(blocks)) {
    return '';
  }

  return blocks
    .map((block) => asRecord(block))
    .filter((block) => block !== null && block.type === 'text' && typeof block.text === 'string')
    .map((block) => String(block?.text))
    .join('\n');
}

// Most MCP result envelopes opened in search of the UAIP response; guards against a cycle of wrappers.
const MAX_UNWRAP_DEPTH = 3;

/**
 * The UAIP response inside a parsed result. A command the editor answers reaches the client as
 * a text block whose text is itself an MCP result (`{ content: [{ type: 'text', text }] }`),
 * while a tool the bridge answers carries the response directly; open envelopes until one
 * holds the response.
 */
function unwrapNestedResult(parsed: Record<string, unknown> | null): Record<string, unknown> | null {
  let current = parsed;

  for (let depth = 0; depth < MAX_UNWRAP_DEPTH; ++depth) {
    if (current === null || !Array.isArray(current.content) || 'Success' in current) {
      return current;
    }

    current = parseJson(extractText(current));
  }

  return current;
}

/** Parses a JSON object, or null when the text is not one. */
function parseJson(text: string): Record<string, unknown> | null {
  try {
    return asRecord(JSON.parse(text));
  } catch {
    return null;
  }
}

/** The value as a plain object, or null when it is not one. */
function asRecord(value: unknown): Record<string, unknown> | null {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) {
    return null;
  }

  return value as Record<string, unknown>;
}

/** Cuts text to a maximum length, ending it with an ellipsis when cut. */
function truncate(text: string, maxLength: number): string {
  return (text.length <= maxLength ? text : `${text.slice(0, maxLength - 1)}…`);
}
