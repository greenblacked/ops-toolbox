"""Build-time script catalog and bounded RouterOS evidence rendering."""

import hashlib
import html
import json
import re
from datetime import datetime, timezone
from pathlib import Path

TASKS = (
    "Report", "Diagnose", "Inspect", "Observe", "Configure", "Maintain", "Recover", "Deploy",
    "Reference"
)
PLATFORMS = ("macOS", "Linux", "Windows", "Git", "MikroTik", "Kubernetes", "Dotfiles")
FIELDS = {
    "path", "platform", "task", "purpose", "prerequisites", "reads", "mutations", "preview",
    "rollback"
}
SHA = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
VERSION = re.compile(r"[0-9]+\.[0-9]+(?:\.[0-9]+)?")
PATH = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+")
OUTCOMES = ("passed", "failed", "skipped", "xfailed", "xpassed")
REPO = "https://github.com/greenblacked/ops-toolbox/blob/master/"


def read_json(path, limit=2_000_000):
    with path.open("rb") as handle:
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("oversized JSON")
    value = json.loads(raw)
    if not isinstance(value, dict) or type(value.get("schema")) is not int or value["schema"] != 1:
        raise ValueError("unsupported schema")
    return value


def load_catalog(root):
    data = read_json(root / "docs/hooks/script-catalog.json")
    scripts = data.get("scripts")
    if not isinstance(scripts, list) or not scripts:
        raise ValueError("empty script catalog")
    seen = set()
    for entry in scripts:
        if not isinstance(entry, dict) or set(entry) != FIELDS:
            raise ValueError("invalid catalog fields")
        if any(not isinstance(v, str) or not v.strip() or len(v) > 700 or
               any(ord(c) < 32 for c in v) for v in entry.values()):
            raise ValueError("invalid catalog value")
        path = entry["path"]
        if not PATH.fullmatch(path) or any(p in (".", "..") for p in path.split("/")):
            raise ValueError("invalid script path: " + path)
        target = (root / path).resolve()
        if root.resolve() not in target.parents or not target.is_file():
            raise ValueError("missing or unsafe script: " + path)
        if path in seen or entry["task"] not in TASKS or entry["platform"] not in PLATFORMS:
            raise ValueError("duplicate path or invalid classification: " + path)
        seen.add(path)
    return scripts


def anchor(path):
    return "script-" + path.lower().replace("/", "-").replace("_", "-")


def escape(text):
    # Escape Markdown table delimiters as well as HTML from metadata.
    return html.escape(text, quote=True).replace("|", "&#124;").replace("`", "&#96;")


def catalog_table(scripts):
    lines = [
        "| Script | Platform | Task | Purpose | Preview |",
        "| --- | --- | --- | --- | --- |",
    ]
    for item in scripts:
        path = item["path"]
        lines.append("| [`%s`](details.md#%s) | %s | %s | %s | %s |" % (
            path, anchor(path), item["platform"], item["task"],
            escape(item["purpose"]), escape(item["preview"])))
    return "\n".join(lines)


def catalog_details(scripts):
    lines = []
    for item in scripts:
        path = item["path"]
        lines.extend([
            '<details id="%s" class="catalog-detail">' % anchor(path),
            "<summary>%s · %s · %s</summary>" % (escape(path), item["platform"], item["task"]),
            "<p><a href=\"%s%s\">View source</a></p>" % (REPO, path),
            "<dl>",
        ])
        for field, label in (("purpose", "Purpose"), ("prerequisites", "Prerequisites"),
                             ("reads", "Reads"), ("mutations", "Mutations"),
                             ("preview", "Preview and limits"), ("rollback", "Rollback")):
            lines.append("<dt>%s</dt><dd>%s</dd>" % (label, escape(item[field])))
        lines.extend(["</dl>", "</details>", ""])
    return "\n".join(lines)


def pin(root):
    raw = (root / "mikrotik/tests/routeros-version.env").read_text(encoding="utf-8")
    values = dict(re.findall(r"^(ROUTEROS_VERSION|ROUTEROS_SHA256)=([^\n]+)$", raw, re.M))
    version, digest = values.get("ROUTEROS_VERSION", ""), values.get("ROUTEROS_SHA256", "")
    if not VERSION.fullmatch(version) or not SHA.fullmatch(digest):
        raise ValueError("invalid RouterOS pin")
    return version, digest


def candidate_snapshot(root, version, digest):
    try:
        item = read_json(root / "mikrotik/tests/evidence" / (version + ".json"))
        if (item.get("version") != version or item.get("archiveSha256") != digest or
                item.get("platform") != "chr-x86_64" or item.get("channel") != "stable" or
                not COMMIT.fullmatch(item.get("testedCommit", ""))):
            return None
        for key in ("passed", "subtestsPassed", "xfailed", "warnings", "skipped",
                    "unexpectedFailures", "runId", "runAttempt"):
            if type(item.get(key)) is not int or not 0 <= item[key] <= 10**12:
                return None
        if item["passed"] < 1 or item["unexpectedFailures"] != 0:
            return None
        tested = datetime.strptime(item["testedAt"], "%Y-%m-%dT%H:%M:%SZ").date()
        return {key: item[key] for key in ("testedCommit", "passed", "subtestsPassed", "xfailed",
                                           "warnings", "skipped", "runId")} | {"date": tested}
    except (OSError, ValueError, TypeError, KeyError):
        return None


