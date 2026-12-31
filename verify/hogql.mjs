import assert from 'node:assert/strict'

// posthog/hogql_queries/test/test_hogql_query_runner.py
export async function verifyHogQL(post, token) {
    const batch = Array.from({length:10}, (_,i) => ({
        distinct_id:'id-' + i, event:'clicky-' + i, properties:{channel:i%2 ? 'organic' : "O'Brien"},
    }))
    assert.equal((await post('/batch/', {api_key:token,batch})).status,200)
    const run = async (query, options={}, status=200) => {
        const response = await post('/api/projects/1/query/', {query:{ kind:'HogQLQuery',query,...options }})
        const text = await response.text()
        assert.equal(response.status,status,query+': '+text)
        return JSON.parse(text)
    }
    const counted = await run('select count(event) from events')
    assert.deepEqual(counted.results,[[10]])
    assert.equal(counted.hasMore,false)
    assert.equal(counted.limit,100)
    const exact = await run('select event from events limit 5',{limit:500})
    assert.equal(exact.results.length,5)
    assert.ok(!('hasMore' in exact))
    const page = await run('select event from events order by event',{limit:2,offset:2})
    assert.equal(page.hasMore,true)
    assert.deepEqual(page.results,[['clicky-2'],['clicky-3']])
    const match = await run('select count(event) from events where event={e}',{values:{e:'clicky-3'}})
    assert.deepEqual(match.results,[[1]])
    const mask = await run('select count(event) from events where {filters}', {
        filters: { properties: [{ type: 'hogql', key: "event='clicky-3'" }] },
    })
    assert.deepEqual(mask.results, [[1]])
    const variable = await run('select count(event) from events where event = {variables.e} and {filters}', {
        variables: { 'variable-id': { code_name: 'e', variableId: 'variable-id', value: 'clicky-3' } },
        filters: { dateRange: {date_from: '-7d'} },
    })
    assert.deepEqual(variable.results, [[1]])
    assert.deepEqual((await run('select count(distinct person_id) from events')).results, [[10]])
    const groups = await run('select properties.channel as channel, count(distinct distinct_id) as users from events group by channel order by channel')
    assert.deepEqual(groups.columns,['channel','users'])
    assert.deepEqual(groups.results,[["O'Brien",5],['organic',5]])
    const escaped = await run("select count(*) from events where properties.channel = 'O''Brien'")
    assert.deepEqual(escaped.results,[[5]])
    await run('select event from events; select 1',{},400)
    await run('select event from another_table',{},400)
    console.log('PASS  HogQL event counts, limits, offset, placeholders, grouping, rejection')
}
