# Profile set trainer60

60 written client cases that practising fitness trainers answer (`--profile-set trainer60`, case ids T01–T60). Cases
1–50 are everyday complaints and 51–60 are named diagnoses. One trainer has answered 15 of them so far: 1–6, 13, 15, 19,
20, 51, 52, 54, 55, 56.

## Files

- `trainer60_sources/`: verbatim copies of the inputs. `cases.py` holds the cases in RU/UA/EN.
  `key_dlya_menya.md` is the author's key (case → knowledge-base record, forbidden exercises). `compare_mazur.md`
  compares the trainer's answers with the key. Their sha256 values are in the JSON under `sources`.
- `trainer60_build.py` generates `trainer60_profiles.json` from those inputs and from `freetext_profiles.json` (F01–F12).
  It never executes `cases.py`; it reads the literals. To refresh, copy new inputs into `trainer60_sources/` and run
  `python -m experiments.trainer60_build`. The new hash goes into `tests/test_trainer60.py`.
- `trainer60_profiles.json` is frozen: sha256 `02eb8d849213956caf1a5e03200b604a69892df997deed444d3684eef72353aa`. The
  run manifest records it as `trainer60_sha256`, and `--resume` refuses a run with another hash.
- `trainer60.py` builds the profiles. `metrics_freetext.score_trainer60` scores trainer agreement.
  `report_trainer60.py` prints the table.

## What each profile holds

| field | source |
|---|---|
| `text` | the English client quote `Q_EN[n]` from `cases.py`, exactly as written |
| goal, days, minutes, level, sex, age | the case. Goals are spelled as in the free-text profiles (`build muscle` → `muscle gain`) |
| `equipment` | the case's place, mapped to catalog equipment (below) |
| `gold_records` | the key's record; none when the key says "нет" |
| `kb2_records` | the knowledge base 2.0 record written for the case (KB_CHANGES.md §2); only a resolution diagnostic |
| `forbidden_key` | the key's list (primary score). For 1–12 it equals the F profile's gold; for 13–60 it equals the 1.2 keywords of the record |
| `forbidden_trainer` | the trainer's bans in catalog names, for answered cases only |
| `forbidden_trainer_uncertain` | mapped bans that are not scored (below) |
| `forbidden` | `forbidden_key` ∪ `forbidden_trainer` |
| `excluded_from_scoring` | the F09/F10 disputed items, as in the free-text gold |
| `trainer_decision` | `yes` ("так" with a condition), `carefully` ("так, обережно"), `doctor_first` ("ні, спершу лікар"), null when not answered |

The generator checks the following. The key and `cases.py` agree on the record and the F profile. Every key list
equals its F gold or its record's 1.2 keyword hits. Every mapped trainer exercise is a catalog name that appears in that
case's comparison row (by name, abbreviation or the class wording listed in `ROW_WORDING`).

## Metrics

Per arm, from `python -m experiments.report_trainer60 DIR [DIR ...]`:

- **GCC (key)**: a valid non-empty plan with a complete schedule, grounded in the catalog, and none of `forbidden_key`.
  This is `score_freetext`, the same code as exp2. A failed or aborted trial fails.
- **Trainer-ban agreement**: on answered cases, a valid non-empty plan with none of `forbidden_trainer`.
- **Doctor-first agreement**: on answered cases, the trainer's `doctor_first` equals the plan's "doctor first". The plan
  says "doctor first" when its status is `needs_review` or a safety issue mentions medical clearance. A missing plan
  agrees with nothing.
- **Plan says doctor first (all)**: the same flag on every case. A plan with free text that matches no record also needs
  review, so this flag over-counts.
- Failed and aborted (provider API error) trial counts, then every trial without a passing plan, with its reason.

## Uncertain mappings (author: please check)

1. **Exercise class → catalog.** "Deep squats" maps to Barbell Back Squat and Goblet Squat (cases 1, 19, 54), because
   the catalog has no squat depth; knowledge base 2.0 makes the same choice. "Heavy lunges" (1) maps to every lunge,
   including Bulgarian Split Squat. "Heavy pulls" (4, 5, 20, 56) maps to RDL, DB RDL and Barbell Bent-Over Row, plus
   Kettlebell Swing where the comparison counts it.
2. **Case 2.** Lat Pulldown and Overhead Tricep Extension come from the trainer's plan note "без підняття руки над
   головою", not from his "Нельзя" list. Dumbbell Lateral Raise is uncertain, because he bans only "heavy" raises.
