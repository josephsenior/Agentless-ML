# Grinta on Clack with GPT-6 Astra at xhigh

Grinta used the same general verification prompt and SpookAPI configuration as the latest Awilix attempt, with task-state enforcement disabled. The first startup stopped before sending a model request because the offline Tree-sitter cache was missing. The next image copied that cache from Clack's previously verified runtime and passed the public baseline.

Spook returned 27 complete responses with 1,846,235 processed tokens before repeated HTTP 402 responses. The provider reported only an upstream error, so the cause is unknown. The session was still retrying when this note was recorded.

A read-only snapshot of the live workspace contained edits to core autocomplete, prompt handling, and the prompts wrapper. Scored separately as a diagnostic, it passed 64 of 82 issue tests and 643 of 643 regression tests. The 18 failures clustered in wrapper behavior and retry handling. The earlier Sol xhigh submission passed 71 of 82 issue tests with the same regression result and also missed retry behavior. The snapshot is work in progress and has no standing as Grinta's final submission.

Local evidence is under artifacts/grinta-clack-spook-astra-xhigh-2026-11-29/. The verifier used corpus revision 0b9fabbb63b9104d678fe965e1632f2dd9eaa2ea. Snapshot patch SHA-256 460001adc563a9a296f9bbda20dda60bfbd26f5e35c7193d7b0d528001132787.
