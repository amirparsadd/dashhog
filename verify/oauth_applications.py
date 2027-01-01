"""HTTP regressions for organization OAuth applications.

Ported from posthog/api/oauth/test_application.py
(TestOrganizationOAuthApplicationViewSet) at verify/posthog.rev:

- rest_router.py:305-310 registers OrganizationOAuthApplicationViewSet as
  `oauth_applications` under organizations, i.e.
  /api/organizations/@current/oauth_applications/.
- application.py:240-275: list/retrieve only, OrganizationAdminReadPermissions,
  organization-scoped queryset ordered by -created.
- Serializer fields (application.py:104-147): id, name, client_id,
  redirect_uris_list, is_verified, is_cimd_client, provisioning_status,
  provisioning_review, created, updated; detail adds registration.
  Sensitive fields (client_secret, redirect_uris, user, algorithm) hidden.
- provisioning_status mapping (provisioning_review.py:563): partner+active
  -> on, disabled -> blocked, non-partner -> not_a_partner, review pending ->
  in_review, needs_human -> waiting_for_staff, changes_requested, declined.
- review_note action (application.py:266-285; provisioning_review.py:465):
  declined/changes_requested -> needs_human (200), a following note while
  needs_human is allowed once then cooled down (400), pending/accepted/
  blocked/no-review refuse with 400 {"note": ...}.

Divergence: upstream is read-only; the scaffold parity-v1 CRUD (create 201,
patch 200, delete 204) over stored rows is exercised here as DashHog's
parity-v1 bar, and seeded rows mirror upstream's ORM-created fixtures
(_create_app in test_application.py). Token issuance is out of scope.
"""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
from uuid import uuid4

sys.dont_write_bytecode = True
from stack import App, Stack, check

EXPECTED_FIELDS = {
    'id', 'name', 'client_id', 'redirect_uris_list', 'is_verified',
    'is_cimd_client', 'provisioning_status', 'provisioning_review',
    'created', 'updated',
}


