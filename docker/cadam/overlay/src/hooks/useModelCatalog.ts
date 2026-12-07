import { useQuery } from '@tanstack/react-query';
import { apiJson } from '@/services/api';
import { derateCatalogSchema } from '@shared/modelCatalog';

export function useModelCatalog() {
  return useQuery({
    queryKey: ['derate-model-catalog'],
    queryFn: () => apiJson('models', {}, derateCatalogSchema),
    staleTime: 30_000,
    retry: false,
  });
}
