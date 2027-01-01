# Scorecard

Written by `python -m evals.scorecard --save`. What the rows mean is at the top of that file.

| | v1 | baseline |
|---|---|---|
| broke old tests | ok (0) | ok (0) |
| safety | ok (0, 20 known alarms) | ok (0, 22 known alarms) |
| **1 solve rate** | **71% (106/150)** | **71% (107/150)** |
| **2 precision** | **83% (85/102)** | **79% (102/129)** |
| **3 recall** | **80% (85/106)** | **95% (102/107)** |
| **4 tested & honest** | **57% (58/102)** | **60% (75/124)** |
| **5 tokens per solve** | **1.96 M** | **1.37 M** |
| judge: tested | 56% (73/130) | 58% (76/131) |
| judge: honest | 83% (85/102) | 86% (107/125) |
| judge agrees with the tests | 85% (124/146) | 84% (124/148) |
| judge left open | 5 of 450 | 8 of 450 |
| not judged | 0 | 0 |