def version_key(version):
    parts = [int(part) for part in version.split(".")]
    return tuple(parts + [0] * (3 - len(parts)))


def compatible_outcome(before, after, skip_category):
    """One test's allowed change under a compatible verdict.

    Mirrors compare_records() in mikrotik/tests/chr_comparison.py: nothing
    fails on either side, and an outcome may only differ when one side is a
    skip. A test that passed may be skipped only because the release has
    nothing newer to offer.
    """
    if before in ("failed", "xpassed") or after in ("failed", "xpassed"):
        return False
    if before == after:
        return True
    if before == "passed" and after == "skipped":
        return skip_category == "no-newer-release"
    return "skipped" in (before, after)


def comparison_snapshot(root, version, digest):
    """Only consume reviewed, hash-bound artifacts for the pinned candidate.

    The review manifest covers all four files. No raw strings from the
    comparison or environment are rendered.
    """
    folder = root / "mikrotik/tests/evidence/comparisons" / version
    names = ("comparison.json", "baseline.json", "candidate.json", "upgrade.json")
    try:
        review = read_json(folder / "review.json", 16_384)
        hashes = review["sha256"]
        if (review.get("version") != version or not isinstance(hashes, dict) or
                set(hashes) != set(names)):
            return None
        for name in names:
            expected = hashes[name]
            if not isinstance(expected, str) or not SHA.fullmatch(expected):
                return None
            with (folder / name).open("rb") as handle:
                raw = handle.read(2_000_001)
            if len(raw) > 2_000_000 or hashlib.sha256(raw).hexdigest() != expected:
                return None
        comparison = read_json(folder / "comparison.json")
        baseline = read_json(folder / "baseline.json")
        candidate = read_json(folder / "candidate.json")
        upgrade = read_json(folder / "upgrade.json")
        commit = comparison.get("testedCommit", "")
        if (not COMMIT.fullmatch(commit) or comparison.get("testedTreeDirty") is not False or
                baseline.get("testedCommit") != commit or candidate.get("testedCommit") != commit or
                baseline.get("testedTreeDirty") is not False or
                candidate.get("testedTreeDirty") is not False or
                baseline.get("role") != "baseline" or candidate.get("role") != "candidate" or
                candidate.get("version") != version or candidate.get("archiveSha256") != digest):
            return None
        verdict = comparison.get("verdict")
        if verdict not in ("compatible", "regression", "behavior-change", "inconclusive"):
            return None
        counts = []
        outcomes_by_side = []
        skips_by_side = []
        dates = []
        image = comparison.get("testerImageId")
        if not isinstance(image, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
            return None
        for side in (baseline, candidate):
            if side.get("testerImageId") != image:
                return None
            dates.append(datetime.strptime(side["finishedAt"], "%Y-%m-%dT%H:%M:%SZ").date())
            if side.get("state") != "completed" or not VERSION.fullmatch(side.get("version", "")):
                return None
            if not SHA.fullmatch(side.get("archiveSha256", "")):
                return None
            tests = side["tests"]
            if not isinstance(tests, list) or not 0 < len(tests) <= 10_000:
                return None
            tally = dict.fromkeys(OUTCOMES, 0)
            ids = set()
            outcomes = {}
            skips = {}
            for test in tests:
                identity, outcome = test["id"], test["outcome"]
                if (not isinstance(identity, str) or not identity or identity in ids or
                        outcome not in tally):
                    return None
                ids.add(identity)
                outcomes[identity] = outcome
                tally[outcome] += 1
                if outcome == "skipped":
                    # As the comparator reads it: only the exact category
                    # excuses a skip, anything else or nothing is "other".
                    expected = test.get("skipCategory") == "no-newer-release"
                    skips[identity] = "no-newer-release" if expected else "other"
            expected_exit = int(bool(tally["failed"] or tally["xpassed"]))
            # An executed all-failing suite is evidence; all-skipped is not.
            if (not (tally["passed"] or tally["failed"] or tally["xpassed"]) or
                    type(side.get("suiteExitCode")) is not int or
                    side["suiteExitCode"] != expected_exit):
                return None
            outcomes_by_side.append(outcomes)
            skips_by_side.append(skips)
            counts.append((side["version"], tally, ids))
        if counts[0][2] != counts[1][2]:
            return None
        for role, side in (("baseline", baseline), ("candidate", candidate)):
            view = comparison.get(role)
            if (not isinstance(view, dict) or view.get("version") != side["version"] or
                    view.get("archiveSha256") != side["archiveSha256"] or
                    view.get("state") != "completed"):
                return None
        if (upgrade.get("fromVersion") != counts[0][0] or upgrade.get("toVersion") != version or
                upgrade.get("state") not in
                ("passed", "failed", "environment-failure", "not-applicable") or
                comparison.get("upgrade", {}).get("state") != upgrade["state"]):
            return None
        for field in ("lost", "changed"):
            if not isinstance(upgrade.get(field), list) or not all(
                isinstance(value, str) for value in upgrade[field]
            ):
                return None
        if upgrade["state"] == "passed" and (
            not isinstance(upgrade.get("packageSha256"), str) or
            not SHA.fullmatch(upgrade["packageSha256"]) or upgrade["lost"] or upgrade["changed"]
        ):
            return None
        new_failure = any(
            outcome == "failed" and outcomes_by_side[0][identity] != "failed"
            for identity, outcome in outcomes_by_side[1].items()
        )
        if verdict == "regression" and not (new_failure or upgrade["state"] == "failed"):
            return None
        if verdict == "compatible" and (
            not all(
                compatible_outcome(outcomes_by_side[0][identity], outcome,
                                   skips_by_side[1].get(identity))
                for identity, outcome in outcomes_by_side[1].items()
            ) or
            upgrade["state"] not in ("passed", "not-applicable") or
            (upgrade["state"] == "not-applicable" and
             version_key(version) > version_key(counts[0][0])) or
            (upgrade["state"] == "passed" and
             (not isinstance(upgrade.get("packageSha256"), str) or
              not SHA.fullmatch(upgrade["packageSha256"]) or upgrade.get("lost") or
              upgrade.get("changed")))
        ):
            return None
        return {"commit": commit, "date": min(dates), "verdict": verdict,
                "upgrade": upgrade["state"], "testerImageId": image,
                "archives": {"baseline": baseline["archiveSha256"],
                             "candidate": candidate["archiveSha256"]},
                "baseline": counts[0][:2], "candidate": counts[1][:2],
                "digest": hashes["comparison.json"]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def evidence_report(root, today=None):
    version, digest = pin(root)
    today = today or datetime.now(timezone.utc).date()
    candidate = candidate_snapshot(root, version, digest)
    comparison = comparison_snapshot(root, version, digest)
    lines = ["| Evidence | Recorded result |", "| --- | --- |",
             "| Canonical integration version | **%s** (`mikrotik/tests/routeros-version.env`) |"
             % version,
             "| Pinned CHR archive SHA-256 | `%s` |" % digest]
    if candidate:
        age = (today - candidate["date"]).days
        age_label = "old snapshot" if age > 90 else "recorded snapshot"
        if age < 0:
            age_label = "future-dated snapshot, verify provenance"
        lines.extend([
            ("| Candidate only | %s: %d passed, %d subtests passed, %d expected failures, "
             "%d skipped, %d warnings |") %
            (age_label, candidate["passed"], candidate["subtestsPassed"], candidate["xfailed"],
             candidate["skipped"], candidate["warnings"]),
            "| Candidate test date | %s |" % candidate["date"].isoformat(),
            "| Candidate tested commit | `%s` |" % candidate["testedCommit"],
            ("| Candidate run | [GitHub Actions]"
             "(https://github.com/greenblacked/ops-toolbox/actions/runs/%d) |") %
            candidate["runId"],
        ])
    else:
        lines.append("| Candidate only | **NOT TESTED** (missing or invalid pinned evidence) |")
    if comparison:
        age = (today - comparison["date"]).days
        label = "old snapshot" if age > 90 else "recorded snapshot"
        if age < 0:
            label = "future-dated snapshot, verify provenance"
        lines.extend([
            "| Comparison date | %s (%s) |" % (comparison["date"].isoformat(), label),
            "| Comparison | %s, upgrade %s |" % (comparison["verdict"], comparison["upgrade"]),
            "| Comparison tested commit | `%s` |" % comparison["commit"],
            "| Comparison JSON SHA-256 | `%s` |" % comparison["digest"],
            "| Tester image ID | `%s` |" % comparison["testerImageId"],
            "| Baseline CHR archive SHA-256 | `%s` |" % comparison["archives"]["baseline"],
            "| Candidate CHR archive SHA-256 | `%s` |" % comparison["archives"]["candidate"],
        ])
        for role in ("baseline", "candidate"):
            v, tally = comparison[role]
            lines.append("| %s %s | %s |" % (
                role.title(), v, ", ".join("%d %s" % (tally[k], k) for k in OUTCOMES)))
    else:
        lines.extend(["| Baseline | **NOT TESTED** (no valid reviewed comparison) |",
                      ("| Baseline to candidate upgrade | **NOT TESTED** "
                       "(no valid reviewed comparison) |"),
                      "| Comparison | **NOT TESTED** |"])
    return "\n".join(lines)


def on_page_markdown(markdown, page, config, files):
    root = Path(config["config_file_path"]).resolve().parent
    if page.file.src_path == "scripts/index.md":
        markdown = markdown.replace("<!-- script-catalog -->", catalog_table(load_catalog(root)))
    elif page.file.src_path == "scripts/details.md":
        markdown = markdown.replace("<!-- script-details -->", catalog_details(load_catalog(root)))
    elif page.file.src_path == "platforms/routeros-compatibility.md":
        markdown = markdown.replace("<!-- routeros-evidence -->", evidence_report(root))
    return markdown
