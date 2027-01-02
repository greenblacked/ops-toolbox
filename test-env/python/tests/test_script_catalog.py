"""Validate the build-time catalog and evidence without installing MkDocs."""

import hashlib
import importlib.util
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location(
    "script_catalog", ROOT / "docs/hooks/script_catalog.py"
)
catalog = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(catalog)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


class CatalogTests(unittest.TestCase):
    def test_catalog_paths_and_page_markers(self):
        entries = catalog.load_catalog(ROOT)
        self.assertGreater(len(entries), 100)
        anchors = [catalog.anchor(entry["path"]) for entry in entries]
        self.assertEqual(len(anchors), len(set(anchors)))
        for page, marker in (
            ("docs/scripts/index.md", "<!-- script-catalog -->"),
            ("docs/scripts/details.md", "<!-- script-details -->"),
            ("docs/platforms/routeros-compatibility.md", "<!-- routeros-evidence -->"),
        ):
            self.assertEqual((ROOT / page).read_text(encoding="utf-8").count(marker), 1)
        version, _ = catalog.pin(ROOT)
        self.assertIn("| Canonical integration version | **%s** " % version,
                      catalog.evidence_report(ROOT))

    def test_missing_renamed_and_unsafe_scripts_fail(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / "linux/test.sh"
            target.parent.mkdir()
            target.write_text("#!/bin/bash\n", encoding="utf-8")
            entry = dict.fromkeys(catalog.FIELDS, "value")
            entry.update(path="linux/test.sh", platform="Linux", task="Report")
            path = root / "docs/hooks/script-catalog.json"
            write_json(path, {"schema": 1, "scripts": [entry]})
            self.assertEqual(len(catalog.load_catalog(root)), 1)
            target.rename(target.with_name("renamed.sh"))
            with self.assertRaisesRegex(ValueError, "missing"):
                catalog.load_catalog(root)
            entry["path"] = "../outside.sh"
            write_json(path, {"schema": 1, "scripts": [entry]})
            with self.assertRaisesRegex(ValueError, "invalid script path"):
                catalog.load_catalog(root)

    def test_sensitive_script_contracts_are_visible(self):
        entries = {item["path"]: item for item in catalog.load_catalog(ROOT)}
        self.assertIn("unreachable", entries["git/git_merge_check.sh"]["mutations"])
        self.assertIn("--source", entries["linux/install_aliases.sh"]["prerequisites"])
        self.assertIn("refs/ops-toolbox/prune-gone", entries["git/git_prune_gone.sh"]["mutations"])
        self.assertIn(
            "BACKUP_REMOVE_PREVIOUS", entries["mikrotik/features/update_check.lua"]["rollback"]
        )
        self.assertIn("lib/", entries["macos-initial-setup/stay_fresh.sh"]["prerequisites"])
        self.assertIn("SSH", entries["mikrotik/features/export_config.py"]["preview"])
        repos = entries["git/git_repos_status.sh"]
        self.assertIn("git fetch --prune", repos["mutations"])
        self.assertIn("removes", repos["mutations"])
        self.assertIn("--dry-run", repos["preview"])
        self.assertIn("git update-ref", repos["rollback"])
        for path in ("git/git_ssh_doctor.py", "mikrotik/features/router_doctor.py"):
            self.assertIn("known_hosts", entries[path]["mutations"])
        self.assertIn("log file", entries["macos-initial-setup/workstation_doctor.sh"]["mutations"])

    def test_metadata_is_escaped(self):
        self.assertEqual(catalog.escape("<script>|\x60"), "&lt;script&gt;&#124;&#96;")


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.version = "7.25.3"
        self.digest = "a" * 64
        self.commit = "b" * 40
        pin = self.root / "mikrotik/tests/routeros-version.env"
        pin.parent.mkdir(parents=True)
        pin.write_text("ROUTEROS_VERSION=%s\nROUTEROS_SHA256=%s\n" %
                       (self.version, self.digest), encoding="utf-8")
        self.folder = self.root / "mikrotik/tests/evidence/comparisons" / self.version

    def comparison(self):
        sides = {}
        views = {}
        for role, version in (("baseline", "7.25"), ("candidate", self.version)):
            side = {"schema": 1, "role": role, "version": version,
                    "archiveSha256": self.digest, "testedCommit": self.commit,
                    "testedTreeDirty": False, "state": "completed", "suiteExitCode": 0,
                    "testerImageId": "sha256:" + self.digest,
                    "finishedAt": "2026-12-01T00:00:00Z",
                    "tests": [{"id": "test_one", "outcome": "passed"}]}
            sides[role + ".json"] = side
            views[role] = {k: side[k] for k in ("version", "archiveSha256", "state")}
        sides["upgrade.json"] = {"schema": 1, "state": "passed", "fromVersion": "7.25",
                                 "toVersion": self.version, "packageSha256": self.digest,
                                 "lost": [], "changed": []}
        sides["comparison.json"] = dict(views, schema=1, testedCommit=self.commit,
                                        testedTreeDirty=False, verdict="compatible",
                                        testerImageId="sha256:" + self.digest,
                                        upgrade={"state": "passed"})
        for name, data in sides.items():
            write_json(self.folder / name, data)
        self.review()

    def review(self):
        names = ("comparison.json", "baseline.json", "candidate.json", "upgrade.json")
        hashes = {name: hashlib.sha256((self.folder / name).read_bytes()).hexdigest()
                  for name in names}
        write_json(self.folder / "review.json",
                   {"schema": 1, "version": self.version, "sha256": hashes})

    def transition(self, before, after, category=None):
        """The snapshot of a forged "compatible" review with one changed test."""
        self.comparison()
        for role, outcome in (("baseline", before), ("candidate", after)):
            path = self.folder / (role + ".json")
            side = json.loads(path.read_text(encoding="utf-8"))
            test = {"id": "test_two", "outcome": outcome}
            if outcome == "skipped" and category is not None:
                test["skipCategory"] = category
            side["tests"].append(test)
            side["suiteExitCode"] = int(outcome in ("failed", "xpassed"))
            write_json(path, side)
        self.review()
        return catalog.comparison_snapshot(self.root, self.version, self.digest)

    def test_compatible_accepts_the_comparators_skip_transitions(self):
        for before, after, category in (
            ("passed", "skipped", "no-newer-release"),
            ("skipped", "passed", "other"),
            ("skipped", "xfailed", "other"),
            ("xfailed", "skipped", "other"),
            ("skipped", "skipped", "other"),
            ("skipped", "skipped", None),
        ):
            with self.subTest(before=before, after=after, category=category):
                result = self.transition(before, after, category)
                self.assertIsNotNone(result)
                self.assertEqual(result["verdict"], "compatible")

    def test_compatible_refuses_lost_coverage_failures_and_changes(self):
        for before, after, category in (
            ("passed", "skipped", "other"),
            ("passed", "skipped", None),
            ("passed", "skipped", "unknown"),
            ("passed", "skipped", ["no-newer-release"]),
            ("passed", "failed", None),
            ("skipped", "failed", "other"),
            ("skipped", "xpassed", "other"),
            ("failed", "skipped", "no-newer-release"),
            ("xpassed", "skipped", "no-newer-release"),
            ("failed", "failed", None),
            ("passed", "xfailed", None),
            ("xfailed", "passed", None),
        ):
            with self.subTest(before=before, after=after, category=category):
                self.assertIsNone(self.transition(before, after, category))
                self.assertIn("| Comparison | **NOT TESTED** |",
                              catalog.evidence_report(self.root, date(2026, 12, 15)))

    def test_checked_in_candidate_is_not_a_comparison(self):
        snapshot = catalog.candidate_snapshot(
            ROOT, "7.25.3", "aa13e8edd7d6f3d0b3688f920dced84e0f0b6bca2d58c9167870f5c9093692f8"
        )
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot["passed"], 75)
        self.assertEqual(snapshot["xfailed"], 9)

    def test_completed_regression_is_reported_with_both_digests(self):
        self.comparison()
        candidate = self.folder / "candidate.json"
        side = json.loads(candidate.read_text(encoding="utf-8"))
        side["tests"] = [{"id": "test_one", "outcome": "failed"},
                         {"id": "test_two", "outcome": "passed"}]
        side["suiteExitCode"] = 1
        side["archiveSha256"] = "c" * 64
        write_json(candidate, side)
        baseline = self.folder / "baseline.json"
        before = json.loads(baseline.read_text(encoding="utf-8"))
        before["tests"].append({"id": "test_two", "outcome": "passed"})
        write_json(baseline, before)
        path = self.folder / "comparison.json"
        comparison = json.loads(path.read_text(encoding="utf-8"))
        comparison["verdict"] = "regression"
        comparison["candidate"]["archiveSha256"] = side["archiveSha256"]
        write_json(path, comparison)
        self.review()
        result = catalog.comparison_snapshot(self.root, self.version, "c" * 64)
        self.assertEqual(result["verdict"], "regression")
        self.assertEqual(result["archives"], {"baseline": self.digest, "candidate": "c" * 64})

    def test_all_failing_candidate_is_reported_as_regression(self):
        self.comparison()
        path = self.folder / "candidate.json"
        candidate = json.loads(path.read_text(encoding="utf-8"))
        candidate["tests"][0]["outcome"] = "failed"
        candidate["suiteExitCode"] = 1
        write_json(path, candidate)
        path = self.folder / "comparison.json"
        comparison = json.loads(path.read_text(encoding="utf-8"))
        comparison["verdict"] = "regression"
        write_json(path, comparison)
        self.review()
        result = catalog.comparison_snapshot(self.root, self.version, self.digest)
        self.assertIsNotNone(result)
        self.assertEqual(result["verdict"], "regression")
        self.assertEqual(result["candidate"][1]["passed"], 0)
        self.assertEqual(result["candidate"][1]["failed"], 1)
        report = catalog.evidence_report(self.root, date(2026, 12, 15))
        self.assertIn("| Comparison | regression, upgrade passed |", report)
        self.assertIn("1 failed", report)

    def test_zero_coverage_and_incomplete_upgrade_are_not_tested(self):
        self.comparison()
        for role in ("baseline", "candidate"):
            path = self.folder / (role + ".json")
            data = json.loads(path.read_text(encoding="utf-8"))
            data["tests"][0]["outcome"] = "skipped"
            write_json(path, data)
        self.review()
        self.assertIsNone(catalog.comparison_snapshot(self.root, self.version, self.digest))
        self.comparison()
        path = self.folder / "upgrade.json"
        upgrade = json.loads(path.read_text(encoding="utf-8"))
        del upgrade["lost"]
        write_json(path, upgrade)
        self.review()
        self.assertIsNone(catalog.comparison_snapshot(self.root, self.version, self.digest))

    def test_missing_and_malformed_are_not_tested(self):
        report = catalog.evidence_report(self.root, date(2026, 12, 15))
        self.assertIn("NOT TESTED", report)
        self.comparison()
        (self.folder / "comparison.json").write_text("{", encoding="utf-8")
        self.assertIsNone(catalog.comparison_snapshot(self.root, self.version, self.digest))
        self.review()
        self.assertIsNone(catalog.comparison_snapshot(self.root, self.version, self.digest))

    def test_reviewed_comparison_requires_matching_pin_and_commit(self):
        self.comparison()
        self.assertIsNotNone(catalog.comparison_snapshot(self.root, self.version, self.digest))
        self.assertIsNone(catalog.comparison_snapshot(self.root, self.version, "c" * 64))
        path = self.folder / "baseline.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["testedCommit"] = "c" * 40
        write_json(path, data)
        self.review()
        self.assertIsNone(catalog.comparison_snapshot(self.root, self.version, self.digest))

    def test_candidate_snapshot_rejects_stale_pin_and_labels_old_data(self):
        path = self.root / "mikrotik/tests/evidence" / (self.version + ".json")
        value = {"schema": 1, "version": self.version, "archiveSha256": self.digest,
                 "platform": "chr-x86_64", "channel": "stable", "testedCommit": self.commit,
                 "passed": 1, "subtestsPassed": 0, "xfailed": 0, "warnings": 0, "skipped": 0,
                 "unexpectedFailures": 0, "runId": 1, "runAttempt": 1,
                 "testedAt": "2020-01-01T00:00:00Z"}
        write_json(path, value)
        self.assertIn("old snapshot", catalog.evidence_report(self.root, date(2026, 12, 15)))
        value["archiveSha256"] = "c" * 64
        write_json(path, value)
        self.assertIsNone(catalog.candidate_snapshot(self.root, self.version, self.digest))


if __name__ == "__main__":
    unittest.main()
