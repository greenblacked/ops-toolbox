"""Validate suite summaries and the CI job inventory."""
import json
import os
import sys
from pathlib import Path

# Keep the legacy required check names covered while branch rules migrate.
# An explicit inventory: a suite that joins CI's matrix is added here as well.
MATRIX = {
    "git": ("git", ""),
    "macos": ("macos", ""),
    "k8s": ("k8s", ""),
    "dotfiles": ("dotfiles", ""),
    "windows": ("windows", ""),
    "linux": ("linux", "debian"),
    "linux (arch)": ("linux", "arch"),
    "linux (fedora)": ("linux", "fedora"),
    "linux (rocky)": ("linux", "rocky"),
}
INVENTORY = "the expected inventory is MATRIX in .github/scripts/required-ci.py"


def check_summary(data, names):
    if data.get("overall") != "pass":
        raise ValueError("suite summary did not pass")
    suites = data.get("suites")
    if not isinstance(suites, list) or len(suites) != len(names):
        raise ValueError("suite summary has missing or extra records")
    if [s.get("name") for s in suites] != names:
        raise ValueError("suite summary names do not match selection")
    for suite in suites:
        if suite.get("status") != "pass" or suite.get("exit_code") != 0:
            raise ValueError("suite did not pass: " + str(suite.get("name")))


def check_gate(needs, evidence):
    def result(job, expected):
        actual = needs.get(job, {}).get("result", "missing")
        if actual != expected:
            raise ValueError(f"{job}: expected {expected}, got {actual}")

    for job in ("changes", "lint", "validate", "test", "static"):
        result(job, "success")
    outputs = needs["changes"]["outputs"]

    def flag(key):
        value = outputs.get(key)
        if value not in ("true", "false"):
            raise ValueError(f"invalid change flag {key}: {value}")
        return value == "true"

    native_macos = flag("native_macos")
    bash32 = flag("bash32")
    for job, selected in (
        ("macos-native", native_macos or bash32),
        ("windows-native", flag("suite_windows")),
        ("python", flag("python")),
    ):
        result(job, "success" if selected else "skipped")

    # A selected job can end successfully while its actual test step is skipped.
    # Require the step outcome, not merely the job conclusion.
    for job, selected, steps in (
        ("macos-native", native_macos or bash32,
         {"bash32": bash32, "contracts": native_macos, "suites": native_macos}),
        ("windows-native", flag("suite_windows"), {"suites": True}),
        ("python", flag("python"), {"suites": True}),
    ):
        if selected:
            for step, required in steps.items():
                expected = "success" if required else "skipped"
                actual = needs[job].get("outputs", {}).get(step, "missing")
                if actual != expected:
                    raise ValueError(f"{job}/{step}: expected {expected}, got {actual}")

    matrix = json.loads(outputs["matrix"])
    if not isinstance(matrix, list):
        raise ValueError("matrix must be a list")
    seen = set()
    for entry in matrix:
        name = entry["check_name"]
        if name in seen or name not in MATRIX:
            raise ValueError(f"unexpected or duplicate matrix check: {name} "
                             f"({INVENTORY})")
        seen.add(name)
        suite, distro = MATRIX[name]
        if (entry["suite"], entry["linux_distro"]) != (suite, distro):
            raise ValueError(f"invalid matrix selection for {name}")
        if entry["changed"] not in ("true", "false"):
            raise ValueError(f"invalid matrix verdict for {name}")
    if seen != set(MATRIX):
        raise ValueError(f"missing matrix checks: {', '.join(sorted(set(MATRIX) - seen))} "
                         f"({INVENTORY})")
    records = {}
    for record in evidence:
        name = record["check_name"]
        if name in records:
            raise ValueError(f"duplicate execution record: {name}")
        records[name] = record
    if set(records) != seen:
        raise ValueError(f"execution inventory mismatch: missing {sorted(seen - set(records))}, "
                         f"unexpected {sorted(set(records) - seen)}")
    for entry in matrix:
        name = entry["check_name"]
        record = records[name]
        if any(record.get(key) != entry[key] for key in
               ("suite", "linux_distro", "changed")):
            raise ValueError(f"execution selection mismatch: {name}")
        expected = "success" if entry["changed"] == "true" else "skipped"
        if record.get("outcome") != expected:
            raise ValueError(f"{name}: expected {expected}, got {record.get('outcome')}")


def report(needs, evidence):
    outputs = needs.get("changes", {}).get("outputs", {})
    rows = ["### Required CI results", "", "| Job or suite | Expected | Actual |",
            "| --- | --- | --- |"]
    for job in ("changes", "lint", "validate", "test", "static"):
        rows.append(f"| {job} | success | {needs.get(job, {}).get('result', 'missing')} |")
    for job, keys in (("macos-native", ("native_macos", "bash32")),
                      ("windows-native", ("suite_windows",)),
                      ("python", ("python",))):
        selected = any(outputs.get(key) == "true" for key in keys)
        expected = "success" if selected else "skipped"
        rows.append(f"| {job} | {expected} | {needs.get(job, {}).get('result', 'missing')} |")
    try:
        matrix = json.loads(outputs.get("matrix", "[]"))
        actual = {record["check_name"]: record.get("outcome", "missing") for record in evidence}
        for entry in matrix:
            name = entry["check_name"]
            expected = "success" if entry["changed"] == "true" else "skipped"
            rows.append(f"| Test / {name} | {expected} | {actual.get(name, 'missing')} |")
        expected_names = {entry["check_name"] for entry in matrix}
        for name in sorted(set(actual) - expected_names):
            rows.append(f"| Unexpected {name} | absent | {actual[name]} |")
    except (ValueError, KeyError, TypeError):
        rows.append("| Matrix | valid inventory | invalid |")
    output = "\n".join(rows) + "\n"
    print(output)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
            stream.write(output)


def load_evidence(directory):
    root = Path(directory)
    records = []
    if not root.is_dir():
        return records
    allowed_dirs = {"required-matrix-" + suite + "-" + distro
                    for suite, distro in MATRIX.values()}
    for path in sorted(root.rglob("*")):
        if path.is_dir():
            if path.parent != root or path.name not in allowed_dirs:
                records.append({"check_name": "unexpected directory " + str(path.relative_to(root)),
                                "outcome": "invalid"})
            continue
        try:
            with path.open(encoding="utf-8") as stream:
                record = json.load(stream)
            suffix = f"{record['suite']}-{record['linux_distro']}"
            expected = Path("required-matrix-" + suffix) / ("matrix-" + suffix + ".json")
            if path.relative_to(root) != expected:
                raise ValueError("unexpected artifact path")
            records.append(record)
        except (ValueError, KeyError, TypeError, OSError):
            records.append({"check_name": "invalid record " + str(path.relative_to(root)),
                            "outcome": "invalid"})
    return records


def main():
    try:
        if sys.argv[1] == "summary":
            with open(sys.argv[2], encoding="utf-8") as stream:
                check_summary(json.load(stream), sys.argv[3:])
        elif len(sys.argv) == 3 and sys.argv[1] == "gate":
            needs = json.loads(os.environ["NEEDS"])
            evidence = load_evidence(sys.argv[2])
            report(needs, evidence)
            if os.environ.get("DOWNLOAD_OUTCOME") != "success":
                raise ValueError("matrix artifact download failed or did not run")
            check_gate(needs, evidence)
        else:
            raise ValueError("expected summary FILE SUITE... or gate")
    except (ValueError, KeyError, IndexError, TypeError, OSError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
