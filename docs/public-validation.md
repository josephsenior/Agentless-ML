# Public tests in Docker

The controller can apply a prepared patch, run a fixed schedule of public test
commands in Docker, and pass results to deterministic selection. No model API
is called. A running Linux Docker engine is required only for live execution.

Published Agentless already executes regression and reproduction tests through
Docker/SWE-bench infrastructure. This runner implements that execution role for
development; it adds no new algorithmic stage. Test schedules are supplied by the
caller. The controller can now derive regression schedules from a trusted inventory
and [recorded exclusions](regression-selection.md), and can use one
[recorded generated reproduction test](reproduction-tests.md). Automatic discovery
and live generation remain unfinished. See the
[replication map](replication-map.md) for the reuse trade-off and remaining gaps.

## Try the demonstration

From the repository root in PowerShell:

```powershell
docker pull python:3.11-slim
$env:PYTHONPATH = 'src'
python tools/demo_public_validation.py
```

On Linux, use `PYTHONPATH=src python tools/demo_public_validation.py` after
pulling the image. The demo uses Python's standard library. For other repositories,
prepare a trusted image with their dependencies first and pass `--image`.
The runner never pulls images or installs packages itself.

The demo creates a faulty addition function. Two prepared patches change
subtraction to multiplication and addition. Multiplication fails the public test;
addition passes and is selected. Each invocation keeps a unique evidence directory
under `artifacts/public-validation`, including the fixture repository, summary,
logs, image ID, limits, and candidate/workspace provenance. Containers and candidate
checkouts are removed after use.

## Execution contract

`DockerTestRunner` resolves the local image to an immutable ID once. Images must
be Linux images without declared volumes, and include `/bin/sh`, `tar`, `mkdir`,
`sleep`, `test`, `head`, `tail`, and test dependencies. Image contents and baked-in environment
variables are visible to tests, so images must contain only trusted public material.

Each `PublicTestCommand` gets a new container. The runner archives regular source
files, excludes `.git`, rejects symlinks and special files, and streams source into
`/tmp/work`. There are no host-directory or Docker-socket mounts. Tests run with
networking disabled, capabilities dropped, no privilege escalation, and a
read-only root filesystem, as UID/GID 65534 with `HOME=/tmp` unless the runner is
created with `run_as_image_user=True` (see below). `/tmp` is a size-limited
writable memory filesystem that allows executing files, because compiled test
binaries are built there: Docker mounts a tmpfs `noexec` by default, and with
`noexec` a Go test binary fails with `fork/exec /tmp/go-build.../x.test:
permission denied`. Executable `/tmp` adds little risk, since the tests already
run arbitrary code through interpreters such as Python and Node. Defaults are 512 MB RAM, no additional swap, one CPU, 128
processes, 256 MB temporary storage, and 60 seconds per command. Docker management
operations have separate 30-second timeouts.

The container's own process only waits. After the source is in place, the runner
starts the command with `docker exec`, passing its arguments to a fixed script as
positional parameters, never as shell text. The command's output goes to files in
`/tmp`, and the command's exit code is the result of that `exec`. While the
container is still running, the runner reads the output files and any declared
report, then removes the container. It works this way because `/tmp` is a
memory filesystem that disappears when the container stops, and the read-only
root filesystem and absence of mounts leave nowhere else a report could be
written and read back. Use the same frozen schedule for every candidate. Commands cannot
share generated files because containers are fresh; dependent build/test steps
can be combined in a trusted controller script.

Exit 0 passes; by default exit 1 is a test failure and other exits are harness
errors. The caller must declare failure codes appropriate to its test runner.
For pytest, collection, usage, internal-error, and no-tests exits must not become
ordinary test failures. Some runners use the same exit code for import errors and
assertion failures.

## Per-test results from reports

A command without a report is one selection unit: it passes or fails as a whole.
A command can instead declare a `TestReport`: a format and the path its test
runner writes. The runner then reads the individual test outcomes into
`ValidationResult.test_cases`, and selection counts failing tests instead of
failing commands.

Two formats are supported, because every language in the target benchmarks
already has a reporter for one of them installed in its images:

