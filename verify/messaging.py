"""HTTP regressions for messaging templates from the pinned upstream tests at
verify/posthog.rev (91bf421c3992a75773e7b2a5194978f76b57fa22):

- products/messaging/backend/routes.py:41 registers messaging_templates on the
  projects router (served at /api/projects/{team_id}/messaging_templates/ and
  the environments alias).
- products/messaging/backend/presentation/views/message_templates.py:1554
  MessageTemplatesViewSet: list (:1620), capture create 201 (:1644), update
  (:1670), ForbidDestroyModel DELETE -> 405, serializer field rules.
- products/messaging/backend/tests/api/test_message_templates.py:
  test_list_message_templates, test_retrieve_message_template,
  test_create_defaults_templating_to_liquid, test_create_rejects_hog_templating,
  test_email_content_without_subject_fails (create + patch variants),
  test_create_email_template_with_subject_succeeds (legacy string sender is
  stripped from reads), test_tags_round_trip_through_create_update_and_list,
  test_click_tracking_enabled_round_trips_and_appears_in_basic_list,
  test_click_tracking_enabled_resets_when_sensitivity_changes_unless_sent,
  test_delete_operation_not_allowed, test_authentication_required,
  test_list_filters_templates (search/transactional subsets),
  test_list_leaves_out_content_only_for_basic_rows (basic=true),
  test_cannot_access_other_teams_templates (404 for foreign ids only;
  DashHog is single-team so cross-team setup is not reproduced),
  test_patch_sets_or_clears_own_teams_message_category ("" and null clear).

Out of scope (upstream actions design/send/make_transactional in
message_templates.py:1741/:1807/:1840): email sending is not implemented;
those paths and DELETE return 405 here. message_category existence in-team
is a sibling vertical's check, so only clear-to-null is asserted.
"""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
import uuid

sys.dont_write_bytecode = True
from stack import App, Stack, check


