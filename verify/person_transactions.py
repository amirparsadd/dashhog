"""Run after bootstrap against a disposable PostgreSQL database using psql's PG* environment."""
import json
import subprocess
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

namespace = uuid.UUID("932979b4-65c3-4424-8467-0b66ec27bc22")


def sql(statement, *, fail=False):
    result = subprocess.run(
        ["psql", "-XqAt", "-v", "ON_ERROR_STOP=1"], input=statement, capture_output=True, text=True, timeout=20
    )
    if fail:
        assert result.returncode and "invalid input syntax for type timestamp" in result.stderr, result.stderr
    else:
        assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def record(did, source="", **changes):
    event = {
        "uuid": str(uuid.uuid4()),
        "distinct_id": did,
        "event": "$identify" if source else "view",
        "timestamp": "2025-01-01T00:00:00Z",
        "properties": {"$set": changes},
    }
    return [str(uuid.uuid5(namespace, "1:" + did)), source, event]


def ingest(*events, fail=False):
    batch = "\n".join(map(json.dumps, events))
    sql(f"SELECT dashhog.person_ingest(uuid,id,$batch${batch}$batch$) FROM dashhog.posthog_team WHERE id=1;", fail=fail)


def profile(did):
    result = sql(f"""SELECT dashhog.person_record(p,'list') FROM dashhog.posthog_person p
        JOIN dashhog.posthog_persondistinctid d ON (d.team_id,d.person_id)=(p.team_id,p.id)
        WHERE d.team_id=1 AND d.distinct_id='{did}';""")
    return json.loads(result) if result else None


def main():
    prefix = uuid.uuid4().hex
    target = prefix + "-target"
    sources = [prefix + f"-{i}" for i in range(12)]
    ingest(*(record(did, **{did: i}) for i, did in enumerate(sources)))
    before = profile(sources[0])
    update = record(target, sources[0], saved=True)
    invalid = record(target)
    invalid[2]["timestamp"] = "invalid"
    ingest(update, invalid, fail=True)
    assert profile(sources[0]) == before and not profile(target)
    # Retry the first event unchanged. A persisted deduplication marker would lose this update.
    ingest(update)
    assert profile(target)["properties"]["saved"]
    barrier = Barrier(len(sources))

    def merge(did):
        barrier.wait(timeout=10)
        ingest(record(target, did, **{"seen_" + did: True}))

    with ThreadPoolExecutor(max_workers=len(sources)) as pool:
        list(pool.map(merge, sources))
    person = profile(target)
    assert set(person["distinct_ids"]) == {target, *sources}
    for i, did in enumerate(sources):
        assert person["properties"][did] == i and person["properties"]["seen_" + did]
    assert sql(f"""SELECT count(*) FROM dashhog.posthog_person WHERE team_id=1 AND
        (properties ? 'seen_{sources[0]}' OR properties ?| ARRAY[{','.join(map(repr, sources))}]);""") == "1"
    print("Atomic rollback, same-UUID retry and 12 concurrent PostgreSQL merges passed")


if __name__ == "__main__":
    main()
