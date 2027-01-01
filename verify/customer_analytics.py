"""HTTP regressions for customer analytics accounts.

Ported from upstream at verify/posthog.rev:
- products/customer_analytics/backend/routes.py:135 (`accounts` registration)
- products/customer_analytics/backend/test/test_views.py TestAccountViewSet
  (create/minimal/status dates, duplicate external_id 409, validation attr
  errors, list churned/ignored visibility, ordering, search, tags filter,
  retrieve by_external_id, update + website_domain normalization, delete)
"""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
from urllib.parse import quote
from uuid import UUID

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

    base = '/api/projects/1/accounts/'
    app.request(base, auth='', expected=401)

    listing = send('GET', base)
    check(listing['count'] == 0 and listing['results'] == [], f'empty list: {listing}')

    # Minimal create: defaults (test_create_minimal_payload_uses_defaults)
    bare = send('POST', base, {'name': 'Bare Account'}, 201)
    UUID(bare['id'])  # upstream ids are UUIDs (UUIDModel)
    check(bare['external_id'] is None and bare['properties'] == {}, f'minimal defaults: {bare}')
    check(bare['churned_at'] is None and bare['ignored_at'] is None, f'status defaults: {bare}')
    check(bare['tags'] == [] and bare['notebooks'] == [] and bare['slack_summary_cadence'] is None,
          f'serializer defaults: {bare}')
    check('created_at' in bare and 'updated_at' in bare, f'timestamps: {bare}')

    # Create with external_id + properties (test_create)
    created = send('POST', base, {
        'name': 'Acme Corp', 'external_id': 'acme-123',
        'properties': {'stripe_customer_id': 'cus_123'}}, 201)
    check(created['name'] == 'Acme Corp' and created['external_id'] == 'acme-123', f'create: {created}')
    check(created['properties'].get('stripe_customer_id') == 'cus_123', f'properties: {created}')
    check(created.get('created_by') in (None, 1), f'created_by: {created}')

    # Duplicate external_id -> 409 (test_create_duplicate_external_id_returns_409)
    dup = send('POST', base, {'name': 'Second', 'external_id': 'acme-123'}, 409)
    check('already exists' in dup['detail'], f'duplicate detail: {dup}')

    # Validation errors carry attr (test_validation_errors)
    for payload, attr in [
        ({}, 'name'),
        ({'name': 'x' * 401}, 'name'),
        ({'name': 'Acme', 'properties': [1, 2, 3]}, 'properties'),
        ({'name': 'Acme', 'properties': 'not-a-dict'}, 'properties'),
        ({'name': 'Acme', 'properties': {'unknown_field': 'x'}}, 'properties'),
        ({'name': 'Acme', 'properties': {'csm': {'id': 1, 'email': 'a@b.co'}}}, 'properties'),
        ({'name': 'Acme', 'slack_summary_cadence': 'hourly'}, 'slack_summary_cadence'),
        ({'name': 'Acme', 'churned_at': 'not-a-date'}, 'churned_at'),
    ]:
        err = send('POST', base, payload, 400)
        check(err.get('type') == 'validation_error' and err.get('attr') == attr,
              f'validation {payload}: {err}')

    # properties null -> {} (test_properties_default_when_null)
    nullprops = send('POST', base, {'name': 'Null Props', 'properties': None}, 201)
    check(nullprops['properties'] == {}, f'null properties: {nullprops}')

    # Status dates round-trip (test_create_with_status_date)
    churned = send('POST', base, {'name': 'Former customer', 'churned_at': '2026-08-01T12:30:00Z'}, 201)
    check(churned['churned_at'] == '2026-08-01T12:30:00Z', f'churned_at: {churned}')

    # Retrieve + malformed UUID is 404 with the DRF detail shape
    detail = send('GET', f"{base}{created['id']}/")
    check(detail == created, f'detail round-trip: {detail}')
    missing = send('GET', base + 'test-id/', status=404)
    check(missing == {'detail': 'Not found.'}, f'malformed uuid 404: {missing}')
    missing = send('GET', base + '00000000-0000-0000-0000-000000000000/', status=404)
    check(missing == {'detail': 'Not found.'}, f'unknown uuid 404: {missing}')

    # by_external_id (test_retrieve_by_external_id_*, 708-716)
    by_ext = send('GET', base + 'by_external_id/?external_id=' + quote('acme-123'))
    check(by_ext['id'] == created['id'], f'by_external_id: {by_ext}')
    send('GET', base + 'by_external_id/', status=400)
    send('GET', base + 'by_external_id/?external_id=missing-account', status=404)

    # Update: rename + properties replaced wholesale, website_domain normalized
    patched = send('PATCH', f"{base}{created['id']}/", {
        'name': 'Renamed',
        'properties': {'sfdc_id': '001xx', 'website_domain': 'https://www.acme.example/about'}})
    check(patched['name'] == 'Renamed', f'patch name: {patched}')
    check(patched['properties'] == {'sfdc_id': '001xx', 'website_domain': 'acme.example'},
          f'patch properties replace+normalize: {patched}')
    check(patched['external_id'] == 'acme-123', f'patch keeps external_id: {patched}')

    # PUT without name -> 400; PUT with name works
    send('PUT', f"{base}{created['id']}/", {'external_id': 'other'}, 400)
    put = send('PUT', f"{base}{created['id']}/", {'name': 'Put Name'})
    check(put['name'] == 'Put Name' and put['external_id'] == 'acme-123', f'put: {put}')

    # Status date set/clear (test_update_and_clear_status_date)
    upd = send('PATCH', f"{base}{created['id']}/", {'churned_at': '2026-08-02T09:00:00Z'})
    check(upd['churned_at'] == '2026-08-02T09:00:00Z', f'set churned: {upd}')
    upd = send('PATCH', f"{base}{created['id']}/", {'churned_at': None})
    check(upd['churned_at'] is None, f'clear churned: {upd}')

    # Tags replace (stored-array divergence: upstream TaggedItem rows)
    tagged = send('PATCH', f"{base}{created['id']}/", {'tags': ['enterprise', 'priority']})
    check(tagged['tags'] == ['enterprise', 'priority'], f'tags: {tagged}')

    # List visibility: churned hidden by default (test_list_churned_visibility)
    names = {r['name'] for r in send('GET', base)['results']}
    check('Former customer' not in names and 'Put Name' in names,
          f'default excludes churned: {names}')
    with_churned = {r['name'] for r in send('GET', base + '?include_churned=true')['results']}
    check('Former customer' in with_churned, f'include_churned: {with_churned}')

    ignored = send('POST', base, {'name': 'Ignored One', 'ignored_at': '2026-08-01T00:00:00Z'}, 201)
    names = {r['name'] for r in send('GET', base)['results']}
    check('Ignored One' not in names, f'default excludes ignored: {names}')
    names = {r['name'] for r in send('GET', base + '?include_ignored=true')['results']}
    check('Ignored One' in names, f'include_ignored: {names}')

    # Ordering + inactive_last (test_list_accounts_ordering_*, inactive_last test)
    ordered = [r['name'] for r in send('GET', base + '?ordering=name&include_churned=true&include_ignored=true')['results']]
    check(ordered == sorted(ordered), f'ordering=name: {ordered}')
    desc = [r['name'] for r in send('GET', base + '?ordering=-name')['results']]
    check(desc == sorted(desc, reverse=True), f'ordering=-name: {desc}')
    bad_order = send('GET', base + "?ordering=robert');drop")
    check(bad_order['count'] >= 1, f'invalid ordering ignored: {bad_order}')
    inactive = [r['name'] for r in send(
        'GET', base + '?include_churned=true&include_ignored=true&inactive_last=true&ordering=name')['results']]
    check(inactive.index('Put Name') < inactive.index('Ignored One'), f'inactive_last: {inactive}')

    # Search: name/external substring, case-insensitive (test_list_accounts_search)
    found = send('GET', base + '?search=acme-123')
    check([r['name'] for r in found['results']] == ['Put Name'], f'search external: {found}')
    found = send('GET', base + '?search=put')
    check([r['name'] for r in found['results']] == ['Put Name'], f'search name ci: {found}')
    found = send('GET', base + '?search=zzzz')
    check(found['results'] == [] and found['count'] == 0, f'search no match: {found}')

    # Tags filter (test_list_tags_filter*, malformed 1142, empty 1152)
    q = quote(json.dumps(['enterprise']))
    found = send('GET', base + f'?tags={q}')
    check([r['id'] for r in found['results']] == [created['id']], f'tags filter: {found}')
    found = send('GET', base + '?tags=' + quote('[]'))
    check(found['count'] >= 1, f'empty tags ignored: {found}')
    for bad in ['not-json', 'billing', '"billing"', '{"name":"billing"}', '[1, 2]', '["billing", 1]']:
        err = send('GET', base + '?tags=' + quote(bad), status=400)
        check('Must be a JSON-encoded list of strings.' in str(err), f'malformed tags {bad}: {err}')

    # Unsupported methods -> 405
    send('POST', f"{base}{created['id']}/", {'name': 'Nope'}, 405)
    send('DELETE', base, status=405)

    # Restart durability
    app.service.stop()
    app.service.start()
    app.service.ready(lambda: http(app.port, '/_ready')[0] == 200)
    check(send('GET', f"{base}{created['id']}/")['name'] == 'Put Name', 'restart lost account')
    print('PASS  customer analytics accounts survive restart')

    # Delete -> 204, then 404 (test_delete)
    send('DELETE', f"{base}{created['id']}/", status=204)
    gone = send('GET', f"{base}{created['id']}/", status=404)
    check(gone == {'detail': 'Not found.'}, f'deleted 404: {gone}')
    send('DELETE', f"{base}{created['id']}/", status=404)
    send('PATCH', f"{base}{created['id']}/", {'name': 'Ghost'}, 404)
    print('PASS  customer_analytics accounts parity-v1 CRUD')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-customer-analytics-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
