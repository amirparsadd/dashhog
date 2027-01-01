"""HTTP regressions for core comments, ported from posthog/api/test/test_comments.py
at verify/posthog.rev (test_creates_comment_successfully,
test_updates_content_and_increments_version, test_empty_comments_list,
test_lists_comments, test_lists_comments_filtering,
test_lists_comments_filtered_by_author, test_lists_comments_thread,
test_count_comments, test_count_comments_with_emoji_filtering,
test_creates_comment_with_validation_errors, test_rejects_non_object_comment_context).

Upstream: posthog/api/comments.py CommentViewSet registered at
posthog/api/rest_router.py:494-499; serializer shape at comments.py:356.
Deferred upstream (documented in the PR): Slack thread actions, mentions
and email notifications, ticket/observation/desktop object-level access
checks, cursor pagination, and activity logging / analytics capture.
"""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
from uuid import UUID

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
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}, body {body[:200]}')
            return json.loads(body) if body else None
        finally:
            client.close()

    base = '/api/projects/1/comments/'
    app.request(base, auth='', expected=401)
    me = app.request(ME)

    # test_empty_comments_list
    listing = send('GET', base)
    check(listing == {'count': 0, 'next': None, 'previous': None, 'results': []}, f'empty list: {listing}')

    # test_creates_comment_with_validation_errors / test_rejects_non_object_comment_context
    bad = send('POST', base, {'content': 'This is a comment'}, 400)
    check(bad.get('attr') == 'scope' and bad.get('code') == 'required', f'missing scope: {bad}')
    bad = send('POST', base, {'content': 'This is a comment', 'scope': 'Notebook', 'item_context': []}, 400)
    check(bad.get('attr') == 'item_context', f'non-object context: {bad}')
    bad = send('POST', base, {'scope': 'Notebook'}, 400)
    check('content' in bad.get('detail', ''), f'missing content: {bad}')
    send('POST', base, None, 400)

    # test_creates_comment_successfully: exact serializer shape.
    created = send('POST', base, {'content': 'This is a comment', 'scope': 'Notebook'}, 201)
    UUID(created['id'])
    check({k: created[k] for k in created if k not in ('id', 'created_by', 'created_at')} == {
        'content': 'This is a comment', 'rich_content': None, 'deleted': False, 'version': 0,
        'item_id': None, 'item_context': None, 'scope': 'Notebook', 'source_comment': None,
        'is_task': False, 'completed_at': None, 'completed_by': None, 'slack_thread': None}, f'create shape: {created}')
    check(created['created_by']['id'] == me['id'], f"created_by: {created['created_by']}")
    check(set(created) == {'id', 'created_by', 'content', 'rich_content', 'deleted', 'version', 'created_at',
                           'item_id', 'item_context', 'scope', 'source_comment', 'is_task', 'completed_at',
                           'completed_by', 'slack_thread'}, f'create keys: {sorted(created)}')

    detail = send('GET', f"{base}{created['id']}/")
    check(detail == created, f'detail: {detail}')
    send('GET', base + 'not-a-uuid/', status=404)
    send('GET', f"{base}{UUID(int=0)}/", status=404)
    send('POST', f"{base}{created['id']}/", {'content': 'x'}, 405)

    # test_updates_content_and_increments_version
    updated = send('PATCH', f"{base}{created['id']}/", {'content': 'This is an edited comment'})
    check(updated['content'] == 'This is an edited comment' and updated['version'] == 1, f'update: {updated}')
    check({k: updated[k] for k in ('scope', 'item_id', 'deleted')} == {'scope': 'Notebook', 'item_id': None, 'deleted': False},
          f'update preserves fields: {updated}')

    # test_lists_comments + test_lists_comments_filtering (fresh rows, newest first).
    def make(content, **extra):
        return send('POST', base, {'content': content, **extra}, 201)

    make('comment notebook-1', scope='Notebook', item_id='1')
    make('comment notebook-2', scope='Notebook', item_id='2')
    make('comment dashboard-1', scope='Dashboard', item_id='1')
    filtered = send('GET', base + '?scope=Notebook&item_id=2')
    check(filtered['count'] == 1 and filtered['results'][0]['content'] == 'comment notebook-2', f'filter: {filtered}')
    mine = send('GET', f"{base}?scope=Notebook&created_by={me['id']}")
    check(mine['count'] == 3, f'created_by filter: {mine["count"]}')
    send('GET', base + '?created_by=not-a-user-id', status=400)
    page1 = send('GET', base + '?scope=Notebook&limit=2')
    page2 = send('GET', base + '?scope=Notebook&limit=2&offset=2')
    check(page1['count'] == page2['count'] == 3 and page1['results'][0]['id'] != page2['results'][0]['id'], 'offset paging')
    env_listing = send('GET', '/api/environments/1/comments/?scope=Notebook')
    check(env_listing['count'] == 3, f'environments prefix: {env_listing["count"]}')

    # test_lists_comments_thread: replies inherit root scope/item, newest first.
    root = make('root', scope='Notebook', item_id='1')
    reply1 = make('comment reply', source_comment=root['id'])
    check(reply1['scope'] == 'Notebook' and reply1['item_id'] == '1' and reply1['source_comment'] == root['id'],
          f'reply inheritance: {reply1}')
    make('comment other reply', source_comment=root['id'])
    send('POST', base, {'content': 'bad task reply', 'source_comment': root['id'], 'is_task': True}, 400)
    for url in [f"{base}{root['id']}/thread/", f"{base}?source_comment={root['id']}"]:
        thread = send('GET', url)
        check([r['content'] for r in thread['results']] == ['comment other reply', 'comment reply'], f'thread {url}: {thread}')

    # test_count_comments / test_count_comments_with_emoji_filtering
    check(send('GET', base + 'count/?scope=Notebook') == {'count': 6}, 'count scope')
    make('👍', scope='Notebook', item_id='1', item_context={'is_emoji': True})
    check(send('GET', base + 'count/?scope=Notebook')['count'] == 7, 'count includes emoji by default')
    check(send('GET', base + 'count/?scope=Notebook&exclude_emoji_reactions=true') == {'count': 6}, 'count excludes emoji')

    # Task complete/reopen actions (comments.py:1271-1320).
    plain = make('plain', scope='Notebook', item_id='1')
    send('POST', f"{base}{plain['id']}/complete/", {}, 400)
    task = make('do the thing', scope='Notebook', item_id='1', is_task=True)
    check(task['is_task'] is True and task['completed_at'] is None, f'task create: {task}')
    done = send('POST', f"{base}{task['id']}/complete/", {})
    check(done['completed_at'] and done['completed_by']['id'] == me['id'], f'complete: {done}')
    send('POST', f"{base}{task['id']}/complete/", {}, 400)
    reopened = send('POST', f"{base}{task['id']}/reopen/", {})
    check(reopened['completed_at'] is None and reopened['completed_by'] is None, f'reopen: {reopened}')
    send('POST', f"{base}{task['id']}/reopen/", {}, 400)
    send('PATCH', f"{base}{task['id']}/", {'is_task': False}, 400)

    # Hard delete is forbidden upstream (ForbidDestroyModel); soft delete via PATCH.
    send('DELETE', f"{base}{created['id']}/", status=405)
    check(send('GET', f"{base}{created['id']}/")['deleted'] is False, 'DELETE must not delete')
    soft = send('PATCH', f"{base}{created['id']}/", {'deleted': True})
    check(soft['deleted'] is True and soft['version'] == 1, f'soft delete keeps version: {soft}')
    send('GET', f"{base}{created['id']}/", status=404)
    check(send('GET', f"{base}{created['id']}/?deleted=true")['deleted'] is True, 'deleted=true retrieve')
    check(send('GET', base + f"?scope=Notebook&item_id=999")['results'] == [], 'deleted row hidden from list')
    restored = send('PATCH', f"{base}{created['id']}/", {'deleted': False, 'content': 'restored'})
    check(restored['deleted'] is False and restored['version'] == 2, f'restore via PATCH: {restored}')
    print('PASS  comments parity-v1 CRUD')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-comments-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
