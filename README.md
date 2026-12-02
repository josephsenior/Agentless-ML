# Agentless-ML

An Agentless-style software-repair framework for **Python, Go, JavaScript,
TypeScript and Rust**, targeting DeepSWE and SWE-bench Pro V2.

The workflow localizes the relevant code, generates several repair candidates,
checks them and selects one final patch. The controller decides the stages;
the model does not choose tools or enter an interactive repair loop.

File localization includes a [declaration index](docs/declaration-index.md):
source-file names plus recognized functions, classes, types and variables with
line ranges. Import maps and additional inspection phases remain disabled.

![Agentless-ML architecture: benchmark inputs and recorded responses enter a fixed localization, repair, public-validation and selection workflow; shared language structure and Docker execution support it, while held-out scoring stays separate.](docs/images/architecture.svg)

Public tests can inform selection. Hidden benchmark verification runs only
after the final patch is exported, with no feedback into repair. The fixed stages
support saved responses or live model requests through Amazon Bedrock by default.
Development runs remain
separate from a frozen benchmark experiment.

[Documentation](docs/README.md) · [Method and differences](docs/replication-map.md) ·
[Commands](tools/README.md) · [Experiment configuration](docs/experimental-configuration.md)

## Current state

The core workflow is implemented and has end-to-end coverage with saved
responses across all five languages. These runs check the implementation;
they are not live-model benchmark results.

Workflow status updated **18 November 2026**; baseline counts last updated 17 October:

| Area | What is established |
| --- | --- |
| Core workflow | Hierarchical localization, multi-file edits including creation, deletion and renaming, reproduction and regression checks, deterministic selection and prediction export. |
| DeepSWE | All 113 tasks have registered usable public baselines. Numba uses its verified two-worker, three-hour public-validation profile; four other tasks use registered supplemented images. |
| SWE-bench Pro V2 | All 642 task descriptions load. Recorded workflows cover selected Python, Go, JavaScript and TypeScript tasks; workspace checks cover selected tasks from nine repositories. Broad full-suite readiness is incomplete. |
| Model execution | Recorded or live fixed stages with configured attempt budgets. [ChatGPT subscription setup](docs/live-subscription.md). |
| Research experiments | The protocol is a draft. The eligible task set, model settings, matched Grinta condition and scoring route still need to be fixed before reporting results. |

These are implementation and environment-readiness counts, not solved-task
results. After correcting its writable cache location, Numba's complete rerun
passed 9,991 tests with zero failures/errors; see the
[full record](docs/history/deepswe-numba-writable-cache-2026-10-17.md).
Current coverage is tracked in [DeepSWE](docs/deepswe.md) and
[SWE-bench Pro V2](docs/swe-bench-pro-v2-readiness.md). Earlier investigations
live in [the development history](docs/history/README.md).

The next research step is a small representative DeepSWE pilot against Grinta
and mainstream agents, before broader runs or V2. The
[comparison plan](docs/grinta-capability-match.md) records the remaining setup.

## Getting started

Python 3.11 or newer is required. A fresh install also needs a C compiler to
build the pinned TypeScript grammar. On Windows, use Visual Studio Build Tools
with the Desktop development with C++ workload. The pinned grammar supports
inline import types that the released grammar rejects.

