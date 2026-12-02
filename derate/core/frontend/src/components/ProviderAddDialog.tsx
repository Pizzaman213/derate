import type { Provider, ProviderKindSpec } from '../api/types'
import { useProviderSecretRefs } from '../state/resources'
import { Dialog } from './Dialog'
import { ProviderAddForm } from './ProviderAddForm'

/** Adding a provider without leaving the Models tab. The shell is `Dialog`
 *  (portal, scrim, focus kept inside, Escape and Close both dismiss -- nothing
 *  is lost by closing it); the body is the same `ProviderAddForm` Settings
 *  renders. */
export function ProviderAddDialog({
  providers,
  kinds,
  onClose,
}: {
  providers: Provider[]
  kinds: ProviderKindSpec[]
  onClose(): void
}) {
  // Mounted only while the dialog is open, so it costs nothing otherwise.
  const secretRefs = useProviderSecretRefs()
  return (
    <Dialog title="Add a provider" onClose={onClose}>
      <p className="unit">
        A provider serves models over its own API. Once added, its models show in the Providers view.
      </p>
      <ProviderAddForm
        providers={providers}
        kinds={kinds}
        knownRefs={secretRefs.data ?? []}
        onAdded={onClose}
      />
    </Dialog>
  )
}
