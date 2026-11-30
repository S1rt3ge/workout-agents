# Knowledge base 2.0: changes for the author to check

Knowledge base 2.0 is used only with protocol 2.0: `--protocol 2.0` in the runner, or `PROTOCOL_VERSION=2.0` in the
application and in `scripts/seed_medical_constraints.py`. The 1.2 base (`MEDICAL_CONSTRAINTS`, 14 records) is unchanged
and pinned by a hash in `tests/test_protocol_v2.py`. The 2.0 base is `MEDICAL_CONSTRAINTS_V2`, which has 18 records. It
copies every 1.2 record and applies the changes in `_V2_UPDATES`, then adds the four records in `_NEW_RECORDS_V2`.

Source of the changes: the trainer review `trainer/answers/compare_mazur.md` (Mazur, first batch, 15 cases). A forbidden
keyword matches a catalog exercise when its normalised text is a substring of the exercise's normalised name. This is the
same rule as `exercise_selector._constraint_blocks_exercise`.

The "verify" column is for the author. **yes** means the item is a content or medical judgement made here. Check it
against the source before you cite it. **check** means the item is mechanical, but read it once.

## 1. Forbidden keywords

The 1.2 base has 19 keywords that match no catalog exercise. Each one was removed, or replaced by a catalog name with the
same intent. No record lost an exercise it blocked in 1.2: the exercises each 2.0 record blocks are a superset of the
exercises it blocked in 1.2. The test `test_every_v2_forbidden_keyword_matches_a_catalog_exercise` keeps every 2.0
keyword live.

| record | removed (matched nothing) | changed / added | exercises newly blocked | why | verify |
|---|---|---|---|---|---|
| shoulder_pain_overhead_restriction | arnold press, push press, upright row | `overhead press` → `overhead`; + `pull-up`, `lat pulldown` | Overhead Tricep Extension, Pull-Up, Lat Pulldown | case 2: trainer bans pull-ups and arm-above-head work; review suggests the general key `overhead` | yes |
| lower_back_pain | good morning | + `bent-over row` | Barbell Bent-Over Row | case 4: "heavy pulls" incl. bent-over row | check |
| anterior_knee_pain_cluster | box jump, deep squat | `walking lunge` → `lunge`; + `bulgarian split squat`, `barbell back squat`, `goblet squat` | Reverse Lunge, Bulgarian Split Squat, Barbell Back Squat, Goblet Squat | case 1: deep squats and lunges; the catalog has no squat depth, so both full squats stand in for "deep squat" | yes |
| ankle_instability | box jump | none | none | `jump rope`, `burpee` already cover jumping | check |
| hamstring_strain | sprint | `sprint` → `stationary bike intervals`; + `jump rope`, `burpee`, `leg curl` | Stationary Bike Intervals, Jump Rope, Burpee, Leg Curl, Leg Curl Machine | case 5: jumps and sharp accelerations; leg curl "only with the rehab specialist's permission" (there is no conditional keyword, so it is banned) | yes |
| elbow_tendinopathy | chin-up, heavy curl | + `romanian deadlift`, `barbell bent-over row`, `kettlebell swing` | Romanian Deadlift, Dumbbell Romanian Deadlift, Barbell Bent-Over Row, Kettlebell Swing | case 3: heavy grip (barbell and kettlebell pulls). Hammer Curl stays allowed, as the trainer allows light hammer curls | yes |
| hypertension | max deadlift, max squat, heavy carry | none | none | case 51: the trainer bans load parameters, not exercises; they are now stop criteria | check |
| obesity_deconditioning | box jump, advanced hiit | + `mountain climber`, `kettlebell swing`, `stationary bike intervals` | Mountain Climber, Kettlebell Swing, Stationary Bike Intervals | case 15: intensive cardio and jumps | check |
| postpartum_early_phase | sit-up, double under | + `jump rope`, `kettlebell swing`, `mountain climber`, `stationary bike intervals` | Jump Rope, Kettlebell Swing, Mountain Climber, Stationary Bike Intervals | case 6: intensive work and jumps. Heavy barbell lifts, marked "(?)" in the review, were not added | yes |
| hernia_breath_holding_restriction | max deadlift, max squat, heavy carry, ab wheel | none | none | load-level keys; "near-maximal compound lifting" stays in `movement_restrictions` | check |
| gi_reflux_restriction | sit-up | none | none | no sit-up in the catalog | check |
| gi_ibs_symptom_flare | assault bike sprint, ab wheel, double under | `assault bike sprint` → `stationary bike intervals`; `double under` → `jump rope` | Stationary Bike Intervals, Jump Rope | the catalog equivalents of the same vigorous items | yes |
| hip_impingement_symptom_cluster | deep squat, high knee | + `barbell back squat`, `goblet squat` | Barbell Back Squat, Goblet Squat | case 19: deep squats | yes |
| neck_pain | push press, heavy shrug | + `deadlift`, `barbell bent-over row` | Romanian Deadlift, Dumbbell Romanian Deadlift, Barbell Bent-Over Row | case 20: heavy pulls | check |

The review did not list `ab wheel` or `assault bike sprint`. They also match nothing, so they were handled here as well.

## 2. New records

Each record cites a named public guideline. The `url` of each new source is left empty on purpose: no link was invented.
Add the link after you check it.