With [uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/josephsenior/Agentless-ML.git
cd Agentless-ML
uv sync --extra dev --locked
uv run --no-sync pytest
```

Benchmark loaders also need the optional dataset dependency:

```bash
uv sync --extra dev --extra benchmarks --locked
```

An ordinary virtual environment works too:

```bash
python -m venv .venv
python -m pip install -e '.[dev]'
python -m pytest
```

Live DeepSWE batches select OpenCode's `deepseek-v4.1-flash-free` by default.
Agentless uses `OPENCODE_API_KEY` from the environment or the ignored root
`.env`, with the local OpenCode credential as a fallback. OpenCode can
restrict free-model requests to its own client. If the endpoint rejects
the request, the run reports the error without switching models.

Use `--provider spook`, `--provider chatgpt-plan`, or `--provider bedrock`
to select another provider. For a single shared task, use `--live` or
`--live-opencode` for OpenCode. The other flags are `--live-spook`,
`--live-subscription`, and `--live-bedrock`.

To use Gemini 3.5 Flash-Lite, set `GEMINI_API_KEY` or `GOOGLE_API_KEY` in the
ignored root `.env` or in your environment. Use `--provider gemini` for a batch
or `--live-gemini` for a single task. The provider uses the model's default
reasoning settings.

Repeat --reuse-localization TASK_ID RUN_DIRECTORY in a batch to reuse each
specified run's saved regression-selection and localization replies. Repairs
are generated live and scored in a fresh run.

Framework tests do not need model credentials or hidden benchmark data.
Some checks require an optional local toolchain and are skipped when it is
unavailable. Actual benchmark runs need separately prepared repositories,
pinned images and Docker.

## Commands

The [tools guide](tools/README.md) separates the main commands, recorded
replays, fixture maintenance and repository-specific diagnostics.

For the small recorded demonstration, inspect its options first:

```bash
uv run python tools/demo_fixed_workflow.py --help
```

With Docker running and the demonstration image already available, the same
script runs the authored example and exports its selected patch:

```bash
uv run python tools/demo_fixed_workflow.py --output artifacts/fixed-workflow
```

For benchmark work, use the documented workflow and survey commands in
[DeepSWE](docs/deepswe.md), [SWE-bench Pro](docs/swe-bench-pro.md) and
[V2 provisioning](docs/batch-v2-provisioning.md).
Post-selection scorers are separate commands; running a public regression
suite does not produce a benchmark score.

## Code and records

| Location | Contents |
| --- | --- |
| `src/agentless_ml/` | Shared schemas, language structure, localization, repair, workspaces, validation, controller and scoring. |
| `tests/` | Framework tests and pinned parity fixtures. |
| `tools/` | Command-line entry points and development helpers, indexed in the tools guide. |
| `experiments/` | Reviewed configurations, corpus pins and compact run evidence. |
| `docs/` | Current method, implementation and benchmark guides. |
| `docs/history/` | Earlier setup investigations and run records. |
| `artifacts/` | Ignored local run outputs; some published development records cite these files. |

See [the experiment records guide](experiments/README.md) before removing
generated outputs. Raw reports and predictions may still be needed to
reproduce a result even though Git ignores them.

## Relationship to Agentless

This is a separate implementation based on
[Agentless](https://github.com/OpenAutoCoder/Agentless), intended as a fixed-workflow
baseline for comparison with Grinta. The aim is to generalize source representation
and benchmark execution without making the repair process an adaptive agent.

The pinned reference is kept unchanged. Python parity is checked at specific
boundaries, while multilingual support and several repair/selection choices
extend or differ from that reference. This is not a claim of full upstream parity.

[The replication map](docs/replication-map.md) records those differences and
their evidence. [The invariants](docs/agentless-invariants.md) state what stays
fixed, and [the design decisions](docs/adr/0001-separate-generalized-baseline.md)
explain the implementation boundary. Upstream revisions and fixture provenance
are listed in [PROVENANCE.md](PROVENANCE.md).

## Remaining work

The next implementation milestone is live model execution through the existing
stages, with enforced call, token and time budgets. Then calibrate a small
development pilot and agree the experimental configuration with Professor Zhang,
including the matched Grinta condition.

Benchmark provisioning can expand by repository as the chosen experiment
requires. Loading every description, running a selected smoke check and
establishing a complete public baseline are different levels of coverage.
Method differences and the remaining integration gaps are listed in
[the proposed configuration](docs/experimental-configuration.md).

## License

[MIT](LICENSE). Upstream fixtures and source-derived regression artifacts retain
the provenance and applicable licenses of their original projects.
