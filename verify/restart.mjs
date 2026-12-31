import assert from 'node:assert/strict'
import { execFileSync, spawn } from 'node:child_process'
import { once } from 'node:events'
import { existsSync, mkdtempSync, rmSync } from 'node:fs'
import { createRequire } from 'node:module'
import { createServer } from 'node:net'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { fileURLToPath } from 'node:url'
import { gzipSync } from 'node:zlib'
import { PostHog } from 'posthog-node'
import { verifyGroupedQueries } from './grouped.mjs'
import { captureV1, verifyV1Events } from './capture-v1.mjs'

process.chdir(fileURLToPath(new URL('../', import.meta.url)))
execFileSync('sh', ['verify/reference.sh'], { stdio: 'inherit' })
const require = createRequire(import.meta.url)
require('tsx/cjs')
const { pageviews, stickinessPageviews } = require('../.reference/posthog/playwright/utils/test-data.ts')
const today = new Date().toISOString().slice(0, 10)
const total = Number(pageviews.expected.total)
// The fixtures share ClickHouse. Each installation owns an empty PostgreSQL
// database, and a restart reuses the same database with a fresh process.
const primary = process.env.DASHHOG_POSTGRES_URL
const stickiness = process.env.DASHHOG_TEST_STICKINESS_URL
const v1 = process.env.DASHHOG_TEST_V1_URL
assert(primary && stickiness && v1 && new Set([primary, stickiness, v1]).size === 3,
    'Run sh verify/clickhouse.sh to provision three isolated PostgreSQL databases')
const workspace = mkdtempSync(join(tmpdir(), 'dashhog-restart-'))
const binary = process.argv[2] ? resolve(process.argv[2]) : join(workspace, 'dashhog')
const compiler = process.env.BLOOD || (existsSync('.reference/toolchain/blood') ? resolve('.reference/toolchain/blood') : 'blood')
const token = 'phc_dashhog'
const admin = crypto.randomUUID()
const headers = { Authorization: 'Bearer ' + admin }
const teams = new Set()
let child
let host
async function start(database = primary) {
    const socket = createServer()
    socket.listen(0, '127.0.0.1')
    await once(socket, 'listening')
    const port = socket.address().port
    await new Promise(resolve => socket.close(resolve))
    host = 'http://127.0.0.1:' + port
    child = spawn(binary, ['start'], {
        cwd: workspace,
        stdio: 'inherit',
        env: { ...process.env, DASHHOG_PORT: String(port), DASHHOG_BIND: '127.0.0.1',
            DASHHOG_TOKEN: token, DASHHOG_ADMIN_TOKEN: admin, DASHHOG_ADMIN_PASSWORD: 'restart-test-password',
            DASHHOG_POSTGRES_URL: database },
    })
    await once(child, 'spawn')
    for (let i = 0; i < 100; i++) {
        assert(child.exitCode === null && child.signalCode === null, 'Server exited during startup')
        try {
            const response = await fetch(host + '/_health', { signal: AbortSignal.timeout(1000) })
            if (response.ok) return
        } catch (error) {
            if (error.cause?.code !== 'ECONNREFUSED') throw error
        }
        await delay(50)
    }
    throw new Error('Server never became ready')
}

// Read through ClickHouse directly so a local cache cannot pass the durability test.
async function assertStoredRows(team, expected) {
    assert.match(team, /^[a-f0-9-]{36}$/)
    const env = process.env
    const db = new URL('http://' + (env.DASHHOG_CLICKHOUSE_HOST || '127.0.0.1') + ':' + (env.DASHHOG_CLICKHOUSE_PORT || 8123))
    const result = await fetch(db, {
        method: 'POST',
        headers: {
            'X-ClickHouse-Database': env.DASHHOG_CLICKHOUSE_DATABASE || 'dashhog',
            'X-ClickHouse-User': env.DASHHOG_CLICKHOUSE_USER || 'dashhog',
            'X-ClickHouse-Key': env.DASHHOG_CLICKHOUSE_PASSWORD,
        },
        body: "SELECT count() FROM events WHERE team_id = '" + team + "'",
        signal: AbortSignal.timeout(5000),
    })
    assert.equal(result.status, 200)
    assert.equal(Number(await result.text()), expected)
}

