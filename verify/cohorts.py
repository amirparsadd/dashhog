"""Pinned posthog/api/test/test_cohort.py scenarios on a disposable direct-ingest server."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

if __name__ == "__main__" and len(sys.argv) == 2:
    from stack import App, Stack

    with tempfile.TemporaryDirectory(prefix="dashhog-cohorts-") as tmp:
        stack = Stack(Path(tmp))
        try:
            stack.postgres(("alpha",))
            stack.clickhouse()
            app = App(stack, Path(sys.argv[1]).resolve(strict=True), "alpha")
            app.start()
            subprocess.run([sys.executable, "-B", __file__], check=True, env=dict(
                os.environ, DASHHOG_PORT=str(app.port), DASHHOG_TOKEN=app.token, DASHHOG_ADMIN_TOKEN=app.admin))
        finally:
            stack.close()
    sys.exit(0)

from persons import request, capture, event, people, token

base = "/api/projects/1/cohorts/"
prefix = uuid.uuid4().hex
user = prefix + "-user"
capture(event(user, prefix, **{"$set": {"tier": "paid"}}), event(prefix + "-other"))
uid = people(user)[0]["uuid"]


def create(**kwargs):
    return request(base, {"name": prefix, **kwargs}, 201)


def detail(c):
    return base + str(c["id"]) + "/"


def filters(*leaves):
    return {"properties": {"type": "AND", "values": leaves}}


def member(c):
    return {"type": "cohort", "key": "id", "value": c["id"], "operator": "in"}


def flag(did=user, **props):
    return request("/flags/", {"token": token, "distinct_id": did, "person_properties": props})["featureFlags"].get(prefix, False)


dynamic = create(groups=[{"properties": {"tier": "paid"}}])
assert dynamic["count"] >= 1
assert request(base + "?search=" + prefix)["count"] == 1
fixed = create(is_static=True, _create_static_person_ids=[uid])
assert fixed["count"] == 1
page = request(detail(fixed) + "persons/?limit=1&search=" + user)
assert page["next"].endswith("offset=1") and not request(page["next"])["results"]
assert not request(detail(fixed) + "persons/?search=missing")["results"]
assert request(detail(fixed) + "persons/")["results"][0]["uuid"] == uid
nested = create(filters=filters(member(dynamic), member(fixed)))
assert nested["count"] == 1
request("/api/projects/1/feature_flags/", {"key": prefix, "filters": {
    "groups": [{"properties": [member(nested)], "rollout_percentage": 100}]}}, 201)
assert flag() and not flag(tier="free") and not flag(prefix + "-other")
for _ in range(2):
    request(detail(fixed) + "remove_person_from_static_cohort", {"person_id": uid}, 200, "PATCH")
assert not flag()
request(detail(fixed) + "add_persons_to_static_cohort", {"person_ids": [uid, uid]}, 200, "PATCH")
assert flag()
behavior = create(filters=filters({"type": "behavioral", "key": prefix, "value": "performed_event",
                                  "event_type": "events", "time_value": 1, "time_interval": "day"}))
assert behavior["count"] == 1
project = request("/api/projects/", {"name": prefix}, 201)
other = f"/api/environments/{project['id']}/"
capture(event(user, prefix), key=project["api_token"])
assert request(other + "cohorts/")["count"] == 0
request(other + "cohorts/" + str(fixed["id"]), status=404)
assert request(detail(behavior))["count"] == 1
request(detail(behavior), {"deleted": True}, 200, "PATCH")
request(detail(behavior), status=404)
request(detail(dynamic), {"filters": filters(member(nested))}, 400, "PATCH")
request(other + "cohorts/", {"name": prefix, "filters": filters(member(dynamic))}, 400)
snapshot = create(is_static=True, filters=filters(member(nested)))
assert snapshot["count"] == 1
request(detail(fixed) + "remove_person_from_static_cohort", {"person_id": uid}, 200, "PATCH")
assert request(detail(snapshot))["count"] == 1
assert request(detail(nested))["count"] == 0
multiple = create(filters=filters({"type": "behavioral", "key": prefix, "value": "performed_event_multiple",
                                   "event_type": "events", "operator": "gte", "operator_value": 2}))
assert multiple["count"] == 0
capture(event(user, prefix))
assert request(detail(multiple))["count"] == 1
request(detail(nested), {"filters": filters(member(multiple))}, 200, "PATCH")
assert flag() and not flag(prefix + "-other")
assert request(base + "?limit=1")["next"].endswith("offset=1")
assert dynamic["condition_type"]["person_properties"]
basic = request(base + "?basic=true&type=static&search=" + prefix)
assert basic["count"] == 2 and all("groups" not in row for row in basic["results"])
assert request(base + "?type=dynamic&search=" + prefix)["count"] == 3
print("PASS cohort criteria, event history, static edits, flag overrides and tenant boundaries")


def upload(csv, path=base, status=201, fields=None):
    from http.client import HTTPConnection

    boundary = "DashHog-" + uuid.uuid4().hex
    if fields is None:
        fields = [("name", prefix), ("is_static", "true"), ("filters", '{"properties":{}}')]
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
             for key, value in fields]
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="csv"; filename="ids.csv"\r\n'
                 'Content-Type: text/csv\r\n\r\n'.encode())
    parts.append(csv if isinstance(csv, bytes) else csv.encode())
    parts.append(f'\r\n--{boundary}--\r\n'.encode())
    client = HTTPConnection("127.0.0.1", int(os.environ["DASHHOG_PORT"]), timeout=15)
    try:
        client.request("POST" if path.endswith("cohorts/") else "PATCH", path, b"".join(parts), {
            "Content-Type": f'multipart/form-data; boundary="{boundary}"',
            "Authorization": "Bearer " + os.environ["DASHHOG_ADMIN_TOKEN"]})
        response = client.getresponse()
        data = response.read()
        assert response.status == status, (path, response.status, data[:300])
        if status < 300:
            return json.loads(data)
    finally:
        client.close()


def members(c):
    return {p["uuid"] for p in request(detail(c) + "persons/")["results"]}


email = prefix + "@example.org"
quoted = prefix + ', "سلام"'
capture(event(quoted, **{"$set": {"email": email}}))
qid = people(quoted)[0]["uuid"]
foreign = people(user, other + "persons/")[0]["uuid"]
assert foreign != uid
csv_cohort = upload(f'\ufeff\r\nname,Person .id,distinct-id,Email\r\n"multi\nline",{uid},{quoted},{email}\r\n'
                    f'short\r\nforeign,{foreign},{quoted},{email}\r\n')
assert members(csv_cohort) == {uid}
assert members(upload(f"email,Distinct_ID\n{email}, {user} \n")) == {uid}
assert members(upload(f"E-mail\n{email}\n{email}")) == {qid}
assert members(upload(f'"""{prefix}"""\n"{prefix}, ""سلام"""\n')) == {qid}
assert members(upload(f"person-id\n{foreign}\nunknown")) == set()
assert members(upload(user, fields=[("name", prefix), ("is_static", "true"),
                                    ("_create_static_person_ids", qid), ("_create_static_person_ids", uid)])) == {uid, qid}
