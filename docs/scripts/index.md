# Scripts overview

Choose a task and platform, then inspect the script's details before running it.
The filter searches the table by task, platform, purpose or preview flag.
A `task:` or `platform:` term, such as `task:maintain`, matches that column exactly.
Without JavaScript the full table remains available.

**Report** and **Diagnose** inspect state. **Observe** can send notifications
or update script state. **Configure**, **Maintain**, **Recover** and **Deploy**
can change the target. **Inspect** covers inspection and forecasts, which can still write Git objects.
**Reference** covers configuration files. These labels describe the primary task. Some scripts
have additional modes, documented in their details and platform guides.

Quick filters for [reports](?filter=task:Report),
[diagnostics](?filter=task:Diagnose),
[recovery](?filter=task:Recover) and
[Linux maintenance](?filter=platform:Linux+task:Maintain) use the same table
filter. See [Philosophy](../getting-started/philosophy.md) for the stages.

!!! preview "Preview scope"
    A preview covers only the options listed for that script. RouterOS scripts
    have no CLI preview. Read the source and platform guide before execution.

<!-- script-catalog -->

Helper programs under `macos-initial-setup/lib/` are used by `stay_fresh.sh`
and are not run directly. `windows/git-bash/default-git-bash/` is superseded
and not an install path. Kubernetes manifests in `k8s-toolbox/debug/` and
`k8s-toolbox/examples/` are applied by hand with `kubectl apply`.

See the platform pages for examples and caveats.
