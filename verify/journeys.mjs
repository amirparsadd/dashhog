import assert from 'node:assert/strict'

// products/product_analytics/backend/hogql_queries/{lifecycle,paths,funnels}/test
export async function verifyJourneys(post, token) {
    const batch = []
    function add(distinct_id, event, timestamp, properties = {}) {
        batch.push({ distinct_id, event, timestamp, properties })
    }
    const node = event => ({ kind: 'EventsNode', event })
    const run = async query => {
        const response = await post('/api/projects/1/query/', { query })
        const text = await response.text()
        assert.equal(response.status, 200, query.kind + ': ' + text)
        return JSON.parse(text)
    }
    // test_lifecycle_trend
    const days = [[11, 12, 13, 15, 17, 19], [9, 12], [12], [15]]
    days.forEach((dates, i) => dates.forEach(day =>
        add('life-' + i, 'life-test', '2020-01-' + String(day).padStart(2, '0') + 'T12:00:00Z')))
    // test_current_url_paths_and_logic with the same resolved actor for both IDs
    for (const [actor, times] of [
        ['path-a', [[21, '/'], [28, '/about']]],
        ['path-b', [[21, '/'], [28, '/pricing'], [29, '/about']]],
        ['path-c', [[21, '/pricing'], [28, '/']]],
        ['path-d', [[21, '/'], [28, '/pricing']]],
    ]) {
        for (const [minute, url] of times) {
            add(actor, '$pageview', '2012-01-14T03:' + minute + ':34Z', { $current_url: url })
        }
    }
    // test_basic_funnel_default_funnel_days
    add('signup-a', 'user signed up', '2020-01-02T14:00:00Z')
    add('signup-a', 'paid', '2020-01-10T14:00:00Z')
    for (const [i, name] of ['alpha', 'alpha', 'interruption', 'beta'].entries()) {
        add('strict-a', name, '2020-01-03T01:00:0' + i + 'Z')
    }
    // test_funnel_with_optional_steps
    for (const sequence of ['1','123','13','12345','1235','134','1345','135']) {
        for (const step of sequence) add('optional-' + sequence, 'step' + step, '2012-01-15T00:0' + step + ':00Z')
    }
    // test_funnel_exclusion_no_end_event
    for (const [actor, events] of [
        ['one', [['enter', '01T01:00'], ['finish', '01T02:00']]],
        ['two', [['enter', '01T03:00'], ['x', '01T03:30'], ['finish', '01T04:00']]],
        ['three', [['enter', '01T05:00'], ['x', '01T06:00']]],
        ['four', [['enter', '01T07:00'], ['x', '02T08:00']]],
    ]) {
        for (const [name, time] of events) add('excluded-' + actor, name, '2021-05-' + time + ':00Z')
    }
    // test_lifecycle_trend_weeks_sunday and test_lifecycle_trend_months
    for (const [i, dates] of [['02-01','02-05','02-10','02-15','02-27','03-02'],['02-11','02-18'],['02-12'],['02-27']].entries()) {
        for (const date of dates) add('weekly-' + i, 'weekly-life', '2020-' + date + 'T12:00:00Z')
    }
    for (const [i, dates] of [['2020-01-11','2020-02-12','2020-03-13','2020-05-15','2020-07-17','2020-09-19'],
        ['2019-12-09','2020-02-12'],['2020-02-12'],['2020-05-15']].entries()) {
        for (const date of dates) add('monthly-' + i, 'monthly-life', date + 'T12:00:00Z')
    }
    for (const [actor, channel] of [['a', "test'123"], ['b','organic'], ['c','organic']]) {
        add('break-' + actor,'start-checkout','2024-03-22T13:46:00Z', { channel })
        add('break-' + actor,'complete-checkout','2024-03-22T13:47:00Z', { channel: 'paid' })
    }
    // test_funnel_with_optional_steps_same_event
    for (const [actor, length] of [1, 2, 3, 3].entries()) {
        for (let i = 0; i < length; i++) {
            add('same-' + actor, 'same_event', '2012-01-15T00:0' + i + ':00Z',
                actor === 3 && i === 1 ? { $current_url: 'url' } : {})
        }
    }
    // test_funnel_exclusion_multiple_possible_no_end_event{1,2,3}, test_excluded_completion
    for (const [actor, timeline] of [
        [[0,'begin'], [1,'block'], [31,'begin']],
        [[0,'begin'], [31,'begin'], [32,'block']],
        [[0,'begin'], [1,'begin'], [2,'block']],
        [[0,'begin'], [11,'block'], [12,'begin'], [13,'block'], [14,'done']],
        [[0,'begin'], [1,'block'], [2,'begin'], [4,'done']],
        [[0,'begin'], [1,'block'], [2,'done']],
    ].entries()) {
        for (const [second, event] of timeline) {
            add('retry-' + actor, event, '2021-05-01T00:00:' + String(second).padStart(2, '0') + 'Z',
                { attempt: actor, blocked: actor !== 5 })
        }
    }
    // test_multiple_events_same_timestamp_exclusions
    for (const [i, name] of [[0,'first'],[1,'forbidden'],[1,'second'],[1,'third'],[2,'fourth']]) {
        add('ties', name, '2024-01-10T12:0' + i + ':00Z')
    }
    // test_breakdown_step_attributions
    for (const [i, [step, browser]] of [[1,'Chrome'],[2,'Safari'],[2,'Chrome'],[3,'Chrome']].entries()) {
        add('browsers', 'browser-' + step, '2021-05-01T00:00:0' + i + 'Z', { $browser: browser, version: 5 })
    }
    // test_path_replacements_apply_capture_group_backreference_alias, with query-local rules
    for (const [i, url] of ['/merchant/123/dashboard/?a=1', '/merchant/123/orders', '/merchant/456/orders', '/cart'].entries()) {
        add('merchant', '$pageview', '2012-01-16T03:0' + i + ':00Z', { $current_url: url })
    }
    // test_hogql_aggregation and test_group_node_basic
    for (const [actor, session, steps] of [['one','1',3], ['one','2',2], ['two','3',1]]) {
        for (let i = 0; i < steps; i++) {
            add('sessions-' + actor, ['join','cart','order'][i], '2024-01-01T0' + session + ':0' + i + ':00Z',
                { $session_id: session, $group_0: 'customers' })
        }
    }
    for (const [i, event] of ['$pageview', '$pageleave', null].entries()) {
        if (event) add('or-' + i, event, '2024-01-01T10:00:00Z')
        add('or-' + i, '$checkout', '2024-01-01T11:00:00Z')
    }
    // test_total_median_conversion_time
    for (const [i, time] of ['01:40', '03:20', '15:00', null].entries()) {
        add('median-' + i, 'visit', '2024-03-01T12:00:00Z', { $browser: i < 2 ? 'Chrome' : 'Safari' })
        if (time) add('median-' + i, 'signup', '2024-03-01T12:' + time + 'Z')
    }
    // test_advanced_funnel_exclusions_between_steps
    for (const [actor, sequence] of ['12x3x4x5', '123x4x5', '1x234x5'].entries()) {
        for (const [i, step] of [...sequence].entries()) {
            add('range-' + actor, 'range-' + step, '2021-05-01T10:0' + i + ':00Z')
        }
    }
    // funnel-udf/src/steps.rs::optional_step_matches_do_not_change_counts
    const tiedCases = [
        { steps: 'ABB', optional: [2], events: 'ABA', counts: [1,1,1] },
        { steps: 'ABBB', optional: [2,3], events: 'ABA', counts: [1,1,1,1] },
        { steps: 'ABCB', optional: [2], events: 'ABC', counts: [1,1,1,1] },
        { steps: 'ABB', optional: [], events: 'ABA', counts: [1,1,0] },
    ]
    for (const [i, { events }] of tiedCases.entries()) {
        for (const [j, event] of [...events].entries()) {
            add('tie-' + i, 'tie-' + i + event, '2021-05-01T11:00:0' + (j === 0 ? 1 : 2) + 'Z')
        }
    }
    for (const [i, sequence] of ['AXC','ABXC','AC','ABC'].entries()) {
        for (const [j, event] of [...sequence].entries()) {
            add('skip-' + i, 'skip-' + event, '2021-05-01T12:00:0' + j + 'Z')
        }
    }
    assert.equal((await post('/batch/', { api_key: token, batch })).status, 200)
    const life = await run({ kind: 'LifecycleQuery', series: [node('life-test')], interval: 'day',
        dateRange: { date_from: '2020-01-12T00:00:00Z', date_to: '2020-01-19T00:00:00Z' } })
    assert.deepEqual(Object.fromEntries(life.results.map(x => [x.status, x.data])), {
        dormant: [0,-2,-1,0,-2,0,-1,0],
        new: [1,0,0,1,0,0,0,0],
        resurrecting: [1,0,0,1,0,1,0,1],
        returning: [1,1,0,0,0,0,0,0],
    })
    const paths = { kind: 'PathsQuery', pathsFilter: { includeEventTypes: ['$pageview'] },
        dateRange: { date_from: '2012-01-14', date_to: '2012-01-14' } }
    const edges = (await run(paths)).results
    assert.deepEqual(edges.map(e => [e.source, e.target, e.value, e.average_conversion_time]), [
        ['1_/', '2_/pricing', 2, 420000], ['1_/', '2_/about', 1, 420000],
        ['1_/pricing', '2_/', 1, 420000], ['2_/pricing', '3_/about', 1, 60000],
    ])
    const bounded = await run({ ...paths, pathsFilter: { ...paths.pathsFilter, startPoint: '/pricing/', endPoint: '/about' } })
    assert.deepEqual(bounded.results.map(e => [e.source, e.target]), [['1_/pricing', '2_/about']])
    const cleaned = await run({ ...paths, dateRange: {date_from: '2012-01-16', date_to: '2012-01-16'},
        pathsFilter: { ...paths.pathsFilter, stripQueryString: true, pathReplacements: false,
            localPathCleaningFilters: [{regex: '/merchant/(\\d+)/(\\w+)', alias: '/m/\\1/\\2'}],
            pathGroupings: ['/m/*/orders'] } })
    assert.deepEqual(cleaned.results.map(e => [e.source, e.target, e.average_conversion_time]), [
        ['1_/m/123/dashboard', '2_/m/*/orders', 120000], ['2_/m/*/orders', '3_/cart', 60000],
    ])
    const funnel = { kind: 'FunnelsQuery', series: [node('user signed up'), node('paid')],
        dateRange: { date_from: '2020-01-01', date_to: '2020-01-14' } }
    const empty = await run({ ...funnel, series: ['missing1', 'missing2'].map(node) })
    assert.deepEqual(empty.results.map(x => x.count), [0,0])
    assert.equal(empty.total_median_conversion_time, null)
    const response = await run(funnel)
    assert.deepEqual(response.results.map(x => [x.name, x.count, x.average_conversion_time]), [['user signed up', 1, null], ['paid', 1, 691200]])
    assert.equal(response.total_median_conversion_time, 691200)
    const limited = await run({ ...funnel, funnelsFilter: { funnelWindowInterval: 7 } })
    assert.equal(limited.results[1].count, 0)
    assert.equal(limited.results[1].median_conversion_time, null)
    const repeat = { ...funnel, series: ['alpha', 'alpha', 'beta'].map(node) }
    assert.deepEqual((await run(repeat)).results.map(x => x.count), [1,1,1])
    assert.deepEqual((await run({ ...repeat, funnelsFilter: { funnelOrderType: 'strict' } })).results.map(x => x.count), [1,1,0])
    const reversed = { ...funnel, series: ['beta', 'alpha', 'alpha'].map(node) }
    const unordered = await run({ ...reversed, funnelsFilter: { funnelOrderType: 'unordered' } })
    assert.deepEqual(unordered.results.map(x => x.count), [1,1,1])
    assert.equal(unordered.results[2].name, 'Completed 3 steps')
    assert.equal(unordered.total_median_conversion_time, 3)
    const restricted = await run({ ...funnel, dateRange: { ...funnel.dateRange, daysOfWeek: [4] } })
    assert.deepEqual(restricted.results.map(x => x.count), [1,0])
    const optional = await run({ kind: 'FunnelsQuery', dateRange: {date_from: '2012-01-15',date_to: '2012-01-15'},
        series: [1,2,3,4,5].map(i => ({ ...node('step' + i), optionalInFunnel: i % 2 === 0 })) })
    assert.deepEqual(optional.results.map(x => x.count), [8,3,7,3,4])
    // Rust collects only required-step timing deltas, in order.
    assert.deepEqual(optional.results.map(x => x.average_conversion_time), [null,120,120,null,null])
    assert.equal(optional.total_median_conversion_time, null)
    for (const [from, to, count] of [[0,1,2], [1,2,2], [2,3,1], [3,4,0], [1,3,1]]) {
        const response = await run({ kind: 'FunnelsQuery', dateRange: {date_from: '2021-05-01', date_to: '2021-05-14'},
            series: [1,2,3,4,5].map(i => node('range-' + i)), funnelsFilter: { exclusions: [
                { kind: 'FunnelExclusionEventsNode', event: 'range-x', funnelFromStep: from, funnelToStep: to },
            ] } })
        assert.deepEqual(response.results.map(x => x.count), Array(5).fill(count))
    }
    const excluded = await run({ kind: 'FunnelsQuery', dateRange: {date_from: '2021-05-01',date_to: '2021-05-14'},
        series: ['enter','finish'].map(node), funnelsFilter: {funnelWindowInterval: 1, exclusions: [
            {kind:'FunnelExclusionEventsNode',event:'x',funnelFromStep:0,funnelToStep:1},
        ]}})
    assert.deepEqual(excluded.results.map(x => x.count), [2,1])
    const same = await run({ kind: 'FunnelsQuery', dateRange: { date_from: '2012-01-15', date_to: '2012-01-15' },
        series: [node('same_event'), { ...node('same_event'), optionalInFunnel: true },
            { ...node('same_event'), properties: [{ type: 'event', key: '$current_url', value: 'url' }] }, node('same_event')] })
    assert.deepEqual(same.results.map(x => x.count), [4,2,1,1])
    const exclusion = { kind: 'FunnelExclusionEventsNode', event: 'block', funnelFromStep: 0, funnelToStep: 1,
        properties: [{ type: 'event', key: 'blocked', value: true }] }
    const retry = { kind: 'FunnelsQuery', dateRange: { date_from:'2021-05-01', date_to:'2021-05-01' },
        series: ['begin','done'].map(node), funnelsFilter: { funnelWindowInterval: 10,
            funnelWindowIntervalUnit: 'second', exclusions: [exclusion] } }
    for (const [attempt, counts] of [[1,0],[1,0],[0,0],[0,0],[1,1],[1,1]].entries()) {
        const response = await run({ ...retry, properties: [{ type: 'event', key: 'attempt', value: attempt }] })
        assert.deepEqual(response.results.map(x => x.count), counts, 'attempt ' + attempt)
    }
    const ties = await run({ kind: 'FunnelsQuery', dateRange: { date_from: '2024-01-10', date_to: '2024-01-12' },
        series: ['first','second','third','fourth'].map(node),
        funnelsFilter: { exclusions: [{ ...exclusion, event: 'forbidden', properties: [] }] } })
    assert.deepEqual(ties.results.map(x => x.count), [1,1,1,1])
    for (const [i, { steps, optional, counts }] of tiedCases.entries()) {
        const series = [...steps].map((event, index) => ({
            ...node('tie-' + i + event), optionalInFunnel: optional.includes(index + 1),
        }))
        for (const funnelOrderType of ['ordered', 'strict']) {
            const response = await run({ ...retry, series, funnelsFilter: { funnelOrderType } })
            assert.deepEqual(response.results.map(x => x.count), counts, 'tied case ' + i + ' ' + funnelOrderType)
        }
    }
    const skipped = await run({ ...retry, series: [node('skip-A'), { ...node('skip-B'), optionalInFunnel: true }, node('skip-C')],
        funnelsFilter: { exclusions: [{ kind: 'EventsNode', event: 'skip-X', funnelFromStep: 1, funnelToStep: 2 }] } })
    assert.deepEqual(skipped.results.map(x => x.count), [2,1,2])
    const browser = { kind: 'FunnelsQuery', series: [1,2,3].map(step => node('browser-' + step)),
        dateRange: retry.dateRange, breakdownFilter: { breakdown: ['$browser', 'version'] } }
    const middle = await run({ ...browser, funnelsFilter: { breakdownAttributionType: 'step', breakdownAttributionValue: 1 } })
    assert.deepEqual(middle.results.map(row => [row[0].breakdown, row.map(x => x.count), row[1].average_conversion_time]), [
        [['Chrome','5'], [1,1,1], 2], [['Safari','5'], [1,1,1], 1],
    ])
    const all = await run({ ...browser, funnelsFilter: { breakdownAttributionType: 'all_events' } })
    assert.deepEqual(all.results.map(row => [row[0].breakdown, row.map(x => x.count)]), [[['Chrome','5'], [1,1,1]]])
    const session = { kind: 'FunnelsQuery', series: ['join','cart','order'].map(node),
        dateRange: { date_from: '2024-01-01', date_to: '2024-01-02' } }
    for (const [field, counts] of [['properties.$session_id',[3,2,1]], ['distinct_id',[2,1,1]], ['person_id',[2,1,1]]]) {
        const response = await run({ ...session, funnelsFilter: { funnelAggregateByHogQL: field } })
        assert.deepEqual(response.results.map(x => x.count), counts)
    }
    const group = await run({ ...session, aggregation_group_type_index: 0 })
    assert.deepEqual(group.results.map(x => x.count), [1,1,1])
    const union = await run({ ...session, series: [
        { kind: 'GroupNode', operator: 'OR', nodes: ['$pageview', '$pageleave'].map(node) }, node('$checkout')] })
    assert.deepEqual(union.results.map(x => [x.name, x.count]), [['$pageview, $pageleave',2], ['$checkout',2]])
    const metadata = await run({ ...session, breakdownFilter: { breakdown_type: 'event_metadata', breakdown: 'distinct_id' } })
    assert.deepEqual(metadata.results.map(row => [row[0].breakdown, row.map(x => x.count)]),
        [[['sessions-one'],[1,1,1]], [['sessions-two'],[1,0,0]]])
    const median = { kind: 'FunnelsQuery', series: ['visit','signup'].map(node),
        dateRange: { date_from: '2024-02-17', date_to: '2024-03-18' } }
    assert.equal((await run(median)).total_median_conversion_time, 200)
    assert.equal((await run({ ...median, breakdownFilter: { breakdown: '$browser' } })).total_median_conversion_time, 200)
    const channel = { kind: 'FunnelsQuery', dateRange: { date_from:'2024-03-22', date_to:'2024-03-22' },
        series: ['start-checkout','complete-checkout'].map(node), breakdownFilter: {breakdown:'channel'} }
    const split = await run(channel)
    assert.deepEqual(split.results.map(x => [x[1].breakdown_value[0],x[1].count]), [['organic',2],["test'123",1]])
    assert.equal(split.total_median_conversion_time,60)
    const boxed = await run({ ...channel, breakdownFilter: { breakdown: ['channel'] } })
    assert.deepEqual(boxed.results, split.results)
    const byStep = await run({ ...channel, funnelsFilter: { breakdownAttributionType: 'step', breakdownAttributionValue: 1 } })
    assert.deepEqual(byStep.results.map(x => [x[1].breakdown_value[0], x[1].count]), [['paid', 3]])
    const last = await run({...channel, funnelsFilter: {breakdownAttributionType:'last_touch'}})
    assert.deepEqual(last.results.map(x => [x[1].breakdown_value[0],x[1].count]), [['paid',3]])
    const other = await run({ ...channel, breakdownFilter: { breakdown: 'channel', breakdown_limit: 1 } })
    assert.deepEqual(other.results.map(x => [x[1].breakdown_value[0],x[1].count]), [['organic',2],['Other',1]])
    // test_lifecycle_interval_boundary_filtering, test_days_of_week_is_ignored
    const boundary = { kind: 'LifecycleQuery', series: [node('life-test')],
        dateRange: { date_from: '2020-01-14', date_to: '2020-01-19', daysOfWeek: [1] } }
    const midWeek = await run({ ...boundary, interval: 'week' })
    assert.equal(midWeek.resolved_date_range.read_from, '2020-01-05T00:00:00Z')
    assert.deepEqual(midWeek.results[0].labels, ['14–18 Jan', '19-Jan-2020'])
    assert.deepEqual(midWeek.results.map(x => x.data), [[2,0],[2,1],[0,0],[0,-3]])
    const midMonth = await run({ ...boundary, interval: 'month' })
    assert.equal(midMonth.resolved_date_range.read_from, '2019-12-01T00:00:00Z')
    assert.deepEqual(midMonth.results[0].labels, ['Jan 2020'])
    assert.deepEqual(midMonth.results.map(x => x.data), [[4],[0],[0],[0]])
    const weekly = await run({kind:'LifecycleQuery',interval:'week',series:[node('weekly-life')],
        dateRange:{date_from:'2020-02-05',date_to:'2020-03-09'}})
    assert.deepEqual(weekly.results[0].days,['2020-02-02','2020-02-09','2020-02-16','2020-02-23','2020-03-01','2020-03-08'])
    assert.deepEqual(weekly.results.map(x => x.data), [[0,2,0,1,0,0],[1,1,1,0,1,0],[0,0,0,1,0,0],[0,0,-2,-1,-1,-1]])
    const monthly = await run({kind:'LifecycleQuery',interval:'month',series:[node('monthly-life')],
        dateRange:{date_from:'2020-02-01',date_to:'2020-09-01'}})
    assert.deepEqual(monthly.results.map(x => x.data), life.results.map(x => x.data))
    const hourly = await run({kind:'LifecycleQuery',interval:'hour',series:[node('life-test')],
        dateRange:{date_from:'2020-01-11T11:30:00Z',date_to:'2020-01-11T13:00:00Z'}})
    assert.deepEqual(hourly.results[0].data,[0,1,0])
    assert.deepEqual(hourly.results[3].data,[0,0,-1])
    assert.deepEqual(hourly.results[0].labels, ['11-Jan 11:00', '11-Jan 12:00', '11-Jan 13:00'])
    assert.deepEqual(hourly.resolved_date_range, { date_from: '2020-01-11T11:30:00Z',
        date_to: '2020-01-11T13:00:00Z', read_from: '2020-01-11T10:00:00Z' })
    const exact = await run({ ...boundary, interval: 'hour', dateRange: { explicitDate: true,
        date_from: '2020-01-11T13:30:00+02:00', date_to: '2020-01-11T15:00:00+02:00' } })
    assert.deepEqual(exact.results[0].days, ['2020-01-11 12:00:00', '2020-01-11 13:00:00'])
    assert.deepEqual(exact.results[0].data, [1,0])
    assert.deepEqual(exact.resolved_date_range, hourly.resolved_date_range)
    const precise = await run({ ...channel, dateRange: { explicitDate: true, date_from: '2024-03-22 13:46:00',
        date_to: '2024-03-22 13:46:59' } })
    assert.deepEqual(precise.results.map(row => row.map(x => x.count)), [[2,0],[1,0]])
    assert.equal(precise.total_median_conversion_time, null)
    const recent = await run({ ...boundary, interval: 'hour', dateRange: { date_from: '-24h' } })
    assert.equal(recent.results[0].days.length, 25)
    assert.equal(Date.parse(recent.resolved_date_range.date_to) - Date.parse(recent.resolved_date_range.date_from), 25 * 3600000 - 1)
    console.log('PASS  Hourly, weekly and monthly Lifecycle, optional steps, exclusions, event breakdowns')
    console.log('PASS  ClickHouse Lifecycle states, Paths edges, ordered, unordered and strict Funnels with repeated steps')
}