def run(stack, binary):
    stack.postgres(('alpha',))
    stack.clickhouse()
    app = App(stack, binary, 'alpha')
    app.start()
    db = stack.databases['alpha']
    org = app.identity[1]

    def send(method, path, data=None, status=200, auth=None):
        client = HTTPConnection('127.0.0.1', app.port, timeout=10)
        try:
            client.request(method, path, json.dumps(data) if data is not None else None, {
                'Authorization': 'Bearer ' + (auth if auth is not None else app.admin),
                'Content-Type': 'application/json'})
            response = client.getresponse()
            body = response.read()
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}: {body[:200]}')
            return json.loads(body) if body else None
        finally:
            client.close()

    team_id = stack.pg_query(db, "SELECT id FROM dashhog.posthog_team ORDER BY id LIMIT 1")

    def seed(app_id, name, data, created):
        payload = json.dumps(data).replace("'", "''")
        stack.pg_query(db, f"""
            INSERT INTO dashhog.posthog_oauth_application(id,organization_id,team_id,client_id,data,created,updated)
            VALUES('{app_id}','{org}',{team_id},'cid-{name}', '{payload}'::jsonb,
                   '{created}'::timestamptz, '{created}'::timestamptz)""")

    base = '/api/organizations/@current/oauth_applications/'
    app.request(base, auth='', expected=401)

    listing = send('GET', base)
    check(listing['count'] == 0 and listing['results'] == [], f'empty list: {listing}')
    check(set(listing) >= {'count', 'next', 'previous'}, f'list envelope: {listing}')

    # Scaffold parity-v1 CRUD over stored rows (upstream read-only divergence).
    created = send('POST', base, {
        'name': 'Created App', 'client_id': 'cid-created',
        'redirect_uris_list': ['https://a.com/cb', 'https://b.com/cb'],
        'client_secret': 'must-not-be-stored-or-returned',
    }, 201)
    check(created.get('name') == 'Created App', f'create: {created}')
    check(created.get('client_id') == 'cid-created', f'create client_id: {created}')
    check(created.get('redirect_uris_list') == ['https://a.com/cb', 'https://b.com/cb'], f'create redirect_uris_list: {created}')
    check(set(created) == EXPECTED_FIELDS | {'registration'}, f'create fields: {sorted(created)}')
    check('client_secret' not in created and 'redirect_uris' not in created, f'secret leaked: {created}')
    check(created.get('provisioning_status') == 'not_a_partner', f'create provisioning_status: {created}')
    detail = send('GET', f"{base}{created['id']}/")
    check(detail.get('id') == created['id'] and 'registration' in detail, f'detail: {detail}')
    check(detail['registration']['redirect_uris'] == ['https://a.com/cb', 'https://b.com/cb'], f'registration redirect_uris: {detail}')
    patched = send('PATCH', f"{base}{created['id']}/", {'name': 'Renamed App'})
    check(patched.get('name') == 'Renamed App', f'patch: {patched}')
    check(patched.get('redirect_uris_list') == ['https://a.com/cb', 'https://b.com/cb'], f'patch keeps redirect_uris: {patched}')
    send('DELETE', f"{base}{created['id']}/", status=204)
    send('GET', f"{base}{created['id']}/", status=404)

    # Seeded rows mirror upstream ORM fixtures.
    first = str(uuid4())
    second = str(uuid4())
    seed(first, 'First', {
        'name': 'First', 'redirect_uris': 'https://example.com/callback',
        'client_secret': 'hidden', 'is_verified': True,
    }, '2026-01-01T00:00:00Z')
    seed(second, 'Second', {
        'name': 'Second', 'redirect_uris': 'https://a.com/cb https://b.com/cb',
        'is_provisioning_partner': True,
        'provisioning_config': {'active': False, 'disabled': False},
        'provisioning_review': {
            'status': 'declined', 'opened_at': '2026-01-02T00:00:00Z', 'decided_at': '2026-01-03T00:00:00Z',
            'partner_message': 'Add a homepage.',
            'timeline': [{'at': '2026-01-02T00:00:00Z', 'kind': 'registered', 'status': None, 'message': '', 'author': ''}],
        },
        'registration': {
            'client_name': 'Second', 'client_uri': 'https://builder.example.com', 'logo_uri': '',
            'tos_uri': '', 'policy_uri': '', 'contacts': ['security@builder.example.com'],
            'redirect_uris': ['https://builder.example.com/new-callback'], 'jwks_uri': '',
            'authentication': 'client_secret_post', 'scopes': ['insight:read'], 'uses_default_scopes': False,
            'needs_signing_key': True, 'can_create_accounts': True, 'can_provision_resources': True,
            'organization_link': 'this_organization', 'metadata_document': '{"client_name": "Second"}',
        },
    }, '2026-01-02T00:00:00Z')

    # Another organization's row must never surface (test_list_does_not_return_apps_from_other_org).
    other_org = str(uuid4())
    stack.pg_query(db, f"INSERT INTO dashhog.posthog_organization(id,name,slug) VALUES('{other_org}','Other Org','{other_org}')")
    foreign = str(uuid4())
    stack.pg_query(db, f"""
        INSERT INTO dashhog.posthog_oauth_application(id,organization_id,team_id,client_id,data)
        VALUES('{foreign}','{other_org}',{team_id},'cid-foreign','{{"name":"Other App"}}'::jsonb)""")

    listing = send('GET', base)
    check(listing['count'] == 2, f'org-scoped count: {listing}')
    # Ordered most-recent-first (test_list_ordered_by_most_recent_first).
    check(listing['results'][0]['id'] == second and listing['results'][1]['id'] == first, f'order: {listing}')
    check(set(listing['results'][0]) == EXPECTED_FIELDS, f'list fields: {sorted(listing["results"][0])}')
    for sensitive in ('client_secret', 'redirect_uris', 'skip_authorization', 'algorithm', 'user'):
        check(sensitive not in listing['results'][1], f'{sensitive} leaked: {listing["results"][1]}')
    check(listing['results'][1]['redirect_uris_list'] == ['https://example.com/callback'], f'first redirect_uris_list: {listing}')
    check(listing['results'][0]['redirect_uris_list'] == ['https://a.com/cb', 'https://b.com/cb'], f'second redirect_uris_list: {listing}')
    check(listing['results'][0]['provisioning_status'] == 'declined', f'declined partner status: {listing["results"][0]}')
    check(listing['results'][0]['provisioning_review']['partner_message'] == 'Add a homepage.', f'review: {listing["results"][0]}')
    check(listing['results'][1]['provisioning_status'] == 'not_a_partner', f'non-partner status: {listing["results"][1]}')
    check(listing['results'][1]['provisioning_review'] is None, f'no review is null: {listing["results"][1]}')
    check(listing['results'][1]['is_verified'] is True, f'is_verified: {listing["results"][1]}')

    # Explicit organization id path also works.
    explicit = send('GET', f'/api/organizations/{org}/oauth_applications/')
    check(explicit['count'] == 2, f'explicit org list: {explicit}')

    # Detail: registration present only on detail (test_detail_shows_...).
    detail = send('GET', f'{base}{second}/')
    check(detail['registration']['client_uri'] == 'https://builder.example.com', f'registration: {detail}')
    check(detail['registration']['organization_link'] == 'this_organization', f'registration link: {detail}')
    send('GET', f'{base}{foreign}/', status=404)
    send('GET', f'{base}not-a-uuid/', status=404)

    # review_note (test_review_note_sends_the_review_back_to_staff + cooldown).
    answered = send('POST', f'{base}{second}/review_note/', {'note': 'We added a homepage.'})
    check(answered['provisioning_status'] == 'waiting_for_staff', f'note reopens review: {answered}')
    check(answered['provisioning_review']['status'] == 'needs_human', f'note status: {answered}')
    check(answered['provisioning_review']['decided_at'] is None, f'note decided_at: {answered}')
    check(answered['provisioning_review']['timeline'][-1]['kind'] == 'partner_note', f'note timeline kind: {answered}')
    check(answered['provisioning_review']['timeline'][-1]['message'] == 'We added a homepage.', f'note timeline message: {answered}')
    check('registration' in answered, f'note returns detail: {sorted(answered)}')
    send('POST', f'{base}{second}/review_note/', {'note': 'It describes the product.'})
    refused = send('POST', f'{base}{second}/review_note/', {'note': 'And the pricing.'}, 400)
    check('note' in refused, f'cooldown refusal: {refused}')
    send('POST', f'{base}{second}/review_note/', {'note': ''}, 400)
    send('POST', f'{base}{second}/review_note/', {}, 400)
    send('POST', f'{base}{second}/review_note/', {'note': 'x' * 4001}, 400)
    send('GET', f'{base}{second}/review_note/', status=405)
    # No review row refuses (400, never 503).
    no_review = send('POST', f'{base}{first}/review_note/', {'note': 'Hello?'}, 400)
    check('note' in no_review, f'no-review refusal: {no_review}')

    # Error shapes: 404 detail, 405 unsupported method, 400 bad input.
    missing = send('GET', f"{base}{uuid4()}/", status=404)
    check(missing == {'detail': 'Not found.'}, f'404 shape: {missing}')
    send('POST', f'{base}{first}/', {'name': 'x'}, 405)
    send('DELETE', base, status=405)
    send('PUT', base, {'name': 'x'}, 405)
    send('POST', base, ['not', 'an', 'object'], 400)
    send('GET', base + 'not-a-uuid-of-any-sort-here/', status=404)

    # OrganizationAdminReadPermissions: a plain member is refused even reads.
    stack.pg_query(db, f"UPDATE dashhog.posthog_organizationmembership SET level=1 WHERE organization_id='{org}'")
    try:
        send('GET', base, status=403)
        send('GET', f'{base}{first}/', status=403)
    finally:
        stack.pg_query(db, f"UPDATE dashhog.posthog_organizationmembership SET level=15 WHERE organization_id='{org}'")
    restored = send('GET', base)
    check(restored['count'] == 2, f'restored admin list: {restored}')

    # DELETE scaffold parity-v1.
    send('DELETE', f'{base}{first}/', status=204)
    send('GET', f'{base}{first}/', status=404)
    print('PASS  oauth_applications parity-v1 CRUD + review_note')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-oauth_applications-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
