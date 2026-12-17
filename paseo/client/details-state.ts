// Remembers which rows the user opened or closed the Details of, so the choice survives a row being
// rendered again or unmounted by the list. It lives in module memory: opening the app again returns
// every row to its default.

// Whether the user flipped the Details of a row away from its default, by row key.
const expandedByKey = new Map<string, boolean>();

/**
 * Key of one row. The agent id is part of it so two agents that share a tool_use id (a forked
 * agent) do not mix; JSON keeps a separator character inside an id from joining two different pairs.
 */
export function detailsKey(agentId: string, callId: string): string {
  return JSON.stringify([agentId, callId]);
}

/** Whether the Details of the row are open: the user's last choice, or `isExpandedByDefault`. */
export function isDetailsExpanded(key: string, isExpandedByDefault: boolean): boolean {
  return (expandedByKey.get(key) ?? isExpandedByDefault);
}

/** Flips the Details of the row and returns the new state. */
export function toggleDetails(key: string, isExpandedByDefault: boolean): boolean {
  const next = !isDetailsExpanded(key, isExpandedByDefault);
  expandedByKey.set(key, next);
  return next;
}

/** Forgets every choice. Used by tests to start from the defaults. */
export function resetDetailsState(): void {
  expandedByKey.clear();
}
