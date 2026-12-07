import { z } from 'zod';

export const derateCatalogSchema = z.object({
  models: z.array(z.object({
    id: z.string().min(1),
    context_length: z.number().int().positive().nullable(),
  })),
  defaultModel: z.string().min(1),
  vision: z.boolean(),
});
export type DerateCatalog = z.infer<typeof derateCatalogSchema>;