async function stop() {
    if (!child || child.exitCode !== null || child.signalCode !== null) return
    const exited = once(child, 'exit')
    child.kill('SIGKILL')
    assert.deepEqual(await exited, [null, 'SIGKILL'])
}

async function post(path, payload) {
    return fetch(host + path, {
        method: 'POST', headers: { ...headers, 'Content-Type': 'application/json' },
        body: JSON.stringify(payload), signal: AbortSignal.timeout(5000),
    })
}

const trendsPath = '/api/projects/1/query/TrendsQuery/'
async function series(expected, path = trendsPath) {
    const query = {
        kind: 'TrendsQuery', series: [{ kind: 'EventsNode', event: '$pageview' }],
        interval: 'day', dateRange: { date_from: pageviews.events[0].timestamp.slice(0, 10), date_to: today },
    }
    const response = await post(path, { query, client_query_id: crypto.randomUUID(), refresh: 'force_blocking' })
    const body = await response.text()
    assert.equal(response.status, 200, body)
    const { results } = JSON.parse(body)
    assert.equal(results.length, 1)
    const [{ count, data, days }] = results
    assert.equal(count, expected)
    assert.equal(data.reduce((sum, n) => sum + n, 0), expected)
    assert.equal(data.length, days.length)
    assert.equal(days.length, 7)
    assert.equal(days.at(-1), today)
    assert.deepEqual(data, days.map(day => expected ? pageviews.events.filter(e => e.timestamp.startsWith(day)).length : 0))
    return { count, data, days }
}

async function capture(events) {
    const client = new PostHog(token, { host, disableCompression: true, fetchRetryCount: 0 })
    for (const { event, distinct_id, timestamp, properties } of events) {
        client.capture({ distinctId: distinct_id, event, timestamp: new Date(timestamp), properties })
    }
    client.capture({ distinctId: 'sdk-smoke', event: 'unrelated' })
    await client.shutdown()
}

async function workspaceIdentity(ingested) {
    const response = await fetch(host + '/api/users/@me/', { headers, signal: AbortSignal.timeout(5000) })
    assert.equal(response.status, 200)
    const { uuid, team, organization } = await response.json()
    assert.equal(team.ingested_event, ingested)
    assert.equal(team.has_pageview, ingested)
    assert.equal(team.organization, organization.id)
    for (const id of [uuid, team.uuid, organization.id]) assert.match(id, /^[0-9a-f-]{36}$/)
    return [uuid, team.uuid, organization.id]
}

async function freshIdentity() {
    const identity = await workspaceIdentity(false)
    assert(!teams.has(identity[1]), 'Independent PostgreSQL databases share a team UUID')
    teams.add(identity[1])
    return identity
}

async function checkRetention() {
    // Recurring UTC cohorts from the same upstream pageview inputs, before identity merges.
    const query = { kind: 'RetentionQuery', dateRange: { date_to: today }, retentionFilter: { totalIntervals: 7 } }
    const response = await post('/api/projects/1/query/RetentionQuery/', { query })
    assert.equal(response.status, 200)
    const { results } = await response.json()
    assert.equal(results.length, 7)
    const cohorts = results.map(row => new Set(pageviews.events
        .filter(event => event.timestamp.startsWith(row.date.slice(0, 10)))
        .map(event => event.distinct_id)))
    for (const [index, row] of results.entries()) {
        assert.equal(row.label, 'Day ' + index)
        assert.equal(row.values.length, 7)
        for (const [lag, value] of row.values.entries()) {
            const returning = [...cohorts[index]].filter(id => cohorts[index + lag]?.has(id))
            assert.equal(value.count, returning.length, 'Retention cohort ' + index + ', lag ' + lag)
        }
    }
}

