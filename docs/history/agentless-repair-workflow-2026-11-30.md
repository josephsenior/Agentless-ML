# Agentless-ML repair workflow changes, November 2026

These notes record what prompted the changes and what the saved runs established.
The live runs are development evidence. Changes in model output, provider and
code revision limit comparisons between runs.

| Change | Why we made it and what we checked |
| --- | --- |
| Nearby read-only source in repair prompts (97d8289) | Mobly's edit-localization prompt showed the existing call to `self.exec_one_test(...)`. It landed between two editable windows and disappeared at repair time. The repair prompt now carries up to 4,000 characters of nearby source already shown during localization. A replay restored the call with identical edit ranges. The fresh Mobly run improved from 36/79 to 76/79 and passed 808/808 regressions. Kysely resolved at 254/254 and 22/22 in a fresh run, where its selected patch avoided the previous bad import. These result changes cannot be attributed to the prompt change alone. |
| TypeScript grammar for inline import types (7b0ae64, e17e9a9) | Tree-sitter rejected valid TypeScript while preparing three DynamoDB Toolbox candidates for voting. TypeScript accepted all the files and a small example isolated the grammar gap. The pinned grammar accepts the original edits. All three then reached DeepSWE scoring and got 0/31 issue tests and 1,267/1,267 regressions. An out-of-range fourth candidate stayed rejected. |
| Spook provider and empty replies (bf2c88d, f5176fa) | The Spook adapter uses Chat Completions and defaults to GPT-6 Astra xhigh for live Agentless runs. Spook can omit visible text when a reply contains only reasoning. We preserve that as an empty answer and let the stage decide whether it is valid. Regression selection can legitimately exclude nothing. |
| Edit-location fences and saved replies (79d7357, a7ac447) | cattrs, Ink and OXVG returned valid paths and lines in fences labeled `text`. Accepting that label preserves the original location checks. Saved regression and localization replies can be reused before live repair. The replay also accepts a change in test report order when the passing-test inventory is identical. |
| Streaming diagnostics | The non-streaming cattrs repair requests timed out. A single saved prompt streamed to completion in 6 min 31 sec. Its reply included two create blocks for the same file, so the existing atomic edit check correctly rejected it. We used streaming again in the True Myth diagnostic. Streaming was scoped to the diagnostics. |

## Symbol localization for additions

True Myth asked for new collection operations. Astra selected relevant files,
then returned intended API names such as `sequence` as symbol locations.
Those names did not exist in the pinned revision. Stripping the `text` fence
label left zero resolved locations. The attempt stopped before requesting a
repair, and has no DeepSWE score.

The fixed controller now asks the model to point to an existing declaration or
source line near any proposed addition. This instruction applies across
languages and to different kinds of additions. The existing location checks,
stage order and edit permissions still apply. The published Python parity
fixture keeps its original wording. The parity test accounts for the earlier
explicit fence instruction (aeec64e). Saved localization responses can be reused
when the only symbol-prompt difference is this exact instruction. The artifacts
flag that prompt difference.

The original True Myth result is retained. Local evidence is in
`artifacts/agentless-spook-streaming-true-myth-2026-11-29/`. The isolated live
checks of the new wording are saved in
`artifacts/symbol-localization-insertion-guidance-2026-11-30/`.


The two isolated checks used GPT-6 Astra xhigh over Spook streaming. We supplied
the selected files from the pinned repositories and ran only symbol localization.
For CSS Tree, an addition task, the model selected the existing `Lexer` class.
For Textual, a change to existing behavior, it selected `RichLog`,
`DeferredRender`, and `Log`. The resolver accepted those locations. We did not
generate patches, score either task, or compare the old and new wording on the
same tasks.

## True Myth retry

We reran the same task with GPT-6 Astra xhigh and the same streaming launcher.
The new symbol prompt produced existing locations including `MaybeImpl`,
`ResultImpl`, and `TaskImpl`. Edit localization resolved, and all four repair
requests completed. The prior run had stopped at symbol localization.

Every repair was rejected for using a SEARCH block outside the writable
`src/maybe.ts` ranges. The last writable window ended at line 1590. The first
rejected block in each sample began at line 1591, 1594, or 1596. All four blocks
were visible in the read-only reference section. This confirms progress through
localization and identifies a separate repair-stage failure. The retry produced
no patch for DeepSWE scoring.

Local artifacts are in
`artifacts/agentless-spook-streaming-true-myth-2026-11-30-insertion-guidance/`.

