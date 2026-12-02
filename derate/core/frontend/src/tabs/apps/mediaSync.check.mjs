// mediaSync.ts drives a Save's media calls in order, every screenshot by FILE
// NAME. These pin what position addressing got wrong: removing the first of
// three deletes exactly that name; a new file after uncaptioned existing ones
// never targets an existing name (the server names it); the order PUT carries
// every file exactly once; and a retry repeats nothing that already landed.
import { load, report } from '../../check/harness.mjs'

const S = await load(import.meta.url, './mediaSync.ts')
const { check, done } = report()

/** A fake server: a list of names it keeps in step, every call recorded,
 *  and the calls named in `refuse` answered with an error. */
function api(serverNames, refuse = {}) {
  const files = [...serverNames]
  const calls = []
  let next = files.length + 1
  const fail = (name, ...args) => {
    if (refuse[name]?.(...args)) throw Object.assign(new Error(`${name} refused`), { status: refuse.status?.(name) ?? 500 })
  }
  return {
    calls,
    files,
    putIcon: async (f) => (calls.push(['putIcon', f]), fail('putIcon', f)),
    deleteIcon: async () => (calls.push(['deleteIcon']), fail('deleteIcon')),
    deleteShot: async (n) => {
      calls.push(['deleteShot', n])
      fail('deleteShot', n)
      const i = files.indexOf(n)
      if (i < 0) throw Object.assign(new Error('no_media'), { status: 404 })
      files.splice(i, 1)
    },
    caption: async (n, c) => (calls.push(['caption', n, c]), fail('caption', n)),
    addShot: async (f, c) => {
      calls.push(['addShot', f, c])
      fail('addShot', f)
      const name = `0${next++}.png`
      files.push(name)
      return name
    },
    putOrder: async (o) => {
      calls.push(['putOrder', o.join('|')])
      fail('putOrder')
      files.splice(0, files.length, ...o)
    },
    isGone: (e) => e?.status === 404,
    describe: (e) => [e.message],
    nameOf: (f) => f,
  }
}
const kept = (name, caption = '') => ({ key: name, name, file: null, caption, saved: caption })
const fresh = (file, caption = '') => ({ key: file, name: null, file, caption, saved: '' })
const state = (over) => ({ icon: null, dropIcon: false, removed: [], items: [], server: [], ...over })
const names = (a) => a.calls.map((c) => c.join(':')).join(' ')

{
  // Three uncaptioned files on the server; the form removes the first.
  const a = api(['01.png', '02.png', '03.png'])
  await S.runMediaPlan(state({ removed: ['01.png'], items: [kept('02.png'), kept('03.png')], server: ['01.png', '02.png', '03.png'] }), a)
  check(names(a) === 'deleteShot:01.png', `removing the first of three deletes exactly that name (${names(a)})`)
  check(a.files.join() === '02.png,03.png', 'and the other two are untouched')
}

{
  // Uncaptioned existing files, then a new one: it is POSTed, never PUT over a name.
  const a = api(['01.png', '02.png'])
  const out = await S.runMediaPlan(state({ items: [kept('01.png'), kept('02.png'), fresh('new.png', 'hi')], server: ['01.png', '02.png'] }), a)
  check(!a.calls.some((c) => c[0] === 'deleteShot' || c[0] === 'putOrder'), 'appending in place needs no delete and no reorder')
  check(names(a) === 'addShot:new.png:hi', `a new file is added, not written to a slot (${names(a)})`)
  check(a.files.join() === '01.png,02.png,03.png', 'existing names survive; the server names the new one')
  check(out.state.items[2].name === '03.png' && out.state.items[2].file === null, 'the new row now carries the server\'s name')
}

{
  // New file placed first in the form: added, then the whole order PUT once.
  const a = api(['01.png', '02.png'])
  await S.runMediaPlan(state({ items: [fresh('n.png'), kept('02.png'), kept('01.png')], server: ['01.png', '02.png'] }), a)
  const put = a.calls.find((c) => c[0] === 'putOrder')
  check(put && put[1] === '03.png|02.png|01.png', `the order PUT names the new file and every kept one (${put?.[1]})`)
  check(new Set(put[1].split('|')).size === 3 && a.files.length === 3, 'every file exactly once')
}

{
  // A caption change is a PATCH by name; an unchanged one sends nothing.
  const a = api(['01.png', '02.png'])
  await S.runMediaPlan(state({ items: [kept('01.png', 'old'), { ...kept('02.png', ''), caption: 'new' }], server: ['01.png', '02.png'] }), a)
  check(names(a) === 'caption:02.png:new', `only the changed caption is sent (${names(a)})`)
}

{
  // A delete that fails is reported, kept for the retry, and the order PUT
  // still names that file (the route takes every current file).
  const a = api(['01.png', '02.png', '03.png'], { deleteShot: (n) => n === '02.png' })
  const out = await S.runMediaPlan(state({ removed: ['02.png'], items: [kept('03.png'), kept('01.png')], server: ['01.png', '02.png', '03.png'] }), a)
  check(out.failed.some((l) => l.startsWith('02.png:')) && out.state.removed.join() === '02.png', 'a refused delete stays to retry, named')
  const put = a.calls.find((c) => c[0] === 'putOrder')
  check(put && put[1] === '03.png|01.png|02.png', `the order still names every current file once (${put?.[1]})`)
  // The retry: the server now lets it go; nothing else is sent again.
  const b = api(a.files)
  await S.runMediaPlan(out.state, b)
  check(names(b) === 'deleteShot:02.png', `a retry sends only the delete that was left (${names(b)})`)
}

{
  // Already gone (404) counts as done; a refused upload stays; the retry adds it once.
  const a = api(['01.png'], { addShot: (f) => f === 'b.png' })
  const out = await S.runMediaPlan(state({ removed: ['09.png'], items: [kept('01.png'), fresh('a.png'), fresh('b.png')], server: ['01.png'] }), a)
  check(out.state.removed.length === 0, 'a delete that answers 404 is done, not failed')
  check(out.state.items[1].name === '02.png' && out.state.items[2].name === null, 'what landed is named; what did not is kept')
  const b = api(a.files)
  await S.runMediaPlan(out.state, b)
  check(names(b) === 'addShot:b.png:', `a retry never re-sends what landed (${names(b)})`)
}

{
  const a = api([], { putIcon: () => true })
  const out = await S.runMediaPlan(state({ icon: 'i.png' }), a)
  check(out.state.icon === 'i.png' && out.failed[0].startsWith('i.png:'), 'a refused icon stays to retry, named')
  const b = api([])
  await S.runMediaPlan(state({ dropIcon: true }), b)
  check(names(b) === 'deleteIcon', 'a removed icon is deleted')
}
done()
