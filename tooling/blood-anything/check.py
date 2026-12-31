"""Draft and cross-check reviewed, dependency-free PostHog helpers in isolation."""

import argparse
import ast
import hashlib
import itertools
import json
import os
import re
import shutil
import string
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
CLI_REV = "4ea7f1fef1162582d62a738bc9520e1399a7a3b2"
CLI_SHA256 = "83c4dd16cac2c74b020a4f07d4e2efedfbdab52c41b9431949c222f8162249d0"
MODULE = "posthog/utils.py"
# Review each extracted function again before changing its digest. These are
# executed by the recorder, unlike the rest of the upstream Django module.
REVIEWED = {
    "_default_event_info_cache_key": "6b2f0644e8ffd14f2ea2357523955a12d221d6e98febfe4891f88c3360dcbd1f",
    "_has_person_email_cache_key": "d7ec12c597e514a9c2a64755905c669d5db2d1ffe216d836d377696e474df2dc",
    "generate_cache_key_prefix": "1525a33f0a440494a74e9f5201c16ced71f14c253f9b91a31d8a5609728ddc7a",
    "get_week_start_for_country_code": "2a8d93aa8ac2c259f6787d43df06dd5826456521ee3b1951e384af89408232da",
}


def pinned_file(path, url, digest, fetch):
    if path.is_file():
        data = path.read_bytes()
    elif fetch:
        with urlopen(url, timeout=30) as response:
            data = response.read(2_000_000)
    else:
        raise SystemExit(f"Missing {path}. Run with --fetch to retrieve pinned files.")
    if hashlib.sha256(data).hexdigest() != digest:
        raise SystemExit(f"Checksum mismatch for {path}. Refusing to run.")
    if not path.exists():
        path.write_bytes(data)
    return data


def extract(source):
    functions = {}
    for node in ast.parse(source).body:
        if not isinstance(node, ast.FunctionDef) or node.name not in REVIEWED:
            continue
        text = ast.get_source_segment(source, node)
        if (
            node.decorator_list
            or hashlib.sha256(text.encode()).hexdigest() != REVIEWED[node.name]
        ):
            raise SystemExit(f"{node.name} changed. Review upstream before recording.")
        # Blood Anything skips private names. Keep the original function body.
        functions[node.name] = text.replace("def _", "def ", 1)
    if functions.keys() != REVIEWED.keys():
        raise SystemExit(f"Missing helpers: {REVIEWED.keys() - functions.keys()}")
    return "\n\n".join(functions.values()) + "\n"


def inputs():
    cases = {
        f"utils:{name.lstrip('_')}": [[n] for n in (1, 2, 2**31, 2**63 - 1)]
        for name in REVIEWED
    }
    cases["utils:get_week_start_for_country_code"] = [
        [a + b] for a, b in itertools.product(string.ascii_uppercase, repeat=2)
    ]
    return cases


def adapt_arrays(draft):
    # Blood 0.0.26 has Vec.contains, but array literals infer [str; N].
    pattern = r'(\["[A-Z]{2}"(?:, "[A-Z]{2}")*\])\.contains\(country_code\.clone\(\)\)'

    def comparisons(match):
        return " ||\n            ".join(
            f'country_code == "{code}"' for code in json.loads(match[1])
        )

    result, count = re.subn(pattern, comparisons, draft)
    if count != 2:
        raise SystemExit(
            "Week-start draft changed. Review its array membership checks."
        )
    return result