## First termenv run

The ANSI reset and truncation task passed localization. All four GPT-6 Astra
xhigh repair streams completed. The first invalid block in each sample searched
`output.go` for code that was absent from both the pinned file and the repair
prompt. Three samples assumed an `Output.String` method. The pinned
implementation instead defines `Profile.String` in `profile.go`, outside the
repair excerpts. The fourth sample searched for fields from the same assumed
implementation. No candidate reached validation and there was no DeepSWE score.

Local artifacts are in `artifacts/agentless-spook-streaming-termenv-2026-11-30/`.


### Read-only context for Go embeddings

File localization showed `Profile.String` in the termenv declaration index, but
Astra omitted `profile.go` from the selected files. The selected `Output` struct
embeds `Profile`, so the repair context can follow an exact source relationship
to find the declaration and its methods in the same package.

The lookup starts from embeddings visible in the editable excerpt and follows
one step. It uses pinned repository source and skips ambiguous names. The
reference excerpts have a 4,000-character limit. This first implementation
covers unqualified Go embeddings. The additional paths are available only as
read-only references.

An offline replay restored `Profile.String` without changing the termenv edit
ranges. A recorded Go controller test checks a method declared in a separate
file and rejects a patch that tries to edit a reference-only file. No new model
request or DeepSWE score was involved in these checks. The rebuilt prompt is
saved in `artifacts/termenv-related-declarations-replay-2026-11-30/`.

### December 1 termenv retry

We reran `termenv-preserve-ansi-resets` at base revision
`368a3572b8146cc038b3f240da6792003d7e42c5` using GPT-6 Astra xhigh,
Spook streaming and four parallel repair samples. Every repair prompt showed
the existing `Profile.String` method in `profile.go`.

All eight model responses completed in a run lasting 10 min 51 sec. The
provider reported 31,780 input and 105,540 output tokens. The controller
counted 43,958 tokens under the once-only context budget.

The four repairs failed exact SEARCH matching in `output.go`. Three searched
for a concrete `Output.String` wrapper that does not exist in the pinned source.
The fourth searched for `WithTTY` with a different doc comment. Its SEARCH
omitted the words “a new” from the first line. We checked the first missing
block against the pinned source after applying the preceding blocks in order
in memory. The baseline ran, but no candidate was exported or scored. The
retry confirms that the method reached the repair prompt and that the model
still made similar assumptions about the source.

Local artifacts are in
`artifacts/agentless-spook-streaming-termenv-2026-12-01-embedded-context/`.

### First live Tomlkit run

We ran `tomlkit-toml-table-converters` at base revision
`dd05eebc8ed9e30fc6c223088a5a450cb54c1cab` using GPT-6 Astra xhigh,
Spook streaming and four parallel repair samples. This was the first live
Agentless-ML run for the task in our local records. The public baseline
passed all 964 cases.

All eight model responses completed in 7 min 43 sec. The provider reported
40,721 input tokens and 86,111 output tokens. The controller counted 42,291
tokens under the once-only context budget.

All four repairs contained a matching SEARCH block outside the lines
authorized by edit localization. Three were rejected in `tomlkit/__init__.py`
and one in `tomlkit/exceptions.py`. For example, edit localization selected
the import area of `__init__.py`. The repair prompt also showed part of
`__all__` in its read-only section, and several replies tried to edit entries
from that section. No candidate was exported or scored.

Local artifacts are in `artifacts/agentless-spook-streaming-tomlkit-2026-12-01/`.

### Edit coverage and SEARCH guidance

The saved edit-localization prompts already showed the source behind the
Tomlkit and True Myth rejections. Tomlkit showed the export-list entries.
True Myth showed the neighboring declarations beyond the final writable
line in `src/maybe.ts`. We updated the instruction to request an anchor at
each distinct edit site. The repair prompt now lists the exact writable
ranges and distinguishes text to copy into SEARCH from new text for
REPLACE. Range calculation and edit validation are unchanged.

We sent each revised localization prompt once using GPT-6 Astra xhigh on
Spook streaming. In Tomlkit, the new reply selected line 54 among the
export entries. The original reply selected line 31 at the start of the
list. Line 54 makes part of the export list writable alongside the import
area. In True Myth, the new reply selected line 1580 again. Its edit window
still ends at line 1590, so this reply did not address the previous
rejections at that boundary.

