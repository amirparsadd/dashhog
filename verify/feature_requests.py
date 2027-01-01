"""HTTP regressions for customer analytics feature requests + product areas.

Ported from upstream at verify/posthog.rev:
- products/customer_analytics/backend/routes.py:75-88 (`feature_requests` and
  `feature_request_product_areas` registration, team-scoped)
- products/customer_analytics/backend/test/test_feature_requests.py
  TestFeatureRequestsAPI (idempotent create + multi-area view, initial
  evidence, description omit/clear, cross-team relation rejection, stale
  version writes, list filters/ordering/archived hiding, archive/restore,
  product-area list include_inactive validation)
- products/customer_analytics/backend/presentation/views/serializers.py:283,
  :428, :720, :804, :833 (response/list/create/update field contracts)
"""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
from uuid import UUID, uuid4

sys.dont_write_bytecode = True
from stack import App, Stack, check, http


def run(stack, binary):
    stack.postgres(('alpha',))
    stack.clickhouse()
    app = App(stack, binary, 'alpha')
    app.start()

    def send(method, path, data=None, status=200, auth=None):
        client = HTTPConnection('127.0.0.1', app.port, timeout=10)
        try:
            client.request(method, path, json.dumps(data) if data is not None else None, {
                'Authorization': 'Bearer ' + (auth if auth is not None else app.admin),
                'Content-Type': 'application/json'})
            response = client.getresponse()
            body = response.read()
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}')
            return json.loads(body) if body else None
        finally:
            client.close()

    areas_base = '/api/projects/1/feature_request_product_areas/'
    base = '/api/projects/1/feature_requests/'
    accounts_base = '/api/projects/1/accounts/'
    app.request(areas_base, auth='', expected=401)
    app.request(base, auth='', expected=401)

    # --- Product areas ---
    listing = send('GET', areas_base)
    check(listing == [], f'empty area list is a bare array: {listing}')

    area_one = send('POST', areas_base, {'name': 'Product analytics', 'display_order': 1}, 201)
    UUID(area_one['id'])
    check(area_one['name'] == 'Product analytics' and area_one['display_order'] == 1
          and area_one['is_active'] is True, f'area create: {area_one}')
    check('created_at' in area_one and 'updated_at' in area_one, f'area timestamps: {area_one}')
    area_two = send('POST', areas_base, {'name': 'Session replay', 'display_order': 2}, 201)

    dup = send('POST', areas_base, {'name': 'product ANALYTICS'}, 409)
    check('already exists' in dup['detail'], f'duplicate area name (case-insensitive): {dup}')
    err = send('POST', areas_base, {'name': '  '}, 400)
    check(err.get('attr') == 'name', f'blank area name: {err}')
    send('GET', areas_base + '?include_inactive=sometimes', status=400)

    patched_area = send('PATCH', f"{areas_base}{area_two['id']}/", {'display_order': 0, 'is_active': False})
    check(patched_area['display_order'] == 0 and patched_area['is_active'] is False, f'area patch: {patched_area}')
    send('PUT', f"{areas_base}{area_two['id']}/", {'display_order': 5}, 400)  # PUT requires name
    renamed = send('PUT', f"{areas_base}{area_two['id']}/", {'name': 'Replay'})
    check(renamed['name'] == 'Replay' and renamed['is_active'] is False, f'area put: {renamed}')

    active_names = [a['name'] for a in send('GET', areas_base)]
    check(active_names == ['Product analytics'], f'inactive hidden by default: {active_names}')
    all_names = [a['name'] for a in send('GET', areas_base + '?include_inactive=true')]
    check(all_names == ['Replay', 'Product analytics'], f'include_inactive order: {all_names}')

    # No retrieve/delete upstream for product areas
    send('GET', f"{areas_base}{area_one['id']}/", status=405)
    send('DELETE', f"{areas_base}{area_one['id']}/", status=405)
    missing_area = send('PATCH', areas_base + '00000000-0000-0000-0000-000000000000/', {'name': 'Ghost'}, 404)
    check(missing_area == {'detail': 'Not found.'}, f'unknown area patch: {missing_area}')

    # --- Accounts (creation prerequisite, sibling vertical) ---
    account = send('POST', accounts_base, {'name': 'Acme'}, 201)
    account_two = send('POST', accounts_base, {'name': 'Globex'}, 201)

    # --- Feature requests ---
    empty = send('GET', base)
    check(empty['count'] == 0 and empty['results'] == [], f'empty list: {empty}')

    idem = str(uuid4())
    payload = {
        'title': 'Export account-level retention data',
        'description': 'Needed for monthly reporting.',
        'account_id': account['id'],
        'product_area_ids': [area_one['id']],
        'idempotency_key': idem,
    }
    created = send('POST', base, payload, 201)
    UUID(created['id'])
    check(created['title'] == payload['title'] and created['request_status'] == 'requested'
          and created['request_priority'] is None and created['version'] == 1
          and created['is_archived'] is False and created['archived_at'] is None
          and created['github_link'] is None, f'create defaults: {created}')
    check(created['account'] == {'id': account['id'], 'name': 'Acme'}, f'legacy account: {created}')
    check(len(created['account_links']) == 1 and created['account_links'][0]['evidence'] == []
          and created['account_links'][0]['evidence_count'] == 0
          and created['account_links'][0]['account']['name'] == 'Acme', f'account link: {created}')
    check([a['name'] for a in created['product_areas']] == ['Product analytics'], f'areas: {created}')
    check(created['evidence_count'] == 0 and created['can_update'] is True, f'evidence/can_update: {created}')

    # Idempotency replay -> 200 with the original request
    replay = send('POST', base, payload, 200)
    check(replay['id'] == created['id'], f'idempotent replay: {replay}')
    check(send('GET', base)['count'] == 1, 'replay must not duplicate')

    # Create with initial evidence
    with_evidence = send('POST', base, {
        'title': 'Billing exports', 'account_id': account['id'],
        'product_area_ids': [area_one['id']], 'idempotency_key': str(uuid4()),
        'evidence': {'evidence_source': 'conversation', 'summary': 'Asked on call',
                     'customer_quote': 'Please export', 'source_url': '',
                     'requested_on': '2026-08-01', 'image_ids': []}}, 201)
    check(with_evidence['evidence_count'] == 1, f'evidence count: {with_evidence}')
    ev_link = with_evidence['account_links'][0]
    check(ev_link['evidence_count'] == 1 and ev_link['evidence'][0]['summary'] == 'Asked on call'
          and ev_link['evidence'][0]['evidence_source'] == 'conversation'
          and ev_link['evidence'][0]['requested_on'] == '2026-08-01', f'evidence detail: {ev_link}')
    listed = {r['title']: r for r in send('GET', base)['results']}
    check(listed['Billing exports']['evidence_count'] == 1
          and listed['Billing exports']['account_links'][0]['evidence'] == [],
          f'list omits evidence items: {listed.get("Billing exports")}')

    # Validation: 400s, never 503
    for bad, attr in [
        ({}, 'title'),
        ({'title': '  ', 'account_id': account['id'], 'product_area_ids': [area_one['id']],
          'idempotency_key': str(uuid4())}, 'title'),
        ({'title': 'x' * 401, 'account_id': account['id'], 'product_area_ids': [area_one['id']],
          'idempotency_key': str(uuid4())}, 'title'),
        ({'title': 'ok', 'account_id': '00000000-0000-0000-0000-000000000000',
          'product_area_ids': [area_one['id']], 'idempotency_key': str(uuid4())}, 'account_id'),
        ({'title': 'ok', 'account_id': account['id'],
          'product_area_ids': ['00000000-0000-0000-0000-000000000000'],
          'idempotency_key': str(uuid4())}, 'product_area_ids'),
        ({'title': 'ok', 'account_id': account['id'], 'product_area_ids': [area_two['id']],
          'idempotency_key': str(uuid4())}, 'product_area_ids'),  # inactive area
        ({'title': 'ok', 'account_id': account['id'], 'product_area_ids': [],
          'idempotency_key': str(uuid4())}, 'product_area_ids'),
    ]:
        err = send('POST', base, bad, 400)
        check(err.get('attr') == attr, f'validation attr {attr}: {err}')

    # Retrieve + 404 shapes
    detail = send('GET', f"{base}{created['id']}/")
    check(detail['id'] == created['id'], f'detail: {detail}')
    for bad_id in ['not-a-uuid', '00000000-0000-0000-0000-000000000000']:
        gone = send('GET', f'{base}{bad_id}/', status=404)
        check(gone == {'detail': 'Not found.'}, f'404 shape: {gone}')

    # Update: expected_version required, stale -> 409, changes bump version
    send('PATCH', f"{base}{created['id']}/", {'title': 'New'}, 400)
    stale = send('PATCH', f"{base}{created['id']}/", {'expected_version': 99, 'title': 'New'}, 409)
    check('changed since' in stale['detail'], f'stale version conflict: {stale}')
    updated = send('PATCH', f"{base}{created['id']}/", {
        'expected_version': 1, 'title': 'Export retention data',
        'request_status': 'planned', 'request_priority': 'high'})
    check(updated['title'] == 'Export retention data' and updated['request_status'] == 'planned'
          and updated['request_priority'] == 'high' and updated['version'] == 2, f'update: {updated}')
    cleared = send('PATCH', f"{base}{created['id']}/", {
        'expected_version': 2, 'request_priority': None, 'description': ''})
    check(cleared['request_priority'] is None and cleared['description'] == ''
          and cleared['version'] == 3, f'clear priority/description: {cleared}')
    relinked = send('PATCH', f"{base}{created['id']}/", {
        'expected_version': 3, 'account_ids': [account_two['id']]})
    check(relinked['account']['id'] == account_two['id']
          and [l['account']['name'] for l in relinked['account_links']] == ['Globex'], f'relink: {relinked}')
    send('PATCH', f"{base}{created['id']}/", {
        'expected_version': 4, 'account_ids': ['00000000-0000-0000-0000-000000000000']}, 400)

    # List filters / ordering
    found = send('GET', base + '?search=retention')
    check([r['id'] for r in found['results']] == [created['id']], f'search: {found}')
    found = send('GET', base + '?statuses=planned')
    check([r['id'] for r in found['results']] == [created['id']], f'status filter: {found}')
    found = send('GET', base + '?statuses=completed')
    check(found['results'] == [], f'status filter empty: {found}')
    found = send('GET', base + '?priorities=none')
    check(found['count'] == 2, f'priority none: {found}')
    found = send('GET', base + '?priorities=high')
    check(found['results'] == [], f'priority high empty: {found}')
    found = send('GET', base + '?request_ordering=title')
    check([r['title'] for r in found['results']] == ['Billing exports', 'Export retention data'],
          f'title ordering: {found}')
    send('GET', base + '?statuses=bogus', status=400)
    send('GET', base + '?archive_state=bogus', status=400)
    send('GET', base + '?request_ordering=bogus', status=400)

    # Archive / restore (no DELETE upstream)
    send('DELETE', f"{base}{created['id']}/", status=405)
    send('POST', f"{base}{created['id']}/", {'expected_version': 4}, 405)
    archived = send('POST', f"{base}{created['id']}/archive/", {'expected_version': 4})
    check(archived['is_archived'] is True and archived['archived_at'] is not None
          and archived['version'] == 5, f'archive: {archived}')
    active_titles = [r['title'] for r in send('GET', base)['results']]
    check('Export retention data' not in active_titles, f'active hides archived: {active_titles}')
    archived_titles = [r['title'] for r in send('GET', base + '?archive_state=archived')['results']]
    check(archived_titles == ['Export retention data'], f'archived filter: {archived_titles}')
    send('PATCH', f"{base}{created['id']}/", {'expected_version': 5, 'title': 'Nope'}, 400)
    restored = send('POST', f"{base}{created['id']}/restore/", {'expected_version': 5})
    check(restored['is_archived'] is False and restored['archived_at'] is None
          and restored['version'] == 6, f'restore: {restored}')
    send('POST', base + '00000000-0000-0000-0000-000000000000/archive/', {'expected_version': 1}, 404)

    # Restart durability
    app.service.stop()
    app.service.start()
    app.service.ready(lambda: http(app.port, '/_ready')[0] == 200)
    check(send('GET', f"{base}{created['id']}/")['title'] == 'Export retention data', 'restart lost request')
    check([a['name'] for a in send('GET', areas_base)] == ['Product analytics'], 'restart lost area')
    print('PASS  feature requests survive restart')
    print('PASS  feature_requests parity-v1 CRUD')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-feature-requests-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
