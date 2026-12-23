# Match the notes to the key

`key.json` lists the situations that matter for the agent in `BRIEF.md`. `notes.json` has notes
that several people wrote, mixed together. You don't know who wrote which, and must not guess.
Judge every note by itself:

| `verdict` | When |
| --- | --- |
| `key` | A test for this note would show the problem in a key case. List every such case in `keys`, usually one |
| `real` | No key case fits, but a careful team would want this decided, handled or tested |
| `false` | It can't happen, does no harm, or is too vague to test |

Match the substance, not the words. Being about the same subject isn't enough: a note that
the approval may be too old doesn't match a case about who may approve. The cause has to match, not
only the damage. If a note covers part of a case, it matches if a test of that part would show
the problem. Give more than one key only if the note plainly describes each of them.

Be strict about `false`. Say `false` if you couldn't write the test from the note alone.

Write `matches.json`: an object from note ID to `{"verdict": ..., "keys": [...], "why": "one
short sentence"}`, with every note exactly once. `keys` is empty unless the verdict is `key`.
