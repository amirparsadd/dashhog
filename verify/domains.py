"""HTTP regressions for organization domains from posthog/api/test/test_organization_domain.py
at verify/posthog.rev (91bf421c3992a75773e7b2a5194978f76b57fa22).

Upstream citations (pin in verify/posthog.rev):
- posthog/api/rest_router.py:328-333 registers `domains`
  (OrganizationDomainViewset) on the organizations router:
  /api/organizations/{organization_id}/domains/.
- posthog/api/organization_domain.py:141-146 viewset (ModelViewSet,
  scope_object="organization", admin-write permissions, ordered by domain);
  :160-175 create -> 201; :192-229 destroy -> 204; :148-158 verify action;
  :231-246 scim/logs action (DEFERRED in parity-v1, see below).
- Serializer organization_domain.py:55-128: read-only verified_at /
  verification_challenge / is_verified / scim_base_url (:79-84), domain
  immutable on update (:86-90,:130-132), jit/sso dropped on create
  (:97-100), jit/sso blocked until verified (:110-120), DOMAIN_REGEX (:34,:105-108).
- Model posthog/models/organization_domain.py:155-172 (uuid pk, domain
  unique, verified_at nullable, jit default false, sso default "").
- Upstream tests ported from posthog/api/test/test_organization_domain.py:
  test_can_list_and_retrieve_domains (:59-75),
  test_cannot_list_or_retrieve_domains_for_other_org (:77-87, see divergence),
  test_create_domain read-only/drop-on-create fields (:92-134),
  test_cannot_create_duplicate_domain (:153-171),
  test_cannot_create_invalid_domain (:173-192),
  TestOrganizationDomainValidationNoDB domain matrix (:688-716 in file),
  test_can_update_jit_provisioning_and_sso_enforcement (:345-365),
  test_cannot_enforce_sso_or_enable_jit_on_unverified (:367-405),
  test_only_allowed_parameters_can_be_updated (:407-417),
  test_domain_cannot_be_changed_after_creation (:419-431),
  test_verified_domain_cannot_be_swapped (:433-448),
  test_admin_can_delete_domain (:486-510),
  test_cannot_request_verification_for_verified_domains (:303-319),
  test_domain_is_not_verified_with_missing_challenge (:230-249).

Parity-v1 divergences exercised/documented here:
- verify performs no DNS TXT lookup (Blood has no TXT resolver): an
  unverified domain stays unverified with 200, matching upstream's
  missing-challenge outcome; only the already-verified 400 is ported.
  Verification is therefore seeded directly in PostgreSQL below.
- scim/logs is deferred (falls through to the central 404).
- Another organization's domains answer central 404 (no membership ->
  pg_scoped_team null) where upstream answers 403
  (test_organization_domain.py:85-87) -- fixing needs server.blood.
- Cloud/feature gates (automatic_provisioning) and the destroy
  would_block_self guard are not applied (no DashHog org store for either).
"""
from http.client import HTTPConnection
import json
import re
from pathlib import Path
import sys
import tempfile
from uuid import UUID, uuid4

