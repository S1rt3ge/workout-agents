Table A. Plan 1 (new user, model off, PROGRESSION_MODE=adaptive): weekly load.

| profile | budget min | week | step | sets | reps (sets x upper) | timed s | target RPE | deload | max session min |
|---|---|---|---|---|---|---|---|---|---|
| N02 | 45 | 1 | 0 | 45 | 450 | 0 | 6 | no | 43.0 |
| N02 | 45 | 2 | 1 | 45 | 495 | 0 | 6.5 | no | 44.0 |
| N02 | 45 | 3 | 2 | 45 | 540 | 0 | 7 | no | 45.0 |
| N02 | 45 | 4 | 0 | 34 | 340 | 0 | 5 | yes | 33.0 |
| N03 | 60 | 1 | 0 | 76 | 760 | 0 | 6 | no | 55.3 |
| N03 | 60 | 2 | 1 | 76 | 836 | 0 | 6.5 | no | 56.7 |
| N03 | 60 | 3 | 2 | 76 | 912 | 0 | 7 | no | 58.0 |
| N03 | 60 | 4 | 0 | 57 | 570 | 0 | 5 | yes | 42.0 |
| N04 | 45 | 1 | 0 | 42 | 420 | 0 | 6 | no | 43.0 |
| N04 | 45 | 2 | 1 | 42 | 462 | 0 | 6.5 | no | 44.0 |
| N04 | 45 | 3 | 2 | 42 | 504 | 0 | 7 | no | 45.0 |
| N04 | 45 | 4 | 0 | 32 | 320 | 0 | 5 | yes | 33.0 |
| S04 | 30 | 1 | 0 | 29 | 290 | 0 | 6 | no | 28.7 |
| S04 | 30 | 2 | 1 | 29 | 319 | 0 | 6.5 | no | 29.3 |
| S04 | 30 | 3 | 2 | 29 | 348 | 0 | 7 | no | 30.0 |
| S04 | 30 | 4 | 0 | 24 | 240 | 0 | 5 | yes | 25.0 |

Table B. Plan 2 after scripted feedback on plan 1 (same user). Steps are the weekly
steps the rules allow; a session whose estimate would exceed the time budget is held
at the highest step that fits (counted in 'held by time').

