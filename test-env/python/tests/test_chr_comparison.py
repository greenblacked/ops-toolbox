"""Tests for the baseline-to-candidate RouterOS CHR comparison. No network, no VM."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[3]
MIKROTIK_TESTS = REPO_ROOT / "mikrotik" / "tests"
sys.path.insert(0, str(MIKROTIK_TESTS))

import chr_comparison
import lab_guard
import routeros_version
import upgrade_check

COMMIT = "c" * 40
OLD_DIGEST = "a" * 64
NEW_DIGEST = "b" * 64
XFAIL = '<skipped type="pytest.xfail" message="SECRET-REASON"/>'
SKIP = '<skipped type="pytest.skip" message="offline"/>'
FAIL = '<failure message="SECRET-MESSAGE">SECRET-TRACEBACK</failure>'
XPASS = '<failure message="[XPASS(strict)] SECRET-REASON">[XPASS(strict)]</failure>'
ERROR = '<error message="SECRET-MESSAGE"/>'


def junit(cases: dict[str, str], subtests: int = 0) -> str:
    """A pytest report. `cases` maps a test name to its child elements."""
    body = "".join(
        '<testcase classname="chr" name="%s" time="0.5">%s</testcase>' % item
        for item in cases.items()
    )
    text = "".join(cases.values())
    return (
        '<testsuites><testsuite tests="%d" failures="%d" errors="%d" skipped="%d">%s'
        "</testsuite></testsuites>"
    ) % (
        len(cases) + subtests,
        text.count("<failure"),
        text.count("<error"),
        text.count("<skipped"),
        body,
    )


def fake_docker(args):
    if args[0] == "version":
        return "29.0.0"
    return "PYTHON_VERSION=3.14.6" if "Env" in args[3] else "sha256:tester"


class Workspace(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def reports(
        self,
        role: str,
        cases: dict[str, str] | None = None,
        phase: str | None = "tests",
        code: int | None = None,
        xml: str | None = None,
    ) -> Path:
        directory = self.root / "work" / role
        directory.mkdir(parents=True, exist_ok=True)
        if cases is not None:
            xml = junit(cases)
        if xml is not None:
            (directory / "tests.xml").write_text(xml, encoding="utf-8")
        if code is None:
            code = 1 if xml and "<failure" in xml else 0
        status = {"suites": [{"name": "mikrotik", "exit_code": code}]}
        (directory / "status.json").write_text(json.dumps(status), encoding="utf-8")
        if phase:
            (directory / "phase").write_text(phase + "\n", encoding="utf-8")
        (directory / "accelerator").write_text("kvm\n", encoding="utf-8")
        return directory

    def record(
        self,
        role: str,
        cases: dict[str, str] | None = None,
        commit: str = COMMIT,
        image: str = "sha256:tester",
        **reports,
    ) -> Path:
        version, digest = (
            ("7.25.3", OLD_DIGEST) if role == "baseline" else ("7.26", NEW_DIGEST)
        )
        payload = chr_comparison.build_record(
            role,
            version,
            digest,
            commit,
            self.reports(role, cases, **reports),
            env={"GITHUB_RUN_ID": "12", "GITHUB_RUN_ATTEMPT": "1"},
            docker=lambda args: image if "{{.Id}}" in args else fake_docker(args),
        )
        path = self.root / (role + ".json")
        chr_comparison.write_json(path, payload)
        return path

    def compare(self, before: dict, after: dict, upgrade: dict | None = None) -> dict:
        path = None
        if upgrade is not None:
            path = self.root / "upgrade.json"
            chr_comparison.write_json(path, upgrade)
        return chr_comparison.compare_records(
            self.record("baseline", before), self.record("candidate", after), path
        )


class JUnitTests(Workspace):
    def parse(self, xml: str) -> list:
        path = self.root / "tests.xml"
        path.write_text(xml, encoding="utf-8")
        return chr_comparison.parse_junit(path)

    def test_outcomes(self) -> None:
        tests = self.parse(
            junit({"a": "", "b": FAIL, "c": SKIP, "d": XFAIL, "e": XPASS})
        )
        self.assertEqual(
            [test["outcome"] for test in tests],
            ["passed", "failed", "skipped", "xfailed", "xpassed"],
        )
        self.assertEqual(tests[0], {"id": "chr::a", "outcome": "passed", "durationSeconds": 0.5})

    def test_subtests_add_to_the_totals_but_not_to_the_cases(self) -> None:
        # pytest counts every subtest in `tests` and repeats the child element.
        tests = self.parse(junit({"a": "", "b": FAIL + FAIL}, subtests=5))
        self.assertEqual([test["outcome"] for test in tests], ["passed", "failed"])

    def test_untrustworthy_reports_are_refused(self) -> None:
        good = junit({"a": "", "b": FAIL})
        for xml in (
            good[: len(good) // 2],
            junit({}),
            junit({"a": ERROR}),
            good.replace('failures="1"', 'failures="0"'),
            good.replace('name="b"', 'name="a"'),
            good.replace('tests="2"', 'tests="1"'),
            good.replace('time="0.5"', 'time="nan"'),
        ):
            with self.subTest(xml=xml), self.assertRaises(chr_comparison.ReportError):
                self.parse(xml)


class RecordTests(Workspace):
    def load(self, path: Path) -> dict:
        return json.loads(path.read_text(encoding="utf-8"))

    def test_completed_record_identifies_image_commit_and_environment(self) -> None:
        record = self.load(self.record("candidate", {"a": ""}))
        self.assertEqual(record["state"], "completed")
        self.assertEqual(record["archiveSha256"], NEW_DIGEST)
        self.assertEqual(record["testedCommit"], COMMIT)
        self.assertEqual(record["testerImageId"], "sha256:tester")
        environment = record["environment"]
        self.assertEqual(environment["accelerator"], "kvm")
        self.assertEqual(environment["python"], "3.14.6")
        self.assertEqual(environment["githubRunId"], "12")

    def test_each_way_of_not_finishing_is_an_environment_failure(self) -> None:
        cases = (
            ({"phase": None, "code": 1}, None),
            ({"phase": "build", "code": 1}, "build"),
            ({"phase": "boot", "code": 1}, "boot"),
            ({"phase": "tests", "code": 1}, "api"),
            ({"phase": "tests", "code": 2, "xml": junit({"a": ""})}, "tests"),
            ({"phase": "tests", "code": 0, "xml": junit({"a": FAIL})}, "tests"),
            ({"phase": "tests", "code": 1, "xml": junit({"a": ""})}, "tests"),
            ({"phase": "tests", "code": 1, "xml": junit({"a": ERROR})}, "tests"),
        )
        for index, (arguments, phase) in enumerate(cases):
            with self.subTest(arguments=arguments):
                self.root = self.root / str(index)
                record = self.load(self.record("candidate", **arguments))
                self.assertEqual(record["state"], "environment-failure")
                self.assertEqual(record["failurePhase"], phase)
                self.assertEqual(record["tests"], [])
                self.assertNotIn("SECRET", json.dumps(record))
                self.root = self.root.parent

    def test_a_log_unusable_as_evidence_is_not_a_completed_run(self) -> None:
        (self.reports("candidate", {"a": ""}) / "log-invalid").touch()
        record = self.load(self.record("candidate", {"a": ""}))
        self.assertEqual(record["state"], "environment-failure")


class CompareTests(Workspace):
    def test_swapped_failure_with_equal_totals_is_a_regression(self) -> None:
        result = self.compare({"a": FAIL, "b": ""}, {"a": "", "b": FAIL})
        self.assertEqual((result["verdict"], result["exitCode"]), ("regression", 1))
        self.assertEqual(result["newFailures"], ["chr::b"])
        self.assertEqual(result["newPasses"], ["chr::a"])

    def test_regression_is_actionable_and_reproducible(self) -> None:
        before = {"test_a": "", "test_b[health_check]": ""}
        result = self.compare(before, {"test_a": "", "test_b[health_check]": FAIL})
        command = (
            "ROUTEROS_VERSION=7.26 ROUTEROS_SHA256=%s ./mikrotik/tests/run.sh "
            "-k 'test_b[health_check]'" % NEW_DIGEST
        )
        self.assertEqual(result["reproduce"], [command])
        markdown = chr_comparison.render_markdown(result)
        for wanted in (command, OLD_DIGEST, NEW_DIGEST, COMMIT, "`chr::test_b[health_check]`"):
            self.assertIn(wanted, markdown)
        self.assertNotIn("SECRET", markdown + json.dumps(result))

    def test_known_xfail_is_not_a_regression(self) -> None:
        result = self.compare({"a": "", "x": XFAIL}, {"a": "", "x": XFAIL})
        self.assertEqual((result["verdict"], result["exitCode"]), ("compatible", 0))
        self.assertEqual(result["knownXfails"], ["chr::x"])
        self.assertEqual(result["newFailures"], [])
        self.assertEqual(result["reproduce"], [])

    def test_an_xfail_that_passes_is_an_unexpected_pass(self) -> None:
        for after in (XPASS, ""):
            with self.subTest(after=after):
                result = self.compare({"x": XFAIL}, {"x": after})
                self.assertEqual((result["verdict"], result["exitCode"]), ("behavior-change", 1))
                self.assertEqual(result["unexpectedPasses"], ["chr::x"])
                self.assertEqual(result["newPasses"], [])

    def test_a_skip_that_depends_on_reachability_is_reported_not_blocking(self) -> None:
        result = self.compare({"a": "", "b": SKIP}, {"a": SKIP, "b": ""})
        self.assertEqual(result["verdict"], "compatible")
        self.assertEqual(len(result["otherChanges"]), 2)

    def test_pass_becoming_xfail_is_a_behavior_change(self) -> None:
        self.assertEqual(self.compare({"a": ""}, {"a": XFAIL})["verdict"], "behavior-change")

    def test_baseline_that_is_not_green_cannot_be_compatible(self) -> None:
        for after in ({"a": FAIL}, {"a": ""}):
            with self.subTest(after=after):
                result = self.compare({"a": FAIL}, after)
                self.assertEqual((result["verdict"], result["exitCode"]), ("inconclusive", 2))
                self.assertIn("baseline is not green", result["reasons"])

    def test_missing_or_unreadable_baseline_fails_closed(self) -> None:
        candidate = self.record("candidate", {"a": ""})
        broken = self.root / "broken.json"
        broken.write_text('{"schema": 1', encoding="utf-8")
        for baseline in (self.root / "absent.json", broken, candidate):
            with self.subTest(baseline=baseline):
                result = chr_comparison.compare_records(baseline, candidate)
                self.assertEqual((result["verdict"], result["exitCode"]), ("inconclusive", 2))
                self.assertEqual(result["newFailures"], [])

    def test_download_failure_is_not_a_regression(self) -> None:
        result = chr_comparison.compare_records(
            self.record("baseline", {"a": ""}), self.record("candidate", phase="build", code=1)
        )
        self.assertEqual((result["verdict"], result["exitCode"]), ("inconclusive", 2))
        self.assertEqual(result["newFailures"], [])
        self.assertIn("candidate run is an environment failure (build)", result["reasons"])

    def test_runs_that_cannot_be_compared_are_inconclusive(self) -> None:
        baseline = self.record("baseline", {"a": ""})
        for arguments, reason in (
            ({"cases": {"a": FAIL}, "commit": "d" * 40}, "different commits"),
            ({"cases": {"a": FAIL}, "image": "sha256:other"}, "same tester image"),
            ({"cases": {"a": FAIL}, "image": ""}, "same tester image"),
            ({"cases": {"z": FAIL}}, "different tests"),
        ):
            with self.subTest(arguments=arguments):
                candidate = self.record("candidate", **arguments)
                result = chr_comparison.compare_records(baseline, candidate)
                self.assertEqual(result["verdict"], "inconclusive")
                self.assertIn(reason, " ".join(result["reasons"]))

    def test_output_is_deterministic(self) -> None:
        before, after = {"b": "", "a": "", "c": XFAIL}, {"c": "", "a": FAIL, "b": FAIL}
        first = self.compare(before, after)
        paths = self.root / "baseline.json", self.root / "candidate.json"
        second = chr_comparison.compare_records(*paths)
        self.assertEqual(json.dumps(first, sort_keys=True), json.dumps(second, sort_keys=True))
        self.assertEqual(
            chr_comparison.render_markdown(first), chr_comparison.render_markdown(second)
        )
        self.assertEqual(first["newFailures"], ["chr::a", "chr::b"])

    def test_test_ids_cannot_break_out_of_markdown(self) -> None:
        name = "test_p[`|&#10;@someone]"
        result = self.compare({name: ""}, {name: FAIL})
        markdown = chr_comparison.render_markdown(result)
        self.assertIn("- `chr::test_p['\\| @someone]`", markdown)
        # Not expressible as a -k term, so the function name is selected.
        self.assertIn("-k test_p", result["reproduce"][0])

    def test_long_lists_are_bounded(self) -> None:
        names = ["test_%03d" % index for index in range(200)]
        result = self.compare({n: "" for n in names}, {n: FAIL for n in names})
        markdown = chr_comparison.render_markdown(result)
        self.assertIn("and 170 more", markdown)
        self.assertLess(len(markdown), 10000)
        self.assertNotIn(" -k ", result["reproduce"][0])

    def upgrade(self, state: str, **extra) -> dict:
        record = chr_comparison.upgrade_record(state, "7.25.3", "7.26", digest=NEW_DIGEST)
        record.update(extra)
        return record

    def test_upgrade_state_decides_the_verdict(self) -> None:
        for upgrade, verdict, code in (
            (self.upgrade("passed"), "compatible", 0),
            (self.upgrade("failed", lost=["bridge pu_ut_bridge"]), "regression", 1),
            (self.upgrade("environment-failure"), "inconclusive", 2),
            (self.upgrade("not-applicable"), "inconclusive", 2),
            (self.upgrade("passed", toVersion="7.27"), "inconclusive", 2),
            (self.upgrade("passed", packageSha256=None), "inconclusive", 2),
            (self.upgrade("passed", lost=["identity"]), "inconclusive", 2),
        ):
            with self.subTest(upgrade=upgrade):
                result = self.compare({"a": ""}, {"a": ""}, upgrade)
                self.assertEqual((result["verdict"], result["exitCode"]), (verdict, code))

    def test_expected_upgrade_evidence_that_is_missing_fails_closed(self) -> None:
        result = chr_comparison.compare_records(
            self.record("baseline", {"a": ""}),
            self.record("candidate", {"a": ""}),
            self.root / "absent.json",
        )
        self.assertEqual(result["exitCode"], 2)

    def test_cli_exit_codes(self) -> None:
        missing = str(self.root / "absent.json")
        output = str(self.root / "comparison.json")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(
                chr_comparison.main(["compare", missing, missing, "--output", output]), 2
            )
        with contextlib.redirect_stderr(io.StringIO()):
            unwritable = str(self.root / "no" / "such" / "dir.json")
            self.assertEqual(
                chr_comparison.main(["compare", missing, missing, "--output", unwritable]), 2
            )
            with self.assertRaises(SystemExit) as caught:
                chr_comparison.main(["compare", "--nope"])
        self.assertEqual(caught.exception.code, 3)


ENV = {
    "OPSTOOLBOX_CHR_LAB": "isolated-qemu-only",
    "ROUTEROS_HOST": "chr",
    "ROUTEROS_PORT": "8728",
    "EXPECT_ROUTEROS_VERSION": "7.25.3",
}


class FakeRouter:
    """Enough of a CHR: menus, a package fetch and a reboot that installs it."""

    def __init__(self, **behaviour):
        self.behaviour = behaviour
        self.version = "7.25.3"
        self.now = 0.0
        self.booted = -100.0
        self.down_until = 0.0
        self.writes: list[tuple[str, str]] = []
        self.fetched = False
        self.tables: dict[str, list[dict]] = {
            "/system/identity": [{"name": b"MikroTik"}],
            "/interface/ethernet": [{"mac-address": lab_guard.LAB_MAC.encode()}],
        }

    def set_timeout(self, seconds):
        pass

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    @contextlib.contextmanager
    def connect(self):
        if self.now < self.down_until:
            raise ConnectionError("rebooting")
        yield self

    def get_binary_resource(self, path):
        router = self

        class Resource:
            def get(self):
                if path == "/system/resource":
                    return [
                        {
                            "board-name": b"CHR QEMU Standard PC",
                            "architecture-name": b"x86_64",
                            "version": ("%s (stable)" % router.version).encode(),
                            "uptime": b"%ds" % max(0, int(router.now - router.booted)),
                        }
                    ]
                return [dict(row) for row in router.tables.get(path, [])]

            def call(self, command, arguments=None):
                arguments = arguments or {}
                assert all(isinstance(value, bytes) for value in arguments.values())
                router.writes.append((path, command))
                router.call(path, command, arguments)

        return Resource()

    def call(self, path, command, arguments):
        if command == "add":
            self.tables.setdefault(path, []).append(dict(arguments))
        elif command == "set":
            self.tables[path][0].update(arguments)
        elif command == "fetch":
            if "fetch_error" in self.behaviour:
                raise RuntimeError("SECRET-MESSAGE")
            size = self.behaviour.get("size", 4)
            self.tables["/file"] = [{"name": arguments["dst-path"], "size": b"%d" % size}]
        elif command == "reboot":
            if self.behaviour.get("ignore_reboot"):
                return
            delay = self.behaviour.get("down_for", 30)
            self.down_until = self.now + delay
            # Booting takes a while even when no poll catches the API away.
            self.booted = self.now + max(min(delay, 30), 5)
            self.version = self.behaviour.get("boots", "7.26")
            for path_, change in self.behaviour.get("changes", {}).items():
                if change is None:
                    self.tables[path_] = []
                else:
                    self.tables[path_][0].update(change)
            raise ConnectionError("connection closed by reboot")


class UpgradeTests(Workspace):
    def run_upgrade(self, router: FakeRouter, env: dict | None = None) -> dict:
        package = self.root / "routeros-7.26.npk"
        package.write_bytes(b"npk!")

        @contextlib.contextmanager
        def serve(path):
            yield "http://172.18.0.3:1/" + path.name

        return upgrade_check.run_upgrade(
            package,
            "7.26",
            ENV if env is None else env,
            connect=router.connect,
            serve=serve,
            clock=router.clock,
            sleep=router.sleep,
        )

    def test_configuration_survives(self) -> None:
        router = FakeRouter()
        result = self.run_upgrade(router)
        self.assertEqual(result["state"], "passed", result)
        self.assertEqual((result["fromVersion"], result["toVersion"]), ("7.25.3", "7.26"))
        self.assertEqual(result["packageSha256"], hashlib.sha256(b"npk!").hexdigest())
        self.assertIn(("/tool", "fetch"), router.writes)

    def test_seeded_rule_and_scheduler_are_disabled(self) -> None:
        router = FakeRouter()
        self.run_upgrade(router)
        for path in ("/ip/firewall/filter", "/system/scheduler"):
            self.assertEqual(router.tables[path][0]["disabled"], b"yes")

    def test_lost_and_changed_items_are_named(self) -> None:
        router = FakeRouter(
            changes={
                "/interface/bridge": None,
                "/ip/dns/static": {"address": b"192.0.2.99"},
            }
        )
        result = self.run_upgrade(router)
        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["lost"], ["bridge pu_ut_bridge"])
        self.assertEqual(result["changed"], ["dns static pu_ut_dns"])

    def test_wrong_version_after_a_verified_transfer_fails(self) -> None:
        # With a one-second outage only the uptime shows that it restarted.
        for down_for in (30, 1):
            with self.subTest(down_for=down_for):
                result = self.run_upgrade(FakeRouter(boots="7.25.3", down_for=down_for))
                self.assertEqual((result["state"], result["phase"]), ("failed", "reboot"))

    def test_never_returning_fails(self) -> None:
        result = self.run_upgrade(FakeRouter(down_for=10**9))
        self.assertEqual((result["state"], result["phase"]), ("failed", "reboot"))

    def test_a_reboot_that_never_happens_is_not_an_upgrade_result(self) -> None:
        result = self.run_upgrade(FakeRouter(ignore_reboot=True))
        self.assertEqual((result["state"], result["phase"]), ("environment-failure", "reboot"))

    def test_transfer_problems_are_environment_failures(self) -> None:
        for behaviour in ({"fetch_error": True}, {"size": 3}):
            with self.subTest(behaviour=behaviour):
                router = FakeRouter(**behaviour)
                result = self.run_upgrade(router)
                self.assertEqual(
                    (result["state"], result["phase"]), ("environment-failure", "transfer")
                )
                self.assertNotIn(("/system", "reboot"), router.writes)
                self.assertNotIn("SECRET", json.dumps(result))

    def test_guard_refuses_before_any_write(self) -> None:
        router = FakeRouter()
        router.tables["/system/script"] = [{"name": b"production"}]
        result = self.run_upgrade(router)
        self.assertEqual((result["state"], result["phase"]), ("environment-failure", "guard"))
        self.assertEqual(router.writes, [])

    def test_other_targets_are_refused_before_connecting(self) -> None:
        router = FakeRouter()
        router.connect = mock.Mock(side_effect=AssertionError("connected"))
        result = self.run_upgrade(router, {**ENV, "ROUTEROS_HOST": "192.168.88.1"})
        self.assertEqual(result["state"], "environment-failure")
        router.connect.assert_not_called()

    def test_there_is_no_host_option(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            upgrade_check.main(["--host", "192.168.88.1"])
        self.assertEqual(caught.exception.code, 3)

    def test_uptime_parsing(self) -> None:
        self.assertEqual(upgrade_check.uptime_seconds("1w2d3h4m5s"), 788645)
        self.assertIsNone(upgrade_check.uptime_seconds("soon"))
        self.assertIsNone(upgrade_check.uptime_seconds(""))


class OneShotServer:
    """Serve one body per connection, optionally cutting it short."""

    def __init__(self, body: bytes, send: int | None = None):
        self.body = body
        self.send = len(body) if send is None else send
        self.socket = socket.socket()
        self.socket.bind(("127.0.0.1", 0))
        self.socket.listen(8)
        self.url = "http://127.0.0.1:%d/routeros.npk" % self.socket.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self) -> None:
        while True:
            try:
                connection, _ = self.socket.accept()
            except OSError:
                return
            with connection, contextlib.suppress(OSError):
                connection.recv(65536)
                connection.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\n"
                    b"Content-Length: %d\r\nConnection: close\r\n\r\n" % len(self.body)
                )
                connection.sendall(self.body[: self.send])

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.socket.shutdown(socket.SHUT_RDWR)
        self.socket.close()
        self.thread.join(timeout=5)


class FetchPackageTests(Workspace):
    BODY = routeros_version.NPK_SIGNATURE + b"package" * 200

    def fetch(self, *bodies: tuple) -> str:
        servers = [OneShotServer(*body) for body in bodies]
        for server in servers:
            self.addCleanup(server.close)
        with mock.patch.object(
            routeros_version, "npk_download_urls", lambda v: [s.url for s in servers]
        ), mock.patch.object(routeros_version, "MINIMUM_NPK_BYTES", 64), contextlib.redirect_stderr(
            io.StringIO()
        ):
            return routeros_version.fetch_package(
                "7.26", self.root / "out.npk", timeout=10, sleep=lambda s: None
            )

    def test_whole_package_is_written_and_hashed(self) -> None:
        # The truncating host leaves nothing behind for the next one to append to.
        digest = self.fetch((self.BODY, 100), (self.BODY,))
        self.assertEqual(digest, hashlib.sha256(self.BODY).hexdigest())
        self.assertEqual((self.root / "out.npk").read_bytes(), self.BODY)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["out.npk"])

    def test_truncated_wrong_magic_or_small_is_refused(self) -> None:
        for body, message in (
            ((self.BODY, 100), "transfer ended after 100"),
            ((b"PK\x03\x04" + self.BODY[4:],), "not a NPK signature"),
            ((self.BODY[:32],), "too small to be a RouterOS package"),
        ):
            with self.subTest(message=message):
                with self.assertRaises(routeros_version.ReleaseError) as caught:
                    self.fetch(body)
                self.assertIn(message, str(caught.exception))
                self.assertEqual(list(self.root.iterdir()), [])

    def test_package_url(self) -> None:
        self.assertEqual(
            routeros_version.npk_download_urls("7.26")[0],
            "https://download.mikrotik.com/routeros/7.26/routeros-7.26.npk",
        )


FAKE_DOCKER = r"""
import json, os, sys
args = sys.argv[1:]
version = os.environ.get("ROUTEROS_VERSION", "")
scenario = os.environ.get("FAKE_SCENARIO", "")
if args[0] == "image":
    print("PYTHON_VERSION=3.14.6" if "Env" in args[3] else "sha256:tester")
