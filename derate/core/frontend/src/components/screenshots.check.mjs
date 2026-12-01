import { load, report } from '../check/harness.mjs'

const S = await load(import.meta.url, './screenshots.ts')
const { check, done } = report()

check(S.wrapIndex(0, 3) === 0 && S.wrapIndex(2, 3) === 2, 'an index inside the range is itself')
check(S.wrapIndex(3, 3) === 0, 'next from the last is the first')
check(S.wrapIndex(-1, 3) === 2, 'previous from the first is the last')
check(S.wrapIndex(-7, 3) === 2 && S.wrapIndex(8, 3) === 2, 'wraps however far it is pushed')
check(S.wrapIndex(5, 0) === 0, 'no images: index 0, never NaN')
check(S.keyStep({ key: 'ArrowLeft' }) === -1 && S.keyStep({ key: 'ArrowRight' }) === 1, 'Left steps back, Right steps on')
check(S.keyStep({ key: 'Escape' }) === 0 && S.keyStep({ key: 'Tab' }) === 0, 'Escape and Tab are not the viewer\'s')
check(S.keyStep({ key: 'ArrowLeft', altKey: true }) === 0, 'Alt+Left stays the browser\'s Back')
check(S.keyStep({ key: 'ArrowRight', metaKey: true }) === 0 && S.keyStep({ key: 'ArrowRight', ctrlKey: true }) === 0, 'a modifier means not ours')
check(S.counter(0, 5) === '1 of 5' && S.counter(4, 5) === '5 of 5', 'counter is one-based')
check(S.counter(5, 5) === '1 of 5', 'counter wraps with the index')
check(S.counter(0, 1) === '', 'one image has no counter')
done()
