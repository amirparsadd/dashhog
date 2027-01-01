"""HTTP regressions for notebooks from
posthog/api/test/notebooks/test_notebook.py at verify/posthog.rev.

Parity-v1 scope: stored-row CRUD at /api/projects/1/notebooks/ addressed
by short_id (list/detail/create/update, soft delete via
PATCH {"deleted": true}, DELETE 405 per ForbidDestroyModel).
Rich-text->markdown conversion on create, collab/kernel/sql_v2/app
actions, activity log, recording_comments, sharing and folder sync are
deferred (see analytics/notebooks_api.blood header); on create, rich
text content is stored verbatim instead of converted.
"""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
from uuid import UUID

sys.dont_write_bytecode = True
from stack import App, Stack, check


def run(stack, binary):
    stack.postgres(('alpha',))
    stack.clickhouse()
    app = App(stack, binary, 'alpha')
    app.start()

    def send(method, path, data=None, status=200, auth=None, raw=False, headers=None):
        client = HTTPConnection('127.0.0.1', app.port, timeout=10)
        try:
            body = data if raw else (json.dumps(data) if data is not None else None)
            all_headers = {
                'Authorization': 'Bearer ' + (auth if auth is not None else app.admin),
                'Content-Type': 'application/json'}
            if headers:
                all_headers.update(headers)
            client.request(method, path, body, all_headers)
            response = client.getresponse()
            payload = response.read()
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}')
            return json.loads(payload) if payload else None
        finally:
            client.close()

    base = '/api/projects/1/notebooks/'
    app.request(base, auth='', expected=401)

    # test_empty_notebook_list
    listing = send('GET', base)
    check(listing['count'] == 0 and listing['results'] == [], f'empty list: {listing}')
    check(listing['next'] is None and listing['previous'] is None, f'pagination links: {listing}')

    empty_md = {"type": "doc", "content": [{"type": "ph-markdown-notebook",
              "attrs": {"nodeId": "markdown-notebook-v2", "markdown": ""}}]}

    # test_create_a_notebook (without_content): POST {} -> 201 with
    # upstream defaults (full serializer shape, app_* fields popped).
    created = send('POST', base, {}, 201)
    UUID(created['id'])  # upstream ids are UUIDs (UUIDTModel), not integers
    check(created['title'] is None and created['deleted'] is False, f'create defaults: {created}')
    check(created['content'] == empty_md, f'create content: {created}')
    check(created['text_content'] == '' and created['version'] == 0, f'create text/version: {created}')
    check(created['variables'] is None and created['parent_resource'] is None, f'create nullable: {created}')
    check(created['user_access_level'] == 'manager', f'create access: {created}')
    check(created['created_at'].endswith('Z'), f'created_at: {created}')
    check(len(created['short_id']) > 0, f'short_id generated: {created}')

    # test_gets_individual_notebook_by_shortid
    detail = send('GET', f"{base}{created['short_id']}/")
    check(detail == created, f'detail round-trip: {detail} vs {created}')

    # test_responds_not_modified_if_versions_match
    send('GET', f"{base}{created['short_id']}/", status=304,
         headers={'If-None-Match': str(created['version'])})

    # Minimal list serializer (notebook.py get_serializer_class):
    # no content/text_content/version on list rows.
    listing = send('GET', base)
    check(listing['count'] == 1, f'list count: {listing}')
    row = listing['results'][0]
    check('content' not in row and 'text_content' not in row and 'version' not in row,
          f'minimal list leaked full fields: {row}')
    check(row['short_id'] == created['short_id'] and row['deleted'] is False, f'list row: {row}')

    # test_create_a_notebook (with_markdown_content_and_stale_text):
    # markdown notebooks pass through and text_content mirrors markdown.
    md_content = {"type": "doc", "content": [{"type": "ph-markdown-notebook",
                  "attrs": {"nodeId": "markdown-notebook-v2", "markdown": "# Test\n\nBody"}}]}
    md = send('POST', base, {'content': md_content, 'text_content': 'stale search text'}, 201)
    check(md['content'] == md_content, f'markdown create content: {md}')
    check(md['text_content'] == '# Test\n\nBody', f'markdown create text: {md}')

    # Rich-text create stores verbatim in parity-v1 (upstream converts
    # to a markdown notebook; conversion is deferred).
    rich = {"type": "doc", "content": [{"type": "paragraph",
            "content": [{"type": "text", "text": "Body"}]}]}
    rich_created = send('POST', base, {'content': rich}, 201)
    check(rich_created['content'] == rich, f'rich create verbatim: {rich_created}')

    # test_create_notebook_with_custom_short_id
    custom = send('POST', base, {'title': 'From Artifact', 'short_id': 'abcd'}, 201)
    check(custom['short_id'] == 'abcd' and custom['title'] == 'From Artifact', f'custom: {custom}')
    check(send('GET', f'{base}abcd/')['title'] == 'From Artifact', 'custom detail')

    # Duplicate short_id rejected; existing row untouched
    # (test_create_notebook_rejects_duplicate_short_id...).
    dup = send('POST', base, {'title': 'Replacement', 'short_id': 'abcd'}, 400)
    check(dup.get('code') == 'unique' and dup.get('attr') == 'short_id', f'duplicate: {dup}')
    check(send('GET', f'{base}abcd/')['title'] == 'From Artifact', 'duplicate changed existing')

    # test_create_notebook_rejects_invalid_short_id
    send('POST', base, {'title': 'Bad', 'short_id': 'a' * 13}, 400)
    send('POST', base, {'title': 'Bad', 'short_id': 'ab-cd!'}, 400)

    # test_updates_notebook: content+title+version patch increments version.
    patched = send('PATCH', f"{base}{created['short_id']}/",
                   {'content': {'some': 'updated content'}, 'version': created['version'],
                    'title': 'New title'})
    check(patched['content'] == {'some': 'updated content'}, f'patch content: {patched}')
    check(patched['title'] == 'New title' and patched['version'] == created['version'] + 1,
          f'patch version: {patched}')
    check(patched['last_modified_at'] >= created['last_modified_at'], f'patch ts: {patched}')

    # Stale version with content is a 409 Conflict upstream (update(), :634-635).
    send('PATCH', f"{base}{created['short_id']}/",
         {'content': {'some': 'stale'}, 'version': created['version']}, 409)

    # Title-only patch does not move the version.
    titled = send('PATCH', f"{base}{created['short_id']}/", {'title': 'Again'})
    check(titled['version'] == patched['version'], f'title-only version: {titled}')

    # test_cannot_change_short_id: accepted and ignored upstream.
    renamed = send('PATCH', f"{base}{created['short_id']}/",
                   {'short_id': 'something', 'version': titled['version']})
    check(renamed['short_id'] == created['short_id'], f'short_id change: {renamed}')

    # Update derivation mirrors create: new markdown content without an
    # explicit text_content re-derives it; explicit text is kept, and a
    # title-only patch does not re-derive over it.
    md2_content = {"type": "doc", "content": [{"type": "ph-markdown-notebook",
                   "attrs": {"nodeId": "markdown-notebook-v2", "markdown": "# Updated\n\nNew body"}}]}
    md2 = send('PATCH', f"{base}{md['short_id']}/",
               {'content': md2_content, 'version': md['version']})
    check(md2['text_content'] == '# Updated\n\nNew body' and md2['version'] == md['version'] + 1,
          f'markdown update text: {md2}')
    chosen = send('PATCH', f"{base}{md['short_id']}/", {'text_content': 'chosen search text'})
    check(chosen['text_content'] == 'chosen search text', f'explicit update text: {chosen}')
    retitled = send('PATCH', f"{base}{md['short_id']}/", {'title': 'MD title'})
    check(retitled['text_content'] == 'chosen search text', f'title-only text kept: {retitled}')

    # TestNotebookVariables: round-trip, null default, uniqueness, names.
    variables = [{'name': 'country', 'type': 'string', 'value': 'US'},
                 {'name': 'lookback_days', 'type': 'number', 'value': 30}]
    var_created = send('POST', base, {'content': None}, 201)
    check(var_created['variables'] is None, f'variables default: {var_created}')
    var_url = f"{base}{var_created['short_id']}/"
    check(send('PATCH', var_url, {'variables': variables})['variables'] == variables, 'variables patch')
    check(send('GET', var_url)['variables'] == variables, 'variables round-trip')
    send('PATCH', var_url, {'variables': [variables[0], variables[0]]}, 400)
    send('PATCH', var_url, {'variables': [{'name': '7days', 'type': 'string', 'value': 'x'}]}, 400)
    send('PATCH', var_url, {'variables': [{'name': 'filters', 'type': 'string', 'value': 'x'}]}, 400)

    # test_cannot_list_deleted_notebook + soft delete (DELETE is 405,
    # ForbidDestroyModel). Order is -last_modified_at.
    one = send('POST', base, {}, 201)
    two = send('POST', base, {}, 201)
    three = send('POST', base, {}, 201)
    send('DELETE', f"{base}{two['short_id']}/", status=405)
    send('PATCH', f"{base}{two['short_id']}/", {'deleted': True})
    send('GET', f"{base}{two['short_id']}/", status=404)
    listed_ids = [r['short_id'] for r in send('GET', base)['results']]
    check(two['short_id'] not in listed_ids, f'deleted listed: {listed_ids}')
    check(listed_ids[:2] == [three['short_id'], one['short_id']], f'delete order: {listed_ids}')

    # Undelete restores visibility (safely_get_queryset update exception).
    send('PATCH', f"{base}{two['short_id']}/", {'deleted': False})
    check(send('GET', f"{base}{two['short_id']}/")['short_id'] == two['short_id'], 'undelete')

    # List filters: short_id (filterset_fields) and search (title/text).
    check(send('GET', base + '?short_id=abcd')['count'] == 1, 'short_id filter')
    check(send('GET', base + '?search=Artifact')['count'] == 1, 'search filter')
    check(send('GET', base + '?search=definitely-not-there')['count'] == 0, 'search miss')

    # Bad input is 400, never 503.
    send('POST', base, '{not json', 400, raw=True)
    send('POST', base, ['not', 'an', 'object'], 400)
    send('POST', base, {'title': 'x' * 257}, 400)
    send('POST', base, {'title': 42}, 400)
    send('POST', base, {'deleted': 'yes'}, 400)
    send('PATCH', f"{base}{created['short_id']}/", {'version': 'zero'}, 400)

    # 404 shape for unknown short_id (lookup is by short_id, not id).
    missing = send('GET', base + 'zzzz9999/', status=404)
    check(missing == {'detail': 'Not found.'}, f'404 shape: {missing}')
    send('PATCH', base + 'zzzz9999/', {'title': 'x'}, status=404)

    # Unsupported method on a detail path.
    send('POST', f"{base}{created['short_id']}/", {}, 405)
    print('PASS  notebooks parity-v1 CRUD')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-notebooks-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