elif args[0] == "version":
    print("29.0.0")
elif args[0] == "compose" and "build" in args:
    sys.exit(1 if scenario == "candidate-build" and version == "7.26" else 0)
elif args[0] == "compose" and "run" in args:
    mounts = dict(a.split(":")[1::-1] for a in args if ":/" in a and not a.startswith("-"))
    reports = mounts["/reports"]
    if "/repo/mikrotik/tests/upgrade_check.py" in args:
        with open(os.path.join(reports, "upgrade.json"), "w") as out:
            json.dump({"schema": 1, "state": "passed", "fromVersion": version,
                       "toVersion": "7.26", "packageSha256": "0" * 64,
                       "lost": [], "changed": []}, out)
        sys.exit(0)
    fail = scenario == "regression" and version == "7.26"
    child = '<failure message="SECRET-MESSAGE"/>' if fail else ""
    with open(os.path.join(reports, "tests.xml"), "w") as out:
        out.write('<testsuite tests="1" failures="%d" errors="0" skipped="0">'
                  '<testcase classname="chr" name="test_routeros_version_matches" time="1">'
                  '%s</testcase></testsuite>' % (int(fail), child))
    print("x.py::test_routeros_version_matches %s [100%%]" % ("FAILED" if fail else "PASSED"))
    print("======= 1 %s in 1.00s =======" % ("failed" if fail else "passed"))
    sys.exit(int(fail))