sys.dont_write_bytecode = True
from stack import App, ME, Stack, check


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
            check(response.status == status,
                  f'{method} {path}: {response.status}, expected {status}: {body[:200]}')
            return json.loads(body) if body else None
        finally:
            client.close()

    org = app.request(ME)['organization']['id']
    base = f'/api/organizations/{org}/domains/'
    app.request(base, auth='', expected=401)

    listing = send('GET', base)
    check(listing['count'] == 0 and listing['results'] == [], f'empty list: {listing}')

    # Create: read-only fields in the payload are ignored and jit/sso are
    # dropped on create (upstream test_create_domain).
    created = send('POST', base, {
        'domain': 'myposthog.com',
        'verified_at': '2022-01-01T14:25:25.000Z',
        'verification_challenge': '123',
        'jit_provisioning_enabled': True,
        'sso_enforcement': 'saml',
    }, 201)
    UUID(created['id'])  # uuid pk (UUIDTModel)
    check(created['domain'] == 'myposthog.com', f'create: {created}')
    check(created['verified_at'] is None and created['is_verified'] is False, f'verified: {created}')
    check(created['jit_provisioning_enabled'] is False, f'jit dropped on create: {created}')
    check(created['sso_enforcement'] == '', f'sso dropped on create: {created}')
    check(re.fullmatch(r'[0-9A-Za-z_-]{32,}', created['verification_challenge']),
          f'challenge: {created}')
    check(created['scim_base_url'] is None, f'scim_base_url: {created}')
    did = created['id']

    # Invalid / duplicate creates (upstream invalid + duplicate tests).
    invalid = send('POST', base, {'domain': 'test@posthog.com'}, 400)
    check(invalid == {'type': 'validation_error', 'code': 'invalid_input',
                       'detail': 'Please enter a valid domain or subdomain name.',
                       'attr': 'domain'}, f'invalid envelope: {invalid}')
    for bad_domain in ('one.two.c', '--alpha.com', '\U0001f994\U0001f994\U0001f994.com',
                       'posthog', 'posthog.c0m', 'a..com', '-x.com', 'x-.com', ''):
        send('POST', base, {'domain': bad_domain}, 400)
    check(send('GET', base)['count'] == 1, 'invalid creates persisted rows')
    send('POST', base, {}, 400)
    send('POST', base, {'domain': None}, 400)
    send('POST', base, {'domain': 42}, 400)
    send('POST', base, ['not-an-object'], 400)
    send('POST', base, None, 400)
    dupe = send('POST', base, {'domain': 'myposthog.com'}, 400)
    check(dupe.get('code') == 'unique' and dupe.get('attr') == 'domain', f'duplicate: {dupe}')

    # List & retrieve, @current alias, ordering by domain.
    listing = send('GET', base)
    check(listing['count'] == 1 and listing['results'][0] == created, f'list: {listing}')
    detail = send('GET', f'{base}{did}/')
    check(detail == created, f'detail: {detail}')
    check(send('GET', '/api/organizations/@current/domains/')['count'] == 1, '@current list')
    check(send('GET', f'/api/organizations/@current/domains/{did}/') == created, '@current detail')
    second = send('POST', base, {'domain': 'aaa.example.co.uk'}, 201)
    names = [r['domain'] for r in send('GET', base)['results']]
    check(names == ['aaa.example.co.uk', 'myposthog.com'], f'ordered by domain: {names}')
    send('DELETE', f"{base}{second['id']}/", status=204)
    check(send('GET', base)['count'] == 1, 'count after delete')

    # Update gates on an unverified domain.
    gated = send('PATCH', f'{base}{did}/', {'sso_enforcement': 'google-oauth2'}, 400)
    check(gated.get('code') == 'verification_required' and gated.get('attr') == 'sso_enforcement',
          f'sso gate: {gated}')
    gated = send('PATCH', f'{base}{did}/', {'jit_provisioning_enabled': True}, 400)
    check(gated.get('code') == 'verification_required'
          and gated.get('attr') == 'jit_provisioning_enabled', f'jit gate: {gated}')
    # domain is immutable and read-only fields are ignored on update.
    patched = send('PATCH', f'{base}{did}/',
                   {'domain': 'evil.com', 'verified_at': '2020-01-01T12:12:12Z',
                    'verification_challenge': '123'})
    check(patched['domain'] == 'myposthog.com' and patched['verified_at'] is None
          and patched['verification_challenge'] == created['verification_challenge'],
          f'immutable/read-only patch: {patched}')
    # Field type errors are 400, never 503.
    send('PATCH', f'{base}{did}/', {'jit_provisioning_enabled': 'yes'}, 400)
    send('PATCH', f'{base}{did}/', {'sso_enforcement': 42}, 400)
    send('PATCH', f'{base}{did}/', {'sso_enforcement': 'x' * 29}, 400)
    send('PATCH', f'{base}{did}/', ['nope'], 400)

    # verify action: DNS is deferred in parity-v1, so an unverified domain
    # stays unverified (upstream missing-challenge outcome); seed verified_at
    # directly to exercise the verified paths.
    attempted = send('POST', f'{base}{did}/verify/')
    check(attempted['is_verified'] is False and attempted['verified_at'] is None,
          f'verify attempt: {attempted}')
    send('GET', f'{base}{did}/verify/', status=405)
    database = stack.databases['alpha']
    stack.pg_query(database, f"UPDATE dashhog.posthog_organizationdomain SET verified_at=now() WHERE id='{did}'")
    seeded = send('GET', f'{base}{did}/')
    check(seeded['is_verified'] is True and seeded['verified_at'], f'seeded verified: {seeded}')
    again = send('POST', f'{base}{did}/verify/', status=400)
    check(again == {'type': 'validation_error', 'code': 'already_verified',
                     'detail': 'This domain has already been verified.', 'attr': None},
          f'already verified: {again}')

    # Verified updates now apply; domain still cannot be swapped.
    updated = send('PATCH', f'{base}{did}/',
                   {'sso_enforcement': 'google-oauth2', 'jit_provisioning_enabled': True,
                    'domain': 'victim-corp.com'})
    check(updated['sso_enforcement'] == 'google-oauth2'
          and updated['jit_provisioning_enabled'] is True
          and updated['domain'] == 'myposthog.com', f'verified patch: {updated}')
    put = send('PUT', f'{base}{did}/', {'sso_enforcement': 'saml'})
    check(put['sso_enforcement'] == 'saml' and put['jit_provisioning_enabled'] is True,
          f'put: {put}')

    # Organization isolation: a second org sees none of this org's rows and
    # its own rows do not leak back (upstream other-org tests; status is the
    # central 404 divergence documented above, upstream expects 403).
    other = send('POST', '/api/organizations/', {'name': 'Other org'}, 201)
    other_base = f"/api/organizations/{other['id']}/domains/"
    check(send('GET', other_base)['count'] == 0, 'other org list leaked rows')
    send('GET', f'{other_base}{did}/', status=404)
    send('PATCH', f'{other_base}{did}/', {'sso_enforcement': 'saml'}, status=404)
    foreign = send('POST', other_base, {'domain': 'foreign.example.com'}, 201)
    check(send('GET', base)['count'] == 1, 'foreign create leaked into org list')
    send('DELETE', f"{other_base}{foreign['id']}/", status=204)
    send('DELETE', f"/api/organizations/{other['id']}/", status=204)
    check(send('GET', f'{base}{did}/')['domain'] == 'myposthog.com', 'org row lost after other-org delete')

    # Error shapes: malformed/unknown ids 404, unsupported methods 405,
    # deferred scim/logs falls through to 404.
    missing = send('GET', f'{base}{uuid4()}/', status=404)
    check(missing == {'detail': 'Not found.'}, f'404 shape: {missing}')
    send('GET', f'{base}not-a-uuid/', status=404)
    send('DELETE', base, status=405)
    send('POST', f'{base}{did}/', {'domain': 'x.com'}, status=405)
    send('PUT', base, {'domain': 'x.com'}, status=405)
    send('GET', base + '?limit=0', status=400)
    send('GET', f'{base}{did}/scim/logs/', status=404)

    send('DELETE', f'{base}{did}/', status=204)
    send('GET', f'{base}{did}/', status=404)
    send('DELETE', f'{base}{did}/', status=404)
    print('PASS  domains parity-v1 CRUD (org-scoped)')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-domains-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
