"""HTTP regressions for file_system from posthog/api/file_system/test/test_file_system.py
and test_file_system_shortcut.py at verify/posthog.rev.

Ported cases: test_list_files_initially_empty, test_create_file,
test_create_shortcut (shortcut flag on a tree row), test_retrieve_file,
test_update_file, test_delete_file, test_delete_folder_obj (recursive=false
409, recursive cascade), test_depth_on_create_multiple_segments,
test_list_by_depth, test_list_by_parent_and_path, test_list_by_type_filter,
test_search_files_by_path, test_search_plain_tokens_include_type,
test_create_file_with_auto_folders, test_move_files_and_folders,
test_move_folder_into_itself_is_rejected, test_link_file_endpoint,
test_count_of_files, test_the_tree_refuses_a_row_of_a_type_it_no_longer_files,
plus shortcut cases test_list_shortcuts_initially_empty, test_create_shortcut,
test_retrieve_shortcut, test_update_shortcut, test_delete_shortcut,
test_create_appends_to_end_of_order, test_reorder_sets_positions_and_returns_new_order
and bulk_update dedupe/removal.

Stored-rows divergences exercised implicitly: destroy deletes tree rows only
(backing objects untouched) and answers 204; ranked search/frequent/most_viewed/
log_view/unfiled/home_folder/undo_delete and tag/content-type enrichment are
deferred (see analytics/file_system_api.blood header).
"""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
import uuid

