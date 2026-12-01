import { useEffect, useRef, useState } from 'react'
import type { AppDefaults, AppDraft, AppValidation } from '../../api/appsTypes'
import { Dialog } from '../../components/Dialog'
import { IssueList } from '../../components/IssueList'
import { useBackend } from '../../state/backend'
import { AppForm } from './AppForm'
import { ImportPane, PastePane } from './AppSourcePanes'
import { ValidationResult } from './ValidationResult'
import { errorLines } from './apps'
import { blankForm, fromDraft, importUrlProblem, slug, toDraft, type FormState } from './definition'

type Mode = 'form' | 'yaml' | 'import'

const MODES: [Mode, string][] = [
  ['form', 'Form'],
  ['yaml', 'Paste YAML'],
  ['import', 'Import from link'],
]

/** Add an app of your own, or edit one. Three ways in -- the form, a pasted
 *  app.yaml, a link to one -- and one way out: Validate asks the server, which
 *  checks the same rules the catalog loader does (and that the image exists
 *  and runs here), and Save writes `<data dir>/apps/<id>/app.yaml`. Nothing is
 *  saved before Save. */
export function AppDefinitionDialog({
  editId,
  defaults,
  onClose,
  onSaved,
}: {
  editId: string | null
  defaults: AppDefaults
  onClose(): void
  onSaved(): void
}) {
  const { backend } = useBackend()
  const [mode, setMode] = useState<Mode>('form')
  const [form, setForm] = useState<FormState>(() => blankForm(defaults))
  const [idTouched, setIdTouched] = useState(editId !== null)
  const [yaml, setYaml] = useState('')
  const [url, setUrl] = useState('')
  const [result, setResult] = useState<AppValidation | null>(null)
  const [errors, setErrors] = useState<string[]>([])
  const [busy, setBusy] = useState<string | null>(null)
  const [loaded, setLoaded] = useState(editId === null)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const deleteRef = useRef<HTMLButtonElement>(null)
  const confirmRef = useRef<HTMLButtonElement>(null)
  const returnFocus = useRef(false)

  useEffect(() => {
    if (editId === null) return
    let live = true
    backend
      .appDefinition(editId)
      .then((d) => {
        if (!live) return
        setForm(fromDraft(d.draft))
        setYaml(d.yaml)
        setLoaded(true)
      })
      .catch((e) => live && setErrors(errorLines(e)))
    return () => {
      live = false
    }
  }, [backend, editId])

  // Same focus contract as the card's Remove: into the confirmation, and back.
  useEffect(() => {
    if (confirmDelete) confirmRef.current?.focus()
    else if (returnFocus.current) {
      returnFocus.current = false
      deleteRef.current?.focus()
    }
  }, [confirmDelete])

  const set = <K extends keyof FormState>(key: K, value: FormState[K]) => {
    setResult(null)
    setForm((f) => {
      const next = { ...f, [key]: value }
      if (key === 'title' && !idTouched) next.id = slug(String(value))
      return next
    })
  }

  // What the current mode would send.
  const body = (): { yaml?: string; draft?: AppDraft } => (mode === 'form' ? { draft: toDraft(form) } : { yaml })

  const run = async (label: string, fn: () => Promise<void>) => {
    setBusy(label)
    setErrors([])
    try {
      await fn()
    } catch (e) {
      setErrors(errorLines(e))
    } finally {
      setBusy(null)
    }
  }

  // A validation that came back with a draft fills the other two views, so
  // switching between them never loses what the server understood.
  const absorb = (v: AppValidation) => {
    setResult(v)
    if (v.draft) {
      setForm(fromDraft(v.draft))
      setIdTouched(true)
    }
    if (v.yaml) setYaml(v.yaml)
  }

  const validate = () => run('validate', async () => absorb(await backend.validateApp({ ...body(), check_image: true })))

  const importIt = () => {
    const problem = importUrlProblem(url)
    if (problem) {
      setErrors([problem])
      return
    }
    void run('import', async () => {
      absorb(await backend.importApp(url.trim()))
      setMode('yaml')
    })
  }

  const save = () =>
    run('save', async () => {
      const id = mode === 'form' ? form.id.trim() : (result?.draft?.id ?? editId ?? form.id.trim())
      if (!id) throw new Error('Validate first, or give the app an id.')
      await backend.saveAppDefinition(id, body())
      onSaved()
    })

  const remove = () =>
    run('delete', async () => {
      if (editId) await backend.deleteAppDefinition(editId)
      onSaved()
    })

  return (
    <Dialog title={editId ? `Edit ${editId}` : 'Add an app'} onClose={onClose} className="appdialog">
      <p className="unit">
        An app is a container image derate runs on this coordinator with its own key to /v1. It gets one named volume
        and the host network, nothing else -- but it is still an image of your choosing, so add only images you trust.
      </p>

      <div className="subs" role="tablist" aria-label="How to describe the app">
        {MODES.map(([m, label]) => (
          <button
            key={m}
            type="button"
            role="tab"
            aria-selected={mode === m}
            onClick={() => {
              setMode(m)
              setResult(null)
            }}
          >
            {label}
          </button>
        ))}
      </div>

      {!loaded ? (
        <div className="unit" aria-busy="true">
          Reading…
        </div>
      ) : mode === 'form' ? (
        <AppForm form={form} set={set} editing={editId !== null} onIdTyped={() => setIdTouched(true)} />
      ) : mode === 'yaml' ? (
        <PastePane
          yaml={yaml}
          onChange={(text) => {
            setYaml(text)
            setResult(null)
          }}
        />
      ) : (
        <ImportPane url={url} onChange={setUrl} />
      )}

      {result ? <ValidationResult result={result} /> : null}
      {errors.length ? (
        <div role="alert">
          <IssueList label="What went wrong" issues={errors.map((message, i) => ({ id: String(i), level: 'error', message }))} />
        </div>
      ) : null}

      {confirmDelete ? (
        <div className="appconfirm" role="group" aria-label={`Delete the ${editId} definition`}>
          <span className="unit">Deletes this definition from {editId ? `apps/${editId}/` : 'the catalog'}. An app still installed must be removed first.</span>
          <div className="appbtns">
            <button ref={confirmRef} type="button" disabled={busy !== null} onClick={() => void remove()}>
              {busy === 'delete' ? 'Deleting…' : 'Delete definition'}
            </button>
            <button
              type="button"
              className="ghost"
              onClick={() => {
                returnFocus.current = true
                setConfirmDelete(false)
              }}
            >
              Cancel
            </button>
          </div>
        </div>
      ) : null}

      <div className="appbtns appdialog-foot">
        {mode === 'import' ? (
          <button type="button" disabled={busy !== null} aria-busy={busy === 'import'} onClick={importIt}>
            {busy === 'import' ? 'Fetching…' : 'Fetch and check'}
          </button>
        ) : (
          <>
            <button type="button" className="ghost" disabled={busy !== null} aria-busy={busy === 'validate'} onClick={() => void validate()}>
              {busy === 'validate' ? 'Checking…' : 'Validate'}
            </button>
            <button type="button" disabled={busy !== null || !loaded} aria-busy={busy === 'save'} onClick={() => void save()}>
              {busy === 'save' ? 'Saving…' : 'Save'}
            </button>
          </>
        )}
        {editId && !confirmDelete ? (
          <button ref={deleteRef} type="button" className="ghost" disabled={busy !== null} onClick={() => setConfirmDelete(true)}>
            Delete definition
          </button>
        ) : null}
      </div>
    </Dialog>
  )
}