def check(work, fetch, out):
    cache = work.parent
    cli = pinned_file(
        cache / "blood_anything.py",
        f"https://raw.githubusercontent.com/lw-xiong/blood-anything/{CLI_REV}/blood_anything.py",
        CLI_SHA256,
        fetch,
    )
    pin = (ROOT / "verify/posthog.rev").read_text().strip()
    if not re.fullmatch("[0-9a-f]{40}", pin):
        raise SystemExit("Invalid PostHog revision")
    ref = ROOT / ".reference/posthog"
    # A default sparse checkout may not include utils.py. Keep it unchanged.
    if not (ref / ".git").exists():
        raise SystemExit(
            "Run sh verify/reference.sh to prepare the pinned PostHog checkout."
        )
    path = ref / MODULE
    if not path.exists():
        path = cache / f"utils-{pin}.py"
    if not path.exists() and fetch:
        with urlopen(
            f"https://raw.githubusercontent.com/PostHog/posthog/{pin}/{MODULE}",
            timeout=30,
        ) as response:
            source = response.read(2_000_000)
    elif path.is_file():
        source = path.read_bytes()
    else:
        raise SystemExit(
            f"Missing {MODULE}. Run with --fetch to retrieve pinned files."
        )
    blob = subprocess.check_output(
        ["git", "-C", ref, "rev-parse", f"{pin}:{MODULE}"], text=True
    ).strip()
    if hashlib.sha1(f"blob {len(source)}\0".encode() + source).hexdigest() != blob:
        raise SystemExit(f"{path} differs from {pin}:{MODULE}")

    if not path.exists():
        path.write_bytes(source)

    project = work / "trial"
    project.mkdir()
    (project / "utils.py").write_text(extract(source.decode()))
    cases = inputs()
    (project / "inputs.json").write_text(json.dumps(cases))
    (work / "blood_anything.py").write_bytes(cli)
    compiler = (
        os.environ.get("BLOOD")
        or shutil.which("blood")
        or ROOT / ".reference/toolchain/blood"
    )
    compiler = Path(compiler).resolve()
    if not compiler.is_file() or compiler.name != "blood":
        raise SystemExit(
            "Set BLOOD to the absolute path of the blood 0.0.26 executable"
        )
    env = {
        "HOME": str(work),
        "PATH": f"{compiler.parent}{os.pathsep}{os.environ['PATH']}",
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    version = subprocess.check_output([compiler, "--version"], env=env, text=True)
    if version.split()[:2] != ["blood", "0.0.26"]:
        raise SystemExit(f"Expected Blood 0.0.26, got {version.strip()}")

    def run(command, *args):
        process = subprocess.run(
            [
                sys.executable,
                "-I",
                "blood_anything.py",
                command,
                "trial",
                "--json",
                *args,
            ],
            env=env,
            cwd=work,
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            timeout=150,
        )
        if process.returncode:
            raise SystemExit(process.stdout or f"{command} failed")
        return json.loads(process.stdout)

    run("transfuse", "--inputs", "inputs.json")
    draft = run("draft")
    if set(draft["drafted"]) != cases.keys():
        raise SystemExit(f"Partial draft: {draft}")
    recorded = json.loads((project / ".blood-anything/state.json").read_text())["units"]
    for key, required in cases.items():
        seen = {tuple(record["args"]) for record in recorded[key]["records"]}
        if not all(tuple(row) in seen for row in required):
            raise SystemExit(f"Recorder skipped inputs for {key}")
    port = project / "blood/port.blood"
    port.write_text(adapt_arrays(port.read_text()))
    gate = run("gate", "--seed", "91", "--held-out", "32")
    if (
        not gate["passed"]
        or gate["cases"] != 835
        or gate["held_out_added"] != 32 * len(cases)
        or gate["units"] != len(cases)
    ):
        raise SystemExit(f"Incomplete verification: {gate}")
    report = {"posthog": pin, "blood_anything": CLI_REV, "gate": gate}
    print(json.dumps(report, indent=2))
    if out:
        (project / "result.json").write_text(json.dumps(report, indent=2) + "\n")
        shutil.copyfile(
            ROOT / "tooling/posthog/LICENSE.posthog", project / "LICENSE.posthog"
        )
        shutil.copytree(project, out, ignore=shutil.ignore_patterns("AGENTS.md"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--fetch", action="store_true", help="download missing pinned files to build/"
    )
    parser.add_argument(
        "--out", type=Path, help="copy the verified project to a new directory"
    )
    args = parser.parse_args()
    base = ROOT / "build/blood-anything"
    base.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=base) as temp:
        check(Path(temp), args.fetch, args.out)
