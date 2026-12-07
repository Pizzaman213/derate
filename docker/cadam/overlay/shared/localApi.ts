import { z } from 'zod';
import type { Message } from './types.ts';
import { asParametricParts } from './parametricParts.ts';

export const MAX_UPLOAD_BYTES = 100 * 1024 * 1024;
export const uuidSchema = z.string().uuid();
export const turnStepSchema = z.number().int().positive();
export const localUserSchema = z.object({
  id: z.string().min(1),
  name: z.string().min(1),
  gate_managed: z.boolean(),
});
export const localSessionSchema = z.object({ user: localUserSchema });
export const settingsSchema = z.object({
  model: z.string().min(1).max(1024).optional(),
  suggestions: z.array(z.string().max(4096)).max(20).optional(),
}).strict().nullable();
const metadataSchema = z.object({
  model: z.string().optional(),
  originalCode: z.string().optional(),
  turnId: z.string().uuid().optional(),
}).catchall(z.unknown());
const partSchema = z.object({ type: z.string().min(1) }).catchall(z.unknown()).superRefine((part, context) => {
  if (part.type === 'text' && typeof part.text !== 'string') context.addIssue({ code: 'custom', message: 'Text parts require text' });
  if (part.type === 'file' && (typeof part.url !== 'string' || typeof part.mediaType !== 'string')) {
    context.addIssue({ code: 'custom', message: 'File parts require a URL and media type' });
  }
  if (part.type === 'data-mesh-context' && (!part.data || typeof part.data !== 'object' || !('meshId' in part.data) || typeof part.data.meshId !== 'string')) {
    context.addIssue({ code: 'custom', message: 'Mesh context requires an upload ID' });
  }
});
const partsSchema = z.array(partSchema).max(10000);
export const createConversationSchema = z.object({
  id: uuidSchema,
  title: z.string().max(4096),
  settings: settingsSchema.optional(),
}).strict();
export const patchConversationSchema = z.object({
  title: z.string().max(4096).optional(),
  settings: settingsSchema.optional(),
  current_message_leaf_id: uuidSchema.nullable().optional(),
}).strict();
export const insertMessageSchema = z.object({
  id: uuidSchema,
  role: z.enum(['user', 'assistant']),
  parent_message_id: uuidSchema.nullable(),
  parts: partsSchema,
  metadata: metadataSchema.optional(),
  rating: z.number().int().min(-1).max(1).optional(),
}).strict();
export const patchMessageSchema = z.object({
  parts: partsSchema.optional(),
  metadata: metadataSchema.optional(),
  rating: z.number().int().min(-1).max(1).optional(),
  turnId: uuidSchema.optional(),
  turnStep: turnStepSchema.optional(),
}).strict().refine((value) => (value.turnId === undefined) === (value.turnStep === undefined), {
  message: 'Turn ID and step must be supplied together',
});
export const conversationSchema = z.object({
  id: uuidSchema, user_id: uuidSchema, title: z.string(), type: z.literal('parametric'),
  created_at: z.string(), updated_at: z.string(),
  current_message_leaf_id: uuidSchema.nullable(), settings: settingsSchema,
});
export const messageSchema = insertMessageSchema.extend({
  conversation_id: uuidSchema, created_at: z.string(),
  metadata: metadataSchema, rating: z.number().int().min(-1).max(1),
}).transform((row): Message => ({ ...row, parts: asParametricParts(row.parts) }));
export const historyConversationSchema = conversationSchema.extend({
  message_count: z.number().int().nonnegative(),
  first_message: z.object({ text: z.string(), images: z.array(z.string()), mesh: z.string().optional() }),
});
export const uploadKindSchema = z.enum(['reference', 'mesh', 'thumbnail', 'inspection']);
export const uploadMetadataSchema = z.object({
  id: uuidSchema, conversation_id: uuidSchema, kind: uploadKindSchema,
  mime_type: z.string(), original_name: z.string(), size: z.number().int().nonnegative(), created_at: z.string(),
});
export const turnStateSchema = z.enum(['running', 'awaiting_tool', 'completed', 'cancelled', 'failed']);
export const startTurnSchema = z.object({
  id: uuidSchema, model: z.string().min(1).max(1024), parent_message_id: uuidSchema.nullable(),
}).strict();
export type LocalUser = z.infer<typeof localUserSchema>;
export type CreateConversation = z.infer<typeof createConversationSchema>;
export type PatchConversation = z.infer<typeof patchConversationSchema>;
export type InsertMessage = z.infer<typeof insertMessageSchema>;
export type PatchMessage = z.infer<typeof patchMessageSchema>;
export type HistoryConversation = z.infer<typeof historyConversationSchema>;
export type UploadKind = z.infer<typeof uploadKindSchema>;
export type UploadMetadata = z.infer<typeof uploadMetadataSchema>;
export type TurnState = z.infer<typeof turnStateSchema>;
export type StartTurn = z.infer<typeof startTurnSchema>;
export type Turn = StartTurn & { conversation_id: string; state: TurnState; steps: number };
