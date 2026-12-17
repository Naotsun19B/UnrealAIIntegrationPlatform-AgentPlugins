import type { FailureStatus } from './contracts';

/** A message key: a server failure status, or a failure the client detects by itself. */
export type MessageKey = FailureStatus | 'rpc-failed' | 'no-session' | 'unsupported-session';

/**
 * Fixed texts shown for a failure. The record type makes adding a status a type error here.
 * The server never sends a message, so exception strings and paths cannot reach the client.
 */
export const STATUS_MESSAGES: Record<MessageKey, string> = {
  'not-found':
    'Image not found. It may have been removed by artifact cleanup, or saved where this plugin does not look.',
  'project-not-found':
    "No Unreal project with a Saved/UAIP folder was found above the agent's working folder.",
  'agent-unavailable': "Could not read the agent's working folder.",
  'link-refused': 'The artifact folder or file is a link; it is not followed.',
  'too-many-artifacts': 'Too many artifacts to search. Artifact cleanup may be turned off.',
  ambiguous: 'More than one file has this artifact id.',
  'not-image': 'This artifact is not stored as an image.',
  'too-large': 'This image is too large to show.',
  unsupported: 'This image format is not supported.',
  corrupt: 'This image file is damaged.',
  unreadable: 'Could not read this image.',
  busy: 'The plugin is busy.',
  'timed-out': 'Processing this image took too long. Try again later.',
  'rpc-failed': 'Could not load the image.',
  'no-session': 'This response does not name a UAIP session, so its images cannot be looked up.',
  'unsupported-session':
    "This response's UAIP session name is stored under a different folder name, so its images cannot be looked up.",
};

export function messageFor(key: MessageKey): string {
  return STATUS_MESSAGES[key];
}
