// Run from verify/feature_flags.py against an isolated, real PostgreSQL workspace.
import assert from 'node:assert/strict'
import { PostHog as V5 } from 'posthog-node'
import { PostHog as V6 } from 'posthog-node-v6'

const host = process.env.DASHHOG_FLAGS_TEST_HOST
const token = process.env.DASHHOG_TOKEN
assert.match(host, /^http:\/\/127\.0\.0\.1:[0-9]+$/)
assert.ok(token)
for (const SDK of [V5, V6]) {
    const client = new SDK(token, { host, disableGeoip: true, fetchRetryCount: 0 })
    try {
        const selected = await client.getAllFlagsAndPayloads('matching_distinct_id', {
            personProperties: { email: 'a@b.com' },
            flagKeys: ['flag1', 'variant'],
        })
        assert.deepEqual(selected.featureFlags, { flag1: true, variant: 'test' })
        assert.deepEqual(selected.featureFlagPayloads.variant, { count: 5 })
        const other = await client.getAllFlagsAndPayloads('not_matching_distinct_id', {
            personProperties: { email: 'a@x.com' },
            flagKeys: ['flag1'],
        })
        assert.deepEqual(other.featureFlags, { flag1: false })
    } finally {
        await client.shutdown()
    }
}
console.log('PASS  Node SDK v5 and v6 remote evaluation, request properties, flag selection, variants and payloads')