async function checkEventPagination() {
    const query = {
        kind: 'EventsQuery', event: '$pageview', after: 'all', orderBy: ['timestamp DESC'],
        select: ['timestamp', 'uuid', 'distinct_id', 'properties.$browser'], limit: 7,
    }
    const ids = new Set()
    for (let offset = 0; offset < total; offset += query.limit) {
        const response = await post('/api/projects/1/query/EventsQuery/', { query })
        assert.equal(response.status, 200)
        const page = await response.json()
        assert.equal(page.results.length, Math.min(query.limit, total - offset))
        for (const [, uuid, actor, browser] of page.results) {
            assert.match(actor, /^pv-user-/)
            assert(['Chrome', 'Firefox'].includes(browser))
            assert(!ids.has(uuid), 'Duplicate event across cursor pages')
            ids.add(uuid)
        }
        assert.equal(page.hasMore, ids.size < total)
        if (page.hasMore) query.before = page.nextCursor
    }
    assert.equal(ids.size, total)
}

async function checkBrowserProperties() {
    const query = {
        kind: 'TrendsQuery',
        properties: [{ type: 'event', key: '$browser', operator: 'is_set' }],
        series: ['Chrome', 'Firefox'].map(browser => ({
            kind: 'EventsNode', event: '$pageview',
            properties: [{ type: 'event', key: '$browser', operator: 'exact', value: [browser] }],
        })),
    }
    const response = await post(trendsPath, { query })
    assert.equal(response.status, 200)
    const { results } = await response.json()
    assert.deepEqual(results.map(r => String(r.count)), [pageviews.expected.chromeTotal, pageviews.expected.firefoxTotal])
}

async function checkStickiness() {
    await start(stickiness)
    await freshIdentity()
    await capture(stickinessPageviews.events)
    const source = {
        kind: 'StickinessQuery', series: [{ kind: 'EventsNode', event: '$pageview' }],
        interval: 'day', dateRange: { date_from: '-6d' },
    }
    const response = await post('/api/projects/1/query/', { query: { kind: 'InsightVizNode', source } })
    assert.equal(response.status, 200)
    const { results: [series] } = await response.json()
    assert.equal(series.count, 10)
    for (const [day, expected] of Object.entries(stickinessPageviews.expected)) {
        const users = series.data[Number(day.slice(3)) - 1]
        assert.deepEqual({ users, percent: users * 100 / series.count }, expected, day)
    }
    console.log('PASS  SDK stickiness fixture through InsightVizNode')
}

