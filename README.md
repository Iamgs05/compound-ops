# CompoundOps

[![CI](https://github.com/kufeng76/compound-ops/actions/workflows/ci.yml/badge.svg)](https://github.com/kufeng76/compound-ops/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/cumulops)](https://pypi.org/project/CumulOps/)
[![Python](https://img.shields.io/pypi/pyversions/cumulops)](https://pypi.org/project/CumulOps/)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)

**Turn a deployment failure into a check that catches it next time.**

CompoundOps wraps your existing scripts. It records what failed, lets you
review a proposed fix, and runs the checks you approve before the next
deploy. You can use the CLI directly or through Claude Code, Codex, or Cursor.

## Try a repeat failure locally

In this simulation, two services start before a third fails because a
runtime is missing. The script restores the runtime and simulates a
reviewer adding a check. When the runtime disappears again, the check
blocks the deployment **before the first service starts**.

Use Git, [uv](https://docs.astral.sh/uv/), and a POSIX shell in a directory
with room for a **fresh clone**. No agent, API key, or global CLI install
is required. Each run resets `state/`, `logs/`, `.ops/runs/`, and
`.ops/knowledge/` inside `examples/image-search/`.

```sh
git clone --depth 1 https://github.com/kufeng76/compound-ops.git &&
uv run --directory compound-ops --isolated --locked sh examples/image-search/demos/run-demo-c.sh
```

Look for these three results in order. The first two failures are intentional.

| Step | What you should see |
| --- | --- |
| First deploy | `deploy command failed (exit=1)` after a partial start |
| Same fault after review | `EXP-0001` and `blocked as expected — exit 2` |
| Runtime restored | `verified READY` followed by `Demo C complete` |

![Terminal showing a partial deployment, a blocked retry and recovery](https://raw.githubusercontent.com/kufeng76/compound-ops/main/docs/assets/demo-c.gif)

[Read the demo script](examples/image-search/demos/run-demo-c.sh) ·
[Find a first issue](https://github.com/kufeng76/compound-ops/labels/good%20first%20issue) ·
[中文快速入门](docs/quickstart-zh.md)

## Use CompoundOps on your project

Install the CLI in a Python 3.10+ virtual environment. The PyPI package is
**CumulOps** and the command is `compoundops`. For a standalone install,
use `pipx install cumulops` instead.

```sh
pip install cumulops
compoundops --version
```

To use an agent, install the skill for Claude Code, Codex, and Cursor:

```sh
compoundops skill-install --host all
```

In your project directory, ask your agent:

> Help me onboard this project with compoundops

The skill drafts `.ops/project-ops.yaml` around your existing test, deploy,
and rollback scripts. Review the commands and targets before running them.
For a CLI walkthrough, see the [ten-minute quickstart](docs/quickstart.md).

### Claude Code: install it as a plugin

In Claude Code the skill can also be installed as a plugin and kept up to date
from this repository. The plugin ships the skill only, so install the CLI
first (`pip install cumulops`), then run:

```text
/plugin marketplace add kufeng76/compound-ops
/plugin install compound-ops@compound-ops
```

After that `/compound-ops` runs the skill, and Claude picks it up on its own
whenever a task calls for it. Codex and Cursor users keep
`compoundops skill-install --host all`. Any agent that reads the Agent Skills
format can also take the skill straight from this repository with
`npx skills add kufeng76/compound-ops`; the CLI is still required, because the
skill only tells the agent how to drive it.

## The loop

```
Task → Recall → Inspect → Preflight → Plan → (approve) → Execute → Verify →
Record → Learn → human review → Verified experience → next task's recall
```

Every real task run through CompoundOps should make the next similar task
safer or faster. That loop — not feature count — is the product.

## What you get

**Eight workflows**, one command each. Every one leaves a run record with its
commands, output and evidence under `.ops/runs/<run-id>/`.

| Command | What it does |
|---|---|
| `inspect` | OS, CPU, memory, disk, runtime, dependencies, services, ports |
| `health` | Per-service probes → `READY` / `DEGRADED` / `FAILED` with evidence |
| `verify` | Post-change checks: probes, dependencies, critical logs |
| `test` | Runs the project's own test command and records the result |
| `deploy` | Plan by default: recall → preflight → plan → approval → execute → verify |
| `rollback` | Plan-first, approval-gated rollback through your own script |
| `run` | Project-specific tasks (index builds, backfills) with the same gates |
| `diagnose` | Read-only evidence bundle for the agent to reason over |

**Safety in code, not in the prompt.** The CLI enforces three modes — `read`,
`plan`, `apply` — with a command classifier, redaction of secrets in every
record, and approval gates on protected environments: a protected apply also
needs a human-recorded approval bound to the plan's digest. `deploy` defaults
to plan mode, so a bare command can never change production.

**Operational memory.** A fix is captured with `learn` as a *candidate*
experience (Markdown with YAML frontmatter, reviewed in git). A human promotes
it with `experience verify`. From then on it is recalled before similar work,
and if it carries a machine-runnable `preflight_checks` entry, that check runs
before every deploy — a failing high-severity check blocks the deploy. An org
library lets one project's verified lessons protect another. Details:
[docs/experience-loop.md](docs/experience-loop.md).

**Host-agnostic.** The logic lives in the `compoundops` CLI; the skill is a
thin policy layer in the open Agent Skills format, so Claude Code, Codex and
Cursor all drive the same core.

## What it is not

No web UI, no database, no vector store, no Kubernetes operator, no CMDB, no
monitoring platform — and it never replaces your test / deploy / rollback
scripts. CompoundOps wraps the automation you already have.

## Proof from real projects

Two real projects and one lab environment have run on it since October 2026.
The numbers are small, and reported as they are.

| Shape | Measured |
|---|---|
| A service deployed by shell scripts over SSH | 59 recorded runs, 85% success; 12 deploys, 92% success. One 30-day window: 21 runs, 95%. Preflight has blocked one high-severity deploy so far. Onboarding took about half a day. |
| A docker-compose data pipeline (lab, synthetic data) | After a fault was injected, one `compoundops diagnose --service s3 --json` located the failing sample service — previously ten-odd minutes of digging through containers by hand. |
| A systemd-managed platform with a MySQL component | Backups run as recorded tasks: 13 of 13 tables dumped, and the password appears 0 times in run records and evidence. Two real defects reported through `compoundops feedback` were each fixed within one release. |

The largest measured gain is evidence: later diagnoses carried complete
container-side output and no longer needed a login on the target machine.
Case pages (Chinese): [docs/benchmarks/](docs/benchmarks/).

## Status

Windows operators can manage Linux over SSH and run local PowerShell projects.
For Windows SSH targets, set `platform: windows` on the environment or host role.
See [Windows setup and limitations](docs/architecture.md#windows-targets).

Version 0.22.x, maintained by one person, with no external users yet —
the projects behind the numbers above are ones I work with. Issues
get a first reply within about 48 hours; there is no SLA.
[ROADMAP.md](ROADMAP.md) lists what is planned and how to vote on it;
[CONTRIBUTING.md](CONTRIBUTING.md) says how to pitch in.

Tried it on a real project? [Share your result in issue #1](https://github.com/kufeng76/compound-ops/issues/1)
under [`adoption`](https://github.com/kufeng76/compound-ops/labels/adoption).
A project type, a command, and what worked or got in the way are enough.
Leave out logs, hostnames, and credentials.

## Documentation

- [Ten-minute quickstart](docs/quickstart.md) — install to first health check
- [Architecture](docs/architecture.md) — layering, module map, run records
- [Security model](docs/security-model.md) — modes, approval gates, redaction
- [Experience loop](docs/experience-loop.md) — the operational-memory design
- [中文文档](docs/quickstart-zh.md)：[十分钟上手](docs/quickstart-zh.md) ·
  [使用与操作手册](docs/manual-zh.md) · [团队推广 checklist](docs/adoption-checklist-zh.md) ·
  [标杆案例](docs/benchmark-case-template-zh.md)

Manifest templates for common shapes ship with the CLI: `compose`, `scripts`,
`web-service`, `platform-cli` (PaaS or in-house ops platforms), `ibmc` (OS
provisioning over Huawei BMC), `mysql`, `postgres` and `ai-service` — see
`compoundops init --help`.

## Feedback

Problems and improvement ideas about compoundops itself can be filed to the
project's issue tracker — by a human or automatically by the agent skill:

```bash
compoundops feedback --title "deploy plan output lacks image digest" \
                     --body "..." --kind suggestion
```

The command deduplicates by exact open-issue title (a match adds a +1 comment
instead of a new issue), appends an environment footer (version, OS, project)
and redacts known token shapes. On failure (offline, missing token) the draft
is saved under `~/.compoundops/feedback/outbox/` and the command still exits 0.

Feedback files GitHub issues by default (`kufeng76/compound-ops`) and needs a
token with Issues read/write on that repo: `export
COMPOUNDOPS_GITHUB_TOKEN=<token>`, or put `token:` in
`~/.compoundops/feedback.yaml`. Logged into the GitHub CLI? One line opts into
borrowing that login instead: `use_gh: true`. GitLab trackers stay supported
via `provider: gitlab`.

Found a security problem? Please report it privately — see
[SECURITY.md](SECURITY.md).

## Principles

1. Agent decides, tools execute.
2. Evidence before diagnosis.
3. Recall before important operations.
4. Verify after every change.
5. Production changes require explicit approval.
6. One incident should make the next similar operation safer.
7. Prefer existing project automation over inventing new automation.
8. Small and embeddable: a manifest, a CLI, a skill — never a platform.

Development setup, test expectations and the pull-request flow are in
[CONTRIBUTING.md](CONTRIBUTING.md).

## Repository layout

- `src/compoundops/` — the Python core and the `compoundops` CLI
- `src/compoundops/skill/` — the agent skill (`skills/` mirrors it for this repo)
- `src/compoundops/manifest/templates/` — the `init --template` manifests
- `examples/image-search/` — a simulated project; `sh demos/run-all.sh`
- `docs/` — design documents (English) and the Chinese guides
- `.claude-plugin/` — the Claude Code plugin and marketplace manifests (the repository is its own marketplace)
- `tests/` — the test suite: `uv sync --extra dev && uv run --extra dev pytest`

## License

Apache-2.0 — see [LICENSE](LICENSE).
