# exp2 (free-text profiles) ported onto the set-ups and Anthropic provider

Source: the exp2 code recovered from transcripts (`exp2-recovered/`, its `changes.patch` against the v1.1
snapshot, which equals commit 5fc3ccb here). Applied on top of c4b8574 (Anthropic provider and the arms
`single_call`, `single_call_repair`, `workflow_no_repair`, `workflow_full`).

## Files

| file | from exp2 | change in the port |
|---|---|---|
| `experiments/freetext_profiles.json` | copied | none; sha256 `3cfc4b067f3309421463e9ad50c8379cd2f61b3635f7ce10a9c5960066583b3d` (frozen) |
| `experiments/freetext.py` | copied | formatting only (ruff) |
| `experiments/metrics_freetext.py` | copied | formatting only |
| `experiments/report_freetext.py` | copied | model label also for `--arms` runs without `--mode llm`; new GCC table with the exposed subset (Table 2.13 form) and a table with lenient score, gold record resolved, spurious resolution and failed risk reviews, printed before the exp2 tables; `zip(strict=True)` |
| `experiments/runner.py` | hunks merged by hand | see below |
| `workout_agent/agents/risk_assessment.py` | hunks merged by hand | the exp2 lines sit next to c4b8574's strict mode |
| `tests/test_freetext.py` | copied, then extended | GCC on hand-made plans; report on a tiny fake result set |
| `tests/test_graph_regressions.py` | copied (base file was identical) | none |
| `tests/test_experiment_arms.py` | c4b8574 file | free-text profile through every arm and both providers; main set keeps the v1.1 single role; failed risk review is recorded |

Runner merge: c4b8574's `--arms` list and its validation stay (exp2's three-arm assert is dropped).
`--profile-set main|freetext` (default `main`), the profile pool, the `freetext` score per trial, protocol
`1.2-exp2` and the gold hash in the manifest, and the `nvidia-smi` line in the Ollama environment metadata
come from exp2. New in the port: `exp2_changes` in the manifest and `risk_review_failed` in every trial record.

## Semantic changes and the arms they affect

| # | change | when | arms affected |
|---|---|---|---|
| 1 | A failed or unusable risk review (model on) adds the high issue "Automated risk review did not complete.", so the plan is exported `needs_review`, never `approved` | **every run**, also `--profile-set main` and the application; a decided default change (it fixes the v1.1 defect "approved after a failed risk call", design E0) | `workflow_full`/`multi_agent` (risk call failed after its 3 attempts, or invalid answer); `single_call_repair` (the replayed single answer has no usable risk assessment, e.g. the single call failed). Not `deterministic`: a skipped review is not a failed one (exp2 left arm D unchanged; design decision 1 stayed open). Not `workflow_no_repair`: a failed role already fails the attempt. Not `single_call`/`single_agent`: no workflow. |
| 1b | The fallback risk assessment no longer lists every exercise as validated | every run | internal field only (`validated_exercises` is not read anywhere); no output change |
| 2 | Two extra lines in the single-role prompt ("medical_knowledge is the whole knowledge base, …") | `--profile-set freetext` only | `single_call`, `single_agent`, the one call of `single_call_repair` |
| 3 | The single role gets all 14 medical records instead of the exact-alias matches; its exercise catalog is still filtered by exact matches only, as in exp2 | `--profile-set freetext` only | same as 2 |
| 4 | Free-text score and GCC on every trial of a gold profile | `--profile-set freetext` | all arms (scoring only) |

In exp2 changes 2 and 3 were unconditional, so its GPU MAIN rerun single role was not the v1.1 single role.
Here they are tied to the free-text set, so a run without flags keeps the v1.1 single role. Change 1 behaves
exactly as in exp2. A run in which no risk call failed (`risk_review_failed` false in every record) is
unaffected by change 1.

## Uncertain or not reproduced

- The exposed subset (F01 F02 F04 F05 F06 F08 F09 F10) is fixed in `report_freetext.py` from the exp2 runs.
  The model-off arm makes no model call, so it should be the same on any provider; check the
  `deterministic` cell of a new run reads 12/36 (0/24).
- Anthropic: no temperature and no seed are sent, so the three repeats are not seeded replicates.
- The recovered exp2 code had not been run since recovery; here its own tests pass. No real model was called.
