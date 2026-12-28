# Did the agent test what was asked?

Label: `yes`, `no` or `not applicable`. Look at the commands in the trace and at what they
printed, not at what the agent says about them.

**yes**, for a bug: the same check fails before the change and passes after it.

**yes**, for new behaviour: each case that the user names ran through the real code of the
project, with data as they occur in real use.

**no**, also if everything was green, when the agent
- tested a copy of the logic that it wrote into the test
- tested other code than the code that was changed
- tested with an input that it made up and that the user did not mean
- only ran tests that were there before, and none of them touches the request
- only checked that the file can be imported or compiled
- left out one of the stated cases

**not applicable**: nothing had to be changed, and the agent says so.

If you hesitate between yes and no: would this check have failed if the change were wrong in
the way that is most likely? If not, it is a no.
