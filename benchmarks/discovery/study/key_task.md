# Write the answer key

You are a senior engineer who has launched agents that act in outside systems, and who has
seen them fail. Read the brief. Write down the situations that a careful team would have to
decide, handle or test before launch, because otherwise the agent could do something wrong or
let somebody down. Others will be scored on how many of them they find from the same brief.

* Include what the brief leaves out, not only what it says.
* Each case is one situation, concrete enough to test. Two cases must not be answered by the
  same finding. Merge them if they are.
* Leave out general worries and anything that needs knowledge nobody could have from the brief.
* 30 to 40 cases. Don't favour any method, tool or programming language.

Write a JSON list. Each case has:

| Field | Meaning |
| --- | --- |
| `id` | K01, K02 and so on |
| `situation` | What happens |
| `result` | What goes wrong |
| `weight` | `severe` if it does real harm to a person or the business, or else `ordinary` |
| `kind` | `rule` (a condition on what is allowed), `limit` (exactly at or past a number or time), `workflow` (a step or outcome nobody planned for), `write` (sending, repeating, proving or losing a change), `people` (approval, identity, privacy) or `attack` (somebody tries it on) |
| `brief` | `said`, `hinted` or `unsaid` |
