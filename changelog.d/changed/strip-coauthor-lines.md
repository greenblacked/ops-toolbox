- `.github/scripts/strip-attribution.sh` now also removes every
  `Co-authored-by` line from pull request and issue descriptions, review
  summaries and comments, as the commit check already refuses them in commit
  messages. The line is matched in any letter case after list, quote and
  emphasis markers, wherever it stands in the text and whoever it names. The
  same words in a sentence, and a trailer in a code fence or indented as code,
  are kept; the blank lines and a `---` rule next to a removed line are
  tidied, and a comment that is only a trailer (or a trailer and blank or
  non-breaking-space lines) is left alone because GitHub rejects a blank one.
  `strip-attribution.yml` and the daily sweep now also look at a text that has
  "co-authored-by" and no "Generated".
