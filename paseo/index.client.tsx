import type { PluginClientContext } from '@getpaseo/plugin/client';

import { UaipCallRowView } from './client/uaip-call-row';
import {
  UAIP_CALL_ROW_KIND,
  UAIP_CALL_ROW_VERSION,
  transformUaipItem,
  uaipCallRowSchema,
} from './client/uaip-timeline-item';

/**
 * Replaces each finished UAIP tool call in Claude's timeline with a summary row: what was called,
 * how it ended, and thumbnails of the images it saved. A call that is still running, was canceled,
 * or has a shape this plugin does not know keeps Paseo's own row. Only the drawing changes: the
 * agent's transcript is untouched.
 */
export default function contribute(client: PluginClientContext): () => void {
  const removeRenderer = client.addTimelineRenderer({
    kind: UAIP_CALL_ROW_KIND,
    version: UAIP_CALL_ROW_VERSION,
    schema: uaipCallRowSchema,
    Component: UaipCallRowView,
  });

  const removeTransformer = client.addTimelineTransformer({
    id: 'uaip-call',
    query: { itemType: 'tool_call' },
    transform({ item, phase }) {
      return transformUaipItem({ item, phase });
    },
  });

  return () => {
    void removeTransformer();
    void removeRenderer();
  };
}
