- The RouterOS version check compares the pinned and candidate CHR test by
  test with `mikrotik/tests/compare.sh`, so a newly failing test is visible
  even when another one recovers, and a download or boot failure reads as
  inconclusive rather than as a regression. Each run leaves JSON evidence
  naming the image digest, tested commit and environment, kept for 90 days.
- The same check upgrades a disposable pinned CHR to the candidate package and
  blocks the bump when configuration is lost or changed, or the router does not
  come back on the new version.
- The CHR tester image installs a hash-locked dependency graph from
  `mikrotik/tests/requirements.txt`, so two runs test with the same packages.
