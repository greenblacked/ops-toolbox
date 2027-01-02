# Development

<!-- markdownlint-disable MD046 -->

A summary of the conventions in
[CONTRIBUTING.md](https://github.com/greenblacked/ops-toolbox/blob/master/CONTRIBUTING.md).
If this page and that file disagree, the file wins.

## Branch names

A branch is `<type>/<slug>`. The slug uses lowercase letters, digits, `.`, `_`
and `-`.

| Type | For |
| --- | --- |
| `feat/` | A new script, flag or behavior. |
| `fix/` | A bug fix. |
| `docs/` | Documentation only. |
| `ci/` | Workflows, linters, the static suite. |
| `test/` | Tests only. |
| `perf/` | Faster, same behavior. |
| `refactor/` | Same behavior, different shape. |
| `deps/` | A version bump: a pinned tool, image or RouterOS release. The RouterOS version workflow pushes `deps/routeros-<version>` and a person opens the pull request. |
| `release/` | A release pull request, `release/<MAJOR.MINOR.PATCH>`. |

There is no `chore/` type, and tool-named prefixes are refused. A tool name as
a whole word anywhere in the name is refused too (`feat/<tool>-cleanup`), while
`ai` and `bot` are refused only as the first segment. A pull request title is
refused when it has a `chore` type, a robot emoji, attribution wording that
names a tool or AI, or a tool tag at the start; a product name elsewhere in a
title is fine. Check a name with
`test-env/static/check_branch_name.sh BRANCH`, and a title with
`test-env/static/check_branch_name.sh --title TITLE BRANCH`.

## Changelog fragments

Each change ships one file under `changelog.d/<type>/` (for example
`changelog.d/added/clone-repos.md`), written as it will appear in the
changelog: a list item, continuation lines indented two spaces. Check with
`changelog.d/changelog.sh check`. See the
[fragment guide](https://github.com/greenblacked/ops-toolbox/blob/master/changelog.d/README.md).

## Scripts

Bash
:   Line 1 is `#!/usr/bin/env bash`, line 2 a comment saying what the script is
    for. Scripts in `git/`, `macos-initial-setup/`, `linux/` and `dotfiles/`
    must parse under Bash 3.2: no `mapfile`, no `declare -A`, no `${x,,}`.

Dry runs
:   `--dry-run` is an integer flag (`DRY_RUN=0`, set to `1`), tested in
    arithmetic context. A dry run must write nothing.

Help
:   Every script answers `--help` with exit 0, and an unknown flag exits 3.

PowerShell
:   Scripts use `-DryRun` and `-Yes`; start from `templates/new_script.ps1`.

RouterOS
:   Scripts are pasted into `/system script`. Avoid underscores in `:global`
    and `:local` names, which RouterOS 7.24 refuses.

Python
:   Standard library only, Python 3.9+, checked with `ruff`.

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Success, including every `--help`. |
| `1` | Generic failure. |
| `2` | Wrong environment or failed preflight. |
| `3` | Invalid usage. |
| `4` | Domain no-op. |
| `5` | Reserved to `gacp.sh`. |

## Documentation site

The site you are reading is built with MkDocs and the Material theme. Its
source is `docs/` and `mkdocs.yml` at the repository root, with theme overrides in `overrides/`.

!!! warning "Links"
    Inside `docs/`, link to other pages with relative links. Anything outside
    `docs/` must be an absolute GitHub URL, because the repository's link
    checker resolves relative links and MkDocs strict mode rejects links that
    leave `docs/`. Do not write line-number citations such as a file name
    followed by a colon and a number.

The Roadmap and Changelog pages are filled from `ROADMAP.md` and `CHANGELOG.md`
at build time by a hook in `docs/hooks/`, so edit those root files, not the
pages.

Search uses a custom `separator` on the `search` plugin in `mkdocs.yml`.
Material's default splits terms only at spaces and hyphens, so a script name
such as `disk_cleanup.sh` was a single term that `cleanup` never found. The
separator also splits at underscores, slashes, dots (but not the dots inside a
version number such as `7.24.6`), brackets and camelCase, and the search box
splits the query the same way. `test-env/python/tests/test_docs_site.py` pins
the splits, and checks under node that the pattern is a valid JavaScript
regular expression, because the search worker compiles it in the browser.

Symlinks under `docs/` are refused: MkDocs follows them and copies what they
point at into the site, so a link to a file outside `docs/` would publish it.
The docs workflow fails the build job before installing anything if it finds
one, in a file or a directory.

### Theme

The look is "report, preview, apply": the site gives each stage of the
toolkit's safety model a colour, so a reader sees what a command does before
reading it. The colours, fonts and component styles live in the portable theme
`docs/stylesheets/theme/rpt-theme.css`, which defines every colour once as a
`--rpt-*` custom property per scheme and maps them onto Material's `--md-*`
variables. `docs/stylesheets/extra.css` loads after it and holds only this
site's own tweaks. The README beside the theme lists the files to copy, the
`mkdocs.yml` settings, the brand tokens and every class, so another
documentation repository can reuse the look.
The palette entries in `mkdocs.yml` use `custom` for primary and accent, and the
default is the dark scheme with a toggle for the light one. Text is IBM Plex Sans
and IBM Plex Mono, self-hosted from `docs/assets/fonts/` (versions, checksums
and update steps are in the README there), so `theme.font` is `false`.

The site mark is a terminal prompt on a graphite tile (`#121417`): a report-blue
`>` chevron (`#5B8DEF`), a preview-amber cursor bar (`#F2B33D`) and an apply-red
dot (`#E5484D`), so the three stage colours are in the icon. It is drawn on a
64-unit grid in multiples of 4, so it stays crisp at 16 and 32 px. The files
are in `docs/assets/images/`: `logo.svg` (header logo, the tile with a hairline
border so it shows on the dark header), `favicon.svg`, `favicon-32.png`,
`favicon-16.png` and `apple-touch-icon.png` (180 px, opaque). Material emits a
single untyped `<link rel="icon">`, so `overrides/main.html` (`theme.custom_dir`)
adds the 32 px PNG fallback, a typed SVG link declared last (for browsers that
pick the last icon) and the apple-touch-icon. `favicon-16.png` is kept for
manual use and is not linked. To change the mark, edit
`favicon.svg`, keep `logo.svg` in step, and re-render the PNGs from the SVG with
a headless browser screenshot at 16, 32 and 180 px.

| Stage | Colour | Meaning |
| --- | --- | --- |
| Report | blue | Read-only: reads state and changes nothing. |
| Preview | amber | Prints what would change (`--dry-run` or the platform's equivalent). |
| Apply | red | Changes things. |

Mark a command or a table cell with a stage pill, an inline HTML span:

```html
<span class="stage stage-report">read-only</span>
<span class="stage stage-preview">dry run</span>
<span class="stage stage-apply">changes things</span>
```

Use a pill only where the page already states the behaviour unambiguously;
never guess.

Give a code block a stage-coloured title with the attribute-list fence: the
first class is the language, the stage class (`.rpt-report`, `.rpt-preview`
or `.rpt-apply`) colours the title bar and the left edge, and `title` is the
bar's text:

````markdown
```{ .bash .rpt-preview title="Preview" }
./macos_defaults.sh --apply --dry-run
```
````

Admonitions follow the same idea. There are three stage kinds, each with its
own icon: `!!! report` (blue, read-only), `!!! preview` (amber, prints what
would change) and `!!! apply` (red, changes things). Use them where a note is
really about one stage, for example a note about a command that writes to a
live system:

```markdown
!!! apply "sysctl changes are live"
    `sysctl_defaults.sh --apply` applies the values live.
```

The other kinds keep their meaning: `note` and `info` are blue, `warning` and
`danger` are red, and `tip` and `example` are neutral.

#### Page scripts

The site's own JavaScript lives in `overrides/assets/javascripts/`. MkDocs
copies every non-template file of `theme.custom_dir` into the site, so the
files are published at `assets/javascripts/`, and `overrides/main.html`
loads them after Material's bundle with `defer`. They are small ES5 files
with no framework and no build step, they make no request to another
origin, and a page without JavaScript looks as it did before them. Each
exports its pure functions for `test-env/python/tests/test_docs_site.py`,
which also refuses HTML parsing APIs, `eval` and requests to another origin
in every file of the folder.

- `rpt-table-filter.js` puts a **Filter rows** box above every Markdown
  table with 15 or more body rows, and reads a `?filter=` link.
- `rpt-checklist.js` turns Markdown task lists into checklists that keep
  their ticks across a reload. See below.
- `rpt-os-tab.js` opens the visitor's OS tab, once per browser, on the
  first page whose content tabs are labelled `macOS`, `Linux` or `Windows`
  (the Quick start). It never overrides a tab the reader already chose, and
  it leaves phones and tablets on the first tab. The labels are matched by
  their text, so renaming one of those tabs turns the feature off for it;
  `test_docs_site.py` fails if the Quick start's labels change.
- `rpt-404.js` runs on the 404 page only (`overrides/404.html` loads it).
  It splits the missing address into words (`/runbooks/linux-low-disk-old/`
  gives `runbooks linux low disk old`), reads the site's own
  `search/search_index.json` (same origin, no credentials), and lists the
  three pages whose titles and addresses match the most words, a title
  match counting three times an address match. Below them is a link that
  opens the search with those words, through Material's `?q=` parameter.
  Renamed pages need no redirect list for this to work. Without
  JavaScript, or when the index cannot be read, the page keeps its three
  steps, plus the search link in the second case.

#### Checklists

A runbook, or any page with steps to work through, can make them a
checklist with Markdown task-list syntax (`pymdownx.tasklist` is enabled
with `clickable_checkbox`):

```markdown
- [ ] Run the report and read the output
- [ ] Run the preview and read every line
- [ ] Apply
```

The boxes toggle without JavaScript. With it, each box is named after its
step for screen readers, a click on the step text ticks it, and a
"Checklist: 1 of 3 steps done" line with a **Reset checklist** button
appears above the first list. What is stored, in the reader's browser only:
one `localStorage` entry per page, `rpt.checklist.v1:` plus the page path,
holding the position and the first 60 characters of each ticked step.
Nothing is sent anywhere, and blocked storage only means the ticks are not
kept. A step written `- [x]` starts ticked. Reword or insert steps freely:
a changed step loses its tick, it never moves to another step.

### Preview locally

```bash
python3 -m venv .venv
.venv/bin/pip install --require-hashes -r docs/requirements.txt
.venv/bin/mkdocs serve
```

`docs/requirements.txt` is a lock file: every package in the dependency graph is
pinned with hashes, so the install is the same locally and in CI. It is
generated from the top-level pins in `docs/requirements.in`; do not edit it by
hand.

To bump a build tool, edit its pin in `docs/requirements.in`, then regenerate
the lock with the command below (pip-tools 7.6.1 on Python 3.13, the version CI
uses). `CUSTOM_COMPILE_COMMAND` makes pip-tools write that same command into the
header of `docs/requirements.txt`, so a regeneration changes only the pins and
hashes:

```bash
python3.13 -m venv /tmp/pip-tools
/tmp/pip-tools/bin/pip install pip-tools==7.6.1
CUSTOM_COMPILE_COMMAND='python3.13 -m piptools compile --generate-hashes --allow-unsafe --strip-extras --output-file docs/requirements.txt docs/requirements.in' \
  /tmp/pip-tools/bin/python -m piptools compile --generate-hashes --allow-unsafe \
  --strip-extras --output-file docs/requirements.txt docs/requirements.in
```

Commit both files. Dependabot does the same for its version bumps.

Open <http://127.0.0.1:8000>. Check for warnings before opening a pull request;
CI runs the same strict build on every pull request that touches the site:

```bash
.venv/bin/mkdocs build --strict
```

The build writes `site/`, which is ignored by Git. The Worker under `worker/`
and the page scripts under `overrides/` are tested by the python suite
(`test_docs_worker.py`, `test_docs_site.py`), and CI runs that suite whenever
`worker/`, `overrides/`, `mkdocs.yml` or a docs file those tests read changes,
not only when Python does.

### Deploy

The site is hosted at <https://ops.szolotov.com>. A push to `dev` that touches the site uploads the
built site as the `site-preview` artifact (no deploy), a push to `master` (the
merged `dev` pull request) updates the stage preview and a release deploys
production; both are done by CI, not
by hand. [Deployment](deployment.md) has the flow, the setup, the commands and
the rollback steps. (`mkdocs gh-deploy` still works for a fork that wants
GitHub Pages.)

!!! tip "Last updated dates"
    The "last updated" date on each page comes from Git history. A shallow
    clone and a page that is not committed yet have no reliable date, so
    `mkdocs build --strict` fails on both. Run `git fetch --unshallow`, or
    commit the page first. Without `--strict` the build only warns: pages in
    a shallow clone can show a date that is too recent, and an uncommitted
    page shows the build date. The CI workflow fetches full history for
    accurate dates.
