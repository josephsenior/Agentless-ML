# Grinta on Clack with GPT-6 Astra at xhigh

Grinta used the same general verification prompt and SpookAPI configuration as the latest Awilix attempt, with task-state enforcement disabled. The first startup stopped before sending a model request because the offline Tree-sitter cache was missing. The next image copied that cache from Clack's previously verified runtime and passed the public baseline.

Spook returned 27 complete responses with 1,846,235 processed tokens before repeated HTTP 402 responses. The provider reported only an upstream error, so the cause is unknown. The session was still retrying when this note was recorded.

A read-only snapshot of the live workspace contained edits to core autocomplete, prompt handling, and the prompts wrapper. Scored separately as a diagnostic, it passed 64 of 82 issue tests and 643 of 643 regression tests. The 18 failures clustered in wrapper behavior and retry handling. The earlier Sol xhigh submission passed 71 of 82 issue tests with the same regression result and also missed retry behavior. The snapshot is work in progress and has no standing as Grinta's final submission.

Local evidence is under artifacts/grinta-clack-spook-astra-xhigh-2026-11-29/. The verifier used corpus revision 0b9fabbb63b9104d678fe965e1632f2dd9eaa2ea. Snapshot patch SHA-256 460001adc563a9a296f9bbda20dda60bfbd26f5e35c7193d7b0d528001132787.

## Recovery and ending

The launcher reread its local credential on each request. After the user changed the key, the original container and session continued at reply 28 and reached 145 completed replies. The host relay recorded 24,597,795 processed tokens and 443,176 tokens under the once-only budget. Spook reported 21,151,885 cached input tokens across 115 replies. These are reported usage figures, not a billing total.

The runner stopped with a harness error reporting that _TurnSlot could not be serialized as JSON. It did not export a normal submission or a complete trajectory. The patch preserved by interrupted-run recovery passed 80/82 issue tests and 643/643 regressions when scored separately. A snapshot captured after the key change also scored 80/82 and 643/643. The two failures in that snapshot concerned displayed errors after an async fetch failed. Live event observations confirmed focused test and typecheck execution while the agent was working.

The later diagnostic artifacts are in after-key-change-diagnostic-score/ and interrupted-diagnostic-score/ under the same run directory. The recovered patch SHA-256 is c2e2e2375bd74bf96fab67aca7955bb84035accacf4787c76c26ee4ad54600f3.
