// Runs Manage Shows' live-filter script against a stubbed browser.
//
// The script is read out of base.html rather than copied here — a copy is a
// copy that drifts, and this exists because three rounds of review found real
// defects in that file that only a browser could see: a failed fetch wedging
// the control, the swap dropping the other table's sort, and a query the
// reader backed out of drawing itself over the list. All of them are state
// machine bugs, and a state machine can be tested without a browser.
//
// Reads a scenario as JSON on stdin, writes what happened as JSON on stdout.
// test_filter_script.py is the caller and the reason for the shape:
//
//   {"html": "<base.html>", "search": "?sort=series", "value": "bluey",
//    "steps": [{"type": "b", "wait": 300}, {"submit": true}],
//    "latency": 60, "latencies": [1500, 100],   // per request, by index
//    "fail": [0],          // these requests reject, as a dropped connection
//    "status": [1],        // ...and these answer non-2xx, as a 500 does
//    "missing": ["addable"]}   // elements the page doesn't have
//
// Everything here is a stub of exactly as much browser as the script touches,
// and deliberately literal: a stub cleverer than the real thing proves nothing
// about the real thing. `latencies` is the one piece of cleverness, and it had
// to be added — with a single latency, answers can only land in the order they
// were fired, so the test named for the out-of-order guard could not exercise
// it, and deleting that guard from the page killed none of these tests.

import { readFileSync } from 'node:fs'

const input = JSON.parse(readFileSync(0, 'utf8'))

// ── the script under test, lifted out of the page ──────────────────────────
// By what it does rather than where it sits: the filter is the IIFE that reads
// the rows endpoint off the field. The other two scripts on that page (the
// progress strip, the relative-time tick) are not under test, and the strip's
// is the one carrying a Jinja expression — taking "the last one" would quietly
// start testing whichever IIFE was added most recently. The marker is the call
// rather than the bare attribute name, so a comment mentioning the attribute
// can't decide which IIFE gets tested.
const marker = 'getAttribute("data-rows")'
const blocks = [...input.html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1])
const block = blocks.find(s => s.includes(marker))
const start = block === undefined ? -1 : block.lastIndexOf('(function ()', block.indexOf(marker))
if (start === -1) {
  console.log(JSON.stringify({ error: 'no filter script in the page: nothing calls ' + marker }))
  process.exit(0)
}
const filter = block.slice(start)
if (filter.includes('{{') || filter.includes('{%')) {
  console.log(JSON.stringify({ error: 'the filter script now carries template syntax' }))
  process.exit(0)
}

// ── the browser, as far as that script is concerned ────────────────────────
const nodes = {}
const requests = []
let failed = 0
let prevented = 0

function el(id, attrs = {}) {
  const node = {
    id,
    value: '',
    innerHTML: '',
    listeners: {},
    attrs: { ...attrs },
    getAttribute: name => (name in node.attrs ? node.attrs[name] : null),
    setAttribute: (name, value) => { node.attrs[name] = value },
    removeAttribute: name => { delete node.attrs[name] },
    addEventListener: (name, fn) => { (node.listeners[name] ??= []).push(fn) },
    fire: (name, event = {}) => (node.listeners[name] || []).forEach(fn => fn(event)),
  }
  nodes[id] = node
  return node
}

// the three elements the script looks for, with the attribute manage.html
// really renders on the field. `missing` leaves one out, which is every other
// page in this app: the script has to find all three or do nothing at all.
const absent = input.missing || []
const field = absent.includes('q') ? null : el('q', { 'data-rows': '/manage/rows' })
const box = absent.includes('addable') ? null : el('addable')
const form = absent.includes('filter') ? null : el('filter')
if (field) field.value = input.value || ''
// the form's Clear, outside the list the script replaces, hidden as the page draws it
// with no query (manage.html); `noClear` leaves it out, as an older page had none
const clear = input.noClear ? null : el('filter-clear')
if (clear) clear.hidden = !input.value

const location = { pathname: '/manage', search: input.search || '' }

globalThis.document = { getElementById: id => nodes[id] || null }
globalThis.location = location
globalThis.history = {
  replaceState: (_state, _title, url) => {
    const mark = url.indexOf('?')
    location.search = mark === -1 ? '' : url.slice(mark)
  },
}
globalThis.URLSearchParams = URLSearchParams
globalThis.fetch = (url) => {
  const index = requests.length
  requests.push(String(url))
  const rejects = (input.fail || []).includes(index)
  const refuses = (input.status || []).includes(index)
  // per request, so an older query can answer after a newer one — which is the
  // ordinary case the script's sequence guard exists for: a broader query is a
  // bigger answer and often a slower one
  const wait = (input.latencies && input.latencies[index] !== undefined)
    ? input.latencies[index]
    : (input.latency === undefined ? 50 : input.latency)
  return new Promise((resolve, reject) => {
    setTimeout(() => {
      if (rejects) { failed += 1; return reject(new Error('offline')) }
      // a 500 from the app (a config.yml it can't read, say) is a different
      // path through the script from a dropped connection: it resolves
      if (refuses) { failed += 1; return resolve({ ok: false, status: 500 }) }
      const q = new URL('http://x' + url).searchParams.get('q')
      resolve({ ok: true, text: () => Promise.resolve('rows for ' + JSON.stringify(q)) })
    }, wait)
  })
}

// ── run it ─────────────────────────────────────────────────────────────────
new Function(filter)()

const sleep = ms => new Promise(r => setTimeout(r, ms))
for (const step of input.steps) {
  if (step.type !== undefined && field) { field.value = step.type; field.fire('input') }
  // preventDefault is counted, not just accepted: without it the button is a
  // whole-page navigation and everything else here is beside the point
  if (step.submit && form) form.fire('submit', { preventDefault() { prevented += 1 } })
  await sleep(step.wait === undefined ? 300 : step.wait)
}
await sleep(input.settle === undefined ? 400 : input.settle)

console.log(JSON.stringify({
  field: field ? field.value : null,
  list: box ? box.innerHTML : null,
  busy: box ? box.getAttribute('aria-busy') : null,
  search: location.search,
  requests,
  failed,
  prevented,
  clearHidden: clear ? clear.hidden : null,
}))