Both replies parsed successfully. These two calls only checked edit
localization. No repair requests, candidate tests, or DeepSWE scoring ran.
Local evidence is in `artifacts/agentless-edit-coverage-checks-2026-12-01/`.

### Full Tomlkit rerun with the revised prompts

We ran the task again with GPT-6 Astra xhigh, Spook streaming, four parallel
repair requests, and the same pinned repository and public schedule. The
baseline passed all 964 checks. Fresh edit localization selected lines 27
and 54 of `tomlkit/__init__.py`, giving the repairs writable ranges
17-37 and 44-60 for the imports and part of the export list.

Two repair streams timed out. Samples 2 and 4 completed. The live run
stopped before candidate validation after 11 min 45 sec. Its six completed
responses account for 64,955 provider-reported tokens. There is no usage
record for the two incomplete streams and no score for the full live run.

We ran a separate recorded replay with both completed replies and their
original localization responses. No new model calls were made. Both patches
passed the edit application checks and reached Docker public validation.
Both failed the candidate import check. Sample 2 created `tomlkit/convert.py`
but tried to import `key` from `tomlkit.items`, where it is absent. Sample 4
added imports from `tomlkit.convert` without creating that module.

Selection exported sample 2 from the two-candidate replay. The DeepSWE
verifier applied the patch and hit the same import error during collection.
The replay score was 0/60 issue checks and 0/964 regression checks. The
revised prompts let these two replies through edit application. Their
implementation errors prevented them from solving the task.

Local artifacts are in
`artifacts/agentless-spook-streaming-tomlkit-2026-12-01-revised-prompts/`.
The recorded replay is in its `saved-two-sample-replay/` subdirectory.

### Python re-export origins in repair context

The Tomlkit file-localization index listed `key` in `tomlkit/api.py`, but
the repair prompt only showed its name in the export list. The prompt now
follows an explicit import when a literal `__all__` entry is in the repair
window. It adds the import path and indexed declaration as read-only
context. This follows one import and adds up to 4,000 characters. External
and ambiguous targets are skipped.

Replaying Tomlkit's four saved localization replies showed
`from tomlkit.api import key` and the declaration at `tomlkit/api.py:240`.
The writable ranges were identical to the previous run. The replay
stopped at the repair prompt and made no new model calls. Its evidence
is in `artifacts/tomlkit-python-export-context-replay-2026-12-01/`.

### Follow-up checks for missing or ambiguous declarations

Two small fixtures reproduced related context failures. A Go method
disappeared from the read-only references when its file was selected,
even if the method was outside the writable window. The resolver now
checks the declaration's actual line range. A Python conditional import
could rebind a public name while the prompt pointed to the first import.
The resolver now skips names with competing module-level imports and
skips initializer files with a wildcard import. A function-local import
does not affect its package's export.

Both checks use pinned-style source fixtures and need no model responses.

### Recovering completed replies after an interruption

The batch tool now accepts `--recover-replies` for a recorded recovery
from an interrupted run. It verifies the original task, image, public
command and editable ranges, then validates and scores the completed
samples with no model calls. The output records both completed and
incomplete sample numbers and identifies the original sample that
supplied the selected patch. It leaves the live result in place.

We tested recovery on a controlled batch with two provider timeouts.
The command also recovered Tomlkit's samples 2 and 4 and selected
sample 2. Its patch hash and verifier result matched the earlier manual
replay. The verifier still reported 0/60 issue checks and 0/964
regression checks because of the saved patch's import error.
Local evidence is in `artifacts/agentless-tomlkit-recovery-verified-2026-12-01/`.

### Completing declarations at writable boundaries

True Myth's fourth saved repair needed the last two lines of
`transposeArray` in `src/maybe.ts`. The earlier window stopped at line
1590 and cut off the end of that function. A later block in the same
repair needed the end of a short declaration in `src/result.ts`.

The default edit-line workflow now completes declarations of at most 25
lines when they overlap an original writable window and edit localization
saw the whole declaration. The check never follows adjacency or expands
recursively. Recovery for older batches still accepts an exact match to
their original fixed windows.

We replayed all four saved True Myth replies with the original
localization, pinned source and public test schedule. No model call ran.
Three repairs still tried to edit separate types outside the writable
ranges. The fourth applied and was exported. Its public command reported
TypeScript source errors even though the counted regression cases passed.
DeepSWE reported 92/96 issue checks and 561/561 regression checks. The four
failed issue checks cover `task.tapRejected` and curried `task.traverse`.
This was a recorded diagnostic under the revised edit-window policy.

