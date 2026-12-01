import type { AppEntry } from '../../api/appsTypes'
import { Select, type SelectOption } from '../../components/Select'
import { plainClick, useRouter } from '../../state/router'
import { keyLine, type CardView, type OpenTarget } from './apps'

const NONE = '—'

/** The card's rows: the model picker, the app's key (a link into
 *  /usage/keys/<id>, where its traffic is), the login user, where Open goes
 *  and the image. Unfit models stay in the picker, disabled, with the reason
 *  as their title -- the card states the same reason in full. */
export function AppFacts({
  app,
  view,
  picked,
  onPick,
  target,
}: {
  app: AppEntry
  view: CardView
  picked: string
  onPick(model: string): void
  target: OpenTarget
}) {
  const { linkTo, navigate } = useRouter()
  const options: SelectOption<string>[] = app.models.map((m) => ({
    value: m.name,
    label: m.context ? `${m.name} · ${Math.round(m.context / 1000)}k` : m.name,
    disabled: !m.ok,
    title: m.reason ?? m.note ?? undefined,
  }))
  const installed = app.installed
  return (
    <div>
      {app.models.length > 0 && view.state !== 'unavailable' ? (
        <div className="row">
          <span>Model</span>
          <Select
            aria-label={`Model for ${app.title}`}
            value={picked}
            options={options}
            onChange={onPick}
            disabled={view.state === 'working'}
          />
        </div>
      ) : null}
      {installed ? (
        <>
          <div className="row">
            <span>Key</span>
            <span>
              <a
                href={linkTo({ dest: 'usage', sub: 'keys', key: installed.key_id })}
                onClick={(e) => {
                  if (!plainClick(e)) return
                  e.preventDefault()
                  navigate({ dest: 'usage', sub: 'keys', key: installed.key_id })
                }}
              >
                {installed.key_name}
              </a>{' '}
              <span className="unit">· {keyLine(installed, Date.now() / 1000)}</span>
            </span>
          </div>
          {installed.login_user ? (
            <div className="row">
              <span>Login</span>
              <span className="mono">{installed.login_user}</span>
            </div>
          ) : null}
        </>
      ) : null}
      <div className="row">
        <span>Address</span>
        <span className="mono">{target.url}</span>
      </div>
      <div className="row">
        <span>Image</span>
        <span className="mono">{app.image || NONE}</span>
      </div>
    </div>
  )
}
