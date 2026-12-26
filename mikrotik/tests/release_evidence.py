"""Emit bounded, non-secret evidence from a successful candidate CHR run."""

import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

VERSION = re.compile(r"[0-9]+\.[0-9]+(?:\.[0-9]+)?")
SHA256 = re.compile(r"[a-f0-9]{64}")
SHA = re.compile(r"[a-f0-9]{40}")


def collect(version, digest, log, commit, run_id, attempt, tested_at):
    """Refuse incomplete or ambiguous test output; never publish raw logs."""
    if not VERSION.fullmatch(version) or not SHA256.fullmatch(digest):
        raise ValueError("invalid version or archive digest")
    if not SHA.fullmatch(commit) or not run_id.isdecimal() or not attempt.isdecimal():
        raise ValueError("invalid workflow provenance")
    if "all selected suites passed" not in log:
        raise ValueError("CHR suite did not finish successfully")
    if not re.search(r"::test_routeros_version_matches PASSED\b", log):
        raise ValueError("installed-version test did not pass")
    summaries = re.findall(r"^=+\s+(.+?)\s+in\s+[\d.]+s.*?=+\s*$", log, re.MULTILINE)
    if len(summaries) != 1:
        raise ValueError("missing or ambiguous pytest summary")
    counts = {}
    for item in summaries[0].split(", "):
        match = re.fullmatch(
            r"(\d+) (passed|subtests passed|xfailed|warnings?|failed|errors?|skipped|xpassed)", item
        )
        if not match:
            raise ValueError("unrecognized pytest summary")
        count, label = match.groups()
        key = label.rstrip("s") if label in ("warnings", "errors") else label
        if key in counts:
            raise ValueError("duplicate pytest summary count")
        counts[key] = int(count)
    if counts.get("passed", 0) < 1 or any(counts.get(k, 0) for k in ("failed", "error", "xpassed")):
        raise ValueError("unexpected test failures")
    return {
        "schema": 1,
        "version": version,
        "channel": "stable",
        "platform": "chr-x86_64",
        "archiveSha256": digest,
        "testedCommit": commit,
        "runId": int(run_id),
        "runAttempt": int(attempt),
        "testedAt": tested_at,
        "passed": counts["passed"],
        "subtestsPassed": counts.get("subtests passed", 0),
        "xfailed": counts.get("xfailed", 0),
        "warnings": counts.get("warning", 0),
        "skipped": counts.get("skipped", 0),
        "unexpectedFailures": 0,
    }


def junit_outcomes(path):
    """Read one complete pytest suite. Never publish XML messages or tracebacks."""
    root = ET.parse(path).getroot()
    if root.tag == "testsuites" and len(root) == 1:
        root = root[0]
    if root.tag != "testsuite" or root.find("testsuite") is not None:
        raise ValueError("expected one pytest suite")
    outcomes = {}
    for case in root.findall("testcase"):
        key = (case.get("classname"), case.get("name"))
        if not all(key) or key in outcomes:
            raise ValueError("missing or duplicate test identity")
        markers = [
            child for child in case if child.tag not in ("properties", "system-out", "system-err")
        ]
        if len(markers) > 1 or (markers and markers[0].tag not in ("failure", "skipped")):
            raise ValueError("test error or ambiguous outcome")
        status = markers[0].tag if markers else "passed"
        if status == "skipped" and markers[0].get("type") == "pytest.xfail":
            status = "xfailed"
        outcomes[key] = status
    statuses = list(outcomes.values())
    totals = {
        "tests": len(outcomes),
        "failures": statuses.count("failure"),
        "errors": 0,
        "skipped": statuses.count("skipped") + statuses.count("xfailed"),
    }
    if not outcomes or any(root.get(k) != str(v) for k, v in totals.items()):
        raise ValueError("empty or inconsistent pytest report")
    return outcomes


def compare_junit(pinned, candidate, *exit_codes):
    """Diagnostic only. The caller must verify run provenance and completion."""
    before, after = junit_outcomes(pinned), junit_outcomes(candidate)
    if before.keys() != after.keys():
        raise ValueError("different test selections")
    if exit_codes:
        expected = tuple("1" if "failure" in run.values() else "0" for run in (before, after))
        if exit_codes != expected:
            raise ValueError("suite exits disagree with JUnit failures")
    keys = sorted(after)
    return {
        "newFailures": [k for k in keys if after[k] == "failure" and before[k] != "failure"],
        "recovered": [k for k in keys if before[k] == "failure" and after[k] == "passed"],
    }


def main():
    if sys.argv[1:2] == ["--compare-junit"]:
        try:
            if len(sys.argv) not in (4, 6):
                raise ValueError("expected pinned.xml candidate.xml [pinned_rc candidate_rc]")
            diff = compare_junit(*sys.argv[2:])
        except (OSError, ET.ParseError, ValueError, LookupError) as exc:
            print(f"JUnit comparison unavailable: {exc}", file=sys.stderr)
            sys.exit(2)
        print(json.dumps(diff))
        sys.exit(1 if diff["newFailures"] else 0)

    validate_only = sys.argv[1:2] == ["--validate-only"]
    version, digest, log_path, commit = sys.argv[2:] if validate_only else sys.argv[1:]
    tested_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = collect(
        version,
        digest,
        Path(log_path).read_text(encoding="utf-8"),
        commit,
        os.environ["GITHUB_RUN_ID"],
        os.environ["GITHUB_RUN_ATTEMPT"],
        tested_at,
    )
    if validate_only:
        return
    directory = Path(__file__).resolve().parent / "evidence"
    directory.mkdir(exist_ok=True)
    path = directory / (version + ".json")
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
