import type { AppEntry } from '../../api/appsTypes'
import { plainClick, useRouter } from '../../state/router'
import { keyLine, modelLine, type OpenTarget } from './apps'

const NONE = '—'

/** The card's rows: the model it starts (or started) on, the app's own key
 *  (a link into /usage/keys/<id>, where its traffic is) and when it renews,
 *  the login user, where Open goes and the image.
 *
 *  There is no model picker. Install starts the app on the server's
 *  `start_model`, and the model is changed inside the app afterwards: its key
 *  reaches every model /v1 serves, and a key renewal keeps the app's choice. */
export function AppFacts({ app, target }: { app: AppEntry; target: OpenTarget }) {
  const { linkTo, navigate } = useRouter()
  const installed = app.installed
  const model = modelLine(app)
  return (
    <div>
      {model ? (
        <div className="row">
          <span>Model</span>
          <span>
            {model.lead}
            <span className="unit">{model.tail}</span>
          </span>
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
