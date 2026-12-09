- `strip-attribution.yml` can be started by hand to clean one description:
  `gh workflow run strip-attribution.yml -f kind=pull -f number=123` (`kind` is
  `pull` or `issue`). It runs the same filter and write-back as the events,
  and checks both inputs before any API call. Its runs are serialised per
  object, so a manual run and an edit event for the same description never
  write at once.
- `commit-trailers.yml` fails a pull request from a branch in this repository
  when any of its commits has a `Co-authored-by` trailer, in any letter case:
  a commit message is never rewritten, so a trailer can only be refused, and
  the check names every offending commit by its short sha. A pull request with
  more than 250 commits fails too, because the API lists no more than that.
  It is a workflow of its own, with no job-level condition and a concurrency
  group per pull request that cancels the run for an older head, so the check
  reports on every head commit and a review or a description edit can never
  replace a failure with a skipped run. The job has a read-only token, takes
  the helper from the base branch and never checks out the pull request, and
  Dependabot and fork pull requests report success without a check.
  `STRIP_MODE=commits` in `strip-attribution.sh` does the work, and the static
  suite covers it and the manual run.
