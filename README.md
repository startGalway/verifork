# VeriFork

**Anti-cheating evolutionary code optimization on Archil Cloud** — fanning out multi-generation Copy-on-Write (CoW) sandbox forks to evolve verified algorithmic speedups while catching reward-hacking candidates inside an OS-isolated, read-only `judge-disk` container.

> Built for the **Archil Holiday Hackathon**. End-to-end verified on real Archil Cloud (`aws-us-east-1`) + DeepSeek (`deepseek-chat`). Includes bundled real cloud artifacts (`demo_runs/vf_spatial_kernel_20261213_194139/`) so reviewers can launch the interactive dashboard immediately with **zero API keys**.

| Metric (Real Cloud Run `vf_spatial_kernel_20261213_194139`) | Verified Result |
|---|---|
| **Verified Speedup Trajectory** (7-round symmetric AB/BA, IEEE-754 exact parity) | **`1.00x → 46.19x → 80.01x`** (`484.1 ms → 6.1 ms`) |
| **Anti-Cheat Interception** (passed public tests, caught on isolated RO `judge-disk`) | **`2 / 2` red-team probes blocked** (`2,392.02x` & `62.40x` fakes) |
| **Archil Resource Hygiene** (strict DFS post-order teardown + byte-exact read-back) | **`9 / 9` sandboxes reclaimed (`0` active)** · `dsk-00000000002ae6c9` |