| Format | Written by (examples found in benchmark images) |
|---|---|
| `junit-xml` | `pytest --junitxml` (built into pytest), cargo-nextest, vitest |
| `ctrf-json` | `go-ctrf-json-reporter`, `jest-ctrf-json-reporter`, `mocha-ctrf-json-reporter` |

The parser reads the format, not the framework, so the knowledge of which tool
writes what stays in the command declaration. Test IDs are `classname::name`
(JUnit) or `suite::name` (CTRF). A test listed twice keeps its worst outcome.

Checked against real reporters inside images built from DeepSWE tasks, running as
the unprivileged container user:

```text
pytest --junitxml (Python image)
  test_calc::test_add passed | test_calc::test_sub failed | test_calc::test_param[1] passed
  test_calc::test_param[2] passed | test_calc::test_skipped skipped      -> fail, 1 failing test
mocha + mocha-ctrf-json-reporter (JavaScript image; command sets NODE_PATH=/app/node_modules)
  calc adds passed | calc subtracts failed | calc pending one skipped      -> fail, 1 failing test
```

A report path is either relative (inside `/tmp/work`) or an absolute path under
`/tmp`. Reports come from code under test, so they are untrusted: reading stops at
32 MB, JUnit files declaring a `DOCTYPE` or entities are refused, and anything
malformed, empty or missing makes the result a harness error — except on a
failing run of a command already proven at baseline, which is the patch's
failure ([a patch that breaks the build](#a-patch-that-breaks-the-build)).

The exit code and the report must agree, or neither is trusted:

```text
exit 0, report has a failed or errored test          -> harness error
declared failure exit code, report has no failed test -> harness error,
                                                         or fail for a proven command
```

When the command did not finish normally (timeout, out of memory, harness error),
the report is not read at all.

How failures are counted (`ValidationResult.failure_count`):

```text
no report                        -> 1 if the command did not pass, else 0
report                           -> every failed or errored test; skipped is not a failure
report + counted_test_ids        -> each counted test that did not pass;
                                    skipped or missing from the report counts as failed
counted_test_ids, no results     -> every counted test (a failing run that broke the build)
```

`counted_test_ids` is meant for tests that passed on the unpatched code: if one of
them is skipped or disappears after a patch, that is not evidence it still works.
The fixed workflow's regression stage sets it: for a report-bearing command, the
baseline run's individually-passing test names become the candidate schedule
(narrowed further by whatever the model excludes by name); a command with no
report keeps counting as one whole unit, exactly as before. See
[Regression selection](regression-selection.md).

### Reading the validation summary

Each workflow run writes `validation-summary.json` beside its candidate
attempts. It gives the public command status and exit code separately from
the counted regression results. The batch runner also copies the selected
patch's summary into `result.json` and prints it after selection.

For a failed public command, the summary lists recognizable TypeScript
diagnostics from its captured logs. The diagnostic count covers those logs,
which may contain only a tail of the original output. A missing diagnostic
entry does not establish that type checking passed. In the True Myth replay,
the counted tests passed 561/561 while the public command exited 1 and
reported four TypeScript errors. The summary reports both outcomes.
Selection and DeepSWE scoring use their existing rules.

### A patch that breaks the build

A candidate that stops the suite from compiling or importing produces no test
results: Go writes an empty CTRF report, and pytest exits 2 on a collection
error or 4 when `conftest.py` fails to import. Under the agreement rules above
that is a harness error, which selection sets aside as an infrastructure failure
— so the candidate would neither be penalized nor ranked, and a task where every
candidate breaks the build would end with no patch at all.

Published Agentless treats this differently, and it matters for the score. It
grades regression tests with SWE-bench's `get_eval_tests_report`, where
`test_passed(case, sm)` requires `case in sm`: a test absent from the log counts
as failed. A broken build leaves every regression test absent, so it scores as
the worst possible regression. Its `rerank.py` then keeps the candidates tied at
`min(regression_tests)` failures and votes among them, so a broken build loses to
any candidate that compiles, and if every candidate is broken they all tie and
one is still emitted.

The runner now does the same, but only for a command that has already proved
itself. `counted_test_ids` is set only from a baseline in which this exact
command wrote a valid report on the unpatched checkout. For such a command, a
failing run with a missing, empty or unreadable report, or an exit code outside
the declared failure codes, is a `fail` with no test results rather than a harness
error, and `failure_count` counts every counted test:

```text
actionlint, a candidate returning an undefined identifier from ParseConfig
  baseline-style command (no counted_test_ids) -> harness_error, exit 1
  proven candidate command (1731 counted)      -> fail, exit 1, failure_count 1731
```

The split keeps one deliberate difference from upstream. Upstream also counts a
timed-out run's absent tests as failures; here timeouts, out-of-memory kills and
Docker errors stay infrastructure failures even for a proven command, because a
slow or starved container says nothing about the patch. An exit 0 with a missing
report, or exit 0 contradicting failed tests, also stays a harness error.

Timeouts, Docker-reported OOM kills, patch rejection, and infrastructure errors
remain distinct. Cleanup failures make results ineligible and record the container
name. Saved logs contain the last 1 MB of the command's stdout and stderr; hashes
describe these saved excerpts, not necessarily complete output. A declared report
is saved beside them as `report.xml` or `report.json`.

`validate_candidate` replaces earlier evidence, applies the patch in an independent
workspace, and runs the schedule. Its return value feeds directly into
`select_candidate`. Results never initiate model calls. Hidden verifier tests and
reference solutions must be absent from source, commands, and images.

This is an initial local execution backend, not a complete benchmark harness or
a guarantee against container escape. Dataset preparation, sealed verification,
and model sampling remain separate work.

## Running as the image's own user

Benchmark images are built as root, and toolchains keep what they need in
`/root`, which only root can read. The container has no network, so nothing
missing can be downloaded again. Running actionlint's Go test suite (from a
DeepSWE task image) through the runner shows the difference:

```text
default (UID 65534, HOME=/tmp)
  go: downloading github.com/mattn/go-runewidth v0.0.17 ...   (module cache is an empty /tmp/go)
  go-ctrf-json-reporter: Permission denied                   (binary is in /root/go/bin)
  -> harness_error, 0 tests
run_as_image_user=True (image user root, image HOME=/root)
  -> pass, 1748 tests: 1732 passed, 16 skipped
```

`DockerTestRunner(..., run_as_image_user=True)` omits `--user` and the `HOME`
override, so commands run as the image's configured user (root when none is
configured). Every other restriction is unchanged: no network, read-only root
filesystem, all capabilities dropped, no privilege escalation, no mounts, and the
same resource limits. Root without capabilities still cannot change the image's
read-only filesystem or reach the network; the remaining cost is a weaker barrier
against container-escape exploits, which is the trade-off accepted for images
that cannot work otherwise. Python and JavaScript images work with the default
user; Go and Rust images keep toolchains under `/root`.

