# Grinta on Yjs with explicit contract verification

The preceding Awilix run threw the expected kind of error but missed the
explicit substring in the task description. Grinta revision `9cd69ccb6` adds
one general verification instruction covering specified names, signatures and
literal text, with the exactness determined by the request. It applies to
ordinary work and uses no held-out benchmark information. The prompt tests
passed, and the original Awilix score remains recorded.

Yjs map conflict detection was a fresh task in the local live-run records.
Grinta used GPT-6 Astra xhigh through SpookAPI with Agent-mode task-state
enforcement. Its pinned offline preparation and public baseline passed.
Dateutil and Optique were attempted only in preparation. Dateutil reproduced
its known 41 failing baseline tests. Optique was stopped by the regular-file
snapshot check because its checkout includes a symlink. Neither sent a model
request.

The Yjs relay logged 42 completed replies, 6,557,972 processed tokens and
159,736 tokens under the once-only budget. The preserved Grinta trace
recorded 32 chunk timeouts of 150 seconds. The final provider request
remained outstanding after the two-hour wall-time cap. The launcher and its
container were stopped manually after an evidence snapshot at about two
hours 40 minutes. The snapshot showed no source changes. The only untracked
files came from public baseline preparation. There is no submitted patch or
DeepSWE score, so this run does not establish whether the wording improved
implementation.

Local evidence is under
`artifacts/grinta-yjs-spook-astra-xhigh-contract-2026-11-30/`. The host
deadline record, workspace status and saved trace are in
`attempt/host-deadline/`.


## Host deadline fix

The relay previously checked the attempt deadline while iterating provider
events. A blocked HTTP read could prevent that loop from reaching the check.
Grinta revision `9c5ceaae0` keeps the deadline check on the host control path
while a worker handles provider I/O. Deadline expiry returns the normal
`time_limit` failure so the launcher can save interrupted artifacts and remove
its container.

The corrected local Spook launcher is under
`artifacts/grinta-spook-deadline-fixed/setup/` and imports the shared watchdog
from the updated Grinta checkout. The historical Yjs launcher and outcome are
retained. In an offline rehearsal with the same pinned Yjs setup, a mock
provider blocked after a request started. A 15-second test budget produced
`BudgetExceeded: time_limit`, saved interruption evidence, and removed the
container. No inference request was sent. The real two-hour run was not
retried. The offline rehearsal artifacts are in
`artifacts/grinta-spook-deadline-fixed/offline-yjs-stall-test/`.
