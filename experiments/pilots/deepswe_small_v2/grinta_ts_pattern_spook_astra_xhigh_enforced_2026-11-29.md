# Grinta solves ts-pattern with GPT-6 Astra at xhigh

Grinta ran the DeepSWE matchEach task from the pinned base checkout with SpookAPI at xhigh. Agent mode used opt-in task-state enforcement, the general verification prompt, and the JSON-compatible guard state. The prepared image applied local Grinta changes through f53dc80df to the pinned runtime. The first offline startup check failed on an incompatible planner import. Applying the enforcement changes to the pinned planner resolved it before inference.

The verifier returned reward 1. All 85 issue tests and all six regression tests passed. The earlier Sol xhigh submission passed 0/85 issue tests and 6/6 regressions after a compile-time issue assertion stopped that issue suite. This comparison changes both the model route and parts of the Grinta setup.

The trajectory recorded acceptance criteria before editing, task updates, and an evidence audit before the final reply. Focused Jest, the test-project TypeScript check, and git diff --check returned success near the end. The trace has no recorded rejection of a premature finish. The exported patch included a generated CTRF report alongside the source and test changes.

The relay completed 37 model replies in about 22 minutes and 20 seconds. It recorded 145,971 once-only budget tokens and 2,261,858 processed tokens. Local evidence is under artifacts/grinta-ts-pattern-spook-astra-xhigh-enforced-2026-11-29/. The verifier used corpus revision 0b9fabbb63b9104d678fe965e1632f2dd9eaa2ea. Patch SHA-256 f70df25704392f9786c68dcdcfecd44c8defdb28cbaf7a9109a6f6906f96ebd9.
