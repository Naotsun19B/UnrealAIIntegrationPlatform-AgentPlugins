// The state contract of uaip-result-view: the values its drawings read.

/** Whether the person flipped one call's details block away from its default. */
export type DetailsToggle = boolean;

declare module 'claude-code' {
  interface PluginState {
    'uaip-result-view': {
      /**
       * Per tool call (keyed by tool_use_id): whether the details block is flipped away from
       * its default (collapsed on success, expanded on failure).
       */
      isToggled: StateFamily<DetailsToggle>;
    };
  }
}
