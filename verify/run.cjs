const assert = require('node:assert/strict')
const { execFileSync } = require('node:child_process')
const { existsSync, mkdirSync } = require('node:fs')
const { resolve } = require('node:path')
const { mock } = require('node:test')

process.chdir(__dirname + '/..')
execFileSync('sh', ['verify/reference.sh'], { stdio: 'inherit' })
const local = resolve('.reference/toolchain/blood')
const blood = process.env.BLOOD || (existsSync(local) ? local : 'blood')
const binary = resolve('build/dashhog-probe')
mkdirSync('build', { recursive: true })
execFileSync(blood, ['build', '-o', binary], { cwd: 'analytics', stdio: 'inherit' })
require('tsx/cjs')

// Freeze the upstream helpers' clock so hoursAgo(36) is always yesterday in UTC.
const now = new Date('2026-01-08T18:00:00Z')
mock.timers.enable({ apis: ['Date'], now })
const { pageviews, stickinessPageviews } = require('../.reference/posthog/playwright/utils/test-data.ts')
mock.timers.reset()

function probe(trends, stickiness) {
    const input = JSON.stringify({ trends, stickiness, today: now.toISOString().slice(0, 10) })
    return JSON.parse(execFileSync(binary, { input }))
}

const result = probe(pageviews.events, stickinessPageviews.events)
assert.deepEqual({
    total: String(result.trends.total),
    chromeTotal: String(result.trends.browsers.Chrome),
    firefoxTotal: String(result.trends.browsers.Firefox),
}, pageviews.expected)
for (const [day, expected] of Object.entries(stickinessPageviews.expected)) {
    assert.deepEqual(result.stickiness[day], expected, day)
}
console.log('PASS  Pageviews', result.trends)
console.log('PASS  Stickiness', Object.keys(stickinessPageviews.expected).join(', '))

// These controls belong to DashHog. Keep them separate from PostHog's assertions.
assert.deepEqual(result.trends.daily, [10, 8, 6, 5, 4, 3, 2])
const sample = pageviews.events[0]
const noise = [
    { ...sample, timestamp: '2026-01-01T23:59:59Z' },
    { ...sample, timestamp: '2026-01-09T00:00:00Z' },
    { ...sample, event: 'signed_up' },
]
assert.deepEqual(probe([...pageviews.events, ...noise], [...stickinessPageviews.events, ...noise]), result)
const extra = probe([...pageviews.events, sample], stickinessPageviews.events)
assert.equal(extra.trends.total, result.trends.total + 1)
assert.deepEqual(extra.stickiness, result.stickiness)
assert.deepEqual(probe([], [sample, sample]).stickiness.day1, { users: 1, percent: 100 })
console.log('PASS  Daily series, UTC boundaries, filtering, repeated pageviews and distinct active days')