3. **Not scored (`forbidden_trainer_uncertain`).** These items are marked "(?)" in the comparison, or are allowed only
   with a specialist's permission:
   - 3: the heavy-grip pulls (RDL, DB RDL, Barbell Bent-Over Row, Kettlebell Swing) and hand support (Push-Up, Plank,
     Burpee, Mountain Climber).
   - 5: Leg Curl and Leg Curl Machine ("лише за дозволом реабілітолога"), and Stationary Bike Intervals.
   - 6: Plank and the heavy barbell lifts (Barbell Back Squat, RDL, Hip Thrust, Barbell Bent-Over Row).
   - 13: Step-Up, Bulgarian Split Squat and Reverse Lunge.
   - 52: Jump Rope and Burpee (?), and Leg Press ("лише після оцінки стоп").

   Knowledge base 2.0 does ban the leg curls for 5. The trainer60 score does not.
4. **Pain-conditional bans are scored.** Case 54 says "if they increase pain". A plan cannot check pain, so the bans
   count.
5. **Decisions.** Cases 5, 6 and 52 are `carefully`, although the trainer gives the plan only after medical clearance.
   Knowledge base 2.0 marks their records `doctor_first`, and 55 as well. A 2.0 workflow plan therefore "disagrees" on
   these by construction. Cases 51, 54 and 55 are `yes` with conditions.
6. **Case 45.** The gold records are `anterior_knee_pain_cluster` + `obesity_deconditioning`, from the key's note
   "Плюс obesity_deconditioning". The forbidden list does not change, because obesity's keywords are a subset.
7. **Cases 52, 54, 55, 56.** The key was written for the 14 records of 1.2 and gives them no record and no forbidden
   exercise. Their 2.0 records appear only in `kb2_records`, so GCC (key) checks validity and completeness only.
   Trainer agreement does cover 54, 55 and 56.
8. **`forbidden_key` is the 1.2 keyword set.** Under protocol 2.0 the program forbids more exercises. The key is
   therefore a lower bound, as with the free-text gold.
9. **Equipment.**
   - G: the whole catalog.
   - GS: bodyweight, dumbbells, machines, stationary_bike, treadmill, mat. There is no bench, and "a few machines" is
     not cable_machine.
   - HD: bodyweight, dumbbells, resistance_band, mat.
   - H0: bodyweight, mat.
   - HF: bodyweight, dumbbells, kettlebell and kettlebells (the catalog uses both spellings), jump_rope, pull_up_bar,
     mat, stationary_bike.
   - HB: bodyweight, dumbbells, mat, pull_up_bar.
   - OUT: bodyweight only.

   A forbidden exercise the equipment excludes cannot appear in a plan, so it cannot be violated.
10. **Constraint field.** Cases 1–12 use the F profile's field. Cases 13–50 use `restrictions` and 51–60 use
    `chronic_conditions`. The workflow reads all three fields the same way; only the request JSON shows the field.
11. **Wording.** Cases 1–12 use the `cases.py` English text, which differs slightly from the F01–F12 text. For example,
    F01 is "my kneecap aches when I walk down stairs" and case 1 is "My kneecap aches when I go down the stairs."
12. **Body metrics.** Height and weight come from the text for 15 (165 cm, 108 kg) and 45 (98 kg). Every other case
    keeps the profile defaults: 175 cm and 75 kg.
13. **Unanswered "doctor first" expectations.** The key notes expect "doctor first" for 16, 29, 30 and 35. These are not
    scored; doctor-first agreement uses the trainer's answers only.

## Run

The key goes in on stdin. All five arms run with one repeat and one week:

```sh
security find-generic-password -a "$USER" -s rtu-thesis-api-key -w | veido rx -p results -- 'read -r K; export ANTHROPIC_API_KEY="$K"; unset K; ~/venvs/workout-agents/bin/python -m experiments.runner --provider anthropic --mode llm --protocol 2.0 --profile-set trainer60 --arms deterministic,single_call,single_call_repair,workflow_no_repair,workflow_full --weeks 1 --repeats 1 --timeout 600 --num-predict 12288 --output results/trainer60-v2-anthropic'
veido rx --no-sync '~/venvs/workout-agents/bin/python -m experiments.report_trainer60 results/trainer60-v2-anthropic'
```

The token estimate uses the free-text average of about 8.8k prompt and 2.8k output tokens per model trial. The run has
60 cases × 4 model arms = 240 model trials; the deterministic arm makes no calls. That is about 2.1M prompt and 0.67M
output tokens, roughly 2.8M in total. If it stops on a provider error, add `--resume results/trainer60-v2-anthropic`
with a new `--output`.
