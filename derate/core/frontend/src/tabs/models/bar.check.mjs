// requires: browser coordinator -- it types into the real bar in a real browser
//
// The Models bar, where it is the DOM that can be wrong: chips, focus, the
// keyboard, the address, and a count against the rows actually on the page.
// What the bar MEANS is `query.check.mjs`, with no browser.
//
//   DERATE_CHECK_ORIGIN=http://localhost:18088 node src/tabs/models/bar.check.mjs

import { ORIGIN, sessionCookie } from '../../check/auth.mjs'
import { chromium } from 'playwright-core'
import { findBrowser } from '../../check/browser.mjs'
import { report } from '../../check/harness.mjs'

const { check, done } = report()
const found = findBrowser()
if (!found.path || !sessionCookie) {
  console.error(found.path ? 'no admin session: set DERATE_CHECK_ADMIN_USER / DERATE_CHECK_ADMIN_PASSWORD' : `no browser: ${found.why}`)
  process.exit(1)
}

const browser = await chromium.launch({ executablePath: found.path })
const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
await context.addCookies([sessionCookie])
const page = await context.newPage()
const errors = []
page.on('pageerror', (e) => errors.push(String(e)))

const box = page.locator('.mdl-search-input')
const filters = page.locator('.mdl-fmenu > button')
const chips = () => page.locator('.mdl-filter-chip').allInnerTexts()
const active = (read) => page.evaluate(read)
const kept = () => new URL(page.url()).searchParams.get('q')
const open = async (path) => {
  await page.goto(ORIGIN + path)
  await box.waitFor()
  await page.locator('.mdl-row, .mdl-ways, .mdl-group-head').first().waitFor()
}

await open('/models')

console.log('--- typing ---')
await page.keyboard.press('/')
check(await box.evaluate((el) => el === document.activeElement && el.value === ''), '/ goes to the bar and is not typed')
await box.pressSequentially('a/b')
check((await box.inputValue()) === 'a/b', 'and is an ordinary character once there')
await box.fill('')
const steps = await page.evaluate(() => history.length)
await box.pressSequentially('quant:bf16')
check((await chips()).length === 0, 'a filter being typed is text')
await box.press('Space')
check((await chips()).join() === 'BF16' && (await box.inputValue()) === '', 'a space makes it a chip')
await box.pressSequentially('task:text')
await box.press('Enter')
await box.pressSequentially('task:vision ')
check((await chips()).join() === 'BF16,Text or Vision', 'Enter does too, and one group is one chip')
await box.press('Backspace')
check((await chips()).join() === 'BF16,Text', 'Backspace in an empty bar takes the last filter off')
await page.waitForTimeout(600)
check(kept() === 'quant:bf16 task:text', 'the address keeps it')
check((await page.evaluate(() => history.length)) === steps, 'without a trail of Back steps')
await page.reload()
await box.waitFor()
check((await chips()).join() === 'BF16,Text', 'a reload brings it back')

await box.fill('qwen 8b')
await box.press('Home')
await box.pressSequentially('fits x')
check((await box.inputValue()) === 'xqwen 8b', 'finishing a filter in front of words leaves the caret where it was')
for (const token of ['on:spark', 'quant:bf16', 'task:text']) {
  await page.locator('.mdl-search-clear').click()
  await box.fill('qwen 8b')
  await box.press('Home')
  await box.pressSequentially(`${token} `)
  check(
    (await box.inputValue()) === 'qwen 8b' && (await page.locator('.mdl-filter-chip').count()) === 1,
    `${token} typed in front of words is one filter, and the words are whole`,
  )
}
// Opened right after the last key: the search has to be on the list's own entry.
await page.locator('.mdl-search-clear').click()
await box.pressSequentially('qwen')
await page.locator('[role="option"] [role="img"], [role="option"]').filter({ hasText: '/' }).first().click()
await page.waitForURL(/\/models\/.+/)
await page.waitForTimeout(400)
await page.goBack()
check((await box.inputValue()) === 'qwen' && new URL(page.url()).pathname === '/models', 'Back comes to the search it was opened from')

