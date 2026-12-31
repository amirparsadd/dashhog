"""Replay pinned TypeScript and Django person fixtures against a disposable direct-ingest server.

Run sh verify/reference.sh first. git show may lazily fetch individual pinned files.
Use the same DASHHOG_PORT, DASHHOG_ADMIN_TOKEN and DASHHOG_TOKEN as verify/persons.py.
"""
import ast
import re
import subprocess
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

from persons import base, capture, event, people, request

root = Path(__file__).resolve().parents[1]
pin = (root / "verify/posthog.rev").read_text().strip()


def pinned(path):
    return subprocess.check_output(
        ["git", "-C", root / ".reference/posthog", "show", f"{pin}:{path}"], text=True
    )


def property_fixtures():
    source = pinned("nodejs/src/ingestion/common/persons/person-update.test.ts")
    table = source.split("describe('projectEventOps'", 1)[1].split("it.each(", 1)[1].split(" as [string,", 1)[0]
    # The table is data only. Quote bare JS object keys and translate literal values.
    table = re.sub(r"([,{]\s*)([\w$]+):", r"\1'\2':", table)
    table = re.sub(r"\bnull\b(?=\s*[,}])", "None", table).replace("denied': true", "denied': True")
    cases = ast.literal_eval(table)
    assert len(cases) == 8
    for label, ops, before, expected in cases:
        did = uuid.uuid4().hex
        props = {"$" + k: ops[k] for k in ("set", "unset") if k in ops}
        if "setOnce" in ops:
            props["$set_once"] = ops["setOnce"]
        first = event(did, **{"$set": before})
        capture(first, event(did, "$exception" if ops.get("denied") else "pageview", **props))
        result, = people(did)
        assert result["properties"] == {**expected, "$creator_event_uuid": first["uuid"]}, label
    return len(cases)


def django_fixtures():
    source = ast.parse(pinned("posthog/api/test/test_person.py"))
    project = request("/api/projects/", {"name": uuid.uuid4().hex}, 201)
    route = f"/api/environments/{project['id']}/persons/"
    cases = 0
    for method in source.body:
        if not isinstance(method, ast.ClassDef) or method.name != "TestPerson":
            continue
        for test in method.body:
            if not isinstance(test, ast.FunctionDef) or test.name not in (
                "test_search", "test_person_property_values", "test_person_display_name_defaults"
            ):
                continue
            events = []
            for statement in test.body:
                if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
                    continue
                call = statement.value
                if getattr(call.func, "id", "") != "_create_person":
                    continue
                data = {k.arg: ast.literal_eval(k.value) for k in call.keywords if k.arg in ("distinct_ids", "properties")}
                events.append(event(data["distinct_ids"][0], **{"$set": data.get("properties", {})}))
            capture(*events, key=project["api_token"])
            if test.name == "test_search":
                assert len(request(route + "?search=another@gm")["results"]) == 1
                matches = request(route + "?search=distinct_id_3&include_matched_fields=true")["results"]
                assert [p["matched_fields"] for p in matches] == [["distinct_id"]]
            elif test.name == "test_person_property_values":
                values = request(route + "values/?key=random_prop")["results"]
                assert values == [{"name": "asdf", "count": 2}, {"name": "qwerty", "count": 1}]
                assert request(route + "values/?key=random_prop&value=qw")["results"] == values[1:]
            else:
                assert [p["name"] for p in request(route)["results"]][::-1] == [
                    "someone@gmail.com", "another_one", "distinct_id3"
                ]
            page = request(route + "?include_total&limit=2")
            assert page["count"] == len(events) and page["next"].startswith(route)
            first = page["results"][0]
            assert request("/api/person/" + first["uuid"])["distinct_ids"] == first["distinct_ids"]
            second = request(page["next"])
            assert second["previous"].startswith(route)
            ids = [p["id"] for p in page["results"] + second["results"]]
            assert len(set(ids)) == len(events)
            deleted = request(route + "bulk_delete/", {"ids": ids}, 202)
            assert deleted["persons_deleted"] == len(events) and not request(route)["results"]
            cases += 1
    assert cases == 3
    return cases