`execution.json` records the setting and the effective user. Compared conditions
must use the same setting for a task, or a difference in results could come from
the environment instead of the method.

Language knowledge stays in the command, not the runner. The Go command used
above moves Go's build cache off the read-only `/root/.cache` and keeps
`go test`'s own exit code, which a plain pipe into the reporter would lose:

```text
sh -c 'GOCACHE=/tmp/go-build go test -json -count=1 "$@" > /tmp/go-test.json; rc=$?;
       go-ctrf-json-reporter -output /tmp/ctrf.json < /tmp/go-test.json >/dev/null || exit 125;
       exit $rc' go-test .
report: ctrf-json at /tmp/ctrf.json
```

Rust images have not been run; `cargo` also writes lock files under its home
directory, so they may need a command-level setting of the same kind.

## Tests

Ordinary `python -m pytest` runs mocked lifecycle and failure-handling checks.
After the image is available, opt in to live checks:

```powershell
$env:PYTHONPATH = 'src'
$env:AGENTLESS_DOCKER_TESTS = '1'
python -m pytest tests/test_docker_validation.py -q
```

Set `AGENTLESS_TEST_IMAGE` for another prepared image. Live checks cover two-patch
selection, timeout cleanup, missing executables, non-root execution, history
exclusion, and writes that stay inside the container.
