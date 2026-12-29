#!/usr/bin/env python3
"""Record RouterOS CHR runs and compare a candidate with the pinned baseline.

Only bounded fields reach the JSON and Markdown: test ids, outcomes, durations
and fixed reasons. Failure messages, tracebacks and logs are never copied.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import re
import shlex
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from routeros_version import SHA256_RE, VERSION_RE, Usage3Parser, version_key

HERE = Path(__file__).resolve().parent
TESTER_IMAGE = "pretty-useful-mikrotik-tester:1"
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
ROLES = ("baseline", "candidate")
OUTCOMES = ("passed", "failed", "skipped", "xfailed", "xpassed")
# Outcomes that fail a pytest run.
RED = ("failed", "xpassed")
PHASES = ("build", "boot", "api", "tests")
EXIT_CODES = {"compatible": 0, "regression": 1, "behavior-change": 1, "inconclusive": 2}
UPGRADE_STATES = ("passed", "failed", "environment-failure", "not-applicable")
MAX_ID = 500
# Markdown goes into a step summary and an issue body, so both are bounded.
MAX_LISTED = 30
MAX_TEXT = 200
MAX_SELECTED = 20


class ReportError(ValueError):
    """The pytest report cannot be trusted as a complete result."""


def parse_junit(path: Path) -> list[dict[str, Any]]:
    """Read one complete pytest suite into sorted {id, outcome, durationSeconds}.

    A test with subtests carries one <failure> or <skipped> child per subtest
    that failed or skipped, and each subtest also counts towards `tests`. The
    failure and skip totals therefore count children, and `tests` is only a
    lower bound on nothing being missing.
    """
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as exc:
        raise ReportError("missing or truncated XML") from exc
    if root.tag == "testsuites" and len(root) == 1:
        root = root[0]
    if root.tag != "testsuite" or root.find("testsuite") is not None:
        raise ReportError("expected one pytest suite")
    tests: dict[str, dict[str, Any]] = {}
    failures = skips = 0
    for case in root.findall("testcase"):
        classname, name = case.get("classname"), case.get("name")
        identity = "%s::%s" % (classname, name)
        if not classname or not name or len(identity) > MAX_ID or identity in tests:
            raise ReportError("missing, oversized or duplicate test identity")
        markers = [
            child for child in case if child.tag not in ("properties", "system-out", "system-err")
        ]
        if any(child.tag not in ("failure", "skipped") for child in markers):
            raise ReportError("test error in %s" % identity)
        failed = [child for child in markers if child.tag == "failure"]
        skipped = [child for child in markers if child.tag == "skipped"]
        failures += len(failed)
        skips += len(skipped)
        if failed:
            strict = all(child.get("message", "").startswith("[XPASS(strict)]") for child in failed)
            outcome = "xpassed" if strict else "failed"
        elif skipped:
            expected = any(child.get("type") == "pytest.xfail" for child in skipped)
            outcome = "xfailed" if expected else "skipped"
        else:
            outcome = "passed"
        try:
            duration = float(case.get("time", ""))
        except ValueError as exc:
            raise ReportError("unreadable test duration") from exc
        if not math.isfinite(duration) or duration < 0:
            raise ReportError("unreadable test duration")
        tests[identity] = {
            "id": identity,
            "outcome": outcome,
            "durationSeconds": round(duration, 3),
        }
    totals = (root.get("errors"), root.get("failures"), root.get("skipped"))
    count = root.get("tests", "")
    if not tests or totals != ("0", str(failures), str(skips)):
        raise ReportError("empty or inconsistent pytest report")
    if not count.isdecimal() or int(count) < len(tests):
        raise ReportError("empty or inconsistent pytest report")
    return [tests[key] for key in sorted(tests)]


def _read_line(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()[:MAX_TEXT]
    except (OSError, UnicodeError):
        return ""


def _suite_exit_code(path: Path) -> int | None:
    """The mikrotik runner's own status from `run-tests.sh --summary-file`."""
    try:
        suites = json.loads(path.read_text(encoding="utf-8"))["suites"]
        if len(suites) != 1 or suites[0]["name"] != "mikrotik":
            return None
        code = suites[0]["exit_code"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return code if type(code) is int else None


def _docker(args: Sequence[str]) -> str:
    try:
        done = subprocess.run(
            ["docker", *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def describe_environment(
    reports: Path, env: Mapping[str, str], docker: Callable[[Sequence[str]], str]
) -> tuple[str | None, dict[str, Any]]:
    """The tester image id and where the run happened. Unknown values are null."""
    image = docker(["image", "inspect", "--format", "{{.Id}}", TESTER_IMAGE]) or None
    image_env = docker(
        ["image", "inspect", "--format", "{{range .Config.Env}}{{println .}}{{end}}", TESTER_IMAGE]
    )
    python = re.search(r"^PYTHON_VERSION=([0-9.]+)$", image_env, re.MULTILINE)
    try:
        lock = (HERE / "requirements.txt").read_text(encoding="utf-8")
    except OSError:
        lock = ""
    pytest = re.search(r"^pytest==([0-9][0-9A-Za-z.]*)", lock, re.MULTILINE)
    accelerator = _read_line(reports / "accelerator")
    return image, {
        "accelerator": accelerator if accelerator in ("kvm", "tcg") else None,
        "os": platform.system(),
        "arch": platform.machine(),
        "kernel": platform.release(),
        "docker": docker(["version", "--format", "{{.Server.Version}}"]) or None,
        "python": python.group(1) if python else None,
        "pytest": pytest.group(1) if pytest else None,
        "githubRunId": env.get("GITHUB_RUN_ID") or None,
        "githubRunAttempt": env.get("GITHUB_RUN_ATTEMPT") or None,
    }


def build_record(
    role: str,
    version: str,
    digest: str,
    commit: str,
    reports: Path,
    tree_dirty: bool = False,
    env: Mapping[str, str] | None = None,
    docker: Callable[[Sequence[str]], str] = _docker,
) -> dict[str, Any]:
    """Classify one run from the files compare.sh and run.sh left in `reports`."""
    if role not in ROLES or not VERSION_RE.fullmatch(version):
        raise ValueError("invalid role or version")
    if not SHA256_RE.fullmatch(digest) or not COMMIT_RE.fullmatch(commit):
        raise ValueError("invalid archive digest or commit")
    image, environment = describe_environment(reports, os.environ if env is None else env, docker)
    code = _suite_exit_code(reports / "status.json")
    phase = _read_line(reports / "phase")
    record: dict[str, Any] = {
        "schema": 1,
        "role": role,
        "version": version,
        "archiveSha256": digest,
        "testedCommit": commit,
        "testedTreeDirty": tree_dirty,
        "testerImageId": image,
        "environment": environment,
        "startedAt": _read_line(reports / "started-at") or None,
        "finishedAt": _read_line(reports / "finished-at") or None,
        "state": "environment-failure",
        "failurePhase": None,
        "reason": None,
        "suiteExitCode": code,
        "tests": [],
    }

    def failed(where: str | None, reason: str) -> dict[str, Any]:
        record["failurePhase"] = where
        record["reason"] = reason
        return record

    if phase == "build":
        return failed("build", "image build or archive download failed")
    if phase == "boot":
        return failed("boot", "the CHR did not become healthy")
    if phase != "tests":
        return failed(None, "the runner stopped before the image build")
    report = reports / "tests.xml"
    if not report.is_file():
        return failed("api", "no pytest report: the RouterOS API or the tester did not start")
    try:
        tests = parse_junit(report)
    except ReportError as exc:
        return failed("tests", str(exc))
    expected = 1 if any(test["outcome"] in RED for test in tests) else 0
    if code != expected:
        return failed("tests", "suite exit status disagrees with the pytest report")
    if (reports / "log-invalid").exists():
        return failed("tests", "the run log cannot be turned into release evidence")
    record["state"] = "completed"
    record["tests"] = tests
    return record


def upgrade_record(
    state: str,
    from_version: str,
    to_version: str,
    phase: str | None = None,
    reason: str | None = None,
    digest: str | None = None,
    lost: Sequence[str] = (),
    changed: Sequence[str] = (),
) -> dict[str, Any]:
    return {
        "schema": 1,
        "state": state,
        "fromVersion": from_version,
        "toVersion": to_version,
        "packageSha256": digest,
        "phase": phase,
        "reason": reason,
        "lost": list(lost),
        "changed": list(changed),
    }


def write_json(path: Path, payload: Mapping[str, Any]) -> None:
    partial = path.with_name(path.name + ".partial")
    partial.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(partial, path)


def _load_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("schema") != 1:
        raise ValueError("unsupported schema")
    return payload


def _matches(pattern: re.Pattern[str], value: Any) -> bool:
    return isinstance(value, str) and bool(pattern.fullmatch(value))


def load_record(path: Path, role: str) -> tuple[dict[str, Any] | None, str | None]:
    """Return a validated record, or why there is none."""
    try:
        record = _load_json(path)
        if record.get("role") != role:
            raise ValueError("wrong role")
        if not _matches(VERSION_RE, record.get("version")):
            raise ValueError("invalid version")
        if not _matches(SHA256_RE, record.get("archiveSha256")):
            raise ValueError("invalid digest")
        if not _matches(COMMIT_RE, record.get("testedCommit")):
            raise ValueError("invalid commit")
        state = record.get("state")
        if state not in ("completed", "environment-failure"):
            raise ValueError("invalid state")
        outcomes: dict[str, str] = {}
        for test in record["tests"]:
            identity, outcome = test["id"], test["outcome"]
            if not isinstance(identity, str) or identity in outcomes or outcome not in OUTCOMES:
                raise ValueError("invalid test entry")
            outcomes[identity] = outcome
        if state == "completed" and not outcomes:
            raise ValueError("completed run without tests")
    except (OSError, ValueError, KeyError, TypeError):
        return None, "%s evidence is missing or unreadable" % role
    record["outcomes"] = outcomes
    return record, None


def load_upgrade(path: Path) -> dict[str, Any]:
    """Return a validated upgrade result. Anything else is an environment failure."""
    try:
        record = _load_json(path)
        if record.get("state") not in UPGRADE_STATES:
            raise ValueError("invalid state")
        for key in ("lost", "changed"):
            if not all(isinstance(item, str) for item in record[key]):
                raise ValueError("invalid item list")
        for key in ("fromVersion", "toVersion"):
            if not _matches(VERSION_RE, record.get(key)):
                raise ValueError("invalid version")
        if record["state"] == "passed" and (
            record["lost"] or record["changed"] or not _matches(SHA256_RE, record["packageSha256"])
        ):
            raise ValueError("inconsistent pass")
    except (OSError, ValueError, KeyError, TypeError):
        return {
            "state": "environment-failure",
            "phase": None,
            "reason": "upgrade evidence is missing or unreadable",
            "lost": [],
            "changed": [],
        }
    return record


def _side(record: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if record is None:
        return None
    environment = record.get("environment")
    accelerator = environment.get("accelerator") if isinstance(environment, dict) else None
    phase = record.get("failurePhase")
    return {
        "version": record["version"],
        "archiveSha256": record["archiveSha256"],
        "state": record["state"],
        "failurePhase": phase if phase in PHASES else None,
        "reason": record.get("reason"),
        "suiteExitCode": record.get("suiteExitCode"),
        "accelerator": accelerator if accelerator in ("kvm", "tcg") else None,
    }


def diff_outcomes(before: Mapping[str, str], after: Mapping[str, str]) -> dict[str, list[Any]]:
    diff: dict[str, list[Any]] = {
        "newFailures": [],
        "newPasses": [],
        "unexpectedPasses": [],
        "otherChanges": [],
        "stillFailing": [],
        "knownXfails": [],
    }
    for identity in sorted(after):
        old, new = before[identity], after[identity]
        if old == new:
            if new == "xfailed":
                diff["knownXfails"].append(identity)
            elif new in RED:
                diff["stillFailing"].append(identity)
        elif new == "failed":
            diff["newFailures"].append(identity)
        elif new == "xpassed" or (old == "xfailed" and new == "passed"):
            diff["unexpectedPasses"].append(identity)
        elif old == "failed" and new == "passed":
            diff["newPasses"].append(identity)
        else:
            diff["otherChanges"].append({"id": identity, "baseline": old, "candidate": new})
    return diff


def _selector(identity: str) -> str | None:
    """A `pytest -k` term for this test, or None when it cannot be written."""
    name = identity.split("::", 1)[-1]
    for term in (name, name.split("[", 1)[0]):
        if re.fullmatch(r"test[A-Za-z0-9_.\-\[\]]*", term):
            return term
    return None


def reproduce_commands(result: Mapping[str, Any]) -> list[str]:
    side = result["candidate"]
    if side is None or result["verdict"] == "compatible":
        return []
    environment = "ROUTEROS_VERSION=%s ROUTEROS_SHA256=%s" % (
        side["version"],
        side["archiveSha256"],
    )
    identities = result["newFailures"] + result["unexpectedPasses"] + result["newPasses"]
    identities += [change["id"] for change in result["otherChanges"] if _blocks(change)]
    terms = [_selector(identity) for identity in identities]
    command = "%s ./mikrotik/tests/run.sh" % environment
    if terms and None not in terms and len(set(terms)) <= MAX_SELECTED:
        command += " -k %s" % shlex.quote(" or ".join(sorted({str(term) for term in terms})))
    commands = [command]
    if result["upgrade"]["state"] in ("failed", "environment-failure"):
        commands.append(
            "./mikrotik/tests/compare.sh --version %s --sha256 %s --output /tmp/chr-comparison"
            % (side["version"], side["archiveSha256"])
        )
    return commands


def _blocks(change: Mapping[str, str]) -> bool:
    """A skip depends on what the runner could reach, so it is reported only."""
    return "skipped" not in (change["baseline"], change["candidate"])


def compare_records(
    baseline_path: Path, candidate_path: Path, upgrade_path: Path | None = None
) -> dict[str, Any]:
    """Build comparison.json. Deterministic for the same input files."""
    baseline, baseline_problem = load_record(baseline_path, "baseline")
    candidate, candidate_problem = load_record(candidate_path, "candidate")
    reasons = [problem for problem in (baseline_problem, candidate_problem) if problem]
    for role, record in (("baseline", baseline), ("candidate", candidate)):
        if record is not None and record["state"] != "completed":
            phase = record.get("failurePhase")
            reasons.append(
                "%s run is an environment failure (%s)"
                % (role, phase if phase in PHASES else "preflight")
            )
    if baseline is not None and candidate is not None:
        if baseline["testedCommit"] != candidate["testedCommit"]:
            reasons.append("the runs tested different commits")
        if not reasons:
            images = (baseline.get("testerImageId"), candidate.get("testerImageId"))
            if not all(images) or images[0] != images[1]:
                reasons.append("the runs did not use the same tester image")
            if baseline["outcomes"].keys() != candidate["outcomes"].keys():
                reasons.append("the runs selected different tests")

    known = candidate if candidate is not None else baseline
    result: dict[str, Any] = {
        "schema": 1,
        "testedCommit": known["testedCommit"] if known else None,
        "testedTreeDirty": bool(known and known.get("testedTreeDirty")),
        "testerImageId": known.get("testerImageId") if known else None,
        "baseline": _side(baseline),
        "candidate": _side(candidate),
    }
    if reasons or baseline is None or candidate is None:
        result.update(diff_outcomes({}, {}))
        verdict = "inconclusive"
    else:
        diff = diff_outcomes(baseline["outcomes"], candidate["outcomes"])
        result.update(diff)
        if diff["newFailures"]:
            verdict = "regression"
            reasons.append("tests fail on the candidate that did not fail on the baseline")
        elif any(outcome in RED for outcome in baseline["outcomes"].values()):
            verdict = "inconclusive"
            reasons.append("baseline is not green")
        elif (
            diff["unexpectedPasses"]
            or diff["newPasses"]
            or any(_blocks(change) for change in diff["otherChanges"])
        ):
            verdict = "behavior-change"
            reasons.append("test outcomes differ between baseline and candidate")
        else:
            verdict = "compatible"

    if upgrade_path is None:
        upgrade: dict[str, Any] = {"state": "skipped", "lost": [], "changed": []}
    else:
        upgrade = load_upgrade(upgrade_path)
        versions = (
            baseline["version"] if baseline else upgrade.get("fromVersion"),
            candidate["version"] if candidate else upgrade.get("toVersion"),
        )
        stale = "fromVersion" in upgrade and versions != (
            upgrade["fromVersion"],
            upgrade["toVersion"],
        )
        newer = None not in versions and version_key(versions[1]) > version_key(versions[0])
        if stale or (upgrade["state"] == "not-applicable" and newer):
            upgrade = {
                "state": "environment-failure",
                "phase": None,
                "reason": "upgrade evidence does not belong to these versions",
                "lost": [],
                "changed": [],
            }
        if upgrade["state"] == "failed":
            verdict = "regression"
            reasons.append("the baseline-to-candidate upgrade check failed")
        elif upgrade["state"] == "environment-failure":
            reasons.append("the upgrade check is an environment failure")
            if verdict == "compatible":
                verdict = "inconclusive"
    result["upgrade"] = upgrade
    result["verdict"] = verdict
    result["exitCode"] = EXIT_CODES[verdict]
    result["reasons"] = reasons
    result["reproduce"] = reproduce_commands(result)
    return result


def _escape(value: Any) -> str:
    """Make untrusted text safe inside a Markdown code span or table cell."""
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value))
    text = text.replace("`", "'").replace("|", "\\|")
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "..."


def _listed(title: str, items: Sequence[str]) -> list[str]:
    if not items:
        return []
    lines = ["", "**%s (%d)**" % (title, len(items)), ""]
    lines += ["- `%s`" % _escape(item) for item in items[:MAX_LISTED]]
    if len(items) > MAX_LISTED:
        lines.append("- and %d more, listed in comparison.json" % (len(items) - MAX_LISTED))
    return lines


def render_markdown(result: Mapping[str, Any]) -> str:
    sides = [result["baseline"], result["candidate"]]

    def row(label: str, value: Callable[[Mapping[str, Any]], Any]) -> str:
        cells = ["`%s`" % _escape(value(side)) if side else "missing" for side in sides]
        return "| %s | %s | %s |" % (label, cells[0], cells[1])

    def suite(side: Mapping[str, Any]) -> str:
        if side["state"] == "completed":
            return "completed"
        return "environment failure (%s)" % (side["failurePhase"] or "preflight")

    lines = [
        "### RouterOS CHR comparison: %s" % result["verdict"],
        "",
        "| | baseline | candidate |",
        "| --- | --- | --- |",
        row("RouterOS", lambda side: side["version"]),
        row("archive SHA-256", lambda side: side["archiveSha256"]),
        row("suite", suite),
        row("accelerator", lambda side: side["accelerator"] or "unknown"),
        "",
        "Tested commit: `%s`%s"
        % (
            _escape(result["testedCommit"] or "unknown"),
            " with uncommitted changes" if result["testedTreeDirty"] else "",
        ),
    ]
    if result["reasons"]:
        lines.append("")
        lines += ["- %s" % _escape(reason) for reason in result["reasons"]]
    for side, record in zip(ROLES, sides):
        if record and record["reason"]:
            lines.append("- %s: `%s`" % (side, _escape(record["reason"])))
    lines += _listed("New failures", result["newFailures"])
    lines += _listed("New passes", result["newPasses"])
    lines += _listed("Unexpected passes of known xfails", result["unexpectedPasses"])
    lines += _listed(
        "Other changed outcomes",
        [
            "%s: %s -> %s" % (change["id"], change["baseline"], change["candidate"])
            for change in result["otherChanges"]
        ],
    )
    lines += _listed("Still failing", result["stillFailing"])
    lines += _listed("Known xfails, unchanged", result["knownXfails"])
    upgrade = result["upgrade"]
    lines += ["", "**Upgrade check:** %s" % upgrade["state"]]
    if upgrade.get("reason"):
        lines.append(
            "(phase `%s`: %s)" % (_escape(upgrade.get("phase")), _escape(upgrade["reason"]))
        )
    lines += _listed("Configuration lost by the upgrade", upgrade["lost"])
    lines += _listed("Configuration changed by the upgrade", upgrade["changed"])
    if result["reproduce"]:
        lines += [
            "",
            "Reproduce at commit `%s`:" % _escape(result["testedCommit"] or "unknown"),
            "",
            "```bash",
            *result["reproduce"],
            "```",
        ]
    return "\n".join(lines) + "\n"


def _record(args: argparse.Namespace) -> int:
    record = build_record(
        args.role,
        args.version,
        args.sha256,
        args.commit,
        Path(args.reports),
        tree_dirty=args.tree_dirty,
    )
    write_json(Path(args.output_dir) / (args.role + ".json"), record)
    print("recorded %s RouterOS %s: %s" % (args.role, args.version, record["state"]))
    return 0


def _compare(args: argparse.Namespace) -> int:
    upgrade = Path(args.upgrade) if args.upgrade else None
    result = compare_records(Path(args.baseline), Path(args.candidate), upgrade)
    write_json(Path(args.output), result)
    sys.stdout.write(render_markdown(result))
    return result["exitCode"]


def _upgrade_state(args: argparse.Namespace) -> int:
    record = upgrade_record(
        args.state, args.from_version, args.to_version, phase=args.phase, reason=args.reason
    )
    write_json(Path(args.output), record)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = Usage3Parser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    record = commands.add_parser("record", help="write <role>.json for one CHR run")
    record.add_argument("--role", choices=ROLES, required=True)
    record.add_argument("--version", required=True)
    record.add_argument("--sha256", required=True, help="digest of the CHR archive")
    record.add_argument("--commit", required=True)
    record.add_argument("--tree-dirty", action="store_true")
    record.add_argument("--reports", required=True, help="directory the run wrote into")
    record.add_argument("--output-dir", required=True)
    record.set_defaults(func=_record)

    compare = commands.add_parser("compare", help="compare two records and print Markdown")
    compare.add_argument("baseline")
    compare.add_argument("candidate")
    compare.add_argument("upgrade", nargs="?")
    compare.add_argument("--output", required=True, help="comparison.json to write")
    compare.set_defaults(func=_compare)

    upgrade = commands.add_parser("upgrade-state", help="record an upgrade check that did not run")
    upgrade.add_argument(
        "--state", choices=("environment-failure", "not-applicable"), required=True
    )
    upgrade.add_argument("--from-version", required=True)
    upgrade.add_argument("--to-version", required=True)
    upgrade.add_argument("--phase")
    upgrade.add_argument("--reason")
    upgrade.add_argument("--output", required=True)
    upgrade.set_defaults(func=_upgrade_state)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:  # exit 1 means a regression, so a crash must not use it
        print("chr_comparison.py: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