def merge_fixtures():
    # person-state.serial.test.ts "merge into distinct_id person and updates properties with $set/$set_once"
    anon, target = uuid.uuid4().hex, uuid.uuid4().hex
    source = event(anon, **{"$set": {"a": 1, "b": 2}})
    source["timestamp"] = "2024-01-01T04:04:00Z"
    survivor = event(target, **{"$set": {"b": 3, "c": 4, "d": 5}})
    survivor["timestamp"] = "2024-01-02T03:02:01Z"
    merge = event(target, "$identify", **{
        "$anon_distinct_id": anon, "$set": {"d": 6, "e": 7}, "$set_once": {"a": 8, "f": 9}
    })
    merge["timestamp"] = "2024-01-01T06:00:00Z"
    capture(source, survivor, merge)
    p, = people(anon)
    assert p["uuid"] == str(uuid.uuid5(uuid.UUID("932979b4-65c3-4424-8467-0b66ec27bc22"), "1:" + target))
    assert p["properties"] == {"a": 1, "b": 3, "c": 4, "d": 6, "e": 7, "f": 9,
                               "$creator_event_uuid": survivor["uuid"]}
    assert datetime.fromisoformat(p["created_at"]) == datetime.fromisoformat("2024-01-01T04:04:00+00:00")
    assert datetime.fromisoformat(p["last_seen_at"]) == datetime.fromisoformat("2024-01-02T03:00:00+00:00")
    assert p["id"] == p["uuid"] and p["is_identified"]
    detail = base + p["uuid"] + "/"
    request("/api/person/" + p["uuid"], status=404)  # legacy uses the newly selected project
    assert request(base + "batch_by_uuids/", {"uuids": [p["uuid"]]})["results"][p["uuid"]] == request(detail)
    request(base + "batch_by_uuids/", {"uuids": ["bad"]}, 400)
    request(detail + "split/", {"distinct_ids_to_split": [anon, target]}, 400)
    request(detail + "split/", {"main_distinct_id": "missing"}, 400)
    request(detail + "delete_property/", {"$unset": []}, 400)
    request(detail + "update_property/", {"key": "x"}, 400)
    request(detail, {"properties": {"email": "a+b@example.test", "json": {"a": [1, 2]}}}, 202, "PATCH")
    assert request(base + "?" + urlencode({"email": "a+b@example.test"}))["results"][0]["id"] == p["uuid"]
    request(detail + "update_property/", {"key": "x", "value": None}, 202)
    assert request(detail)["properties"]["x"] is None
    request(detail + "delete_property/", {"$unset": "x"}, 201)
    assert "x" not in request(detail)["properties"]
    request(detail + "?delete_events=true", status=400, method="DELETE")
    request(base + "bulk_delete/", {"distinct_ids": [anon, target]}, 202)
    assert not people(anon) and not people(target)


def cohort_fixtures():
    # posthog/api/test/test_person.py::TestPerson::test_person_cohorts
    project = request("/api/projects/", {"name": uuid.uuid4().hex}, 201)
    project_path = f"/api/projects/{project['id']}/"
    route = project_path + "persons/"
    capture(*(event(str(i), **{"$set": {"$some_prop": "something", "number": i}}) for i in (1, 2)),
            key=project["api_token"])
    second, = people("2", route)
    cohorts = []
    for key, value in [("$some_prop", "something"), ("number", 1), ("number", 2)]:
        cohorts.append(request(project_path + "cohorts/", {
            "name": f"cohort{len(cohorts) + 1}",
            "groups": [{"properties": [{"key": key, "value": value, "type": "person"}]}],
        }, 201))
    cohorts.append(request(project_path + "cohorts/", {
        "name": "cohort4", "is_static": True, "_create_static_person_ids": [second["uuid"]]
    }, 201))
    result = request(route + "cohorts/?person_id=" + second["uuid"])
    assert result["results"] == [
        {"id": cohorts[i]["id"], "name": cohorts[i]["name"], "count": n}
        for i, n in [(0, 2), (2, 1), (3, 1)]
    ], result
    numeric = request(route + second["uuid"])["id"]
    assert request(route + "cohorts/?person_id=" + str(numeric)) == result
    request(base + "cohorts/?person_id=" + second["uuid"], status=404)


def split_and_recreate():
    # When the ID that originally named a UUID is split off, the survivor retains that UUID.
    anon, user = uuid.uuid4().hex, uuid.uuid4().hex
    capture(event(anon), event(user, "$identify", **{"$anon_distinct_id": anon}))
    original, = people(anon)
    request(base + original["uuid"] + "/split/", {"main_distinct_id": user}, 201)
    detached, = people(anon)
    request(base + detached["uuid"], status=202, method="DELETE")
    capture(event(anon))
    assert people(user)[0]["uuid"] == original["uuid"] != people(anon)[0]["uuid"]


if __name__ == "__main__":
    print(f"{property_fixtures()} property and {django_fixtures()} API fixtures passed at {pin}")
    merge_fixtures()
    print("Merge, timestamps, batch lookup, validation, property updates and bulk deletion passed")
    split_and_recreate()
    cohort_fixtures()
    print("Split, re-creation, cohort membership and isolation passed")