Local evidence is in
`artifacts/true-myth-complete-declarations-replay-2026-12-01/`.

### Tomlkit repair-only rerun with Python export context

We replayed the four saved regression-selection and localization replies
and requested four fresh repairs with GPT-6 Astra xhigh over Spook
streaming. All four saved prompts matched. The new repair prompts showed
`from tomlkit.api import key`. The current declaration-window rule also
extended the writable range in `exceptions.py` from 225-235 to 221-235.
The `__init__.py` ranges remained the same.

Spook returned error events for repair samples 1 and 3. The live attempt
stopped after 15 min 4 sec. The two completed repair replies account for
42,441 provider-reported tokens. We recovered samples 2 and 4 with no
additional model calls. Sample 2 imported `key` from `tomlkit.api`, passed
all 964 public regression checks and was selected. Sample 4 imported
from `tomlkit.convert` without creating that module.

DeepSWE scored the selected patch at 18/60 issue checks and 964/964
regressions. The task remains unresolved. Of the 42 failing issue
checks, 21 reported missing constructor arguments for `Table` or
`InlineTable`. The earlier replay had stopped at the bad `key` import
and scored 0/60 and 0/964.

Local evidence is in `artifacts/agentless-spook-tomlkit-repair-only-2026-12-01/`
and `artifacts/agentless-spook-tomlkit-repair-only-recovery-2026-12-01/`.

### Python constructors and direct factories in repair context

Tomlkit's fresh repair used the correct import for `key`, then called
`Table()` and `InlineTable()` without the required constructor arguments.
The file index showed where both classes lived. The repair prompt showed
the `table()` signature, but omitted both constructors and the
`inline_table()` factory.

When a Python repair has a class name from the issue that matches a unique
indexed declaration, the controller can now include the explicit
constructor and direct factory examples in read-only context. It follows
unambiguous local imports and shows factories that end with a call to the
class constructor. It considers up to eight class names and two factories
per class within 4,000 characters. The controller does not resolve inherited
constructors, runtime import redirects or indirect factory calls.

A recorded fixture added a new module with the aid of a constructor and
factory from unselected files, then checked that an edit to one of those
files was rejected. An offline rebuild of the Tomlkit repair prompt showed
both constructor signatures and the exact calls used by `table()` and
`inline_table()`. No new model calls were made on Tomlkit.

The first live check used the previously untried
`psd-tools-blend-range-api` task, GPT-6 Astra xhigh and Spook streaming.
All four repair prompts included the read-only `Layer` constructor.
Spook returned an error event for sample 1, incomplete streams for
samples 2 and 3, and a timeout for sample 4. None of the repair replies
completed, so there were no saved repairs to recover or score. This
run confirmed prompt delivery on a fresh task. It did not measure the
effect on repair quality.

Local evidence is in
`artifacts/agentless-spook-psd-tools-constructor-context-2026-12-01/`.

### Single Tomlkit repair with constructor context

We replayed all four saved localization and regression-selection
responses and sent one fresh repair request with GPT-6 Astra xhigh over
Spook streaming. The writable ranges matched the previous repair-only
run. The repair prompt included the `Table` and `InlineTable`
constructors and both factory calls in its read-only section.

Spook returned an error event after about 15 min 7 sec. There was no
completed repair response, prediction or verifier score. No retry was
made. The previous scored result of 18/60 issue checks and 964/964
regression checks remains the latest scored Tomlkit evidence.

Local artifacts are in
`artifacts/tomlkit-constructor-single-repair-2026-12-01/`.

### First Gemini 3.5 Flash-Lite DeepSWE run

We tried one fresh repair sample on `superjson-error-stack-serialization`
with Gemini 3.5 Flash-Lite. The public baseline had 82 passing and two
skipped cases. All five model requests completed: regression selection,
file localization, symbol localization, edit localization and repair.
Google reported 17,958 input tokens and 32,689 output tokens. The repair
alone accounted for 32,283 output tokens.

The repair response contained multiple versions of the edits. Two fenced
SEARCH/REPLACE blocks lacked a preceding file path inside their fences.
The parser stopped with `SEARCH block is missing a preceding '### path'`.
No patch reached validation or DeepSWE scoring.

Local evidence is in
`artifacts/agentless-gemini-flash-lite-superjson-2026-12-02/`.
