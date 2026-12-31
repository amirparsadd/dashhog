import assert from 'node:assert/strict'
import { verifyJourneys } from './journeys.mjs'

// products/product_analytics/backend/hogql_queries/trends/test/test_trends_query_runner.py
// test_trends_aggregation_{dau,wau,mau}. Use names distinct from all other SDK fixtures.
export async function verifyGroupedQueries(post, token) {
    await verifyJourneys(post, token)
    const event = "roll'\\up — 😀"
    const days = [[11, 12, 13, 15, 17, 19], [9, 12], [12], [15]]
    const timestamp = d => '2020-01-' + String(d).padStart(2, '0') + 'T12:00:00Z'
    const batch = days.flatMap((dates, actor) => dates.map(day => ({
        event, distinct_id: 'p' + actor, timestamp: timestamp(day),
        properties: { "$session_id": 's' + day, "$group_0": 'g' + (actor % 2), "k'\\": event, on: false },
    })))
    // stickiness/test/test_stickiness_query_runner.py::test_cumulative_stickiness
    for (let person = 1; person <= 3; person++) {
        for (let day = 11; day < 15 - person; day++) {
            batch.push({ event: 'sticky', distinct_id: 'p' + person, timestamp: timestamp(day) })
        }
    }
    // retention/test/test_retention_query_runner.py::test_day_interval
    const cohorts = [[10, 11, 12, 15, 15, 16], [11, 12, 13, 16]]
    cohorts.forEach((dates, i) => dates.forEach(day => batch.push({
        event: 'cohort', distinct_id: 'p' + i, timestamp: '2020-06-' + day + 'T12:00:00Z',
    })))
    // events_query_runner.py::test_cursor_pagination_advances_through_identical_timestamps
    for (let i = 1; i <= 5; i++) {
        batch.push({ event: 'tied', distinct_id: 'tie', timestamp: timestamp(11), properties: { idx: i },
            uuid: '00000000-0000-0000-0000-00000000000' + i })
    }
    const result = await post('/batch/', { api_key: token, batch })
    assert.equal(result.status, 200)
    const run = async query => {
        const response = await post('/api/projects/1/query/', { query })
        const text = await response.text()
        assert.equal(response.status, 200, text)
        return JSON.parse(text).results
    }
    const base = {
        kind: 'TrendsQuery', dateRange: { date_from: '2020-01-09', date_to: '2020-01-20' },
        properties: [{ type: 'event', key: "k'\\", value: [event] }, { type: 'event', key: 'on', value: false }],
        series: ['dau', 'weekly_active', 'monthly_active', 'unique_session', 'unique_group'].map(math => ({
            math, event, kind: 'EventsNode', ...(math === 'unique_group' ? { math_group_type_index: 0 } : {}),
        })),
    }
    const [dau, wau, mau, session, group] = await run(base)
    assert.deepEqual(dau.data, [1,0,1,3,1,0,2,0,1,0,1,0])
    assert.deepEqual(wau.data, [1,1,2,3,3,3,4,4,4,4,2,2])
    assert.deepEqual(mau.data, [1,1,2,3,3,3,4,4,4,4,4,4])
    assert.equal(session.count, 7)
    assert.equal(group.count, 9)
    const cumulative = await run({ ...base, trendsFilter: { display: 'ActionsLineGraphCumulative' } })
    assert.equal(cumulative[0].count, 4)
    assert.equal(cumulative[4].count, 2)
    const sticky = {
        kind: 'StickinessQuery', dateRange: { date_from: '2020-01-11', date_to: '2020-01-13' },
        series: [{ kind: 'EventsNode', event: 'sticky' }], stickinessFilter: { computedAs: 'cumulative' },
    }
    assert.deepEqual((await run(sticky))[0].data, [3, 2, 1])
    assert.deepEqual((await run({ ...sticky, intervalCount: 2 }))[0].data, [3, 2])
    const entity = { type: 'events', id: 'cohort' }
    const retentionFilter = { totalIntervals: 11, targetEntity: entity, returningEntity: entity }
    const retention = { kind: 'RetentionQuery', dateRange: { date_to: '2020-06-20T06:00:00Z' }, retentionFilter }
    const matrix = await run(retention)
    const expected = [[1,1,1,0,0,1,1], [2,2,1,0,1,2], [2,1,0,1,2], [1,0,0,1], [], [1,1], [2], [], [], [], []]
    assert.equal(matrix.length, 11)
    matrix.forEach((row, i) => assert.deepEqual(row.values.map(v => v.count),
        Array.from({ length: 11 }, (_, j) => expected[i][j] ?? 0)))
    const repeat = await run({ ...retention, retentionFilter: { ...retentionFilter, minimumOccurrences: 2, cumulative: true } })
    assert.deepEqual(repeat[0].values.map(v => v.count), [1,1,1,1,1,1,0,0,0,0,0])
    const events = { kind: 'EventsQuery', event: 'tied', select: ['uuid', 'timestamp', 'properties.idx'],
        orderBy: ['timestamp DESC'], after: '2020-01-10', before: '2020-01-12', limit: 2 }
    assert.deepEqual((await run({ ...events, offset: 2 })).map(row => row[2]), [3, 2])
    const seen = []
    for (let i = 0; i < 3; i++) {
        const response = await post('/api/projects/1/query/', { query: events })
        assert.equal(response.status, 200)
        const page = await response.json()
        seen.push(...page.results.map(row => row[2]))
        assert.equal(page.hasMore, i < 2)
        events.before = page.nextCursor
    }
    assert.deepEqual(seen, [5, 4, 3, 2, 1])
    console.log('PASS  ClickHouse retention matrix, occurrence thresholds, tied timestamp cursors and offsets')
    console.log('PASS  ClickHouse active windows, grouped and cumulative distincts, literal filters, interval stickiness')
}
