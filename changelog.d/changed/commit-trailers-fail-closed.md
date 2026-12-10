- The `Commit trailers` workflow no longer skips with a warning when the base
  branch's `strip-attribution.sh` has no `commits` mode. That fallback only
  covered the window before `master` carried the mode, which ended with
  v0.5.0, and a skip there showed as a pass. The step now fails when the
  helper cannot run the check.