for _ in range(2):
    assert upload(f"email\n{email}", detail(csv_cohort), 200, [])["count"] == 2
assert members(csv_cohort) == {uid, qid}
before = request(base)["count"]
upload("x\n" * 1_000_001, status=400)
upload("x" * 131_073, status=400)
request(base, {"name": prefix, "is_static": True, "_create_static_person_ids": [uid] * 1001}, 400)
for invalid in ("", "\n\r\n", "name,age\na,1", "email\n ", 'email\n"unterminated', b"bad\xff", "a\x00b"):
    upload(invalid, status=400)
    upload(invalid, detail(csv_cohort), 400, [("name", "must not persist")])
assert request(base)["count"] == before
assert request(detail(csv_cohort))["name"] == prefix and members(csv_cohort) == {uid, qid}
upload(user, other + f"cohorts/{csv_cohort['id']}/", 404, [])
assert upload(user, other + "cohorts/")["count"] == 1
request(detail(csv_cohort), {"filters": filters(member(dynamic))}, 400, "PATCH")
add = detail(fixed) + "add_persons_to_static_cohort/"
for invalid in ([], [foreign], ["invalid", uid], [uid] * 1001, None):
    request(add, {"person_ids": invalid}, 400, "PATCH")
assert not members(fixed)
request(add, {"person_ids": [uid] * 1000}, 200, "PATCH")
request(add, {"person_ids": [uid, foreign, uid]}, 200, "PATCH")
assert members(fixed) == {uid}
request(detail(fixed) + "remove_person_from_static_cohort/", {"person_id": foreign}, 404, "PATCH")
request(detail(dynamic) + "add_persons_to_static_cohort/", {"person_ids": [uid]}, 400, "PATCH")
assert members(fixed) == {uid}
print("PASS multipart CSV, ID precedence, repeated imports, atomic rejection and scoped edits")
