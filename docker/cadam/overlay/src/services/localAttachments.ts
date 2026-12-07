import type { MessageItem } from '@/types/misc';
import { apiBinary, apiJson } from './api';
import type { AppUIMessage } from '@shared/chatAi';
import { uploadMetadataSchema, uuidSchema } from '@shared/localApi';

export async function uploadQueuedAttachments(
  conversationId: string,
  images: MessageItem[],
  mesh: MessageItem | null,
) {
  for (const item of [...images, ...(mesh ? [mesh] : [])]) {
    if (!item.file) continue;
    const kind = item === mesh ? 'mesh' : 'reference';
    await apiJson(`conversations/${conversationId}/uploads/${kind}/${item.id}`, {
      method: 'PUT', body: item.file,
      headers: {
        'Content-Type': kind === 'mesh' ? 'model/stl' : item.file.type,
        'X-CADAM-Filename': encodeURIComponent(item.file.name),
      },
    });
  }
}

/** Load only the supplied ancestry; the latest owned file with a given name wins. */
export async function loadOwnedMeshFiles(
  conversationId: string,
  messages: readonly Pick<AppUIMessage, 'parts'>[],
  signal: AbortSignal,
): Promise<{ filename: string; blob: Blob }[]> {
  const ids = new Set<string>();
  for (const message of messages) for (const part of message.parts) {
    if (part.type !== 'data-mesh-context') continue;
    if (part.data.fileType !== 'stl') throw new Error('Only owned STL uploads can be imported into OpenSCAD.');
    ids.add(uuidSchema.parse(part.data.meshId));
  }
  const latestByName = new Map<string, string>();
  for (const id of ids) {
    signal.throwIfAborted();
    const path = `conversations/${conversationId}/uploads/mesh/${id}`;
    const metadata = await apiJson(`${path}?metadata=1`, { signal }, uploadMetadataSchema);
    latestByName.set(metadata.original_name, path);
  }
  return Promise.all([...latestByName].map(async ([filename, path]) => {
    const blob = await apiBinary(path, { signal });
    signal.throwIfAborted();
    return { filename, blob };
  }));
}
