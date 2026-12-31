"""Experiment lifecycle and exposure isolation on the native stack."""
from http.client import HTTPConnection
import json
import math
from pathlib import Path
import sys
import tempfile

sys.dont_write_bytecode = True
from stack import ME, App, Stack, check, http


def inference(app, send, base):
    # Reconstruct the integer sample moments in stats/tests/test_bayesian.py
    # (100, 500, 2550) and (100, 550, 3050) from individual events.
    variants = [{'key': key, 'split_percent': 25} for key in ('test', 'control', 'missing', 'excluded')]
    draft = send('POST', base, {
        'name': 'Inference', 'feature_flag_key': 'inference',
        'feature_flag': {'filters': {'multivariate': {'variants': variants}}},
        'excluded_variants': ['excluded'],
    }, 201)
    detail = base + str(draft['id']) + '/'
    send('POST', detail + 'launch/', {})
    for arm, counts in [('control', [4] * 25 + [5] * 50 + [6] * 25), ('test', [5] * 50 + [6] * 50)]:
        batch = []
        for i, count in enumerate(counts):
            actor = f'inference-{arm}-{i}'
            batch.append({'event': '$feature_flag_called', 'distinct_id': actor,
                          'properties': {'$feature_flag': 'inference', '$feature_flag_response': arm}})
            if i == 0:
                batch.append({'event': '$identify', 'distinct_id': actor + '-known',
                              'properties': {'$anon_distinct_id': actor}})
                actor += '-known'
            batch.extend({'event': 'purchase', 'distinct_id': actor} for _ in range(count))
            if count == 6:
                batch.extend({'event': 'renew', 'distinct_id': actor} for _ in range(2))
        for start in range(0, len(batch), 100):
            app.request('/batch/', {'api_key': app.token, 'batch': batch[start:start + 100]}, auth='')

    metric = {'metric_type': 'mean', 'source': {'kind': 'EventsNode', 'event': 'purchase', 'math': 'total'}}
    query = {'query': {'kind': 'ExperimentQuery', 'experiment_id': draft['id'], 'metric': metric}}
    path = '/api/environments/1/query/'

    def compare(config, probability, lower, upper, significant):
        send('PATCH', detail, {'stats_config': config})
        response = send('POST', path, query)
        baseline = config.get('baseline_variant_key', 'control')
        check(response['baseline']['key'] == baseline and response['baseline']['validation_failures'] == [], str(response))
        variant, missing = response['variant_results']
        check(variant['key'] == ('test' if baseline == 'control' else 'control'), str(response))
        check(variant['number_of_samples'] == 100 and not variant['validation_failures'], str(variant))
        check(missing['key'] == 'missing' and missing['number_of_samples'] == 0, str(missing))
        check(missing['validation_failures'] == ['not-enough-exposures'], str(missing))
        frequentist = config.get('method') == 'frequentist'
        method = 'frequentist' if frequentist else 'bayesian'
        value, interval = ('p_value', 'confidence_interval') if frequentist else ('chance_to_win', 'credible_interval')
        check(variant['method'] == missing['method'] == method, str(response))
        check(missing[value] is None and missing[interval] is None and missing['significant'] is None, str(missing))
        check(variant['significant'] is significant, str(variant))
        check(math.isclose(variant[value], probability, rel_tol=1e-10, abs_tol=1e-14), str(variant))
        check(len(variant[interval]) == 2, str(variant))
        for actual, expected in zip(variant[interval], [lower, upper]):
            check(math.isclose(actual, expected, rel_tol=1e-10, abs_tol=1e-11), str(variant))
        return variant

    result = compare({}, 0.9999999628141093, 0.06357131060846077, 0.13642868939153924, True)
    check(result['sum'] == 550 and result['sum_squares'] == 3050, str(result))
    compare({'method': 'frequentist'}, 2.3165294060767394e-7, 0.06332222031656197, 0.13667777968343803, True)
    compare({'method': 'frequentist', 'frequentist': {'sequential_testing_enabled': True}},
            0.035095957860115275, 0.00521006553277252, 0.19478993446722748, True)
    metric['threshold'] = 5.5
    compare({}, 0.9937903346742238, 0.21601440618397838, 1.7839855938160216, True)
    compare({'method': 'frequentist'}, 0.013248163197180807, 0.21109400772414388, 1.7889059922758561, True)
    compare({'method': 'frequentist', 'frequentist': {'sequential_testing_enabled': True}},
            0.5405657379231263, -1.0399839879589776, 3.0399839879589776, False)

    del metric['threshold']
    metric['source'].update(event='renew', math='dau')
    compare({'method': 'unknown', 'bayesian': []}, 0.9935672093527219, 0.21206483159644962, 1.7879351684035503, True)
    compare({'baseline_variant_key': 'test', 'bayesian': {'difference_type': 'ABSOLUTE', 'ci_level': 0.9}},
            8.471960109685317e-5, -0.3593449393861511, -0.14065506061384897, True)
    options = {'difference_type': 'ABSOLUTE', 'alpha': '0.1'}
    config = {'method': 'frequentist', 'baseline_variant_key': 'test', 'frequentist': options}
    compare(config, 0.00022423341693666998, -0.359869490505039, -0.14013050949496095, True)
    options.update(sequential_testing_enabled=True, sequential_tuning_parameter=1000)
    compare(config, 0.028970102124614275, -0.45712142782727905, -0.04287857217272095, True)

    metric['threshold'] = 2
    zero = send('POST', path, query)
    check(zero['baseline']['validation_failures'] == ['baseline-mean-is-zero'], str(zero))
    check(zero['variant_results'][0]['p_value'] is None, str(zero))
    del metric['threshold']
    send('PATCH', detail, {'stats_config': {'frequentist': {'alpha': 0}, 'method': 'frequentist'}})
    send('POST', path, query, 400)
    send('PATCH', detail, {'stats_config': {'baseline_variant_key': 'excluded'}})
    check(send('POST', path, query, 400)['code'] == 'no_data', 'excluded baseline')
    send('PATCH', detail, {'stats_config': {'baseline_variant_key': 'missing'}})
    empty = send('POST', path, query)
    check(empty['baseline']['validation_failures'] == ['not-enough-exposures', 'baseline-mean-is-zero'], str(empty))
    check(all(v['chance_to_win'] is None for v in empty['variant_results']), str(empty))
    print('PASS experiment Bayesian, fixed-horizon and sequential inference')


