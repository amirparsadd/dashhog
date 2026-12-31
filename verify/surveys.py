"""SurveyViewSet and get_surveys_response cases from products/surveys/backend/api/test/test_survey.py."""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile

sys.dont_write_bytecode = True
from stack import App, Stack, check, http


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
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}')
            return json.loads(body) if body else None
        finally:
            client.close()

    from uuid import uuid4
    root = '/api/projects/1/surveys/'
    sdk = '/api/surveys/?token=' + app.token
    app.request(root, auth='', expected=401)
    data = {'name': 'Notebooks beta release survey', 'type': 'popover',
            'description': 'Get feedback on the new notebooks feature',
            'questions': [{'type': 'open', 'question': 'What do you think of the new notebooks feature?'}],
            'targeting_flag_filters': None}
    send('POST', root, dict(data, questions=[{}]), 400)
    survey = send('POST', root, data, 201)
    assert survey['schedule'] == 'once' and survey['enable_partial_responses'] is False
    sid = survey['id']
    qid = survey['questions'][0]['id']
    detail = '/api/environments/1/surveys/' + sid + '/'
    assert app.request(root + '?status=draft')['count'] == 1
    assert app.request(sdk, auth='') == {'surveys': []}
    send('PATCH', detail, {'targeting_flag_filters': {'groups': [{'properties': [], 'rollout_percentage': 50}]}})
    send('POST', root, data, 400)
    send('PATCH', detail, {'conditions': {'seenSurveyWaitPeriodInDays': '7'}}, 400)
    send('PATCH', detail, {'targeting_flag_filters': {'groups': [{'rollout_percentage': 100}]}}, 400)
    assert app.request(root + 'question_labels/')['labels'][0]['question_id'] == qid
    launched = send('POST', detail + 'launch/', {})
    assert send('POST', detail + 'launch/', {})['start_date'] == launched['start_date']
    public, = app.request(sdk, auth='')['surveys']
    assert public['id'] == sid and 'description' not in public and public['targeting_flag_key']
    internal = public['internal_targeting_flag_key']
    payload = {'token': app.token, 'distinct_id': 'reader'}
    assert app.request('/flags/', payload, auth='')['featureFlags'][internal]
    dismissed = dict(payload, person_properties={'$survey_dismissed/' + sid: True})
    assert not app.request('/flags/', dismissed, auth='')['featureFlags'].get(internal)
    other = send('POST', '/api/projects/', {'name': 'Other'}, 201)
    foreign = f"/api/projects/{other['id']}/surveys/"
    app.request(foreign + sid + '/', expected=404)
    send('PATCH', foreign + sid + '/', {'name': 'wrong'}, 404)
    send('POST', foreign, dict(data, linked_flag_id=launched['targeting_flag']), 400)
    assert app.request(foreign + 'question_labels/')['labels'] == []
    assert app.request(detail + 'stats/')['stats']['survey sent']['total_count'] == 0
    app.request('/capture/', {'api_key': app.token, 'event': 'survey shown', 'distinct_id': 'reader',
                              'properties': {'$survey_id': sid}}, auth='')
    uuid = str(uuid4())
    event = {'api_key': app.token, 'event': 'survey sent', 'distinct_id': 'reader', 'uuid': uuid,
             'properties': {'$survey_id': sid, '$survey_submission_id': 'partial', '$survey_response_' + qid: 'Useful', '$browser': 'Chrome'}}
    app.request('/capture/', dict(event, uuid=str(uuid4())), auth='')
    app.request('/capture/', event, auth='')
    assert app.request(detail + 'stats/')['rates']['response_rate'] == 100
    assert app.request(root + 'stats/')['stats']['survey sent']['unique_persons'] == 1
    assert app.request(root + 'responses_count/') == {sid: 1}
    assert app.request(foreign + 'responses_count/') == {}
    assert app.request('/api/surveys/?token=' + other['api_token'], auth='') == {'surveys': []}
    app.request('/capture/', dict(event, api_key=other['api_token'], uuid=str(uuid4()),
                                  properties={'$survey_id': sid, '$survey_response_' + qid: 'Foreign'}), auth='')
    assert app.request(root + 'responses_count/') == {sid: 1}
    responses = detail + 'responses/'
    row, = app.request(responses)['results']
    assert row['answers'][0]['answer'] == 'Useful' and row['extra']['browser'] == 'Chrome'
    assert app.request(responses + '?question_id=' + qid)['results'] == [row]
    app.request(responses + '?score_lte=6', expected=400)
    send('POST', responses + uuid + '/archive/', {})
    assert not app.request(root + 'responses_count/?exclude_archived=true')
    assert app.request(responses + '?exclude_archived=true')['results'] == []
    send('POST', responses + uuid + '/unarchive/', {})
    assert app.request(detail + 'archived-response-uuids/') == []
    rating = str(uuid4())
    send('PATCH', detail, {'questions': survey['questions'] + [{'id': rating, 'type': 'rating', 'question': 'Score?'}]})
    base = {'$survey_id': sid, '$survey_submission_id': 'split'}
    app.request('/capture/', dict(event, uuid=str(uuid4()), properties={**base, '$survey_response_' + rating: '3'}), auth='')
    app.request('/capture/', dict(event, uuid=str(uuid4()), event='survey abandoned',
                                  properties={**base, '$survey_partially_completed': True,
                                              '$survey_response_' + qid: 'Because reasons'}), auth='')
    assert app.request(root + 'responses_count/') == {sid: 2}
    assert app.request(detail + 'stats/')['stats']['survey sent']['total_count'] == 2
    first = app.request(responses + '?limit=1')
    assert first['has_more'] and first['previous'] is None
    second = app.request(first['next'])
    assert not second['has_more'] and second['next'] is None and second['results'][0]['uuid'] == uuid
    assert app.request(second['previous']) == first
    app.service.stop()
    app.service.start()
    app.service.ready(lambda: http(app.port, '/_ready', timeout=2)[0] == 200)
    assert app.request(sdk, auth='')['surveys'][0]['id'] == sid
    merged = app.request(responses)['results'][0]
    assert [a['answer'] for a in merged['answers']] == ['Because reasons', '3']
    assert len(app.request(responses + '?question_id=' + rating + '&score_lte=6')['results']) == 1
    questions = app.request(detail + 'stats/?include_per_question_stats=true')['per_question_stats']
    assert questions[0]['distribution'] == {} and questions[0]['response_count'] == 2
    assert questions[1]['distribution'] == {'3': 1} and questions[1]['average'] == 3
    choice = str(uuid4())
    send('PATCH', detail, {'questions': [{'id': choice, 'type': 'single_choice', 'choices': ['yes', 'no'],
                                          'question': 'Would you recommend it?'}]})
    for answer in ['yes', 'a private explanation']:
        app.request('/capture/', dict(event, uuid=str(uuid4()),
                                      properties={'$survey_id': sid, '$survey_response_' + choice: answer}), auth='')
    question, = app.request(detail + 'stats/?include_per_question_stats=true')['per_question_stats']
    assert question['distribution'] == {'yes': 1, '<other>': 1}
    assert send('PATCH', detail, {'remove_targeting_flag': True})['targeting_flag'] is None
    send('POST', detail + 'stop/', {})
    assert not app.request(sdk, auth='')['surveys']
    send('POST', detail + 'launch/', {}, 400)
    send('DELETE', detail, {}, 204)
    app.request(detail, expected=404)
    print('PASS  Survey lifecycle, SDK projection, targeting, responses, archive and isolation')
if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-survey-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
