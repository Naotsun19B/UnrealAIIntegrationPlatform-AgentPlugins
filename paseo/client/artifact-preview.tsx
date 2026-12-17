// The enlarged view of one image: a modal that fetches the preview variant when it opens.
//
// This file also owns the pure rules shared with the thumbnail (what an image query's state means for
// the screen, and how a picture is fitted), so that they can be tested without rendering.

import type { PluginTheme } from '@getpaseo/plugin';
import { Modal, ScrollView } from '@getpaseo/plugin/client/ui';
import type { ReactElement } from 'react';
import { Image, Pressable, Text, View } from 'react-native';

import { type MessageKey, messageFor } from '../shared/status-messages';
import {
  type ArtifactImageOutput,
  BusyError,
  type HostLike,
  isTransientStatus,
  useArtifactImage,
} from './image-query';

/** What an image query currently means for the screen. */
export type ImageView =
  | { kind: 'loading' }
  | { kind: 'image'; dataUri: string; width: number; height: number }
  | { kind: 'failure'; key: MessageKey; canRetry: boolean };

/** The part of a query result the view depends on. */
export interface ImageQueryState {
  data: ArtifactImageOutput | undefined;
  isError: boolean;
  isFetching: boolean;

  /** The error the query holds, if any; a `BusyError` means every automatic resend answered busy. */
  error?: unknown;
}

/**
 * Decides what to draw for an image query. A picture wins over everything. While a request is in
 * flight (the first one, an automatic resend after `busy`, or a manual retry) the view is loading.
 * An error thrown by the query is an RPC failure or a `busy` that outlasted the automatic resends;
 * both can be tried again by hand. A failure status that came back as a normal value is retryable
 * only when it is transient.
 */
export function resolveImageView(state: ImageQueryState): ImageView {
  const { data } = state;
  if (data !== undefined && data.status === 'ok') {
    return {
      kind: 'image',
      dataUri: `data:${data.mimeType};base64,${data.dataBase64}`,
      width: data.width,
      height: data.height,
    };
  }
  if (state.isFetching || (data === undefined && !state.isError)) {
    return { kind: 'loading' };
  }
  if (data !== undefined) {
    return { kind: 'failure', key: data.status, canRetry: isTransientStatus(data.status) };
  }
  if (state.error instanceof BusyError) {
    return { kind: 'failure', key: 'busy', canRetry: true };
  }
  return { kind: 'failure', key: 'rpc-failed', canRetry: true };
}

/** Aspect ratio (width over height) that keeps the picture's shape; a square when a side is unusable. */
export function aspectRatioOf(width: number, height: number): number {
  return ((width > 0 && height > 0) ? (width / height) : 1);
}

/** Title of the enlarged view: the stored file name, or the artifact id when there is none. */
export function previewTitle(fileName: string | undefined, artifactId: string): string {
  return ((fileName !== undefined && fileName !== '') ? fileName : artifactId);
}

/** Props of {@link ArtifactPreview}. */
export interface ArtifactPreviewProps {
  host: HostLike;
  agentId: string;
  sessionId: string;
  artifactId: string;
  fileName?: string;
  theme: PluginTheme;

  /** Whether the modal is shown. The preview is fetched only while it is. */
  isOpen: boolean;
  onClose(): void;
}

/** The enlarged view. Nothing is fetched while it is closed. */
export function ArtifactPreview(props: ArtifactPreviewProps): ReactElement | null {
  if (!props.isOpen) {
    return null;
  }
  return <OpenPreview {...props} />;
}

function OpenPreview(
  { host, agentId, sessionId, artifactId, fileName, theme, onClose }: ArtifactPreviewProps,
): ReactElement {
  const query = useArtifactImage(host, agentId, sessionId, artifactId, 'preview');
  const view = resolveImageView({ data: query.data, isError: query.isError, isFetching: query.isFetching, error: query.error });
  const { colors } = theme;

  return (
    <Modal
      title={previewTitle(fileName, artifactId)}
      open
      onOpenChange={(isOpen) => {
        if (!isOpen) {
          onClose();
        }
      }}
    >
      <Modal.Content scrollable={false}>
        <ScrollView style={{ flex: 1 }}>
          {(view.kind === 'loading' ? <Text style={{ color: colors.foregroundMuted }}>Loading…</Text> : null)}
          {(view.kind === 'failure' ?
            (
              <View style={{ gap: 4 }}>
                <Text style={{ color: colors.foregroundMuted }}>{messageFor(view.key)}</Text>
                {(view.canRetry ?
                  (
                    <Pressable accessibilityRole="button" onPress={() => { void query.refetch(); }}>
                      <Text style={{ color: colors.accent }}>[Retry]</Text>
                    </Pressable>
                  ) :
                  null
                )}
              </View>
            ) :
            null
          )}
          {(view.kind === 'image' ?
            (
              <Image
                source={{ uri: view.dataUri }}
                style={{ width: '100%', aspectRatio: aspectRatioOf(view.width, view.height) }}
                resizeMode="contain"
              />
            ) :
            null
          )}
        </ScrollView>
      </Modal.Content>
    </Modal>
  );
}
