"""Exercise the CI gate with missing, skipped and failed results."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location(
    "required_ci", ROOT / ".github/scripts/required-ci.py"
)
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)


def valid_needs():
    matrix = [
        {"check_name": name, "suite": suite, "linux_distro": distro, "changed": "false"}
        for name, (suite, distro) in gate.MATRIX.items()
    ]
    needs = {job: {"result": "success"} for job in
             ("changes", "lint", "validate", "test", "static")}
    needs.update({job: {"result": "skipped"} for job in
                  ("macos-native", "windows-native", "python")})
    needs["changes"]["outputs"] = {
        "native_macos": "false", "bash32": "false", "suite_windows": "false",
        "python": "false", "matrix": json.dumps(matrix),
    }
    return needs


def valid_evidence(needs):
    return [{**entry, "outcome": "success" if entry["changed"] == "true" else "skipped"}
            for entry in json.loads(needs["changes"]["outputs"]["matrix"])]


class RequiredCiTests(unittest.TestCase):
    def test_valid(self):
        needs = valid_needs()
        gate.check_gate(needs, valid_evidence(needs))
        gate.check_summary({"overall": "pass", "suites": [
            {"name": "git", "status": "pass", "exit_code": 0}
        ]}, ["git"])

    def test_missing_and_failed_jobs(self):
        for state in ("skipped", "cancelled", "failure", "missing"):
            with self.subTest(state=state):
                needs = valid_needs()
                if state == "missing":
                    del needs["test"]
                else:
                    needs["test"]["result"] = state
                with self.assertRaises(ValueError):
                    gate.check_gate(needs, valid_evidence(needs))

    def test_selected_native_must_run(self):
        for flag in ("native_macos", "bash32", "suite_windows", "python"):
            with self.subTest(flag=flag):
                needs = valid_needs()
                needs["changes"]["outputs"][flag] = "true"
                with self.assertRaises(ValueError):
                    gate.check_gate(needs, valid_evidence(needs))

    def test_selected_native_steps_must_run(self):
        needs = valid_needs()
        needs["changes"]["outputs"]["native_macos"] = "true"
        needs["macos-native"] = {
            "result": "success",
            "outputs": {"bash32": "skipped", "contracts": "success", "suites": "success"},
        }
        gate.check_gate(needs, valid_evidence(needs))
        needs["macos-native"]["outputs"]["contracts"] = "skipped"
        with self.assertRaisesRegex(ValueError, "macos-native/contracts"):
            gate.check_gate(needs, valid_evidence(needs))

    def test_missing_matrix_entry(self):
        needs = valid_needs()
        outputs = needs["changes"]["outputs"]
        outputs["matrix"] = json.dumps(json.loads(outputs["matrix"])[1:])
        with self.assertRaises(ValueError):
            gate.check_gate(needs, valid_evidence(needs))

    def test_skipped_or_missing_suite(self):
        for suites in ([], [{"name": "git", "status": "skip", "exit_code": 0}],
                       [{"name": "git", "status": "fail", "exit_code": 1}]):
            with self.subTest(suites=suites), self.assertRaises(ValueError):
                gate.check_summary({"overall": "pass", "suites": suites}, ["git"])

    def test_selected_leg_requires_execution_evidence(self):
        needs = valid_needs()
        outputs = needs["changes"]["outputs"]
        matrix = json.loads(outputs["matrix"])
        matrix[0]["changed"] = "true"
        outputs["matrix"] = json.dumps(matrix)
        evidence = valid_evidence(needs)
        gate.check_gate(needs, evidence)
        with self.assertRaises(ValueError):
            gate.check_gate(needs, evidence[1:])
        for outcome in ("skipped", "failure", "cancelled", ""):
            evidence[0]["outcome"] = outcome
            with self.subTest(outcome=outcome), self.assertRaises(ValueError):
                gate.check_gate(needs, evidence)

    def test_artifact_paths_are_validated(self):
        record = {"suite": "linux", "linux_distro": "arch", "check_name": "linux (arch)",
                  "changed": "true", "outcome": "success"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            expected = root / "required-matrix-linux-arch" / "matrix-linux-arch.json"
            expected.parent.mkdir()
            expected.write_text(json.dumps(record), encoding="utf-8")
            self.assertEqual(gate.load_evidence(root), [record])
            duplicate = root / "required-matrix-other" / "matrix-linux-arch.json"
            duplicate.parent.mkdir()
            duplicate.write_text(json.dumps(record), encoding="utf-8")
            loaded = gate.load_evidence(root)
            self.assertEqual(len(loaded), 3)
            self.assertEqual(loaded.count(record), 1)
            self.assertEqual(sum(item["outcome"] == "invalid" for item in loaded), 2)
            with self.assertRaises(ValueError):
                needs = valid_needs()
                gate.check_gate(needs, loaded)
