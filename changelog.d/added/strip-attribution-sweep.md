- `strip-attribution-sweep.yml` removes a tool attribution footer that
  `strip-attribution.yml` never saw: a pull request closed before that
  workflow existed, a pull request whose head branch lacks it (pull request
  events run the pull request's own copy), and anything edited while a run was
  skipped or failed. It runs every day over the last 7 days and by hand with
  `gh workflow run strip-attribution-sweep.yml -f since_days=all`. It reads
  issues and pull requests, issue comments, review comments and the reviews of
  every pull request it saw, page by page, and cleans each body with the same
  filter and the same write-back as the event-driven job, so a clean body costs
  no write and a comment that is only a footer is never blanked. One object
  that fails does not stop the rest; the run prints a scanned, cleaned,
  skipped and failed line per kind and fails if any object failed. The edit
  history keeps the earlier revision, as before.
