import { useEffect, useRef, useState } from 'react'
import type { AppDefaults, AppDraft, AppEntry, AppValidation, MediaLimits } from '../../api/appsTypes'
import { Dialog } from '../../components/Dialog'
import { IssueList } from '../../components/IssueList'
import { useBackend } from '../../state/backend'
import { AppForm } from './AppForm'
import { mediaFrom, type MediaState } from './AppMedia'
import { ImportPane, PastePane } from './AppSourcePanes'
import { ValidationResult } from './ValidationResult'
import { errorLines } from './apps'
import { blankForm, fromDraft, importUrlProblem, slug, toDraft, type FormState } from './definition'
import { runMediaPlan, type SyncState } from './mediaSync'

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
  limits,
  categories,
  app,
  onClose,
  onSaved,
}: {
  editId: string | null
  defaults: AppDefaults
  /** The server's `media_limits`. */
  limits: MediaLimits
  categories: string[]
  /** The app being edited, for its current icon and screenshots. */
  app: AppEntry | null
  onClose(): void
  onSaved(): void
}) {
  const { backend } = useBackend()
  const [mode, setMode] = useState<Mode>('form')
  const [form, setForm] = useState<FormState>(() => blankForm(defaults, categories))
  // From the entry as the dialog opened: every file the server lists. A poll
  // landing later does not reset what the user has arranged.
  const [media, setMedia] = useState<MediaState>(() => mediaFrom(app))
  // The screenshot names the server lists, as last known: what an order PUT
  // has to name exactly once. Starts from the entry; each sync updates it.
  const server = useRef<string[]>((app?.screenshots ?? []).map((s) => s.file))
  // The definition saved but an upload did not: Save again retries only the
  // uploads that are left, never a second definition write the operator did
  // not ask for.
  const [saved, setSaved] = useState<string | null>(null)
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

  const blocked = [media.icon, ...media.items].some((p) => p?.problem)

  // Media changes after the definition exists, through the media routes; the
  // images never ride the definition. The order and the retry rules are
  // mediaSync.ts's `runMediaPlan`, pinned by mediaSync.check.mjs; this only
  // hands it the backend and folds its answer back into the dialog's state.
  const upload = async (id: string): Promise<string[]> => {
    const state: SyncState<File> = {
      icon: media.icon?.file ?? null,
      dropIcon: media.dropIcon,
      removed: media.removed,
      items: media.items.map((m) => ({ key: m.key, name: m.name, file: m.file, caption: m.caption.trim(), saved: m.saved })),
      server: server.current,
    }
    const out = await runMediaPlan(state, {
      putIcon: (f) => backend.uploadAppIcon(id, f),
      deleteIcon: () => backend.deleteAppMedia(id, 'icon'),
      deleteShot: (name) => backend.deleteAppMedia(id, { screenshot: name }),
      caption: (name, caption) => backend.captionAppScreenshot(id, name, caption),
      // The server names the file; it is the new last entry of the answer.
      addShot: async (f, caption) => {
        // The server names the file it wrote; never inferred from list order,
        // which a file that appeared on disk meanwhile would shift.
        const r = await backend.addAppScreenshot(id, f, caption)
        return r.file
      },
      putOrder: (order) => backend.orderAppScreenshots(id, order),
      // 404 `no_media`: that file is already gone, which is what a delete wanted.
      isGone: (e) => (e as { status?: number; body?: string } | null)?.status === 404,
      describe: errorLines,
      nameOf: (f) => f.name,
    })
    server.current = out.state.server
    // The icon's preview is replaced by the server's; a sent screenshot keeps
    // showing its own bytes until the dialog closes, so its URL stays live.
    if (media.icon && out.uploaded.includes(media.icon.file)) URL.revokeObjectURL(media.icon.preview)
    setMedia({
      icon: out.state.icon ? media.icon : null,
      dropIcon: out.state.dropIcon,
      removed: out.state.removed,
      // Sent rows become kept rows, by the name the server gave them.
      items: media.items.map((m) => {
        const now = out.state.items.find((i) => i.key === m.key)
        return now && now.name && m.file ? { ...m, name: now.name, file: null, saved: now.saved } : now ? { ...m, saved: now.saved } : m
      }),
    })
    return out.failed
  }

  const save = () =>
    run('save', async () => {
      const id = mode === 'form' ? form.id.trim() : (result?.draft?.id ?? editId ?? form.id.trim())
      if (!id) throw new Error('Validate first, or give the app an id.')
      if (saved !== id) {
        await backend.saveAppDefinition(id, body())
        setSaved(id)
      }
      const failed = await upload(id)
      if (failed.length) {
        setErrors(['The definition was saved. These files were not; fix them and press Save again.', ...failed])
        return
      }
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
        <AppForm
          form={form}
          set={set}
          editing={editId !== null}
          onIdTyped={() => setIdTouched(true)}
          categories={categories}
          limits={limits}
          app={app}
          media={media}
          onMedia={setMedia}
        />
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
            <button type="button" disabled={busy !== null || !loaded || blocked} aria-busy={busy === 'save'} onClick={() => void save()}>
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