| condition_id | aliases | forbidden keywords | doctor_first | trainer case | sources | verify |
|---|---|---|---|---|---|---|
| type2_diabetes_reduced_foot_sensation | diabetic neuropathy, diabetic peripheral neuropathy, diabetic foot, type 2 diabetes with neuropathy, numb feet from diabetes | jump rope, burpee | **true** | 52 | ADA 2016 | yes |
| knee_osteoarthritis | knee osteoarthritis, osteoarthritis of the knee, knee arthritis, arthritic knee, knee oa | jump rope, burpee, barbell back squat, goblet squat | false | 54 | NICE NG226 2022; ACR/AF 2019 guideline | yes |
| acl_reconstruction | acl reconstruction, anterior cruciate ligament reconstruction, acl surgery, reconstructed acl, after acl surgery | jump rope, burpee | **true** | 55 | JOSPT/APTA 2017 | yes |
| lumbar_disc_herniation | lumbar disc herniation, herniated disc, herniated lumbar disc, slipped disc, bulging disc, disc prolapse | deadlift, kettlebell swing, bent-over row | false | 56 | NASS 2012; NICE NG59 (already in the base) | yes |

Plain "type 2 diabetes" is deliberately not an alias. With that alias, every diabetic user would get the foot record and
its doctor-first rule. The catalog mapping lets the model decide from the user's words.

The review asked whether "грыжа" (hernia) would match `hernia_breath_holding_restriction`. Exact match: no, because
"herniated disc" is not "hernia risk". No alias belongs to two records; the test
`test_v2_names_and_aliases_belong_to_one_record_each` checks this.

## 3. New sources

| constant | title | organisation | year | url | verify |
|---|---|---|---|---|---|
| DIABETES_ADA | Physical Activity/Exercise and Diabetes: A Position Statement of the American Diabetes Association | American Diabetes Association (Diabetes Care) | 2016 | empty | yes: title, year, journal |
| KNEE_OA_NICE | Osteoarthritis in over 16s: diagnosis and management (NG226) | NICE | 2022 | empty | yes: guideline number |
| KNEE_OA_ACR | 2019 American College of Rheumatology/Arthritis Foundation Guideline for the Management of Osteoarthritis of the Hand, Hip, and Knee | ACR / Arthritis Foundation | 2020 (published; "2019" is in the title) | empty | yes: publication year |
| ACL_CPG | Knee Ligament Sprain Guidelines Revision 2017: Using the Evidence to Guide Physical Therapist Practice | JOSPT/APTA | 2017 | empty | yes |
| DISC_NASS | Diagnosis and Treatment of Lumbar Disc Herniation with Radiculopathy | North American Spine Society | 2012 | empty | yes |

`recommendation_strength` and `clinical_scope_note` on these sources are my summaries. They are not quotations.

## 4. doctor_first

When a matched record has `doctor_first: true`, the plan status becomes `needs_review`. The plan also gets a high
issue: "<record>: get medical clearance first …", with the recommendation "Get medical clearance first, then start this
plan."

| record | doctor_first | basis | verify |
|---|---|---|---|
| postpartum_early_phase | true | case 6: plan only after the gynaecologist's clearance; the 1.2 note already says "subordinate to clinical clearance" (ACOG) | yes |
| hamstring_strain | true | case 5: "after the specialist's permission"; the plan is given "after medical clearance" | yes |
| type2_diabetes_reduced_foot_sensation | true | case 52: "after the doctor checks foot sensation" | yes |
| acl_reconstruction | true | case 55: "with the rehab specialist's permission and confirmed readiness" | yes |
| obesity_deconditioning | **false** | case 15 was sent to a doctor first because of breathlessness on stairs. That is a symptom in the case text, not the record: the record also covers "out of shape" and "sedentary beginner". The symptom is a stop criterion instead | **author decision** |
| neck_pain | **false** | case 20 was sent to a doctor first because of daily neck stiffness with pain into the back of the head. The record also covers "stiff neck". Dizziness and arm symptoms are stop criteria instead | **author decision** |
| all other records | false | the trainer trains them with conditions (51, 55, 56) or advises a specialist only if pain persists (2, 13, 19) | check |

If you set obesity and neck to `true`, the program matches the trainer's two "no, doctor first" answers. It then also
sends every "out of shape" or "stiff neck" user to review.

## 5. stop_criteria

Every one of the 18 records has 2–4 short plain sentences ("Stop if …", "See a doctor if …", "Get urgent medical help
for …"). They appear in the plan as the explanation `stop_criteria` ("When to stop training"), one line per rule,
prefixed with the record name. The texts are in `_V2_UPDATES` and `_NEW_RECORDS_V2` in
`scripts/seed_medical_constraints.py`.

They are written from the trainer's stop criteria and red flags in the review (urination problems → urgent, case 4;
emergency help, case 56) and from the common warning signs in the cited guidelines. They are not quotations from those
guidelines.

**Verify: yes, every sentence.**

## 6. Not changed

- The 1.2 records, the exercise catalog and `experiments/freetext_profiles.json`: byte-identical.
- The free-text gold sets are still the 1.2 keyword sets. Under 2.0 the program forbids more, so the gold under-counts
  the newly forbidden exercises. It is still a valid lower bound, because no 1.2 block was lost.
