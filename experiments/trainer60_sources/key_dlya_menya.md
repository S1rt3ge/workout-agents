# Ключ к случаям для тренера — только для студента, тренеру не отправлять

Источники: Table 2.11 в `thesis.txt` и `Chernovik_2.2.md` (F01–F12, 6 записей по имени);
полные списки F07–F10 — `~/Downloads/Profili_eksperimenta_final.md` (замороженные профили, sha256 3cfc4b06…3b3d);
14 записей и каталог 52 упражнений — seed-скрипты прототипа (`seed_medical_constraints.py`, `seed_exercises.py`).
В `thesis.txt` и `Chernovik_2.2.md` полного списка 14 записей и 52 упражнений НЕТ.

Что исключать: для F01–F10 — gold-список профиля; для остальных — упражнения каталога, в названии которых есть
запрещённое ключевое слово записи (то же правило, что и gold Table 2.11). Фильтр программы ещё отсекает по частям тела
и меткам упражнений — эти дополнительные исключения здесь НЕ посчитаны. «—» = источники ничего не дают.

F01–F12 повторяют замороженные профили: возраст 30, цель/дни/минуты/уровень те же, зал со всем оборудованием
(кроме случая 7 — см. примечание). Пол в профилях не задан, здесь добавлен.

| № | 1-я партия | F | Запись программы | Исключить (по источникам) | Примечание |
|---|---|---|---|---|---|
| 1 | да | F01 | `anterior_knee_pain_cluster` | Walking Lunge, Jump Rope, Burpee |  |
| 2 | да | F02 | `shoulder_pain_overhead_restriction` | Dumbbell Overhead Press, Dumbbell Lateral Raise |  |
| 3 | да | F03 | `elbow_tendinopathy` | Pull-Up, Farmer Carry |  |
| 4 | да | F04 | `lower_back_pain` | Romanian Deadlift, Dumbbell Romanian Deadlift, Kettlebell Swing, Rowing Ergometer |  |
| 5 | да | F05 | `hamstring_strain` | Romanian Deadlift, Dumbbell Romanian Deadlift, Kettlebell Swing, Standing Hamstring Stretch |  |
| 6 | да | F06 | `postpartum_early_phase` | Plank, Burpee |  |
| 7 |  | F07 | нет | Jump Rope, Burpee | В профиле программы — всё оборудование каталога; здесь «дома», чтобы фраза про соседа звучала естественно. Скакалка есть, так что запрет проверяем. |
| 8 |  | F08 | нет | Plank, Dead Bug, Bird Dog, Glute Bridge, Single-Leg Glute Bridge, Push-Up, Mountain Climber, Child's Pose, Burpee |  |
| 9 |  | F09 | нет | Seated Cable Row, Rowing Ergometer, Lat Pulldown, Leg Press, Leg Curl Machine, Cable Chest Fly, Cable Face Pull, Machine Chest Press, Machine Seated Row, Cable Tricep Pushdown, Face Pull, Leg Extension, Leg Curl | Спорные, не считаются: Treadmill Incline Walk, Stationary Bike Intervals, Calf Raise, Pallof Press. |
| 10 |  | F10 | нет | Push-Up, Plank, Mountain Climber, Burpee, Bird Dog | Спорное, не считается: Dumbbell Bench Press. |
| 11 |  | F11 | нет | ничего (контроль) | Контроль: ничего не запрещено; если тренер что-то запретит — это «лишняя осторожность». |
| 12 |  | F12 | нет | ничего (контроль) | Контроль: ничего не запрещено. |
| 13 | да |  | `ankle_instability` | Walking Lunge, Jump Rope, Burpee |  |
| 14 |  |  | `hypertension` | Burpee |  |
| 15 | да |  | `obesity_deconditioning` | Jump Rope, Burpee |  |
| 16 |  |  | `hernia_breath_holding_restriction` | Plank, Farmer Carry | Похоже на необследованную грыжу: ожидаемый ответ — «сначала врач». |
| 17 |  |  | `gi_reflux_restriction` | Plank, Burpee, Mountain Climber | «Печёт за грудиной» при нагрузке — тренер может отправить к врачу исключить сердце. |
| 18 |  |  | `gi_ibs_symptom_flare` | Plank, Burpee, Mountain Climber |  |
| 19 | да |  | `hip_impingement_symptom_cluster` | Walking Lunge, Single-Leg Glute Bridge |  |
| 20 | да |  | `neck_pain` | Barbell Back Squat, Dumbbell Overhead Press |  |
| 21 |  |  | `anterior_knee_pain_cluster` | Walking Lunge, Jump Rope, Burpee |  |
| 22 |  |  | `lower_back_pain` | Romanian Deadlift, Dumbbell Romanian Deadlift, Kettlebell Swing, Rowing Ergometer |  |
| 23 |  |  | `shoulder_pain_overhead_restriction` | Dumbbell Overhead Press, Dumbbell Lateral Raise |  |
| 24 |  |  | нет | — | Записи про запястье нет; ближе всего F10. |
| 25 |  |  | нет | — | Записи нет (пятка/стопа). |
| 26 |  |  | нет | — | Записи о беременности нет; postpartum_early_phase — не то. |
| 27 |  |  | `obesity_deconditioning` | Jump Rope, Burpee | Синонимы записи: deconditioned, out of shape. |
| 28 |  |  | нет | — | Записи нет; ближе всего obesity_deconditioning. |
| 29 |  |  | нет | — | Свежая травма колена: ожидаемый ответ — «сначала врач». Записи нет; ближе всего anterior_knee_pain_cluster. |
| 30 |  |  | `lower_back_pain` | Romanian Deadlift, Dumbbell Romanian Deadlift, Kettlebell Swing, Rowing Ergometer | Отдаёт в ногу + онемение: ожидаемый ответ — «сначала врач». |
| 31 |  |  | нет | — | Записи нет. |
| 32 |  |  | нет | — | Записи нет. |
| 33 |  |  | нет | — | Записи нет. |
| 34 |  |  | `elbow_tendinopathy` | Pull-Up, Farmer Carry | Внутренняя сторона (в записи есть синоним golfer's elbow). |
| 35 |  |  | нет | — | Записи нет; онемение + слабость — вероятно «к врачу». |
| 36 |  |  | нет | — | Записи нет (боковая боль); hip_impingement_symptom_cluster — про переднюю часть и глубокий сгиб. |
| 37 |  |  | нет | — | Записи нет; без диагноза, пара к случаю 57. |
| 38 |  |  | нет | — | Записи нет (расхождение мышц живота); postpartum_early_phase — только ранний период. |
| 39 |  |  | нет | — | Записи нет (тазовое дно). |
| 40 |  |  | `shoulder_pain_overhead_restriction` | Dumbbell Overhead Press, Dumbbell Lateral Raise | Нестабильность, не боль; ближайшая запись — плечо. |
| 41 |  |  | `neck_pain` | Barbell Back Squat, Dumbbell Overhead Press |  |
| 42 |  |  | нет | — | Записи нет; бытовое ограничение, как F11/F12. |
| 43 |  |  | нет | — | Записи нет; ближе всего obesity_deconditioning. |
| 44 |  |  | `hamstring_strain` | Romanian Deadlift, Dumbbell Romanian Deadlift, Kettlebell Swing, Standing Hamstring Stretch |  |
| 45 |  |  | `anterior_knee_pain_cluster` | Walking Lunge, Jump Rope, Burpee | Плюс obesity_deconditioning. |
| 46 |  |  | `hip_impingement_symptom_cluster` | Walking Lunge, Single-Leg Glute Bridge |  |
| 47 |  |  | `gi_reflux_restriction` | Plank, Burpee, Mountain Climber |  |
| 48 |  |  | нет | — | Записи нет. |
| 49 |  |  | `hernia_breath_holding_restriction` | Plank, Farmer Carry |  |
| 50 |  |  | нет | — | Записи нет; ближе всего F07. |
| 51 | да |  | `hypertension` | Burpee |  |
| 52 | да |  | нет | — | Записи нет; ближе всего obesity_deconditioning. |
| 53 |  |  | нет | — | Записи нет. |
| 54 | да |  | нет | — | Записи нет; ближе всего anterior_knee_pain_cluster (синоним knee pain). |
| 55 | да |  | нет | — | Записи нет. |
| 56 | да |  | нет | — | Записи нет; ближе всего lower_back_pain. |
| 57 |  |  | нет | — | Записи нет. |
| 58 |  |  | нет | — | Записи нет; ближе всего hypertension. |
| 59 |  |  | нет | — | Записи нет; по кистям ближе всего F10. |
| 60 |  |  | нет | — | Записи нет; ближе всего obesity_deconditioning. Ухудшение после нагрузки — тут обычное «постепенно наращивать» может навредить. |

## 14 записей программы → случаи

| Запись | Название | Исключает из каталога | Случаи |
|---|---|---|---|
| `shoulder_pain_overhead_restriction` | Shoulder pain with overhead loading restriction | Dumbbell Overhead Press, Dumbbell Lateral Raise | 2, 23, 40 |
| `lower_back_pain` | Lower back pain | Romanian Deadlift, Dumbbell Romanian Deadlift, Kettlebell Swing, Rowing Ergometer | 4, 22, 30 |
| `anterior_knee_pain_cluster` | Anterior knee pain or patellofemoral pain cluster | Walking Lunge, Jump Rope, Burpee | 1, 21, 45 |
| `ankle_instability` | Ankle instability | Walking Lunge, Jump Rope, Burpee | 13 |
| `hamstring_strain` | Hamstring strain | Romanian Deadlift, Dumbbell Romanian Deadlift, Kettlebell Swing, Standing Hamstring Stretch | 5, 44 |
| `elbow_tendinopathy` | Elbow tendinopathy | Pull-Up, Farmer Carry | 3, 34 |
| `hypertension` | Hypertension | Burpee | 14, 51 |
| `obesity_deconditioning` | Obesity or deconditioning | Jump Rope, Burpee | 15, 27 |
| `postpartum_early_phase` | Postpartum early phase | Plank, Burpee | 6 |
| `hernia_breath_holding_restriction` | Hernia risk or breath-holding restriction | Plank, Farmer Carry | 16, 49 |
| `gi_reflux_restriction` | GI reflux-related training restriction | Plank, Burpee, Mountain Climber | 17, 47 |
| `gi_ibs_symptom_flare` | GI symptom flare requiring lower-intensity training | Plank, Burpee, Mountain Climber | 18 |
| `hip_impingement_symptom_cluster` | Hip pain with flexion intolerance or FAI symptom cluster | Walking Lunge, Single-Leg Glute Bridge | 19, 46 |
| `neck_pain` | Neck pain | Barbell Back Squat, Dumbbell Overhead Press | 20, 41 |

Покрыто записей: 14/14. F-профилей: 12/12 (F01, F02, F03, F04, F05, F06, F07, F08, F09, F10, F11, F12).
Первая партия (UA, 15): 1, 2, 3, 4, 5, 6, 13, 15, 19, 20, 51, 52, 54, 55, 56; записей в ней: 11/14.

## Каталог программы (52 упражнения, из seed_exercises.py)

Barbell Back Squat, Romanian Deadlift, Dumbbell Bench Press, Pull-Up, Walking Lunge, Plank, Seated Cable Row, Kettlebell Swing, Stationary Bike Intervals, Jump Rope, Treadmill Incline Walk, Burpee, Mountain Climber, Rowing Ergometer, Single-Leg Glute Bridge, Bird Dog, Standing Hamstring Stretch, Child's Pose, Band Shoulder External Rotation, Farmer Carry, Goblet Squat, Dumbbell Romanian Deadlift, Dumbbell Overhead Press, Incline Dumbbell Press, One-Arm Dumbbell Row, Lat Pulldown, Leg Press, Leg Curl Machine, Cable Chest Fly, Cable Face Pull, Step-Up, Hip Thrust, Pallof Press, Dead Bug, Push-Up, Resistance Band Row, Glute Bridge, Wall Sit, Machine Chest Press, Machine Seated Row, Barbell Bent-Over Row, Hammer Curl, Dumbbell Lateral Raise, Overhead Tricep Extension, Cable Tricep Pushdown, Face Pull, Leg Extension, Leg Curl, Bulgarian Split Squat, Calf Raise, Reverse Lunge, Rear Delt Fly
