import { useEffect, useState } from 'react'
import { Dialog } from '../components/Dialog'
import { Icon } from '../components/Icon'
import { TapRow } from '../components/TapRow'
import { useAuth } from '../state/auth'
import { plainClick, useRouter, type Dest } from '../state/router'
import { useTyping } from '../state/useTyping'
import { BAR, DESTS } from './destinations'

/** A phone's destinations: four in a bar under the thumb, the rest and Sign out
 *  behind More. Anchors for the same reason the header's are -- each is a real
 *  URL, so a long press can copy it or open it in a tab. */
export function BottomNav({ dest }: { dest: Dest }) {
  const { linkTo, navigate } = useRouter()
  const { state: auth, logout } = useAuth()
  const [more, setMore] = useState(false)
  const typing = useTyping()
  // Back, or a link inside the app, can change the screen under the list.
  useEffect(() => setMore(false), [dest])

  const go = (id: Dest) => ({
    href: linkTo({ dest: id }),
    'aria-current': dest === id ? ('page' as const) : undefined,
    onClick: (e: React.MouseEvent) => {
      if (!plainClick(e)) return
      e.preventDefault()
      setMore(false)
      navigate({ dest: id })
    },
  })
  const behind = DESTS.filter((d) => !BAR.includes(d.id))

  return (
    <>
      <nav className="bottomnav" aria-label="Destination" data-typing={typing || undefined}>
        {BAR.map((id) => DESTS.find((d) => d.id === id)!).map((d) => (
          <a key={d.id} {...go(d.id)}>
            <Icon name={d.icon} size={20} decorative />
            {d.label}
          </a>
        ))}
        <button
          type="button"
          aria-haspopup="dialog"
          aria-expanded={more}
          data-current={behind.some((d) => d.id === dest) || undefined}
          onClick={() => setMore(true)}
        >
          <Icon name="menu" size={20} decorative />
          More
        </button>
      </nav>
      {more ? (
        <Dialog title="More" onClose={() => setMore(false)}>
          <nav className="taplist" aria-label="More destinations">
            {behind.map((d) => {
              const { href, onClick } = go(d.id)
              return <TapRow key={d.id} icon={d.icon} title={d.label} sub={d.about} href={href} current={dest === d.id} onClick={onClick} />
            })}
          </nav>
          {auth?.username ? (
            <div className="taplist">
              <TapRow icon="log-out" title="Sign out" sub={`Signed in as ${auth.username}`} onClick={() => void logout()} />
            </div>
          ) : null}
        </Dialog>
      ) : null}
    </>
  )
}
