import assert from 'node:assert/strict'
import { PostHog } from 'posthog-node-v6'

// Pinned rust/capture/tests/v1_http_integration.rs, v1_http_batch_to_kafka.
// Read back through EventsQuery in place of Kafka. Keep SDK and HTTP assertions separate.
async function sendBatch(host, token, batch) {
    const now = new Date().toISOString()
    return fetch(host + '/i/v1/analytics/events', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'User-Agent': 'dashhog-verification/1',
            'PostHog-Sdk-Info': 'dashhog-verification/1',
            'PostHog-Attempt': '1',
            'PostHog-Request-Id': crypto.randomUUID(),
            'PostHog-Request-Timestamp': now,
            ...(token && { Authorization: 'Bearer ' + token }),
        },
        body: JSON.stringify({ created_at: now, batch }),
        signal: AbortSignal.timeout(5000),
    })
}

export async function captureV1(host, token) {
    const sdk = new PostHog(token, { host, disableCompression: true, fetchRetryCount: 0 })
    try {
        await sdk.captureImmediate({ distinctId: 'http-user-1', event: '$pageview', properties: { plan: 'pro' } })
    } finally {
        await sdk.shutdown()
    }
    const batch = ['$pageview', '$identify', 'button_clicked'].map((event, i) => ({
        event, uuid: crypto.randomUUID(), distinct_id: 'http-batch-' + i,
        timestamp: new Date().toISOString(), properties: {}, options: {},
    }))
    const missing = await sendBatch(host, null, batch)
    assert.equal(missing.status, 401)
    const unowned = batch.map(e => ({ ...e, uuid: crypto.randomUUID(), distinct_id: 'other-project' }))
    const unknown = await sendBatch(host, 'phc_' + 'a'.repeat(43), unowned)
    assert.equal(unknown.status, 200)
    const unknownBody = await unknown.json()
    for (const event of unowned) assert.equal(unknownBody.results[event.uuid].result, 'ok')

    const invalid = { ...batch[0], uuid: crypto.randomUUID(), timestamp: 'invalid' }
    const response = await sendBatch(host, token, [...batch, batch[0], invalid])
    assert.equal(response.status, 200)
    const { results } = await response.json()
    assert.deepEqual(Object.keys(results), [...batch, invalid].map(e => e.uuid))
    for (const event of batch) assert.equal(results[event.uuid].result, 'ok')
    assert.equal(results[batch[0].uuid].duplicates_dropped, 1)
    assert.deepEqual(results[invalid.uuid], { result: 'drop', details: 'invalid_event_timestamp' })
    const rejected = [
        [{ event: '$performance_event' }, 'dropped_performance_event'],
        [{ event: '' }, 'missing_event_name'],
        [{ event: 'x'.repeat(201) }, 'event_name_too_long'],
        [{ distinct_id: '    ' }, 'missing_distinct_id'],
        [{ distinct_id: 'x'.repeat(201) }, 'distinct_id_too_large'],
        [{ properties: [] }, 'malformed_event_properties'],
        [{ options: [] }, 'invalid_options'],
    ]
    const malformed = rejected.map(([patch]) => ({ ...batch[0], uuid: crypto.randomUUID(), ...patch }))
    const drops = await sendBatch(host, token, malformed)
    assert.equal(drops.status, 200)
    const outcomes = (await drops.json()).results
    malformed.forEach(({ uuid }, i) => assert.deepEqual(outcomes[uuid], { result: 'drop', details: rejected[i][1] }))
    return batch
}

export async function verifyV1Events(post, batch) {
    const query = {
        kind: 'EventsQuery', after: 'all', orderBy: ['timestamp DESC'],
        select: ['timestamp', 'uuid', 'distinct_id', 'event', 'properties.plan', 'properties.$lib_version'],
        limit: 2,
    }
    const rows = []
    for (const hasMore of [true, false]) {
        const response = await post('/api/projects/1/query/EventsQuery/', { query })
        assert.equal(response.status, 200)
        const page = await response.json()
        assert.equal(page.hasMore, hasMore)
        assert.equal(page.results.length, 2)
        rows.push(...page.results)
        if (hasMore) {
            assert.match(page.nextCursor, /\|[a-f0-9-]{36}$/)
            query.before = page.nextCursor
        }
    }
    const sdk = rows.find(row => row[2] === 'http-user-1')
    assert.deepEqual(sdk?.slice(3), ['$pageview', 'pro', '6.13.6'])
    for (const event of batch) {
        const row = rows.find(row => row[1] === event.uuid)
        assert.deepEqual(row?.slice(2, 4), [event.distinct_id, event.event])
    }
}
