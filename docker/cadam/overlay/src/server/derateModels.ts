import { createOpenAICompatible } from '@ai-sdk/openai-compatible';
import { z } from 'zod';
import { requiredEnv } from './env.ts';
import type { DerateCatalog } from '../../shared/modelCatalog.ts';

const catalogSchema = z.object({ data: z.array(z.object({
  id: z.string().min(1),
  modality: z.string().optional(),
  context_length: z.number().int().positive().nullable().optional(),
})) });

export function visionEnabled(): boolean {
  return requiredEnv('CADAM_VISION') === 'true';
}

export async function getDerateCatalog(signal?: AbortSignal): Promise<DerateCatalog> {
  let response: Response;
  try {
    response = await fetch(`${requiredEnv('CADAM_BASE_URL').replace(/\/$/, '')}/models`, {
      headers: { Authorization: `Bearer ${requiredEnv('CADAM_API_KEY')}` },
      signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(15_000)]) : AbortSignal.timeout(15_000),
    });
  } catch {
    throw new Error('Cannot reach derate model discovery. Restore the connection and retry.');
  }
  if (!response.ok) {
    throw new Error(`derate model discovery failed (HTTP ${response.status}). Check the app key and retry.`);
  }
  const result = catalogSchema.safeParse(await response.json().catch(() => null));
  if (!result.success) throw new Error('derate returned an invalid model catalog. Retry after checking the gateway.');
  return {
    models: result.data.data.filter((model) => model.modality === 'text')
      .map(({ id, context_length }) => ({ id, context_length: context_length ?? null })),
    defaultModel: requiredEnv('CADAM_DEFAULT_MODEL'),
    vision: visionEnabled(),
  };
}

export function derateModel(modelId: string) {
  return createOpenAICompatible({
    name: 'derate',
    baseURL: requiredEnv('CADAM_BASE_URL').replace(/\/$/, ''),
    apiKey: requiredEnv('CADAM_API_KEY'),
    supportsStructuredOutputs: false,
  }).chatModel(modelId);
}