try {
    if (!process.argv[2]) execFileSync(compiler, ['build', '-o', binary], { cwd: 'analytics', stdio: 'inherit' })
    await start()
    assert.equal((await fetch(host + '/_ready')).status, 200)
    assert.equal((await fetch(host + '/api/users/@me/')).status, 401)
    assert.equal((await fetch(host + '/api/users/@me/', { headers: { Authorization: 'Bearer ' + token } })).status, 401)
    const identity = await freshIdentity()
    for (const path of ['/_app_context', '/project/1/_app_context']) {
        assert.equal((await fetch(host + path)).status, 401)
        const response = await fetch(host + path, { headers })
        assert.equal(response.status, 200)
        assert.match(response.headers.get('cache-control'), /private, no-store/)
        const { app_context, feature_flags } = await response.json()
        assert.equal(app_context.current_user.uuid, identity[0])
        assert.equal(app_context.current_team.uuid, identity[1])
        assert.equal(app_context.current_project.id, 1)
        assert.equal(feature_flags, null)
    }
    // PostHog-style email login: precheck, bad credentials, session cookie,
    // CSRF-guarded writes, logout. Owner is seeded from the environment.
    const loginPage = await fetch(host + '/login')
    assert.equal(loginPage.status, 200)
    const csrfPair = loginPage.headers.getSetCookie().find((c) => c.startsWith('posthog_csrftoken='))
    assert.ok(csrfPair, 'login page must set the CSRF cookie')
    const precheck = async (email) => (await fetch(host + '/api/login/precheck', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email }),
    })).json()
    assert.equal((await precheck('owner@dashhog.invalid')).account_exists, true)
    assert.equal((await precheck('nobody@example.com')).account_exists, false)
    const badLogin = await fetch(host + '/api/login', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: 'owner@dashhog.invalid', password: 'wrong-password' }),
    })
    assert.equal(badLogin.status, 400)
    assert.equal((await badLogin.json()).code, 'invalid_credentials')
    const login = await fetch(host + '/api/login', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: 'owner@dashhog.invalid', password: 'restart-test-password' }),
    })
    assert.equal(login.status, 200)
    assert.deepEqual(await login.json(), { success: true })
    const cookies = login.headers.getSetCookie()
    const sessionPair = cookies.find((c) => c.startsWith('sessionid='))
    const csrfPair2 = cookies.find((c) => c.startsWith('posthog_csrftoken='))
    assert.ok(sessionPair && csrfPair2, 'login must set session and CSRF cookies')
    const cookieHeader = cookies.map((c) => c.split(';')[0]).join('; ')
    const csrfToken = csrfPair2.split(';')[0].split('=')[1]
    const ctx = await fetch(host + '/_app_context', { headers: { Cookie: cookieHeader } })
    assert.equal(ctx.status, 200)
    assert.equal((await ctx.json()).app_context.current_user.email, 'owner@dashhog.invalid')
    const noCsrf = await fetch(host + '/api/projects/1/query/', {
        method: 'POST', headers: { 'Content-Type': 'application/json', Cookie: cookieHeader }, body: '{}',
    })
    assert.equal(noCsrf.status, 403)
    const logout = await fetch(host + '/logout', {
        method: 'POST', redirect: 'manual',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded', Cookie: cookieHeader },
        body: new URLSearchParams({ csrfmiddlewaretoken: csrfToken }),
    })
    assert.equal(logout.status, 302)
    assert.equal(new URL(logout.headers.get('location'), host).pathname, '/login')
    assert.equal((await fetch(host + '/_app_context', { headers: { Cookie: cookieHeader } })).status, 401)
    // Without SMTP configured, reset/verification honestly report
    // email_not_available (upstream behavior) and login stays token/password based.
    const resetNoSmtp = await fetch(host + '/api/reset/', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: 'owner@dashhog.invalid' }),
    })
    assert.equal(resetNoSmtp.status, 400)
    assert.equal((await resetNoSmtp.json()).code, 'email_not_available')
    const verifyNoSmtp = await fetch(host + '/api/users/request_email_verification/', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ uuid: identity[0] }),
    })
    assert.equal(verifyNoSmtp.status, 400)
    assert.equal((await verifyNoSmtp.json()).code, 'email_not_available')
    // Invite a read-level (Member) user: can read and run queries, cannot
    // administer the project. Personal-key scopes are checked elsewhere.
    const ownerCtx = await (await fetch(host + '/_app_context', { headers })).json()
    const orgId = ownerCtx.app_context.current_team.organization
    const inviteRes = await fetch(host + `/api/organizations/${orgId}/invites/`, {
        method: 'POST', headers: { ...headers, 'Content-Type': 'application/json' },
        body: JSON.stringify({ target_email: 'invitee@dashhog.invalid', first_name: 'Invited', level: 1 }),
    })
    assert.equal(inviteRes.status, 201)
    const inviteId = (await inviteRes.json()).id
    assert.equal((await fetch(host + `/api/signup/${inviteId}/`)).status, 200)
    const joined = await fetch(host + `/api/signup/${inviteId}/`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ first_name: 'Invited', password: 'invitee-password-1' }),
    })
    assert.equal(joined.status, 201)
    const inviteeCookies = joined.headers.getSetCookie()
    const inviteeCookie = inviteeCookies.map((c) => c.split(';')[0]).join('; ')
    const inviteeCsrf = inviteeCookies.find((c) => c.startsWith('posthog_csrftoken=')).split(';')[0].split('=')[1]
    const inviteeCtx = await fetch(host + '/_app_context', { headers: { Cookie: inviteeCookie } })
    assert.equal(inviteeCtx.status, 200)
    const inviteeBody = await inviteeCtx.json()
    assert.equal(inviteeBody.app_context.current_user.email, 'invitee@dashhog.invalid')
    assert.equal(inviteeBody.app_context.current_team.user_access_level, 'member')
    const memberQuery = await fetch(host + '/api/projects/1/query/', {
        method: 'POST', headers: { 'Content-Type': 'application/json', Cookie: inviteeCookie, 'X-CSRFToken': inviteeCsrf }, body: '{}',
    })
    assert.equal(memberQuery.status, 400)
    const memberPatch = await fetch(host + '/api/projects/1/', {
        method: 'PATCH', headers: { 'Content-Type': 'application/json', Cookie: inviteeCookie, 'X-CSRFToken': inviteeCsrf },
        body: JSON.stringify({ name: 'nope' }),
    })
    assert.equal(memberPatch.status, 403)
    const memberList = await fetch(host + `/api/organizations/${orgId}/members/`, { headers: { Cookie: inviteeCookie } })
    assert.equal(memberList.status, 200)
    assert.ok((await memberList.json()).results.some((m) => m.user.email === 'invitee@dashhog.invalid'))
    assert.equal((await fetch(host + '/project/2/_app_context', { headers })).status, 404)
    const denied = await post('/batch/', { api_key: 'phc_other', batch: [pageviews.events[0]] })
    assert.equal(denied.status, 401)
    const malformed = await post('/batch/', { api_key: token, batch: [pageviews.events[0], {}] })
    assert.equal(malformed.status, 400)
    await series(0, '/api/environments/1/query/')
    await capture(pageviews.events)
    await assertStoredRows(identity[1], total + 1)
    assert.deepEqual(await workspaceIdentity(true), identity)
    await checkBrowserProperties()
    await checkEventPagination()
    await checkRetention()
    const before = await series(total)
    assert.deepEqual(await series(total, '/api/environments/1/query/'), before)
    await stop()
    await start()
    assert.deepEqual(await workspaceIdentity(true), identity)
    assert.deepEqual(await series(total), before)
    await checkBrowserProperties()
    const unknown = await post('/api/projects/2/query/', { query: { kind: 'TrendsQuery' } })
    assert.equal(unknown.status, 404)
    const compressed = await fetch(host + '/batch/', {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'Content-Encoding': 'gzip' },
        body: gzipSync(JSON.stringify({ api_key: token, batch: [pageviews.events[0]] })),
        signal: AbortSignal.timeout(5000),
    })
    assert.equal(compressed.status, 200)
    const result = await post(trendsPath, { query: {
        kind: 'TrendsQuery', interval: 'day', series: [{ kind: 'EventsNode', event: '$pageview' }],
    } })
    assert.equal((await result.json()).results[0].count, total + 1)
    console.log('PASS  Rejected wrong token and malformed batch, accepted gzip after restart')
    console.log('PASS  Node SDK capture, event filtering, daily totals and SIGKILL recovery')
    await stop()
    await checkStickiness()
    await stop()
    await start(v1)
    const v1Identity = await freshIdentity()
    const batch = await captureV1(host, token)
    await assertStoredRows(v1Identity[1], 4)
    await verifyV1Events(post, batch)
    await stop()
    await start(v1)
    assert.deepEqual(await workspaceIdentity(true), v1Identity)
    await verifyV1Events(post, batch)
    await verifyGroupedQueries(post, token)
    console.log('PASS  SDK v6, capture v1 outcomes, EventsQuery pagination and restart')
} finally {
    await stop()
    rmSync(workspace, { recursive: true, force: true })
}