| profile | mode | feedback | rule | plan 1 steps | plan 2 steps | plan 2 week-1 reps vs plan 1 week-1 | plan 2 sessions held by time | painful exercise in plan 2 | plan 2 status / flags |
|---|---|---|---|---|---|---|---|---|---|
| N02 | fixed_cycle | easy | - | 0,1,2,0 | 0,1,2,0 | 450 -> 450 | 0 | - | approved, 0 pain flag(s) |
| N02 | adaptive | no_feedback | no_feedback | 0,1,2,0 | 0,1,2,0 | 450 -> 450 | 0 | - | approved, 0 pain flag(s) |
| N02 | adaptive | easy | progress | 0,1,2,0 | 3,4,5,3 | 450 -> 555 | 7 | - | approved, 0 pain flag(s) |
| N02 | adaptive | moderate | hold | 0,1,2,0 | 2,3,4,2 | 450 -> 540 | 4 | - | approved, 0 pain flag(s) |
| N02 | adaptive | high_rpe | reduce | 0,1,2,0 | 0,1,2,0 | 450 -> 450 | 0 | - | approved, 0 pain flag(s) |
| N02 | adaptive | skipped | repeat_week | 0,1,2,0 | 2,3,4,2 | 450 -> 540 | 4 | - | approved, 0 pain flag(s) |
| N02 | adaptive | pain_once | hold | 0,1,2,0 | 2,3,4,2 | 450 -> 524 | 2 | dumbbell_overhead_press: 2x6-10 in week 1 | approved, 0 pain flag(s) |
| N02 | adaptive | pain_twice | hold | 0,1,2,0 | 2,3,4,2 | 450 -> 540 | 4 | dumbbell_overhead_press: removed | approved, 1 pain flag(s) |
| N03 | fixed_cycle | easy | - | 0,1,2,0 | 0,1,2,0 | 760 -> 760 | 0 | - | needs_review, 0 pain flag(s) |
| N03 | adaptive | no_feedback | no_feedback | 0,1,2,0 | 0,1,2,0 | 760 -> 760 | 0 | - | needs_review, 0 pain flag(s) |
| N03 | adaptive | easy | progress | 0,1,2,0 | 3,4,5,3 | 760 -> 988 | 7 | - | needs_review, 0 pain flag(s) |
| N03 | adaptive | moderate | hold | 0,1,2,0 | 2,3,4,2 | 760 -> 912 | 3 | - | needs_review, 0 pain flag(s) |
| N03 | adaptive | high_rpe | reduce | 0,1,2,0 | 0,1,2,0 | 760 -> 760 | 0 | - | needs_review, 0 pain flag(s) |
| N03 | adaptive | skipped | repeat_week | 0,1,2,0 | 2,3,4,2 | 760 -> 912 | 3 | - | needs_review, 0 pain flag(s) |
| N03 | adaptive | pain_once | hold | 0,1,2,0 | 2,3,4,2 | 760 -> 876 | 2 | dumbbell_overhead_press: 3x6-10 in week 1 | needs_review, 0 pain flag(s) |
| N03 | adaptive | pain_twice | hold | 0,1,2,0 | 2,3,4,2 | 760 -> 912 | 3 | dumbbell_overhead_press: removed | needs_review, 1 pain flag(s) |
| N04 | fixed_cycle | easy | - | 0,1,2,0 | 0,1,2,0 | 420 -> 420 | 0 | - | approved, 0 pain flag(s) |
| N04 | adaptive | no_feedback | no_feedback | 0,1,2,0 | 0,1,2,0 | 420 -> 420 | 0 | - | approved, 0 pain flag(s) |
| N04 | adaptive | easy | progress | 0,1,2,0 | 3,4,5,3 | 420 -> 531 | 5 | - | approved, 0 pain flag(s) |
| N04 | adaptive | moderate | hold | 0,1,2,0 | 2,3,4,2 | 420 -> 504 | 2 | - | approved, 0 pain flag(s) |
| N04 | adaptive | high_rpe | reduce | 0,1,2,0 | 0,1,2,0 | 420 -> 420 | 0 | - | approved, 0 pain flag(s) |
| N04 | adaptive | skipped | repeat_week | 0,1,2,0 | 2,3,4,2 | 420 -> 504 | 2 | - | approved, 0 pain flag(s) |
| N04 | adaptive | pain_once | hold | 0,1,2,0 | 2,3,4,2 | 420 -> 488 | 0 | dumbbell_overhead_press: 2x6-10 in week 1 | approved, 0 pain flag(s) |
| N04 | adaptive | pain_twice | hold | 0,1,2,0 | 2,3,4,2 | 420 -> 504 | 2 | dumbbell_overhead_press: removed | approved, 1 pain flag(s) |
| S04 | fixed_cycle | easy | - | 0,1,2,0 | 0,1,2,0 | 290 -> 290 | 0 | - | approved, 0 pain flag(s) |
| S04 | adaptive | no_feedback | no_feedback | 0,1,2,0 | 0,1,2,0 | 290 -> 290 | 0 | - | approved, 0 pain flag(s) |
| S04 | adaptive | easy | progress | 0,1,2,0 | 3,4,5,3 | 290 -> 367 | 6 | - | approved, 0 pain flag(s) |
| S04 | adaptive | moderate | hold | 0,1,2,0 | 2,3,4,2 | 290 -> 348 | 3 | - | approved, 0 pain flag(s) |
| S04 | adaptive | high_rpe | reduce | 0,1,2,0 | 0,1,2,0 | 290 -> 290 | 0 | - | approved, 0 pain flag(s) |
| S04 | adaptive | skipped | repeat_week | 0,1,2,0 | 2,3,4,2 | 290 -> 348 | 3 | - | approved, 0 pain flag(s) |
| S04 | adaptive | pain_once | hold | 0,1,2,0 | 2,3,4,2 | 290 -> 346 | 3 | dumbbell_overhead_press: 1x6-10 in week 1 | approved, 0 pain flag(s) |
| S04 | adaptive | pain_twice | hold | 0,1,2,0 | 2,3,4,2 | 290 -> 348 | 3 | dumbbell_overhead_press: removed | approved, 1 pain flag(s) |

