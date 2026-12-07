import type { DerateCatalog } from '@shared/modelCatalog';
import type { ModelConfig } from '@/types/misc';

export function modelChoices(catalog: DerateCatalog | undefined, selected: string): ModelConfig[] {
  const options: ModelConfig[] = (catalog?.models ?? []).map((model) => ({
    id: model.id, name: model.id,
    description: model.context_length === null ? 'Context length unknown'
      : `${model.context_length.toLocaleString()} token context`,
  }));
  if (selected && !options.some((model) => model.id === selected)) {
    options.push({ id: selected, name: `${selected} (unavailable)`,
      description: 'Choose a currently served model to generate.', disabled: true });
  }
  return options;
}

export function modelProblem(catalog: DerateCatalog | undefined, selected: string): string | null {
  if (!catalog) return 'The served-model catalog is not available.';
  if (!catalog.models.length) return 'No chat models are served. Serve a text chat model in derate, then retry discovery.';
  if (!selected) return 'Choose a served model to generate.';
  if (!catalog.models.some((model) => model.id === selected)) {
    return `The saved model ${selected} is unavailable. Choose a currently served model to generate.`;
  }
  return null;
}
