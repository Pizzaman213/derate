import { generateText } from 'ai';
import { answerUserSchema, type AppUIMessage } from '../../shared/chatAi.ts';
import { getParametricText } from '../../shared/parametricParts.ts';
import { normalizeConversationSuggestions } from '../../shared/suggestions.ts';
import { derateModel, getDerateCatalog } from './derateModels.ts';
import { localStore, LocalStoreError } from './localStore.ts';

export function selectCatalogModel(model: unknown, models: { id: string }[]): string {
  if (!models.length) throw new LocalStoreError(409, 'No chat model is served. Serve a tool-capable chat model in derate before generating.');
  if (typeof model !== 'string' || !models.some((entry) => entry.id === model)) {
    throw new LocalStoreError(409, 'The selected model is unavailable. Select a currently served chat model before generating.');
  }
  return model;
}
export async function auxiliaryModel(body: Record<string, unknown>, signal?: AbortSignal): Promise<string> {
  const selected = typeof body.conversationId === 'string'
    ? localStore().getConversation(body.conversationId).settings?.model : body.model;
  let catalog;
  try { catalog = await getDerateCatalog(signal); }
  catch (error) { throw new LocalStoreError(503, error instanceof Error ? error.message : 'Model discovery failed. Retry the request.'); }
  return selectCatalogModel(selected, catalog.models);
}
export function normalizedTitle(text: string): string {
  return text.trim().split('\n').find((line) => line.trim())?.trim().replace(/^#+\s*|^["'`]+|["'`]+$/g, '').slice(0, 80) || '';
}
export function fallbackTitle(text: string): string {
  return normalizedTitle(text.trim().split(/\s+/).slice(0, 5).join(' ')) || 'New Creation';
}
export async function generateConversationTitle(model: string, firstMessage: AppUIMessage, abortSignal?: AbortSignal): Promise<string> {
  const text = getParametricText(firstMessage.parts) || 'New conversation';
  try {
    const result = await generateText({ model: derateModel(model), abortSignal,
      system: 'Generate a concise descriptive CAD project title under 80 characters. Return only the title, no explanation.',
      prompt: text.slice(0, 4000) });
    return normalizedTitle(result.text) || fallbackTitle(text);
  } catch { return fallbackTitle(text); }
}
export async function generateConversationSuggestions(model: string, branch: AppUIMessage[], abortSignal?: AbortSignal): Promise<string[]> {
  const first = branch.find((message) => message.role === 'user');
  let last: AppUIMessage | undefined;
  for (let index = branch.length - 1; index >= 0; index--) {
    if (branch[index].role === 'assistant') { last = branch[index]; break; }
  }
  let lastText = getParametricText(last?.parts);
  if (last) for (let index = last.parts.length - 1; index >= 0; index--) {
    const part = last.parts[index];
    if (part.type !== 'tool-answer_user') continue;
    const answer = answerUserSchema.safeParse(part.input);
    if (answer.success) { lastText = answer.data.message; break; }
  }
  try {
    const result = await generateText({ model: derateModel(model), abortSignal,
      system: 'Suggest exactly two short next CAD instructions (three words or fewer each). Return one instruction per line, no numbering, quotes or explanation.',
      prompt: `User request: ${getParametricText(first?.parts).slice(0, 400)}\nLatest reply: ${lastText.slice(0, 400)}` });
    return normalizeConversationSuggestions(result.text.split('\n').map((line) => line.replace(/^\s*(?:[-*•]|\d+[.)])\s*/, '').trim()).filter(Boolean).slice(0, 2));
  } catch { return []; }
}
export async function generatePrompt(model: string, existingText: string, abortSignal?: AbortSignal): Promise<string> {
  const result = await generateText({ model: derateModel(model), abortSignal,
    system: 'Write a concise prompt for a practical dimensional household object or functional CAD part. Include useful dimensions. Return only the prompt, no quotes or explanation.',
    prompt: existingText ? `Improve this prompt while preserving its intent:\n${existingText}` : 'Suggest a practical parametric CAD project.' });
  const prompt = result.text.trim().replace(/^["'`]+|["'`]+$/g, '').slice(0, 2000);
  if (!prompt) throw new LocalStoreError(502, 'The model returned no prompt. Retry the request.');
  return prompt;
}