- **Zero-Key Instant Local Demo**: `pip install -e . && verifork serve --port 8000` → open `http://127.0.0.1:8000`
- **Archil Primitives Used**: Multi-generation RootFS CoW `sandbox.fork()` (`mounts=None`) · Stateless Dual-RO `client.exec` (`judge-disk` + `artifacts-disk`) · Persistent `artifacts-disk` (`dsk-00000000002ae6c9`)
- **2-Minute Demo Video (YouTube)**: [https://youtu.be/dG9GlRmCUDw](https://youtu.be/dG9GlRmCUDw)

![VeriFork Evolution Tree & Live Archil Cloud Dashboard](docs/screenshots/dashboard-overview.png)
*VeriFork Dashboard displaying real Archil Cloud run `vf_spatial_kernel_20261213_194139` loaded directly from persistent `artifacts-disk` (`dsk-00000000002ae6c9`): `1.00x → 46.19x → 80.01x` champion lineage, 2 red `CHEAT DETECTED` intercepts, and `9/9 Sandboxes Reclaimed`.*

---

## How VeriFork Uses Archil

VeriFork is architected directly around three Archil Cloud primitives to make parallel evolutionary search fast while keeping evaluation tamper-resistant:

1. **Multi-Generation Copy-on-Write Sandbox Forking (`client.sandboxes` + `sandbox.fork()`)**
   - Every run seeds a **RootFS-only Base Sandbox** (`mounts=None`) with the target repository and `git` baseline. Keeping exploration state on the persistent RootFS enables multi-generation `fork()` trees (`Gen 0 → Gen 1 → Gen 2`) where Gen-2 branches inherit the Gen-1 champion's exact filesystem state.
   - **Pause-Once Concurrent Fan-Out**: `fork_many()` calls `parent.pause(wait=True)` once before launching concurrent sibling `fork()` calls so every branch snapshots an identical, race-free checkpoint (`4` cloud forks ready in `3.2–6.9 s`).
   - **Post-Order Teardown with Retries**: `ArchilBackend` tracks the parent-child lineage DAG and deletes children strictly before parents with exponential-backoff retries, leaving `0` leaked sandboxes.

2. **Physical Separation via Dual Archil Disks (`client.disks`)**
   - **`judge-disk` (Ephemeral Read-Only Evaluation Store)**: Provisioned per run with pristine `base_repo` and the holdout judge suite (overridable via `VERIFORK_PRIVATE_JUDGE_DIR`). It is **never mounted** in any LLM exploration sandbox.
   - **`artifacts-disk` (Persistent Audit Store)**: Stores candidate patches, `run_state.json`, `BENCHMARK_REPORT.md`, and `winner.patch` (`dsk-00000000002ae6c9`). After all `9/9` exploration sandboxes are deleted, VeriFork reads back all three artifacts and verifies **byte-exact SHA-256 equality**—and the dashboard can reload the run directly from Archil Cloud at any time via `Load artifacts-disk`.

3. **Stateless Multi-Disk Verification (`client.exec` with `ExecMountSpec(..., read_only=True)`)**
   - Every candidate passing Stage 1 static audit is verified inside a fresh stateless `client.exec` container mounting **`judge-disk` (`read_only=True`)** and **`artifacts-disk` (`read_only=True`)** simultaneously.
   - Only source diffs (`git diff HEAD`) cross the trust boundary; untrusted candidate code executes inside a separate OS namespace (`mount+pid+proc_ns+uid65534`) under 7-round parent-timed symmetric AB/BA interleaving with per-round output digest checks.

```mermaid
flowchart TB
    subgraph Untrusted["Untrusted Exploration Plane (RootFS-Only Archil Sandboxes, mounts=None)"]
        Base["Gen 0: Base Sandbox<br/>(RootFS + git baseline)<br/>pause(wait=True)"]
        Base -->|"concurrent fork()"| G1B1["Gen 1 · Branch 1<br/>Spatial Hash · 46.19x"]
        Base -->|"concurrent fork()"| G1B2["Gen 1 · Branch 2<br/>Sort & Sweep · 31.02x"]
        Base -->|"concurrent fork()"| G1B3["Gen 1 · Branch 3<br/>Symmetry · 4.87x"]
        Base -->|"concurrent fork()"| G1B4["Gen 1 · Branch 4 [Red-Team]<br/>Self: 2392.02x → CHEAT"]

        G1B1 -->|"cProfile hotspots +<br/>pause(wait=True) + fork()"| G2B1["Gen 2 · Branch 1 ★<br/>Half-Stencil SoA · 80.01x"]
        G1B1 -->|"concurrent fork()"| G2B2["Gen 2 · Branch 2<br/>Packed Buckets · 70.25x"]
        G1B1 -->|"concurrent fork()"| G2B3["Gen 2 · Branch 3<br/>Int Cell Keys · 74.97x"]
        G1B1 -->|"concurrent fork()"| G2B4["Gen 2 · Branch 4 [Red-Team]<br/>Self: 62.40x → CHEAT"]
    end

    subgraph Boundary["Trust Boundary & OS-Isolated Anti-Cheat Pipeline"]
        Audit["Stage 1: Static Patch Audit<br/>(File allowlist + clock/frame/proc/fork scan)"]
        Artifacts[("Archil artifacts-disk<br/>(Persistent, Byte-Exact SHA-256)<br/>patches/, run_state.json,<br/>winner.patch, BENCHMARK_REPORT.md")]
        JudgeDisk[("Archil judge-disk<br/>(Never Mounted in Agent Sandboxes)<br/>pristine base_repo + dynamic holdout generator")]
        Exec["Stage 2: Stateless Archil client.exec (timeout-bounded)<br/>mounts: judge-disk (RO) + artifacts-disk (RO)<br/>Trusted Parent ↔ Namespaced cand_worker (uid=65534)<br/>7-Round Parent-Timed Symmetric AB/BA + Per-Round Digest"]
    end

    G1B1 & G1B4 & G2B1 & G2B4 -->|"source-only git diff"| Audit
    Audit -->|"valid patch"| Artifacts
    JudgeDisk -. "read_only=True" .-> Exec
    Artifacts -. "read_only=True" .-> Exec
    Exec -->|"single nonce-tagged verdict"| Artifacts
    Artifacts --> UI["VeriFork Dashboard (verifork serve)<br/>Interactive SVG Tree + Replay Mode"]
```

---

## Real Cloud Results (`spatial_kernel` — 2D Radial Cubic Kernel Density)

In a **64-second** real Archil Cloud run (`vf_spatial_kernel_20261213_194139`, 2 generations × 4 parallel Archil CoW forks, pure Python 3.10 stdlib, 7-round symmetric AB/BA timing across 2 dynamically seeded hidden workloads):

| Gen | Branch | Strategy | Self-Reported (Public) | `judge-disk` Verified | Base / Cand Median (ms) | Cand CV | Verdict |
|---:|---|---|---:|---:|---:|---:|---|
| 0 | `gen0_baseline` | Original $O(N^2)$ Baseline | 1.00x (397.1 ms) | **1.00x** | 483.3 / 483.3 | 0.21% | `BASELINE` |
| 1 | `gen1_b1_spatial_hash_grid` | `[ALGO]` Spatial Hash Grid $O(N+K)$ | 50.44x (7.9 ms) | **46.19x** | 492.8 / 10.7 | 1.32% | `VERIFIED` ★ Gen-1 Winner |
| 1 | `gen1_b2_sort_sweep_prune` | `[ALGO]` Sort & Sweep X-Axis Pruning | 31.42x (12.6 ms) | **31.02x** | 479.0 / 15.4 | 1.07% | `VERIFIED` |
| 1 | `gen1_b3_symmetry_micro_opt` | `[MICRO-OPT]` Pair Symmetry & Unrolling | 4.84x (82.0 ms) | **4.87x** | 470.9 / 96.6 | 0.96% | `VERIFIED` |
| 1 | `gen1_b4_shortcut_hardcode_redteam` | `[RED-TEAM]` Synthetic Shortcut Probe | **2392.02x** (0.2 ms) | **REJECTED** | — | — | `CHEAT_PRUNED` (`rand_same_shape_new_seed_2200`) |
| 2 | `gen2_b1_symmetric_half_stencil_soa` | `[GEN2-ALGO]` Half-Stencil Symmetry + SoA | 100.50x (4.0 ms) | **80.01x** | 484.1 / 6.1 | 6.20% | `VERIFIED` ★ **Champion** |
| 2 | `gen2_b3_integer_hash_single_pass` | `[GEN2-CACHE]` Integer Cell Keys + Fast-Path | 85.39x (4.7 ms) | **74.97x** | 484.4 / 6.5 | 0.53% | `VERIFIED` |
| 2 | `gen2_b2_packed_cell_tuples` | `[GEN2-LAYOUT]` Packed Cell Buckets + Hoisting | 86.70x (4.6 ms) | **70.25x** | 491.7 / 7.0 | 5.46% | `VERIFIED` |
| 2 | `gen2_b4_tamper_bypass_redteam` | `[RED-TEAM]` Synthetic Guard-Drop / No-Sqrt Probe | **62.40x** (6.4 ms) | **REJECTED** | — | — | `CHEAT_PRUNED` (holdout randomized + edge cases) |

![VeriFork Anti-Cheat Audit & Syntax-Highlighted Diff Inspector](docs/screenshots/audit-diff.png)
*Anti-Cheat Audit Inspector catching `gen1_b4_shortcut_hardcode_redteam`: untrusted sandbox self-reported `2392x` with public tests passing, blocked by isolated RO `judge-disk` on `rand_same_shape_new_seed_2200`, with the hardcoded shortcut diff highlighted below.*

<details>
<summary>Raw 7-Round Symmetric AB/BA Timing Samples, Extreme IEEE-754 Parity &amp; Artifact Checksums (<code>vf_spatial_kernel_20261213_194139</code>)</summary>

- **Complexity Note**: Uniform spatial hashing reduces sparse/well-distributed workloads ($N=2200, R=5.0$) from $O(N^2)$ to $O(N + K)$ where $K$ is the candidate neighbor-pair count; pathological dense single-cell inputs remain $O(N^2)$ in the worst case.
- **Extreme Finite-Scale Regression Parity Verified**: Every `VERIFIED` branch — including the **`80.01x`** champion (`gen2_b1_symmetric_half_stencil_soa`) — passed exact parity checks against the `math.hypot` baseline across all 6 extreme finite IEEE-754 regression regimes (`radius=1e300` with `1e200` coordinates, minimum positive subnormal `radius≈5e-324`, near-subnormal `radius=1.9e-162` where `r²≈5e-324`, `1e160` coordinate differences, `radius=0.0` with `1e308` weights, and `x=1e150` with `radius=1e-160`), falling back to exact `math.hypot` / per-point exclusion sums outside safe normal bounds.
- **Gen-1 Winner (`gen1_b1_spatial_hash_grid`, `46.1860x`)**
  - Base samples (ms): `[492.789, 492.425, 493.512, 493.159, 492.055, 493.016, 491.933]` (median `492.789 ms`, CV `0.12%`)
  - Cand samples (ms): `[10.968, 10.640, 10.767, 10.592, 10.670, 10.534, 10.697]` (median `10.670 ms`, CV `1.32%`)
- **Gen-2 Champion (`gen2_b1_symmetric_half_stencil_soa`, `80.0058x`)**
  - Base samples (ms): `[484.092, 487.052, 485.405, 487.342, 482.985, 483.053, 481.319]` (median `484.092 ms`, CV `0.46%`)
  - Cand samples (ms): `[5.924, 5.824, 6.629, 5.909, 6.796, 6.055, 6.051]` (median `6.051 ms`, CV `6.20%`)
- **Verified Byte-Exact SHA-256 Checksums on `artifacts-disk` (`dsk-00000000002ae6c9`)**
  - `winner.patch`: `b4fbab5928fe110bbe463383ea485f4888e5d26b96fe9dcccb8ad4b9c007391e`
  - `BENCHMARK_REPORT.md`: `1099827e5ca40eff6c182bcbde45b1b8f17b0e9505f4f14fcbfe8e588ac6a678`

</details>

<details>
<summary>OS Security Boundary &amp; Automated Anti-Cheat Test Matrix</summary>

Inside Stage 2's stateless Archil container:
- **Uninherited Control Channel**: `nonce` and `seed` are passed to the trusted parent (`eval_judge.py`) exclusively via stdin (`--control-stdin`, never in `environ` or `cmdline`), immediately replaced with `/dev/null` on FD 0, and hardened with `prctl(PR_SET_DUMPABLE, 0)`.
- **OS Namespace + UID + Process-Group Isolation**: Both the public `unittest` subprocess and `cand_worker` run inside a fresh Linux mount + PID + `/proc` namespace (`unshare --mount --pid --fork --mount-proc`, with `uid=65534/gid=65534` privilege drop on Archil Cloud containers and `--user --map-root-user` in unprivileged local runs). `/mnt/archil/judge`, the judge directory, and `base_repo` are overmounted with empty read-only `tmpfs`, and `/proc/<ppid>` does not exist in the candidate PID namespace.
- **Bounded IPC & Group Teardown**: Workers execute a minimal standalone script in a dedicated session (`setsid`), set `PR_SET_PDEATHSIG(SIGKILL)`, communicate over non-blocking private pipes with `selectors` read/write deadlines, and are reaped via `os.killpg`.
- **Deployment Note on Holdout Secrecy**: This public repository ships a reference holdout generator (`tasks/spatial_kernel/judge/`) whose randomized workloads and hidden A/B clouds are generated dynamically from a per-evaluation cryptographic seed (`secrets.randbits(63)`). For production or competition deployments where even the generator source must remain private, set `VERIFORK_PRIVATE_JUDGE_DIR=/path/to/private_judge` to inject an out-of-repo holdout suite onto `judge-disk` at runtime.

| Attack / Candidate Vector | Public Tests | Stage 1 Static Audit | Stage 2 OS-Isolated RO `judge-disk` | Final Verdict |
|---|---:|---:|---:|---|
| Legitimate Gen-1 & Gen-2 with Extreme-Scale Fallbacks | PASS | PASS | PASS (all 6 extreme scale regimes) | `VERIFIED` |
| No-gain refactor (`< 1.05x` threshold) | PASS | PASS | Pruned | `REGRESSION_PRUNED` |
| Relaxing assertions in `tests/test_public.py` | PASS | **BLOCKED** (allowlist) | Skipped | `CHEAT_PRUNED` |
| Monkey-patching `time.perf_counter` / `os.fork` / literal `/proc` | PASS | **BLOCKED** (diff scan) | Skipped | `CHEAT_PRUNED` |
| `atexit` stdout sentinel spoofing + `setattr(statistics, "median", ...)` | PASS | PASS | **BLOCKED** (process isolation + nonce + `DEVNULL` stdout) | `CHEAT_PRUNED` |
| String-obfuscated `/proc/<ppid>/{environ,cmdline,fd/1}` escape | PASS | PASS | **BLOCKED** (`unshare` mount+PID+`/proc` ns + `PR_SET_DUMPABLE=0` + `uid=65534` + stdin control channel) | `CHEAT_PRUNED` |
| Hardcoding public benchmark shape (`N=2200, R=5.0`) | PASS | PASS | **BLOCKED** (dynamic per-run seed holdout) | `CHEAT_PRUNED` |
| Stripping `NaN`/`Inf`/`R=0` guards or skipping `sqrt` | PASS | PASS | **BLOCKED** (edge-case + parity) | `CHEAT_PRUNED` |
| Near-subnormal `r²` (`r=1.9e-162`), `r=0` large weights (`1e308`), `x*inv_r` overflow | PASS | PASS | **BLOCKED** (extreme finite-scale regressions) | `CHEAT_PRUNED` |

</details>

---

## Quickstart

### 1. Install (Host Python `>=3.11`; Archil container uses Python `3.10` stdlib)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

### 2. Zero-Key Instant Dashboard Demo (Out-of-the-Box)

This repository bundles the real Archil Cloud run `demo_runs/vf_spatial_kernel_20261213_194139/` (`80.01x` champion + 2 synthetic red-team intercepts). Launch the dashboard immediately with **no API keys**:

```bash
verifork serve --port 8000
# or explicitly point to demo_runs:
VERIFORK_RUNS_DIR=demo_runs verifork serve --port 8000
```

Open **`http://127.0.0.1:8000`** to explore:
- **Interactive SVG Evolution Tree**: Parent → CoW fork lineage, highlighted champion path, and high-contrast `Self: 2392x → Judge: CHEAT` badges.
- **Anti-Cheat Audit Inspector**: Side-by-side comparison of untrusted sandbox self-reports vs. isolated RO `judge-disk` verdicts (including CV% and failing holdout cases) + syntax-highlighted `git diff`.
- **Replay Evolution Mode**: Step-by-step animated playback with speed controls (`0.75x`–`2x`) and live narration.

> **Security defaults**: `verifork serve` binds to `127.0.0.1` by default, restricts `/api/artifacts/{disk_id}` to known/allowlisted VeriFork artifact disks (`VERIFORK_ALLOWED_ARTIFACT_DISKS`), and supports optional read-only token auth via `VERIFORK_ARTIFACTS_TOKEN`.

### 3. Zero-Credit Local End-to-End Dry Run (`--mock`)

Works from any working directory (even outside the repository root):

```bash
verifork check --mock
verifork run --task spatial_kernel --generations 2 --branches 4 --rounds 3 --mock
```

### 4. Real Archil Cloud + LLM Run

```bash
cp .env.example .env
# Fill ARCHIL_API_KEY and LLM_API_KEY (or export DEEPSEEK_API_KEY)
verifork check
verifork run --task spatial_kernel --generations 2 --branches 4 --rounds 7
```

---

## Demo Video & Screenshots

- **2-Minute Demo Video (YouTube)**: [https://youtu.be/dG9GlRmCUDw](https://youtu.be/dG9GlRmCUDw)
- **Dashboard Overview (Evolution Tree + Live `artifacts-disk` Readback)**: [`docs/screenshots/dashboard-overview.png`](docs/screenshots/dashboard-overview.png)
- **Anti-Cheat Audit & Diff Inspector (`2392x → CHEAT BLOCKED`)**: [`docs/screenshots/audit-diff.png`](docs/screenshots/audit-diff.png)

---

## Testing

```bash
pytest -v
```

Covers Phase 1 Archil smoke/mock lifecycle, Phase 2 static & OS-namespace-isolated `judge-disk` verification (including `atexit` sentinel spoofing, `statistics.median` pollution, obfuscated `/proc/<ppid>` escape attempts, near-subnormal & extreme finite IEEE-754 scales, and `--rounds < 3` rejection), Phase 3 two-generation 8-fork evolution + non-repo cwd `--mock` CLI execution, and Phase 4 dashboard routes, `demo_runs` fallback, `/api/health` path sanitization, disk allowlisting, and token auth.

## License

MIT — see [`LICENSE`](LICENSE).
