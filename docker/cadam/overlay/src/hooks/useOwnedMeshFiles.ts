import { useEffect, useMemo, useState } from 'react';
import { useMeshFiles } from '@/contexts/MeshFilesContext';
import { loadOwnedMeshFiles } from '@/services/localAttachments';
import type { AppUIMessage } from '@shared/chatAi';

/** Do not mount a viewer against another project's same-named STL or missing imports. */
export function useOwnedMeshFiles(conversationId: string, messages: readonly Pick<AppUIMessage, 'parts'>[]) {
  const { clearMeshFiles, setMeshFile } = useMeshFiles();
  const imports = useMemo(() => messages.flatMap((message) =>
    message.parts.filter((part) => part.type === 'data-mesh-context')), [messages]);
  const key = JSON.stringify([conversationId, imports]);
  const [state, setState] = useState<{ key: string; error: Error | null }>({ key: '', error: null });
  useEffect(() => {
    const [projectId, ownedImports] = JSON.parse(key) as [string, AppUIMessage['parts']];
    const abort = new AbortController();
    clearMeshFiles();
    void loadOwnedMeshFiles(projectId, [{ parts: ownedImports }], abort.signal).then((files) => {
      if (abort.signal.aborted) return;
      for (const file of files) setMeshFile(file.filename, file.blob);
      setState({ key, error: null });
    }).catch((error: unknown) => {
      if (!abort.signal.aborted) setState({ key, error: error instanceof Error ? error : new Error('STL upload could not be loaded') });
    });
    return () => abort.abort();
  }, [key, clearMeshFiles, setMeshFile]);
  return { ready: state.key === key && !state.error, error: state.key === key ? state.error : null };
}
