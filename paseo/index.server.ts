import type { PluginHandlerContext, PluginServerContext } from '@getpaseo/plugin/server';

import { createArtifactHandlers } from './server/artifact-handlers';
import { artifactClassify, artifactImage } from './shared/contracts';

/**
 * Serves the two image RPCs from the daemon. The handlers share one root cache, one session listing,
 * one work queue and one output cache for the whole plugin process.
 *
 * The Paseo API reaches the plugin only with each handler call, while the root resolver is built once.
 * The resolver therefore asks Paseo through the API of the latest call; every call of this process
 * talks to the same daemon.
 */
export default function contribute(server: PluginServerContext): () => void {
  let paseo: PluginHandlerContext['paseo'] | null = null;

  const handlers = createArtifactHandlers({
    refreshAgent: async (agentId) => {
      if (paseo === null) {
        return null;
      }
      return await paseo.agents.ref(agentId).refresh();
    },
  });

  server.handle(artifactImage, (input, context) => {
    paseo = context.paseo;
    return handlers.image(input);
  });
  server.handle(artifactClassify, (input, context) => {
    paseo = context.paseo;
    return handlers.classify(input);
  });
  return () => {};
}