"""


@unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "needs git and bash")
class CompareScriptTests(Workspace):
    """compare.sh, run-tests.sh and run.sh for real, with docker replaced."""

    def setUp(self) -> None:
        super().setUp()
        self.tree = self.root / "repo"
        tests = self.tree / "mikrotik" / "tests"
        tests.mkdir(parents=True)
        shutil.copy(REPO_ROOT / "run-tests.sh", self.tree)
        for name in (
            "compare.sh",
            "run.sh",
            "chr_comparison.py",
            "release_evidence.py",
            "routeros_version.py",
            "docker-compose.yml",
            "requirements.txt",
        ):
            shutil.copy(MIKROTIK_TESTS / name, tests)
        (tests / "routeros-version.env").write_text(
            "ROUTEROS_VERSION=7.25.3\nROUTEROS_SHA256=%s\n" % OLD_DIGEST, encoding="utf-8"
        )
        module = tests / "routeros_version.py"
        stub = textwrap.dedent(
            """\
            def fetch_package(version, output):
                if os.environ.get("FAKE_SCENARIO") == "package-download":
                    raise ReleaseError("unreachable")
                output.write_bytes(b"npk")
                return "0" * 64


            """
        )
        marker = 'if __name__ == "__main__":'
        module.write_text(
            module.read_text(encoding="utf-8").replace(marker, stub + marker), encoding="utf-8"
        )
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        for name, body in (
            ("docker", "#!%s\n%s" % (sys.executable, FAKE_DOCKER)),
            # Whatever is listening on this machine must not fail the port check.
            ("lsof", "#!/bin/sh\nexit 1\n"),
        ):
            (bin_dir / name).write_text(body, encoding="utf-8")
            (bin_dir / name).chmod(0o755)
        self.env = {
            "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
            "HOME": str(self.root),
            "TMPDIR": str(self.root),
            "CHR_KVM": "0",
            "KEEP_CHR": "1",
        }
        git = ["git", "-C", str(self.tree), "-c", "user.name=t", "-c", "user.email=t@invalid"]
        for command in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "t"]):
            subprocess.run(git + command, check=True, env=self.env)

    def run_compare(
        self, scenario: str = "", version: str = "7.26", digest: str = NEW_DIGEST, *extra: str
    ) -> tuple[int, str, dict]:
        output = self.root / "out"
        done = subprocess.run(
            [
                "bash",
                str(self.tree / "mikrotik/tests/compare.sh"),
                "--version",
                version,
                "--sha256=" + digest,
                "--output",
                str(output),
                *extra,
            ],
            env={**self.env, "FAKE_SCENARIO": scenario},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=120,
        )
        path = output / "comparison.json"
        result = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        return done.returncode, done.stdout, result

    def test_compatible_candidate(self) -> None:
        code, log, result = self.run_compare()
        self.assertEqual((code, result.get("verdict")), (0, "compatible"), log)
        self.assertEqual(result["upgrade"]["state"], "passed", log)
        self.assertNotIn("KEEP_CHR=1", log)
        output = self.root / "out"
        for name in ("baseline.json", "candidate.json", "upgrade.json", "comparison.md"):
            self.assertTrue((output / name).is_file(), name)
        # The workflow hands this log to release_evidence.py for the bump.
        candidate_log = (output / "candidate.log").read_text(encoding="utf-8")
        self.assertIn("all selected suites passed", candidate_log)
        self.assertIn("::test_routeros_version_matches PASSED", candidate_log)

    def test_synthetic_regression(self) -> None:
        code, log, result = self.run_compare("regression")
        self.assertEqual((code, result.get("verdict")), (1, "regression"), log)
        self.assertEqual(result["newFailures"], ["chr::test_routeros_version_matches"])
        self.assertNotIn("SECRET", json.dumps(result))

    def test_candidate_build_failure_is_inconclusive(self) -> None:
        code, log, result = self.run_compare("candidate-build")
        self.assertEqual((code, result.get("verdict")), (2, "inconclusive"), log)
        self.assertEqual(result["candidate"]["failurePhase"], "build")

    def test_package_download_failure_is_inconclusive(self) -> None:
        code, log, result = self.run_compare("package-download")
        self.assertEqual((code, result.get("verdict")), (2, "inconclusive"), log)
        self.assertEqual(result["upgrade"]["phase"], "download")

    def test_older_candidate_has_no_upgrade(self) -> None:
        code, log, result = self.run_compare(version="7.24")
        self.assertEqual((code, result.get("verdict")), (0, "compatible"), log)
        self.assertEqual(result["upgrade"]["state"], "not-applicable")

    def test_refusals(self) -> None:
        code, log, _ = self.run_compare(version="7.25.3")
        self.assertEqual(code, 2, log)
        self.assertIn("differs from the digest", log)
        (self.root / "out").mkdir()
        (self.root / "out" / "comparison.json").write_text("{}", encoding="utf-8")
        code, log, _ = self.run_compare()
        self.assertEqual(code, 2, log)
        self.assertIn("new or empty", log)
        code, log, _ = self.run_compare("", "7.26", NEW_DIGEST, "--nope")
        self.assertEqual(code, 3, log)


class WorkflowTests(unittest.TestCase):
    def step(self, name: str) -> str:
        text = (REPO_ROOT / ".github/workflows/routeros-version.yml").read_text(encoding="utf-8")
        return text.split("- name: %s\n" % name, 1)[1].split("\n      - name:", 1)[0]

    def test_only_an_incompatibility_files_an_issue(self) -> None:
        compare = self.step("Compare pinned and candidate RouterOS CHR")
        self.assertIn("mikrotik/tests/compare.sh", compare)
        self.assertIn('[ "$rc" -eq 1 ]', compare)
        self.assertIn(
            "steps.candidate.outputs.incompatible == 'true'",
            self.step("Record a failed release-candidate test"),
        )

    def test_only_json_is_uploaded(self) -> None:
        upload = self.step("Upload CHR comparison evidence")
        paths = re.findall(r"^\s+\$\{\{ runner\.temp \}\}/\S+$", upload, re.M)
        self.assertEqual(len(paths), 4)
        self.assertTrue(all(path.endswith(".json") for path in paths))
        self.assertIn("if-no-files-found: error", upload)
        self.assertIn("retention-days: 90", upload)


if __name__ == "__main__":
    unittest.main()
