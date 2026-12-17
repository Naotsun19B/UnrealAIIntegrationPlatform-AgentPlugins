// One thumbnail: fetches the small variant, draws it (or why there is none), and opens the enlarged
// view when pressed.
//
// The pure rules (box size, retry registry) are exported on their own for tests. The state-to-view
// rule lives in artifact-preview.tsx and is shared with the enlarged view.

import type { PluginTheme } from '@getpaseo/plugin';
import { type ReactElement, useEffect, useState } from 'react';
import { Image, Pressable, Text, View } from 'react-native';

import { messageFor } from '../shared/status-messages';
import { ArtifactPreview, resolveImageView } from './artifact-preview';
import { type HostLike, useArtifactImage } from './image-query';

/** Thumbnail width on a narrow (phone) layout. */
export const THUMBNAIL_WIDTH_COMPACT = 160;

/** Thumbnail width on a wide layout. */
export const THUMBNAIL_WIDTH_WIDE = 240;

/** A thumbnail is never taller than this many times its width; taller pictures are contained. */
export const MAX_HEIGHT_TO_WIDTH = 2;

/** The loading placeholder is this many times as tall as it is wide. */
const PLACEHOLDER_HEIGHT_TO_WIDTH = 0.5625;

/** Size of the frame a thumbnail is drawn in. */
export interface ThumbnailBox {
  width: number;
  height: number;

  /** True when the picture is taller than the frame allows and is fitted inside it. */
  isHeightClamped: boolean;
}

/**
 * The frame for a picture of the given size: fixed width, the picture's shape kept, and the height
 * limited to twice the width so a very tall image does not stretch the row.
 */
export function thumbnailBox(isCompact: boolean, pictureWidth: number, pictureHeight: number): ThumbnailBox {
  const width = (isCompact ? THUMBNAIL_WIDTH_COMPACT : THUMBNAIL_WIDTH_WIDE);
  const maxHeight = width * MAX_HEIGHT_TO_WIDTH;
  if (!(pictureWidth > 0 && pictureHeight > 0)) {
    return { width, height: width, isHeightClamped: false };
  }
  const naturalHeight = Math.round((width * pictureHeight) / pictureWidth);
  const isHeightClamped = (naturalHeight > maxHeight);
  return { width, height: (isHeightClamped ? maxHeight : Math.max(naturalHeight, 1)), isHeightClamped };
}

/** The frame of the loading placeholder, which does not know the picture's shape yet. */
export function placeholderBox(isCompact: boolean): { width: number; height: number } {
  const width = (isCompact ? THUMBNAIL_WIDTH_COMPACT : THUMBNAIL_WIDTH_WIDE);
  return { width, height: Math.round(width * PLACEHOLDER_HEIGHT_TO_WIDTH) };
}

/**
 * Lets a row retry every thumbnail that is showing a transient failure with one press. A thumbnail
 * registers its refetch while it shows such a failure and removes it when the failure goes away.
 */
export interface RetryRegistry {
  /** Adds a retry action. The returned function removes it. */
  register(retry: () => void): () => void;

  /** Runs every registered action. */
  retryAll(): void;

  /** How many actions are registered right now. */
  readonly size: number;
}

export function createRetryRegistry(): RetryRegistry {
  const actions = new Set<() => void>();
  return {
    register: (retry) => {
      // A wrapper per registration, so registering the same function twice stays two entries.
      const entry = () => retry();
      actions.add(entry);
      return () => {
        actions.delete(entry);
      };
    },
    retryAll: () => {
      for (const action of [...actions]) {
        action();
      }
    },
    get size() {
      return actions.size;
    },
  };
}

/** Props of {@link ArtifactThumbnail}. */
export interface ArtifactThumbnailProps {
  host: HostLike;
  agentId: string;
  sessionId: string;
  artifactId: string;
  fileName?: string;
  theme: PluginTheme;

  /** `layout.compact` of the host: a phone-sized layout. */
  isCompact: boolean;

  /** Where this thumbnail lists its retry while it shows a transient failure. */
  retryRegistry?: RetryRegistry;

  /** Called instead of this thumbnail's own refetch when its `[Retry]` is pressed (the row retries everything). */
  onRetry?: () => void;
}

export function ArtifactThumbnail(props: ArtifactThumbnailProps): ReactElement {
  const { host, agentId, sessionId, artifactId, fileName, theme, isCompact, retryRegistry, onRetry } = props;
  const [isPreviewOpen, setIsPreviewOpen] = useState(false);
  const query = useArtifactImage(host, agentId, sessionId, artifactId, 'thumbnail');
  const view = resolveImageView({ data: query.data, isError: query.isError, isFetching: query.isFetching, error: query.error });
  const { colors } = theme;
  const { refetch } = query;
  const isRetryable = (view.kind === 'failure' && view.canRetry);

  useEffect(() => {
    if (retryRegistry === undefined || !isRetryable) {
      return undefined;
    }
    return retryRegistry.register(() => {
      void refetch();
    });
  }, [retryRegistry, isRetryable, refetch]);

  if (view.kind === 'loading') {
    const box = placeholderBox(isCompact);
    return (
      <View style={{ width: box.width, height: box.height, justifyContent: 'center' }}>
        <Text style={{ color: colors.foregroundMuted }}>Loading…</Text>
      </View>
    );
  }

  if (view.kind === 'failure') {
    return (
      <View style={{ maxWidth: (isCompact ? THUMBNAIL_WIDTH_COMPACT : THUMBNAIL_WIDTH_WIDE) * 2, gap: 2 }}>
        <Text style={{ color: colors.foregroundMuted }}>{messageFor(view.key)}</Text>
        {(view.canRetry ?
          (
            <Pressable
              accessibilityRole="button"
              onPress={() => {
                if (onRetry !== undefined) {
                  onRetry();
                } else {
                  void refetch();
                }
              }}
            >
              <Text style={{ color: colors.accent }}>[Retry]</Text>
            </Pressable>
          ) :
          null
        )}
      </View>
    );
  }

  const box = thumbnailBox(isCompact, view.width, view.height);
  return (
    <View>
      <Pressable accessibilityRole="button" onPress={() => setIsPreviewOpen(true)}>
        <Image
          source={{ uri: view.dataUri }}
          style={{ width: box.width, height: box.height, borderRadius: 4, borderWidth: 1, borderColor: colors.border }}
          resizeMode="contain"
        />
      </Pressable>
      <ArtifactPreview
        host={host}
        agentId={agentId}
        sessionId={sessionId}
        artifactId={artifactId}
        fileName={fileName}
        theme={theme}
        isOpen={isPreviewOpen}
        onClose={() => setIsPreviewOpen(false)}
      />
    </View>
  );
}
