"""Experiment lifecycle and exposure isolation on the native stack."""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile

sys.dont_write_bytecode = True
from stack import ME, App, Stack, check, http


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
    report = send('POST', '/api/projects/1/query/', query)
    check(report['baseline']==rows[0] and report['variant_results'][0]['sum_squares']==4, str(report))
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
if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-experiments-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
