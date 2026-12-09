- The RouterOS release watcher no longer fails every run that passed its CHR
  test. It tried to open the bump pull request with the workflow token, which
  the repository setting for Actions-created pull requests refuses (and a pull
  request opened that way would have started no checks), so a candidate that
  passed all tests, 7.25.2 among them, still ended red. It now pushes
  `deps/routeros-<version>`, ends green, and reports the branch with a compare
  link in the step summary and a notice, for a person to open the pull request
  as `release-prepare.yml` already expects. The job's `pull-requests` scope
  drops from write to read. A pushed bump branch with no pull request yet is now
  treated like an existing pull request, so the version is no longer re-tested
  and force-pushed on every poll; delete the branch to retest it.
