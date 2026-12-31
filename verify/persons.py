"""Run against a disposable direct-ingest DashHog with PostgreSQL and ClickHouse."""
import json
import os
import uuid
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

host = "http://127.0.0.1:" + os.environ["DASHHOG_PORT"]
token = os.environ["DASHHOG_TOKEN"]
base = "/api/projects/1/persons/"


def request(path, data=None, status=200, method=None):
    headers = {"Content-Type": "application/json"}
    if path.startswith("/api/"):
        headers["Authorization"] = "Bearer " + os.environ["DASHHOG_ADMIN_TOKEN"]
    payload = None if data is None else json.dumps(data).encode()
    try:
        response = urlopen(Request(host + path, payload, headers, method=method), timeout=10)
    except HTTPError as exc:
        response = exc
    with response:
        body = response.read()
        assert response.status == status, (path, response.status, body[:200])
        return json.loads(body or b"null")


def event(did, name="view", **props):
    return dict(uuid=str(uuid.uuid4()), distinct_id=did, event=name, properties=props)


def capture(*events, key=token):
    request("/batch/", {"api_key": key, "batch": events})


def people(did, route=base):
    return request(route + "?" + urlencode({"distinct_id": did}))["results"]


def main():
    prefix = uuid.uuid4().hex
    anon, user, alias, rival, skipped = [prefix + k for k in "abcde"]
    original = event(anon, **{"$set": {"tier": "trial", "old": 1}, "$set_once": {"first": 1}})
    capture(original, event(user, **{"$set": {"tier": "paid"}}),
            event(skipped, **{"$process_person_profile": False}))
    assert not people(skipped)
    target = people(user)[0]["uuid"]
    source = people(anon)[0]["uuid"]
    capture(event(user, "$identify", **{"$anon_distinct_id": anon, "$set_once": {"first": 2},
                                        "$set": {"name": "Ada"}, "$unset": ["old"]}),
            event(user, "$create_alias", alias=alias), original)
    p, = people(alias)
    assert p["uuid"] == target and p["is_identified"]
    assert set(p["distinct_ids"]) == {anon, user, alias}
    assert p["properties"]["tier"] == "paid" and p["properties"]["first"] == 1
    assert "old" not in p["properties"] and p["name"] == "Ada"
    request(base + source, status=404)
    capture(event(rival, "$identify"), event(user, "$create_alias", alias=rival),
            event(user, "$create_alias", alias="GuEsT"), event(user, "$exception", **{"$set": {"tier": 0}}))
    assert people(rival)[0]["uuid"] != target
    assert people(user)[0]["distinct_ids"] == p["distinct_ids"]
    assert people(user)[0]["properties"]["tier"] == "paid"
    capture(event(user, "$merge_dangerously", alias=rival))
    assert people(rival)[0]["uuid"] == target
    detail = base + target + "/"
    numeric = request(detail)["id"]
    assert request(base + str(numeric))["uuid"] == target
    request(detail + "update_property/", {"key": "score", "value": 7}, 202)
    query = urlencode({"distinct_id": user, "properties": json.dumps([{"key": "score", "operator": "gt", "value": 6}])})
    assert request(base + "?" + query)["results"][0]["uuid"] == target
    request(detail + "delete_property/", {"$unset": ["score"]}, 201)
    assert not request(base + "?" + query)["results"]
    batch = request(base + "batch_by_distinct_ids/", {"distinct_ids": [alias, user]})["results"]
    assert batch[alias]["uuid"] == batch[user]["uuid"] == target
    project = request("/api/projects/", {"name": prefix}, 201)
    other = f"/api/environments/{project['id']}/persons/"
    capture(original, key=project["api_token"])
    assert people(anon, other)[0]["uuid"] != target
    request(other + target, status=404)
    request(other + target, {"properties": {"tier": "wrong"}}, 404, "PATCH")
    assert request(detail)["properties"]["tier"] == "paid"
    request(detail + "split/", {"distinct_ids_to_split": [alias]}, 201)
    assert people(alias)[0]["uuid"] != target
    request(detail, status=202, method="DELETE")
    assert not people(user) and people(anon, other)
    print("Person identity, merges, edits, replay and tenant isolation passed")


if __name__ == "__main__":
    main()