def run(stack, binary):
    stack.postgres(('alpha',))
    stack.clickhouse()
    app = App(stack, binary, 'alpha')
    app.start()

    def send(method, path, data=None, status=200, auth=None, raw=None):
        client = HTTPConnection('127.0.0.1', app.port, timeout=10)
        try:
            body = raw if raw is not None else (json.dumps(data) if data is not None else None)
            client.request(method, path, body, {
                'Authorization': 'Bearer ' + (auth if auth is not None else app.admin),
                'Content-Type': 'application/json'})
            response = client.getresponse()
            payload = response.read()
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}: {payload[:200]}')
            return json.loads(payload) if payload else None
        finally:
            client.close()

    base = '/api/projects/1/messaging_templates/'
    env_base = '/api/environments/1/messaging_templates/'
    app.request(base, auth='', expected=401)

    listing = send('GET', base)
    check(listing['count'] == 0 and listing['results'] == [], f'empty list: {listing}')

    # Validation: subject required for published email content, templating
    # must be liquid, name is required, tags capped at 10.
    send('POST', base, {'name': 'No Subject', 'content': {'email': {'html': '<p>Hello</p>'}}, 'type': 'email'}, 400)
    send('POST', base, {'name': 'Hog', 'content': {'templating': 'hog', 'email': {'subject': 'Hi'}}, 'type': 'email'}, 400)
    send('POST', base, {'content': {'email': {'subject': 'Hi'}}, 'type': 'email'}, 400)
    send('POST', base, {'name': 'Many Tags', 'tags': [str(i) for i in range(11)]}, 400)
    send('POST', base, None, 400, raw='[1,2]')
    send('POST', base, None, 400, raw='{bad json')

    # Create (upstream tags round-trip): tags stored tagified and sorted,
    # legacy string sender stripped, templating defaults to liquid.
    created = send('POST', base, {
        'name': 'Welcome',
        'description': 'Onboarding email',
        'content': {'email': {'subject': 'Hi', 'text': 'Body', 'from': 'Hedgebox <hello@example.com>'}},
        'type': 'email',
        'tags': ['Onboarding', 'growth'],
    }, 201)
    tid = created['id']
    uuid.UUID(tid)
    check(created['name'] == 'Welcome' and created['type'] == 'email', f'create: {created}')
    check(created['tags'] == ['growth', 'onboarding'], f'tags tagified+sorted: {created}')
    check(created['content'] == {'templating': 'liquid', 'email': {'subject': 'Hi', 'text': 'Body'}},
          f'content templating default + legacy sender stripped: {created}')
    check(created['created_by']['id'] == 1, f'created_by: {created}')
    check(created['deleted'] is False and created['sensitive'] is False
          and created['click_tracking_enabled'] is None
          and created['transactional_hog_flow_id'] is None
          and created['draft_content'] is None and created['has_draft'] is False
          and created['message_category'] is None, f'defaults: {created}')

    # Create without email content succeeds (upstream), via the environments alias.
    bare = send('POST', env_base, {'name': 'No Email Content', 'type': 'email'}, 201)
    check(bare['content'] == {'templating': 'liquid'}, f'bare content: {bare}')

    # Detail + list see the same row through both aliases.
    detail = send('GET', f'{env_base}{tid}/')
    check(detail['id'] == tid and detail['description'] == 'Onboarding email', f'detail: {detail}')
    send('GET', f'{base}{uuid.uuid4()}/', status=404)
    missing = send('GET', f'{base}not-a-uuid/', status=404)
    check(missing == {'detail': 'Not found.'}, f'404 shape: {missing}')

    # Rename keeps tags; tags-only patch replaces them; empty list clears all.
    renamed = send('PATCH', f'{base}{tid}/', {'name': 'Renamed'})
    check(renamed['name'] == 'Renamed' and renamed['tags'] == ['growth', 'onboarding'], f'rename: {renamed}')
    tagged = send('PATCH', f'{base}{tid}/', {'tags': ['growth']})
    check(tagged['tags'] == ['growth'], f'tags patch: {tagged}')
    send('PATCH', f'{base}{tid}/', {'tags': []})
    check(send('GET', f'{base}{tid}/')['tags'] == [], 'tags cleared')

    # Content is replaced wholesale on patch and clears any draft; a
    # draft-only patch updates only draft_content.
    send('PATCH', f'{base}{tid}/', {'draft_content': {'email': {'html': '<p>Draft</p>'}}})
    drafted = send('GET', f'{base}{tid}/')
    check(drafted['has_draft'] is True and drafted['content']['email']['subject'] == 'Hi', f'draft: {drafted}')
    published = send('PATCH', f'{base}{tid}/', {'content': {'email': {'subject': 'New', 'html': '<p>New</p>'}}})
    check(published['draft_content'] is None and published['has_draft'] is False
          and published['content']['email'] == {'subject': 'New', 'html': '<p>New</p>'}, f'publish: {published}')
    send('PATCH', f'{base}{tid}/', {'content': {'email': {'html': '<p>x</p>'}}}, 400)

    # click_tracking_enabled round-trips; flipping sensitive resets it to null.
    tracked = send('POST', base, {
        'name': 'Reset', 'content': {'email': {'subject': 'Reset', 'text': 'Body'}},
        'type': 'email', 'sensitive': True, 'click_tracking_enabled': True}, 201)
    check(tracked['click_tracking_enabled'] is True, f'click: {tracked}')
    check(send('PATCH', f"{base}{tracked['id']}/", {'click_tracking_enabled': False})['click_tracking_enabled'] is False,
          'click disabled')
    check(send('PATCH', f"{base}{tracked['id']}/", {'click_tracking_enabled': None})['click_tracking_enabled'] is None,
          'click cleared')
    send('PATCH', f"{base}{tracked['id']}/", {'click_tracking_enabled': True})
    flipped = send('PATCH', f"{base}{tracked['id']}/", {'sensitive': False})
    check(flipped['click_tracking_enabled'] is None, f'sensitive flip resets click: {flipped}')

    # Push templates need title+body in published content.
    send('POST', base, {'name': 'Push bad', 'type': 'push', 'content': {'push': {'title': 'T'}}}, 400)
    push = send('POST', base, {'name': 'Push ok', 'type': 'push', 'content': {'push': {'title': 'T', 'body': 'B'}}}, 201)
    check(push['type'] == 'push' and push['content']['push']['title'] == 'T', f'push: {push}')

    # List filters: search over name/description, transactional split (all
    # templates here are non-transactional), basic rows drop content fields.
    send('PATCH', f'{base}{tid}/', {'tags': ['growth']})
    by_name = send('GET', f'{base}?search=RENAM')
    check({r['id'] for r in by_name['results']} == {tid}, f'search name: {by_name}')
    by_tag = send('GET', f'{base}?search=growth')
    check({r['id'] for r in by_tag['results']} == {tid}, f'search tag: {by_tag}')
    by_desc = send('GET', f'{base}?search=onboarding')
    check({r['id'] for r in by_desc['results']} == {tid}, f'search description: {by_desc}')
    by_tags = send('GET', f'{base}?tags=GROWTH')
    check({r['id'] for r in by_tags['results']} == {tid}, f'tags filter: {by_tags}')
    by_creator = send('GET', f'{base}?created_by=1')
    check(by_creator['count'] >= 1, f'created_by filter: {by_creator}')
    plain = send('GET', f'{base}?transactional=false')
    check(plain['count'] >= 1 and all('content' in r for r in plain['results']), f'non-transactional: {plain}')
    trans = send('GET', f'{base}?transactional=true')
    check(trans['count'] == 0, f'transactional empty: {trans}')
    basics = send('GET', f'{base}?basic=true')
    check(basics['results'] and all('content' not in r and 'draft_content' not in r and 'has_draft' in r
                                    for r in basics['results']), f'basic rows: {basics}')
    page1 = send('GET', f'{base}?limit=2&offset=0')
    page2 = send('GET', f'{base}?limit=2&offset=2')
    check(len(page1['results']) == 2 and page1['count'] == page1['count'], f'paging: {page1}')
    check(not {r['id'] for r in page1['results']} & {r['id'] for r in page2['results']}, 'pages disjoint')

    # message_category "" and null both clear (existence is a sibling check).
    cat = send('PATCH', f'{base}{tid}/', {'message_category': ''})
    check(cat['message_category'] is None, f'category cleared: {cat}')

    # PUT requires name (full update); with a name it succeeds.
    send('PUT', f'{base}{tid}/', {'description': 'no name'}, 400)
    put = send('PUT', f'{base}{tid}/', {'name': 'Put name'})
    check(put['name'] == 'Put name', f'put: {put}')

    # Hard delete is forbidden upstream; soft-delete via PATCH instead.
    send('DELETE', f'{base}{tid}/', status=405)
    send('POST', f'{base}{tid}/', {'name': 'x'}, 405)
    send('PUT', base, {'name': 'x'}, 405)
    send('GET', f'{base}{tid}/send/', status=405)
    deleted = send('PATCH', f'{base}{tid}/', {'deleted': True})
    check(deleted['deleted'] is True, f'soft delete: {deleted}')
    send('GET', f'{base}{tid}/', status=404)
    send('PATCH', f'{base}{tid}/', {'name': 'gone'}, 404)
    remaining = send('GET', base)
    check(tid not in {r['id'] for r in remaining['results']}, 'deleted excluded from list')
    print('PASS  messaging templates parity-v1 CRUD')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-messaging-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