sys.dont_write_bytecode = True
from stack import App, Stack, check, ME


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
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}: {body[:300]!r}')
            return json.loads(body) if body else None
        finally:
            client.close()

    base = '/api/projects/1/file_system/'
    sbase = '/api/projects/1/file_system_shortcut/'
    app.request(base, auth='', expected=401)
    app.request(sbase, auth='', expected=401)

    # Empty lists (test_list_files_initially_empty / test_list_shortcuts_initially_empty)
    listing = send('GET', base)
    check(listing['count'] == 0 and listing['results'] == [], f'empty fs list: {listing}')
    slisting = send('GET', sbase)
    check(slisting['count'] == 0 and slisting['results'] == [], f'empty shortcut list: {slisting}')

    # Create with auto parent folders (test_create_file, test_create_file_with_auto_folders)
    created = send('POST', base, {'path': 'MyFolder/Document.txt', 'type': 'doc-file',
                                  'meta': {'description': 'A test file'}}, 201)
    uuid.UUID(created['id'])
    check(created['path'] == 'MyFolder/Document.txt' and created['type'] == 'doc-file', f'create: {created}')
    check(created['shortcut'] is False and created['depth'] == 2, f'create depth/shortcut: {created}')
    check(created['meta'] == {'description': 'A test file'}, f'create meta: {created}')
    check(created['ref'] is None and created['href'] is None, f'create nulls: {created}')
    check(created['last_viewed_at'] is None and created['user_access_level'] is None, f'create null fields: {created}')
    parents = send('GET', base + '?path=MyFolder')['results']
    check(len(parents) == 1 and parents[0]['type'] == 'folder' and parents[0]['depth'] == 1, f'auto folder: {parents}')

    # Shortcut flag on a tree row (test_create_shortcut)
    sc_row = send('POST', base, {'path': 'MyFolder/Linked.txt', 'type': 'doc-file', 'shortcut': True,
                                 'meta': {'description': 'A test file'}}, 201)
    check(sc_row['shortcut'] is True, f'tree shortcut row: {sc_row}')

    # Retrieve (test_retrieve_file)
    detail = send('GET', f"{base}{created['id']}/")
    check(detail == created, f'detail mismatch: {detail} vs {created}')

    # Filters: type / depth / parent / path / search (upstream search + list tests)
    check(send('GET', base + '?type=doc-file')['count'] == 2, 'type filter')
    check(send('GET', base + '?depth=1')['count'] == 1, 'depth filter')
    check(send('GET', base + '?parent=MyFolder')['count'] == 2, 'parent filter')
    check(send('GET', base + '?search=MyFolder')['count'] == 3, 'search path token (incl folder)')
    check(send('GET', base + '?search=Document')['count'] == 1, 'search Document')
    check(send('GET', base + '?search=type:doc-file')['count'] == 2, 'search type token')
    check(send('GET', base + '?search=flag')['count'] == 0, 'search no match')
    send('GET', base + '?include_content_type=invalid', status=400)
    send('GET', base + '?tags=finance', status=400)
    send('GET', base + '?tags=' + json.dumps(['finance']))  # valid JSON array; tag filtering deferred

    # Validation refusals (test_the_tree_refuses_a_row_of_a_type_it_no_longer_files)
    refused = send('POST', base, {'path': 'Filed/T', 'type': 'hog_flow', 'ref': str(uuid.uuid4())}, 400)
    check(refused.get('attr') == 'type', f'unfiled type refusal: {refused}')
    send('POST', base, {'type': 'doc'}, 400)
    send('POST', base, {'path': 'A/B', 'meta': [1, 2]}, 400)
    send('POST', base, {'path': 'A/B', 'meta': 'x'}, 400)
    send('POST', base, {'path': '///'}, 400)

    # Update / partial update depth (test_update_file, test_depth_on_partial_update)
    patched = send('PATCH', f"{base}{created['id']}/", {'path': 'NewPath/Renamed.txt', 'type': 'new-type'})
    check(patched['path'] == 'NewPath/Renamed.txt' and patched['type'] == 'new-type' and patched['depth'] == 2,
          f'patch: {patched}')
    send('PUT', f"{base}{created['id']}/", {'type': 'x'}, 400)

    # 404 / 405 shapes
    send('GET', f"{base}{uuid.uuid4()}/", status=404)
    send('GET', base + 'not-a-uuid/', status=404)
    send('DELETE', base, status=405)
    send('POST', f"{base}{created['id']}/", {'path': 'X/Y'}, 405)

    # Move folder + children, move-into-itself rejection (test_move_files_and_folders)
    folder = send('GET', base + '?path=MyFolder')['results'][0]
    moved = send('POST', f"{base}{folder['id']}/move/", {'new_path': 'Archive/Moved'})
    check(moved['path'] == 'Archive/Moved' and moved['depth'] == 2, f'move folder: {moved}')
    children = send('GET', base + '?parent=Archive/Moved')['results']
    # Document.txt was patched out to NewPath/ above, so only Linked.txt moves.
    check({c['path'] for c in children} == {'Archive/Moved/Linked.txt'}, f'move children: {children}')
    send('POST', f"{base}{folder['id']}/move/", {'new_path': 'Archive/Moved/Inside'}, 400)
    send('POST', f"{base}{folder['id']}/move/", {}, 400)
    send('POST', f"{base}{folder['id']}/move/", {'new_path': 'Archive/Moved'}, 400)

    # Link a file (test_link_file_endpoint); original stays put
    orig = send('POST', base, {'path': 'Docs/Orig.txt', 'type': 'doc-file'}, 201)
    linked = send('POST', f"{base}{orig['id']}/link/", {'new_path': 'Docs/Copy.txt'})
    check(linked['path'] == 'Docs/Copy.txt' and linked['shortcut'] is True and linked['id'] != orig['id'],
          f'link: {linked}')
    check(send('GET', f"{base}{orig['id']}/")['path'] == 'Docs/Orig.txt', 'link keeps original')

    # Count by id and by path (test_count_of_files)
    docs_folder = send('GET', base + '?path=Docs')['results'][0]
    counted = send('POST', f"{base}{docs_folder['id']}/count/")
    check(counted['count'] == 2 and len(counted['entries']) == 2 and counted['has_more'] is False, f'count: {counted}')
    counted2 = send('POST', base + 'count_by_path/?path=Docs')
    check(counted2['count'] == 2, f'count_by_path: {counted2}')
    send('POST', base + 'count_by_path/', status=400)
    send('POST', f"{base}{orig['id']}/count/", status=400)

    # Delete: non-empty folder without recursive -> 409; recursive -> cascade (test_delete_folder_obj)
    send('DELETE', f"{base}{docs_folder['id']}/?recursive=false", status=409)
    check(send('GET', base + '?parent=Docs')['count'] == 2, 'non-recursive refusal kept children')
    send('DELETE', f"{base}{docs_folder['id']}/", status=204)
    check(send('GET', base + '?parent=Docs')['count'] == 0, 'recursive delete cascaded')
    send('GET', f"{base}{orig['id']}/", status=404)

    # Single file delete (test_delete_file stored-rows shape)
    lone = send('POST', base, {'path': 'Lone.txt', 'type': 'doc-file'}, 201)
    send('DELETE', f"{base}{lone['id']}/", status=204)
    send('GET', f"{base}{lone['id']}/", status=404)
    send('DELETE', f"{base}{lone['id']}/", status=404)

    # ---- file_system_shortcut CRUD ----
    s1 = send('POST', sbase, {'path': 'Zebra', 'type': 't'}, 201)
    uuid.UUID(s1['id'])
    check(s1['order'] == 1 and s1['ref'] is None and s1['href'] is None, f'shortcut create: {s1}')
    dup = send('POST', sbase, {'path': 'Zebra', 'type': 't'}, 200)
    check(dup['id'] == s1['id'], f'shortcut duplicate returns existing: {dup}')
    s2 = send('POST', sbase, {'path': 'Apples', 'type': 't', 'href': '/apples'}, 201)
    check(s2['order'] == 2, f'shortcut appends order: {s2}')
    check(send('GET', sbase)['results'][0]['id'] == s1['id'], 'shortcut default ordering')
    check(send('GET', f"{sbase}{s2['id']}/") == s2, 'shortcut retrieve')
    patched_s = send('PATCH', f"{sbase}{s1['id']}/", {'path': 'newfile.txt', 'type': 'new-type'})
    check(patched_s['path'] == 'newfile.txt' and patched_s['type'] == 'new-type', f'shortcut patch: {patched_s}')
    send('POST', sbase, {'path': 'X', 'type': 'link'}, 400)
    send('POST', sbase, {'type': 't'}, 400)

    # Reorder (test_reorder_sets_positions_and_returns_new_order)
    reordered = send('POST', sbase + 'reorder/', {'ordered_ids': [s2['id'], s1['id']]})
    check([r['id'] for r in reordered] == [s2['id'], s1['id']], f'reorder: {reordered}')
    check([r['order'] for r in reordered] == [0, 1], f'reorder positions: {reordered}')
    unknown = send('POST', sbase + 'reorder/', {'ordered_ids': [str(uuid.uuid4())]}, 400)
    check('unknown_ids' in unknown, f'reorder unknown: {unknown}')
    send('POST', sbase + 'reorder/', {'ordered_ids': []}, 400)

    # Bulk update: add (dedupe) + remove (test_bulk_update_adds_removes_and_skips_duplicates)
    bulk = send('POST', sbase + 'bulk_update/', {
        'add': [{'path': 'Logs', 'type': 'logs', 'href': '/logs'},
                {'path': 'Logs', 'type': 'logs', 'href': '/logs'},
                {'path': 'Apples', 'type': 't', 'href': '/apples'}],
        'remove_ids': [s1['id']]})
    check(len(bulk) == 2 and bulk[0]['id'] == s2['id'] and bulk[1]['path'] == 'Logs', f'bulk_update: {bulk}')
    send('POST', sbase + 'bulk_update/', {'remove_ids': [str(uuid.uuid4())]}, 400)
    send('GET', f"{sbase}{s1['id']}/", status=404)

    send('DELETE', f"{sbase}{s2['id']}/", status=204)
    send('GET', f"{sbase}{s2['id']}/", status=404)

    # Restart persistence
    app.service.stop()
    app.start()
    check(send('GET', base + '?path=Archive/Moved')['count'] == 1, 'fs rows survive restart')
    check(send('GET', sbase)['count'] == 1, 'shortcut rows survive restart')

    # Team scoping: a sibling project must not see alpha's rows.
    org = app.request(ME)['organization']['id']
    project = send('POST', f'/api/organizations/{org}/projects/', {'name': 'Sibling'}, 201)['id']
    sibling = f'/api/environments/{project}/file_system/'
    check(app.request(sibling)['count'] == 0, 'sibling project leaked alpha rows')
    send('POST', sibling, {'path': 'SiblingOnly.txt', 'type': 'doc-file'}, 201)
    check(send('GET', base + '?path=SiblingOnly.txt')['count'] == 0, 'sibling row leaked into alpha')
    print('PASS  file_system parity-v1 CRUD + shortcuts, filters, move/link/count, restart')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-file_system-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