console.log('--- the menu ---')
await open('/models?q=')
await filters.focus()
await page.keyboard.press('Enter')
check((await active(() => document.activeElement.getAttribute('role'))) === 'menuitemcheckbox', 'opening it focuses the first choice')
const tops = await page.locator('.mdl-fmenu-group').evaluateAll((groups) =>
  groups.map((g) => ['.mdl-fmenu-title', '.mdl-fmenu-note', '.mdl-fmenu-item'].map((s) => Math.round(g.querySelector(s).getBoundingClientRect().top))),
)
const lines = new Map(tops.map((t) => [t[0], t]))
check(tops.every((t) => JSON.stringify(t) === JSON.stringify(lines.get(t[0]))), 'names, notes and first choices line up across columns')
// Every choice, for real: what it counts is what the page then draws.
const tokens = await page.locator('.mdl-fmenu-item').evaluateAll((els) => els.map((e) => [e.title, Number(e.querySelector('.mdl-fmenu-count').textContent.replace(/\D/g, ''))]))
const wrong = []
for (const [token, count] of tokens) {
  await page.locator(`.mdl-fmenu-item[title="${token}"]`).click()
  const drawn = await page.locator('.mdl-list .mdl-row').count()
  // Verdicts land while this runs, so compare with the count as it is now too.
  const now = Number((await page.locator(`.mdl-fmenu-item[title="${token}"] .mdl-fmenu-count`).innerText()).replace(/\D/g, ''))
  if (drawn !== count && drawn !== now) wrong.push(`${token}: said ${now}, drew ${drawn}`)
  await page.locator(`.mdl-fmenu-item[title="${token}"]`).click()
}
check(tokens.length > 0 && wrong.length === 0, `each of ${tokens.length} counts is the rows it draws ${wrong.join('; ')}`)
await filters.hover()
const ink = () => filters.evaluate((el) => getComputedStyle(el).color + getComputedStyle(el).backgroundColor)
const under = await ink()
await page.mouse.move(0, 0)
await page.waitForTimeout(300)
check(under === (await ink()), 'the open button reads the same under the mouse')
await page.locator('.mdl-fmenu-item').first().focus()
await page.keyboard.press('Escape')
check((await page.locator('[role="menu"]').count()) === 0 && (await filters.evaluate((el) => el === document.activeElement)), 'Escape closes it and gives the focus back')

console.log('--- nothing found, and narrow ---')
await page.evaluate(() => localStorage.setItem('derate.models.view', 'cluster'))
await open('/models?q=quant:nosuchquant')
const way = page.locator('.mdl-ways button').first()
const promised = Number((await way.innerText()).match(/see ([\d,]+)/)[1].replace(/,/g, ''))
check(promised > 0, 'an empty list says what to take off')
await way.click()
check(await page.evaluate(() => document.activeElement?.id === 'mt-panel'), 'the focus goes to the list it brought')
const total = await page.locator('.mdl-group-head').evaluateAll((els) => els.reduce((n, e) => n + Number(e.lastElementChild.textContent.replace(/\D/g, '')), 0))
check(total === promised, `and that shows what it said: ${promised}`)
// A publisher with many models shows the first few until asked for the rest.
await page.getByLabel('Sort models').first().click()
await page.getByRole('option', { name: 'Who made it?' }).click()
const more = page.locator('.mdl-more').first()
if (await more.count()) {
  const section = page.locator('.mdl-table > section:has(.mdl-more)').first()
  const first = await section.locator('.mdl-group-title').innerText()
  await more.focus()
  await page.keyboard.press('Enter')
  await page.waitForTimeout(200)
  check(
    await page.evaluate((title) => {
      const s = document.activeElement?.closest('section')
      return s?.querySelector('.mdl-group-title')?.innerText === title && [...s.querySelectorAll('.mdl-row')].indexOf(document.activeElement) === 8
    }, first),
    'Show all moves the focus to the first row it brought',
  )
} else console.log('      no heading here is long enough to shorten')
await page.setViewportSize({ width: 480, height: 900 })
await filters.click()
check(
  await page.evaluate(() => [...document.querySelectorAll('.mdl-search > *, .mdl-fmenu-item, .mdl-row')].every((e) => e.getBoundingClientRect().right <= innerWidth)),
  'the bar, the menu and the rows stay inside a narrow window',
)
check(
  await page.evaluate(() => {
    const at = (s) => document.querySelector(s).getBoundingClientRect()
    return !document.querySelector('.mdl-search-clear') || at('.mdl-search-clear').top <= at('.mdl-search-icon').bottom
  }),
  'the clear button stays on the first line',
)
// `main` is shorter than the open menu when the list is short, and clipped it.
for (const width of [480, 380]) {
  await page.setViewportSize({ width, height: 900 })
  await open('/models?q=task:text quant:bf16')
  await filters.click()
  const clear = page.getByRole('button', { name: 'Clear all' })
  await clear.click({ timeout: 3000 }).catch(() => {})
  check((await page.locator('.mdl-filter-chip').count()) === 0, `Clear all can be pressed at ${width} wide`)
  check(
    await page.evaluate(() =>
      [...document.querySelectorAll('.mdl-row')].every((row) => {
        const on = [...row.querySelectorAll('.mdl-num > span:last-child, .mdl-num')].filter((e) => e.matches('.mdl-num') && getComputedStyle(e).visibility !== 'hidden')
        const text = on.map((e) => { const r = document.createRange(); r.selectNodeContents(e); return r.getBoundingClientRect() })
        return text.length < 2 || text[0].right <= text[1].left + 1 || text[0].bottom <= text[1].top + 1
      }),
    ),
    `speed and memory do not print over each other at ${width} wide`,
  )
}
check(errors.length === 0, `no error on the page ${errors.join('; ')}`)
await browser.close()
done()
