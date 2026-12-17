// What a phone does to a page, measured inside the page. Run by
// shell/phone.check.mjs at phone width with touch on; proved on hand-built
// pages by phoneAudit.check.mjs.
//
// The page's own scroll width cannot answer "does it fit": <main> is
// `overflow: hidden`, so anything too wide is cut off and the page still
// measures exactly one screen across. So every box is asked instead.
//
//   off screen   text or a control past the screen's edge, or past the edge of
//                a box that clips it, with no sideways scroller to reach it by.
//                An ellipsis is a decision, not an accident, and is let through.
//   touch size   a control under 44px either way. A link in running text is
//                exempt; so is a checkbox whose <label> is big enough to hit.
//   input size   a text field under 16px, which iOS zooms the page into.
//
// Pure DOM, no imports and no closure over this module: Playwright serialises
// the function's source into the page.

export function phoneAudit({ touch = 44, input = 16 } = {}) {
  const out = { offscreen: [], small: [], zooms: [] }
  const width = document.documentElement.clientWidth
  // Half a pixel of rounding is not a finding.
  const SLOP = 1

  const dialogs = [...document.querySelectorAll('[role="dialog"]')]
  const root = dialogs.at(-1) ?? document.body

  const shown = (el) => {
    for (let p = el; p && p !== document.documentElement; p = p.parentElement) {
      const cs = getComputedStyle(p)
      if (cs.display === 'none' || Number(cs.opacity) === 0) return false
    }
    const r = el.getBoundingClientRect()
    return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden'
  }
  // Drawn for a screen reader only: `.sr-only`, or any box clipped to nothing
  // the way it is (a stacked table's header, a chart's data table).
  const srOnly = (el) => {
    for (let p = el; p && p !== document.documentElement; p = p.parentElement) {
      const cs = getComputedStyle(p)
      if (cs.position === 'absolute' && (/inset\(50%/.test(cs.clipPath) || /^rect\(0px|^rect\(1px/.test(cs.clip))) return true
      if (cs.position === 'absolute' && p.clientWidth <= 1 && p.clientHeight <= 1 && cs.overflow !== 'visible') return true
    }
    return false
  }
  const name = (el) => {
    const cls = typeof el.className === 'string' ? el.className.split(/\s+/).filter(Boolean).slice(0, 2) : []
    return el.tagName.toLowerCase() + (el.id ? `#${el.id}` : '') + (cls.length ? `.${cls.join('.')}` : '')
  }
  const where = (el) => {
    const parts = []
    for (let p = el; p && p !== document.body && parts.length < 4; p = p.parentElement) parts.unshift(name(p))
    return parts.join(' > ')
  }
  const says = (el) =>
    (el.getAttribute('aria-label') || el.textContent || el.getAttribute('placeholder') || '').trim().replace(/\s+/g, ' ').slice(0, 32)

  /** The horizontal span an element can be seen in, or null when it sits in
   *  something that scrolls sideways and so can be reached. Text is held by its
   *  own element too (`text`); a control's box is held by what is around it. */
  const span = (el, text) => {
    let left = 0
    let right = width
    for (let p = el; p && p !== document.documentElement; p = p.parentElement) {
      const cs = getComputedStyle(p)
      if (cs.textOverflow === 'ellipsis' && cs.overflowX !== 'visible') return null
      if (p !== el || text) {
        if (/auto|scroll/.test(cs.overflowX) && p.scrollWidth > p.clientWidth + SLOP) return null
        if (cs.overflowX !== 'visible') {
          const r = p.getBoundingClientRect()
          left = Math.max(left, r.left)
          right = Math.min(right, r.right)
        }
      }
      if (cs.position === 'fixed') break
    }
    return { left, right }
  }
  const past = (el, r, text = false) => {
    const s = span(el, text)
    if (!s) return null
    const over = Math.max(r.right - s.right, s.left - r.left)
    return over > SLOP ? over : null
  }

  // Canvases pan; what is off one is reached by panning it.
  const panned = (el) => el.closest('.react-flow__viewport, .xterm, .uplot') !== null

  const CONTROL =
    'button, select, textarea, summary, a[href], [role="button"], [role="option"], input:not([type="hidden"])'
  const controls = [...root.querySelectorAll(CONTROL)].filter((el) => shown(el) && !srOnly(el) && !panned(el))

  for (const el of controls) {
    const r = el.getBoundingClientRect()
    const over = past(el, r)
    if (over) out.offscreen.push(`${where(el)} "${says(el)}": ${Math.round(over)}px past the edge`)

    const isField = el.matches('textarea, select, input:not([type="checkbox"]):not([type="radio"]):not([type="range"]):not([type="file"])')
    if (isField && parseFloat(getComputedStyle(el).fontSize) < input - 0.01) {
      out.zooms.push(`${where(el)} "${says(el)}": ${getComputedStyle(el).fontSize}`)
    }

    // What a finger can actually land on: the control, or the label that
    // toggles it.
    let hit = r
    if (el.matches('input[type="checkbox"], input[type="radio"]')) {
      const label = el.closest('label') ?? (el.id ? document.querySelector(`label[for="${CSS.escape(el.id)}"]`) : null)
      if (label) hit = label.getBoundingClientRect()
    }
    // A link inside a sentence is read, not aimed at.
    if (el.matches('a[href]') && getComputedStyle(el).display === 'inline') continue
    // A field wrapped by the box that draws it (PasswordField) is as tall as
    // that box less its border.
    const least = touch - SLOP - (el.matches('input, textarea') ? 2 : 0)
    if (hit.height < least || hit.width < least) {
      out.small.push(`${where(el)} "${says(el)}": ${Math.round(hit.width)}x${Math.round(hit.height)}`)
    }
  }

  const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  const range = document.createRange()
  const named = new Set()
  for (let n = walk.nextNode(); n; n = walk.nextNode()) {
    const el = n.parentElement
    if (!n.textContent.trim() || !el || named.has(el) || el.closest('script, style, option') || srOnly(el) || panned(el)) continue
    if (!shown(el)) continue
    range.selectNodeContents(n)
    const r = range.getBoundingClientRect()
    if (r.width === 0) continue
    const over = past(el, r, true)
    if (over) {
      named.add(el)
      out.offscreen.push(`${where(el)} "${n.textContent.trim().slice(0, 32)}": text ${Math.round(over)}px past the edge`)
    }
  }
  return out
}

/** Whether the bottom bar sits on top of the page's last line once it is
 *  scrolled to the end. `null` when there is no bar on this screen. */
export function coveredByBar() {
  const bar = document.querySelector('.bottomnav')
  if (!bar || getComputedStyle(bar).display === 'none') return null
  window.scrollTo(0, document.documentElement.scrollHeight)
  const top = bar.getBoundingClientRect().top
  const main = document.querySelector('main')
  // What scrolls inside its own box is reached there, what is clipped away for
  // a screen reader covers nothing, and a fixed panel is over the page, not on it.
  const own = (el) => {
    // A closed fold still has boxes, none of them drawn.
    const fold = el.closest('details:not([open])')
    if (fold && !el.closest('summary')) return false
    for (let p = el; p && p !== main; p = p.parentElement) {
      const cs = getComputedStyle(p)
      if (cs.position === 'fixed' || (cs.position === 'absolute' && p.clientWidth <= 1)) return false
      if (p !== el && cs.overflowY !== 'visible' && p.scrollHeight > p.clientHeight + 1) return false
    }
    return true
  }
  const last = [...main.querySelectorAll('section:not([hidden]) *')]
    .filter((el) => el.children.length === 0 && el.getBoundingClientRect().height > 0 && own(el))
    .reduce((m, el) => Math.max(m, el.getBoundingClientRect().bottom), 0)
  window.scrollTo(0, 0)
  return Math.max(0, Math.round(last - top))
}
