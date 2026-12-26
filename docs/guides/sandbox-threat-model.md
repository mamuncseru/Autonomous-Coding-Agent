# Sandbox threat model

`pytest` executes code the agent just wrote against tests the agent may have
touched. That is untrusted by construction, so test execution never happens in
the agent's own process or environment.

## Comparing the two backends

| Property | `DockerSandbox` | `LocalSandbox` |
| --- | --- | --- |
| Isolation | Container: `--network none`, `--memory` / `--memory-swap`, `--cpus`, `--user`, `--init` | Subprocess with empty network namespace via unprivileged `unshare -rn` |
| Filesystem | Workspace bind-mounted at `/workspace` | The workspace directory itself on the host |
| Resource limits | Docker cgroups + in-container `timeout` | `RLIMIT_AS`, `RLIMIT_CPU`, `RLIMIT_CORE`, wall-clock kill of the full process group |
| Environment | Scrubbed env, throwaway `HOME` | Scrubbed env, throwaway `HOME` |
| Lifetime | One long-lived container per run (so `pip install -e .` persists across commands) | One process per command |

## Choosing a backend

- `--sandbox auto` (default): probes for a working Docker daemon and falls back
  to `LocalSandbox` if none answers.
- `--sandbox docker`: fails loudly if Docker is unavailable rather than
  silently running tests on the host.
- `--sandbox local`: always uses `LocalSandbox`.

## What `LocalSandbox` does not give you

`LocalSandbox` does **not** provide a filesystem boundary: the test process can
read anything the invoking user can read and write anywhere that user can
write. It also depends on the Linux kernel permitting unprivileged user/network
namespaces (`unshare -rn`); if the kernel refuses, `LocalSandbox.network_isolated`
reports `False` honestly rather than pretending network isolation is active.

Use `--sandbox docker` whenever you are running the agent on a repository you
do not trust.