def run(stack, binary):
    stack.postgres(('alpha',))
    stack.clickhouse()
    app = App(stack, binary, 'alpha')
    app.start()

    def send(method, path, data, status=200):
        client = HTTPConnection('127.0.0.1', app.port, timeout=10)
        try:
            client.request(method, path, json.dumps(data), {
                'Authorization': 'Bearer ' + app.admin, 'Content-Type': 'application/json'})
            response = client.getresponse()
            body = response.read()
            check(response.status == status, f'{method} {path}: {response.status} {body}, expected {status}')
            return json.loads(body) if body else None
        finally:
            client.close()

    org = app.request(ME)['organization']['id']
    other = send('POST', f'/api/organizations/{org}/projects/', {'name': 'Second'}, 201)
    base = '/api/projects/1/experiments/'
    foreign = f"/api/environments/{other['id']}/experiments/"
    app.request(base, auth='', expected=401)
    payload = {'name': 'Signup', 'feature_flag_key': 'signup',
               'metrics': [{'kind': 'ExperimentMetric', 'source': {'kind': 'EventsNode', 'event': 'paid', 'math':'dau'}}]}
    variants = [{'key': 'Control', 'split_percent': 30}, {'key': 'test', 'split_percent': 60}]
    payload['feature_flag'] = {'filters': {'multivariate': {'variants': variants}}}
    send('POST', base, payload, 400)
    variants[1]['split_percent'] = 70
    draft = send('POST', base, payload, 201)
    check(not draft['feature_flag']['active'] and draft['parameters']['feature_flag_variants'][0]['key']=='control', 'draft')
    send('POST', foreign, payload, 201)
    detail = base + str(draft['id']) + '/'
    send('POST', foreign + str(draft['id']) + '/launch/', {}, 404)
    check(app.request(base)['count']==1, 'list isolation')

    def action(name, data=None, expected=200):
        return send('POST', detail + name + '/', data or {}, expected)

    def enabled():
        flags = app.request('/flags/', {'api_key': app.token, 'distinct_id': 'a'}, auth='')
        return flags['featureFlags'].get('signup')

    check(app.request(base+'?search=ign&status=draft')['count']==1, 'draft search')
    check(app.request(base+'?status=running')['count']==0, 'running search')
    send('PATCH', detail, {'feature_flag':{'filters':{'groups':[{'rollout_percentage':101}]}}}, 400)
    send('PATCH', detail, {'name':'Updated'}, 200)
    app.service.stop()
    app.service.start()
    app.service.ready(lambda: http(app.port, "/_ready", timeout=2)[0] == 200)
    check(app.request(detail)['name']=='Updated', 'restart')
    action('pause', expected=400)
    action('launch')
    check(enabled() in ('control','test'), 'flag activation')
    action('launch', expected=400)
    action('pause')
    check(not enabled(), 'paused')
    action('resume')
    action('archive', expected=400)
    for token in [app.token, other['api_token']]:
        def exposure(actor, arm):
            return {'event': '$feature_flag_called', 'distinct_id': actor,
                    'properties': {'$feature_flag': 'signup', '$feature_flag_response': arm}}
        batch = [exposure('a','control'), exposure('b','test'), exposure('c','test'), exposure('c','control'),
                 {'event': 'paid', 'distinct_id': 'b'}, {'event': 'paid', 'distinct_id': 'b'}]
        if token != app.token:
            batch.append(exposure('foreign','test'))
        app.request('/batch/', {'api_key': token, 'batch': batch}, auth='')
    rows = send('GET', detail + 'results/', {})['variants']
    check(rows == [{'key':'control','number_of_samples':1,'sum':0,'sum_squares':0},
                   {'key':'test','number_of_samples':1,'sum':1,'sum_squares':1}], str(rows))
    query = {'query': {'kind':'ExperimentQuery','experiment_id':draft['id'],
                       'metric':{'metric_type':'mean','source':{'kind':'EventsNode','event':'paid','math':'total'}}}}
    send('POST', '/api/projects/1/query/', {'query': {'kind': 'ExperimentQuery', 'experiment_id': draft['id']}}, 400)
    report = send('POST', '/api/projects/1/query/', query)
    check(report['baseline'] == dict(rows[0], validation_failures=['not-enough-exposures', 'baseline-mean-is-zero']), str(report))
    check(report['variant_results'] == [dict(rows[1], sum=2, sum_squares=4, method='bayesian',
          validation_failures=['not-enough-exposures'], chance_to_win=None, credible_interval=None, significant=None)], str(report))
    send('POST', f"/api/projects/{other['id']}/query/", query, 400)
    metric = query['query']['metric']
    metric.update(threshold=2, conversion_window=1, conversion_window_unit='day')
    check(send('POST', '/api/projects/1/query/', query)['variant_results'][0]['sum']==1, 'threshold')
    metric['source']['properties']=[{'type':'event','key':'plan','value':'premium','operator':'exact'}]
    check(send('POST', '/api/projects/1/query/', query)['variant_results'][0]['sum']==0, 'filtered mean')
    action('ship_variant', {'variant_key':'missing'}, 400)
    action('end')
    action('ship_variant', {'variant_key':'test','release_to_everyone':True})
    check(enabled()=='test', 'shipped winner')
    check(action('archive', {'disable_feature_flag': True})['feature_flag']['archived'], 'archive')
    check(not action('unarchive')['feature_flag']['active'], 'unarchive')
    check(action('reset')['start_date'] is None, 'reset')
    send('DELETE', detail, {}, 204)
    app.request(detail, expected=404)
    print('PASS experiments, flags and exposure results')
    inference(app, send, base)


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-experiments-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
