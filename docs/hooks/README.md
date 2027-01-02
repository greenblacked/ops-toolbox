# Docs hooks

[Ops Toolbox](../../README.md) / **Docs hooks**

MkDocs hooks for the documentation site configured in `mkdocs.yml`. They run
only while the site is built; nothing here is a command-line tool.

| File | Purpose |
| --- | --- |
| `repo_files.py` | Fills the Roadmap and Changelog pages from `ROADMAP.md` and `CHANGELOG.md` at build time, so the site never holds a second copy. |

The hook replaces a marker comment in the page with the root file, drops that
file's title and breadcrumb line, and rewrites relative links to absolute
GitHub URLs on `master`. The `exclude_docs` setting in `mkdocs.yml` keeps this
folder out of the published site.

Only root files listed in the `ALLOWED` set in `repo_files.py` can be
included; any other name in a marker fails the build with an error naming the
marker and the page. To include another root file, add its name to `ALLOWED`
and put the marker in the page.

The `pymdownx.snippets` extension is deliberately not enabled: it can embed
any file the build runner can read, which would bypass this allowlist.

## Script catalog and RouterOS evidence

`script_catalog.py` replaces the catalog and evidence markers during the
MkDocs build. `script-catalog.json` contains the platform, task, purpose,
prerequisites, reads, mutations, preview limits and rollback for each listed
script. Update it when adding, moving or removing a script. Paths are checked
against the repository at build time and by the static test suite. The catalog
is never needed to run a standalone script.

The pinned candidate snapshot is read from
`mikrotik/tests/evidence/<version>.json`. A comparison requires a reviewed
directory at `mikrotik/tests/evidence/comparisons/<version>/` containing
`comparison.json`, `baseline.json`, `candidate.json`, `upgrade.json` and
`review.json`. The review file has schema 1, the candidate `version`, and a
`sha256` object mapping the four JSON filenames to their SHA-256 digests.
Only commit reviewed, sanitized comparison artifacts. Do not commit logs,
environment descriptions, router exports or credentials. The renderer publishes
only bounded counts, versions, hashes and fixed status values. It checks the
candidate against the pin and binds both runs to the same clean tested commit.
Missing, malformed or mismatched artifacts render NOT TESTED. A reviewed
artifact is a historical CHR observation, and cannot verify physical hardware.
