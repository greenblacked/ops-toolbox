- The quarterly pin review moved the pins whose new release asset could be
  checked against a checksum published by the project itself. In
  `k8s-toolbox/versions.env`, yq goes from v4.53.3 to v4.55.1 (with updated
  x/net and x/text), kubectl from v1.36.3 to v1.36.8 (patch release carrying
  updated x/net, x/text and x/crypto) and kustomize from v5.8.1 to v5.8.3. The
  security fixes in the yq and kustomize bumps are listed under Security.
  kubectl digests were compared with the `.sha256` files on dl.k8s.io, yq with
  the SHA-256 column of the release `checksums` file and kustomize with the
  release `checksums.txt`, each after hashing the downloaded binary for amd64
  and arm64. Hadolint in `.github/ci-tool-checksums.env` goes from 2.15.1 to
  2.16.1 with the Linux and both macOS digests copied from the release
  `checksums.sha256`, which also corrects a comment in `ci.yml` that said
  Hadolint publishes no checksums. The README copy of the pinned versions
  follows. All three pin files are stamped `last-reviewed: 2026-12-15`.

- Pins that were reviewed and deliberately kept. Helm stays at v4.2.3 and
  gcloud at 579.0.0, because get.helm.sh and the Cloud SDK downloads could not
  be reached to check a new digest, so v4.3.3 (which carries a Go
  vulnerability fix in OpenTelemetry) remains a follow-up. ShellCheck stays at
  0.10.0: 0.12.0 adds SC2337, which makes actionlint fail on six findings in
  four existing workflow scripts, so it needs those scripts fixed first. Ruff
  stays at 0.15.8: 0.17.7 flags a nested `if` in `git/git_signing_doctor.py`,
  and has no security fix to justify changing that file now. actionlint 1.7.12
  and kubeconform 0.8.0 are the latest releases and their recorded digests
  match the upstream checksum files. RouterOS stays at 7.25.2; 7.25.3 lands
  through its own `deps/routeros-7.25.3` branch, which has to be rebased onto
  `dev` first, and the newest stable release and its notes could not be read
  from here, so that file's review date records a check of the pin, its
  evidence and that branch, not of vendor release notes.
