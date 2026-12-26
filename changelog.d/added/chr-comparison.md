- The RouterOS version check compares pinned and candidate CHR tests by
  name, so a newly failing test is visible even when another test recovers.
  Incomplete reports block the bump without filing a compatibility issue.
