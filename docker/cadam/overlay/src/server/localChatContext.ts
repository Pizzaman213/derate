import { convertToModelMessages, type ModelMessage } from 'ai';
import { chatTools, meshContextDataSchema, parametricCompileOutputSchema, type AppUIMessage } from '../../shared/chatAi.ts';
import { asParametricParts } from '../../shared/parametricParts.ts';
import { imageFilePartUrl } from '../../shared/imageRefs.ts';
import { uuidSchema } from '../../shared/localApi.ts';
import type { Message } from '../../shared/types.ts';
import { LocalStoreError } from './localStore.ts';
import type { LocalUploads } from './localUploads.ts';
import { resolveDanglingToolParts } from './chatToolPersistence.ts';

export const parametricTools = {
  build_parametric_model: {
    ...chatTools.build_parametric_model,
    toModelOutput({ output }: { output: unknown }) {
      const compiled = parametricCompileOutputSchema.parse(output);
      return { type: 'text' as const, value: `OpenSCAD compilation succeeded. ${compiled.message.replace(/[^\n]*image[^\n]*(?:attached|attachment)[^\n]*/gi, '').trim()}` };
    },
  },
  answer_user: chatTools.answer_user,
};

export function branchUI(rows: Message[]): AppUIMessage[] {
  return rows.map((row) => ({
    id: row.id, role: row.role, metadata: row.metadata as AppUIMessage['metadata'],
    parts: resolveDanglingToolParts(asParametricParts(row.parts)),
  }));
}
type OwnedUploads = Pick<LocalUploads, 'get'>;
function ownedImage(uploads: OwnedUploads, conversationId: string, kind: 'reference' | 'inspection', id: string) {
  try {
    const file = uploads.get(conversationId, kind, id);
    if (!file.metadata.mime_type.startsWith('image/') || !file.bytes.length) throw new Error();
    return { type: 'file' as const, mediaType: file.metadata.mime_type,
      url: `data:${file.metadata.mime_type};base64,${file.bytes.toString('base64')}` };
  } catch {
    throw new LocalStoreError(400, kind === 'inspection'
      ? 'The latest compiled model inspection image is missing. Rebuild the model before using vision.'
      : 'An image reference is missing. Remove or upload the reference again before generating.');
  }
}

/** Convert only owned bytes. The inspection user message exists only in this payload, never in the tree. */
export async function modelContext(branch: AppUIMessage[], conversationId: string, uploads: OwnedUploads, vision: boolean): Promise<ModelMessage[]> {
  let latestBuild: string | undefined;
  for (const message of branch) {
    if (message.role === 'assistant' && message.parts.some((part) => part.type === 'tool-build_parametric_model' &&
        part.state === 'output-available' && parametricCompileOutputSchema.safeParse(part.output).success)) latestBuild = message.id;
  }
  const hydrated: AppUIMessage[] = [];
  for (const message of branch) {
    const parts: AppUIMessage['parts'] = [];
    for (const part of message.parts) {
      if (part.type === 'file') {
        if (!vision) throw new LocalStoreError(400, 'This branch contains image references. Enable CADAM_VISION with an image-capable model, or start a branch without images.');
        if (!part.mediaType.startsWith('image/')) throw new LocalStoreError(400, 'Only owned image reference attachments are supported.');
        const prefix = imageFilePartUrl(conversationId, '');
        const id = part.url.startsWith(prefix) ? part.url.slice(prefix.length) : '';
        if (!uuidSchema.safeParse(id).success) throw new LocalStoreError(400, 'Image references must be uploaded to this project.');
        parts.push({ ...part, ...ownedImage(uploads, conversationId, 'reference', id) });
      } else if (part.type === 'data-mesh-context') {
        const parsed = meshContextDataSchema.safeParse(part.data);
        if (!parsed.success || parsed.data.fileType !== 'stl') throw new LocalStoreError(400, 'Only uploaded STL context is supported.');
        let file;
        try { file = uploads.get(conversationId, 'mesh', parsed.data.meshId); }
        catch { throw new LocalStoreError(400, 'An attached STL is missing. Upload it again before generating.'); }
        parts.push({ ...part, data: { ...parsed.data, filename: file.metadata.original_name } });
      } else if (part.type === 'dynamic-tool' || (part.type.startsWith('tool-') &&
          part.type !== 'tool-build_parametric_model' && part.type !== 'tool-answer_user')) {
        if ('state' in part && part.state === 'output-error') {
          parts.push({ type: 'text', text: 'A previous model attempt called an unsupported tool and failed. Use only build_parametric_model and answer_user.' });
        } else throw new LocalStoreError(400, 'This branch contains an unsupported tool. Retry from its parent user request.');
      } else parts.push(part);
    }
    hydrated.push({ ...message, parts });
    if (vision && message.id === latestBuild) {
      const inspectionId = message.metadata?.inspectionObjectId ?? message.id;
      if (!uuidSchema.safeParse(inspectionId).success) throw new LocalStoreError(400, 'The saved model inspection reference is invalid. Rebuild the model before using vision.');
      hydrated.push({ id: `inspection-${message.id}`, role: 'user', parts: [
        { type: 'text', text: 'Multi-view inspection render from the compiled tool result above. Inspect it against the requested geometry.' },
        ownedImage(uploads, conversationId, 'inspection', inspectionId),
      ] });
    }
  }
  return convertToModelMessages<AppUIMessage>(hydrated, {
    tools: parametricTools,
    convertDataPart(part) {
      if (part.type !== 'data-mesh-context') return undefined;
      const { filename, boundingBox } = part.data;
      const dimensions = boundingBox ? ` Dimensions in mm: ${JSON.stringify(boundingBox)}.` : '';
      return { type: 'text', text: `User attached STL ${JSON.stringify(filename)}.${dimensions} Use import(${JSON.stringify(filename)}) to include the original model, and expose rotation_x, rotation_y and rotation_z parameters.` };
    },
  });
}
