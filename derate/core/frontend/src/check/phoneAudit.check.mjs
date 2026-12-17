// requires: browser
//
// The phone audit (check/phoneAudit.mjs) against hand-built pages: that each
// rule shell/phone.check.mjs enforces catches what it was written for, and
// stays quiet on the layouts that only look like it, without a coordinator.

import { chromium } from 'playwright-core'
import { findBrowser } from './browser.mjs'
import { report } from './harness.mjs'
import { coveredByBar, phoneAudit } from './phoneAudit.mjs'

const { check, done } = report()
const found = findBrowser()
if (!found.path) {
  console.error(`no browser: ${found.why}`)
  process.exit(1)
}
const engine = await chromium.launch({ executablePath: found.path })
const page = await engine.newPage({ viewport: { width: 390, height: 844 } })

const open = (body) =>
  page.setContent(
    `<!doctype html><style>*{box-sizing:border-box}body{margin:0;font:16px sans-serif}main{overflow:hidden}button{height:44px;width:100px}</style>${body}`,
  )
const audit = async (body) => {
  await open(body)
  return page.evaluate(phoneAudit)
}
const none = (f) => f.offscreen.length + f.small.length + f.zooms.length === 0
const says = (f) => JSON.stringify(f)

// ---- cut off at the edge ---------------------------------------------------
// <main> clips, so the page still measures one screen wide: the case a check
// of the page's scroll width passes.
const wide = '<div style="width:600px;display:flex;justify-content:space-between"><span>left</span><button>Save</button></div>'
let got = await audit(`<main>${wide}</main>`)
check(got.offscreen.length === 2, `a button past the edge is named, as a control and as text (${says(got)})`)
check(await page.evaluate(() => document.documentElement.scrollWidth) === 390, 'and the page itself still measures one screen')
got = await audit(`<main><div style="overflow-x:auto">${wide}</div></main>`)
check(none(got), `the same row in a sideways scroller is reachable (${says(got)})`)
got = await audit('<main><div style="width:200px;overflow:hidden;white-space:nowrap">a name far too long for the box that it was put in</div></main>')
check(got.offscreen.length === 1, `text clipped by its own box is named (${says(got)})`)
got = await audit('<main><div style="width:200px;overflow:hidden;white-space:nowrap;text-overflow:ellipsis">a name far too long for the box that it was put in</div></main>')
check(none(got), 'an ellipsis is a decision, not an accident')
got = await audit('<main><p style="position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap">for a screen reader only, at any length at all</p></main>')
check(none(got), 'what only a screen reader gets is not judged')

// ---- too small to hit ------------------------------------------------------
got = await audit('<main><button style="height:24px">Stop</button></main>')
check(got.small.length === 1 && got.small[0].includes('100x24'), `a 24px button is named with its size (${says(got)})`)
got = await audit('<main><p>Read <a href="#x">the guide</a> first.</p></main>')
check(none(got), 'a link in a sentence is read, not aimed at')
got = await audit('<main><a href="#x" style="display:inline-flex">CSV</a></main>')
check(got.small.length === 1, 'a link standing alone is a control')
const tick = (h) => `<main><label style="display:flex;align-items:center;height:${h}px"><input type="checkbox">Warnings only</label></main>`
check(none(await audit(tick(44))), 'a checkbox is as big as its label')
check((await audit(tick(20))).small.length === 1, 'and as small as it')

// ---- iOS zoom --------------------------------------------------------------
const field = (px) => `<main><input style="height:44px;font-size:${px}px" placeholder="Search"></main>`
check((await audit(field(13))).zooms.length === 1, 'a 13px field is named: iOS zooms the page into it')
check(none(await audit(field(16))), 'a 16px field is not')

// ---- an open dialog is the screen ------------------------------------------
got = await audit('<main><button style="height:10px">under</button></main><div role="dialog"><button>Close</button></div>')
check(none(got), 'with a dialog open, only the dialog is judged')

// ---- the bottom bar --------------------------------------------------------
const barred = (pad, extra = '') =>
  `<main><section><div style="height:1200px"></div><p style="margin:0;height:20px">last line</p></section><div style="height:${pad}px"></div>${extra}</main>` +
  '<nav class="bottomnav" style="position:fixed;inset:auto 0 0;height:56px"></nav>'
const covered = async (body) => {
  await open(body)
  return page.evaluate(coveredByBar)
}
check((await covered(barred(0))) === 56, 'a last line under the bar is measured')
check((await covered(barred(56))) === 0, 'room for the bar leaves nothing under it')
check(
  (await covered(barred(56).replace('</section>', '<div style="position:fixed;inset:auto 0 0"><i>picker</i></div></section>'))) === 0,
  'a panel over the page is not the page\'s last line',
)
check((await covered('<main><section><p>x</p></section></main>')) === null, 'no bar, no answer')

await engine.close()
done()
