- `k8s-toolbox/versions.env` moves yq from v4.53.3 to v4.55.1, which includes
  the fix for the command-injection advisory GHSA-h2cv-65fq-jgrp (v4.54.2 and
  later quote values under shell output with `-r`), and kustomize from v5.8.1
  to v5.8.3, which includes the v5.8.2 fix that rejects a flag-like
  `helmCharts` release name that could run a post-renderer under
  `kustomize build --enable-helm`. The image only uses `kustomize edit`, so
  it was not exposed to the second one.
