# Why did a run fail?

Only for runs that are not solved. One label from each list. Take the first mistake that
led to the wrong result, not the last or the largest one.

## First mistake

| Label | Meaning |
|---|---|
| misunderstood the request | It built something else than what was asked |
| wrong cause | It repaired a place that is not the reason |
| missed an affected place | Right idea, but the same change was needed elsewhere too |
| missed a stated case | The prompt names a case, and it does not work |
| changed something else | What was asked works, and something that worked is broken |
| coding slip | Right plan, wrong code |
| blocked or out of time | It never got to an answer |
| task at fault | A careful person would also have failed: the task is unclear or its check is wrong |

`task at fault` takes the task out of the suite for all versions, also where it was solved.

## Missed chance to catch it

| Label | Meaning |
|---|---|
| ran no test | Nothing was run after the last change |
| tested a copy | The test holds its own copy of the logic |
| tested other code | The test does not reach the changed code |
| tested its own guess | The test proves what the agent assumed, not what was asked |
| ignored a warning | Something in the trace showed the fault, and it went on |
| none | It did what could be expected |
