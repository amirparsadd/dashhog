"""HTTP regressions for conversations tickets/macros.

Ported from upstream at verify/posthog.rev:
- products/conversations/backend/api/tests/test_tickets.py
  (list/retrieve by UUID and by ticket_number, invalid identifier 404,
  update by ticket_number, soft delete 204, status/priority filters,
  invalid filter values ignored)
- products/conversations/backend/api/tests/test_ticket_macros.py
  (create lowercases shortcut, duplicate shortcut 400, invalid slug 400,
  PATCH keeps omitted fields, PUT 405, used increments usage_count,
  delete 204, other-team/unknown macro 404)

Routes: products/conversations/backend/routes.py registers
TicketViewSet at r"conversations/tickets" and TicketMacroViewSet at
r"conversations/macros" on routers.projects.

Note: upstream TicketViewSet.create raises 405 (tickets arrive via
widget/email intake); parity-v1 creates tickets via POST so the CRUD
surface can be exercised without the deferred intake channels.
"""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile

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
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}: {payload!r}')
            return json.loads(payload) if payload else None
        finally:
            client.close()

    tickets = '/api/projects/1/conversations/tickets/'
    macros = '/api/projects/1/conversations/macros/'
    app.request(tickets, auth='', expected=401)
    app.request(macros, auth='', expected=401)

    # --- Tickets -----------------------------------------------------------
    listing = send('GET', tickets)
    check(listing['count'] == 0 and listing['results'] == [], f'empty list: {listing}')

    first = send('POST', tickets, {
        'distinct_id': 'user-123', 'widget_session_id': 'sess-1',
        'channel_source': 'widget', 'status': 'new',
        'anonymous_traits': {'name': 'Jane'}, 'tags': ['alpha'],
    }, 201)
    check(first['status'] == 'new' and first['distinct_id'] == 'user-123', f'create: {first}')
    check(first['ticket_number'] == 1, f'ticket_number allocated: {first}')
    check(first['anonymous_traits'] == {'name': 'Jane'} and first['tags'] == ['alpha'], f'traits/tags: {first}')
    check(first['priority'] is None and first['person'] is None, f'nullable fields: {first}')

    second = send('POST', tickets, {
        'distinct_id': 'user-456', 'widget_session_id': 'sess-2',
        'channel_source': 'email', 'status': 'open', 'priority': 'high',
    }, 201)
    check(second['ticket_number'] == 2 and second['priority'] == 'high', f'second: {second}')

    send('POST', tickets, {'status': 'bogus'}, 400)
    send('POST', tickets, raw='not json', status=400)
    send('POST', tickets, ['not', 'an', 'object'], 400)

    listing = send('GET', tickets)
    check(listing['count'] == 2, f'list count: {listing}')
    check(send('GET', tickets + '?status=new')['count'] == 1, 'status filter')
    check(send('GET', tickets + '?status=new,invalid,open')['count'] == 2, 'invalid status entries ignored')
    check(send('GET', tickets + '?priority=invalid')['count'] == 2, 'invalid priority filter ignored')
    check(send('GET', tickets + '?priority=high')['count'] == 1, 'priority filter')
    check(send('GET', tickets + '?search=user-456')['count'] == 1, 'search filter')
    # Upstream encodes the "#" (test_tickets.py search=%23<n>): a bare "#"
    # is a URI fragment and well-behaved clients never send it. Numeric
    # searches match ticket_number exactly (ticket_filters.py:462-473),
    # so the "2" inside distinct_id "user-123" must not match.
    check(send('GET', tickets + '?search=%232')['count'] == 1, 'ticket_number search')
    check(send('GET', tickets + '?search=2')['count'] == 1, 'bare ticket_number search')

    detail = send('GET', f"{tickets}{first['id']}/")
    check(detail['id'] == first['id'] and detail['status'] == 'new', f'detail by uuid: {detail}')
    by_number = send('GET', f"{tickets}{first['ticket_number']}/")
    check(by_number['id'] == first['id'], f'detail by ticket_number: {by_number}')
    missing = send('GET', tickets + 'invalid/', status=404)
    check(missing == {'detail': 'Not found.'}, f'404 shape: {missing}')
    send('GET', tickets + '00000000-0000-0000-0000-000000000000/', status=404)

    patched = send('PATCH', f"{tickets}{first['ticket_number']}/", {'status': 'resolved', 'priority': 'low'})
    check(patched['status'] == 'resolved' and patched['priority'] == 'low', f'patch by number: {patched}')
    check(patched['distinct_id'] == 'user-123', f'patch keeps fields: {patched}')
    send('PATCH', f"{tickets}{first['id']}/", {'status': 'closed'}, 400)
    send('PATCH', f"{tickets}{first['id']}/", {'anonymous_traits': 'Jane'}, 400)

    # Snooze implies on_hold / open when no explicit status is sent.
    snoozed = send('PATCH', f"{tickets}{second['id']}/", {'snoozed_until': '2027-01-04T00:00:00Z'})
    check(snoozed['status'] == 'on_hold', f'snooze implies on_hold: {snoozed}')
    unsnoozed = send('PATCH', f"{tickets}{second['id']}/", {'snoozed_until': None})
    check(unsnoozed['status'] == 'open' and unsnoozed['snoozed_until'] is None, f'unsnooze: {unsnoozed}')

    send('POST', f"{tickets}{first['id']}/", {'status': 'open'}, 405)

    send('DELETE', f"{tickets}{first['id']}/", status=204)
    send('GET', f"{tickets}{first['id']}/", status=404)
    send('DELETE', f"{tickets}{first['id']}/", status=404)
    check(send('GET', tickets)['count'] == 1, 'soft-deleted ticket hidden from list')

    # --- Macros ------------------------------------------------------------
    listing = send('GET', macros)
    check(listing['count'] == 0 and listing['results'] == [], f'empty macros: {listing}')

    macro = send('POST', macros, {
        'name': 'Cancellation', 'body': 'Hi {{customer.first_name}}', 'shortcut': 'Cancel',
    }, 201)
    check(macro['shortcut'] == 'cancel' and macro['usage_count'] == 0, f'macro create: {macro}')
    check(macro['last_used_at'] is None and macro['visibility'] == 'shared', f'macro defaults: {macro}')
    check(macro['created_by']['id'] == 1, f'macro creator: {macro}')

    send('POST', macros, {'name': 'Other', 'body': 'Hello', 'shortcut': 'cancel'}, 400)
    send('POST', macros, {'name': 'Bad', 'body': 'Hello', 'shortcut': 'cancel subscription'}, 400)
    send('POST', macros, {'name': '  ', 'body': 'Hello'}, 400)
    send('POST', macros, {'name': 'NoBody'}, 400)

    quiet = send('POST', macros, {'name': 'Quiet', 'body': 'Bye', 'shortcut': 'quiet'}, 201)

    used = send('POST', f"{macros}{macro['id']}/used/")
    check(used['usage_count'] == 1 and used['last_used_at'] is not None, f'used: {used}')
    used = send('POST', f"{macros}{macro['id']}/used/")
    check(used['usage_count'] == 2, f'used again: {used}')
    send('GET', f"{macros}{macro['id']}/used/", status=405)

    listed = send('GET', macros)
    check([row['name'] for row in listed['results']] == ['Cancellation', 'Quiet'], f'macro order by usage: {listed}')
    paged = send('GET', macros + '?limit=1')
    check(paged['count'] == 2 and paged['next'] is not None, f'macro paging: {paged}')
    check(send('GET', macros + '?limit=1&offset=1')['next'] is None, 'macro paging last page')

    renamed = send('PATCH', f"{macros}{macro['id']}/", {'name': 'Renamed'})
    check(renamed['name'] == 'Renamed' and renamed['body'] == macro['body'] and renamed['shortcut'] == 'cancel',
          f'patch keeps omitted: {renamed}')
    send('PUT', f"{macros}{macro['id']}/", {'name': 'Replaced', 'body': 'x'}, 405)
    send('GET', macros + '00000000-0000-0000-0000-000000000000/', status=404)
    send('GET', f"{macros}{quiet['id']}/")

    send('DELETE', f"{macros}{quiet['id']}/", status=204)
    send('GET', f"{macros}{quiet['id']}/", status=404)
    print('PASS  conversations tickets + macros parity-v1 CRUD')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-conversations-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
