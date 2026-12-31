"""Pinned posthog/api/test/test_cohort.py scenarios on a disposable direct-ingest server."""
import uuid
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
