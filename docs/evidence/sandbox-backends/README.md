# Sandbox backends — acceptance records (#430)

`xenon/sandbox/backends.py` exposes three backends. Only one of them is a real
isolation boundary when configured correctly, and the docs must not blur that:

| backend | isolation | what it is |
| --- | --- | --- |
| `process` (default) | **none** | Runs on the host with in-process fences (path validation, command policy). **Not a security boundary**, and described as such. |
| `docker` | external | `docker run --rm -i --cap-drop ALL --security-opt no-new-privileges -v <ws>:/workspace -w /workspace [--network none] <image>` |
| `wsl` | external | `wsl.exe --cd <workspace> -e <command>` (a real Linux userland; not a network or filesystem jail by itself) |

## How a record is produced

```bash
python scripts/sandbox_acceptance.py --backend docker --out docs/evidence/sandbox-backends/docker-<date>.md
python scripts/sandbox_acceptance.py --backend wsl    --out docs/evidence/sandbox-backends/wsl-<date>.md
```

The script runs a read → write → test round trip **through the same command
prefix the tool layer uses**, then checks:

1. a host file is readable inside the backend;
2. a write inside the backend lands on the host (workspace bind-mount);
3. `pytest` runs inside the backend;
4. a marker file **outside** the workspace is not visible;
5. `id -u` is not `0` (docker);
6. the network is unreachable when `network=False` (docker);
7. only the workspace is bind-mounted (docker).

Exit codes: `0` all checks passed, `1` a check failed, `2` the backend cannot
run here (reported, not raised — that is the fail-closed behaviour itself).

## Records

| date | backend | result | record |
| --- | --- | --- | --- |
| 2026-11-30 | `process` | PASS (read + write; isolation checks do not apply) | [process-2026-11-30.md](process-2026-11-30.md) |
| 2026-11-30 | `docker` | **unavailable** — `docker is not on PATH` | [docker-2026-11-30-unavailable.md](docker-2026-11-30-unavailable.md) |
| 2026-11-30 | `wsl` | **unavailable** — `no WSL distribution is installed` | [wsl-2026-11-30-unavailable.md](wsl-2026-11-30-unavailable.md) |

### What the 2026-11-30 run actually proved

The machine used for that run has **no Docker** and **WSL with no distro
installed**. Both were reported unavailable and `build_runtime` refused with the
`sandbox` error envelope, which is the acceptance criterion for "a backend that
cannot run must fail closed".

It also found a real hole, now fixed: `wsl.exe` ships with Windows, so the old
check ("is the executable on PATH?") said **available** and the failure only
surfaced later as an opaque error inside a task. The probe now asks whether a
distribution exists (`wsl --list --quiet`) and whether the Docker **daemon**
answers (`docker info`), and `describe()` reports the reason.

The docker/wsl **isolation** rows in the table above are therefore still
pending; they need a machine with Docker or a WSL distro. `scripts/sandbox_acceptance.py`
is the one command that closes them.
