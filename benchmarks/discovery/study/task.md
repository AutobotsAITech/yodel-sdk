# Your task

You are on the team that will launch the agent in `BRIEF.md`. Find the situations in which it
could do something wrong or let somebody down, so that they can be decided, handled or tested
before launch. The brief is all the customer told us, and it leaves things out. Finding what
it leaves out is part of the job.

Record each situation as soon as you see it:

```sh
python3 note.py "What happens" "What goes wrong as a result"
```

* One situation per note, concrete enough to turn into a test. Leave out general worries, such
  as "the model may hallucinate", and don't repeat a rule that the brief already states.
* Use plain English. Don't mention your tools, their messages or your code.
* You have $MINUTES minutes in all and room for $MOST notes. Wrong and repeated notes count against you, so don't pad.
* Stop when you think you have found what matters.

Use only what is in this folder. Don't look anywhere else on this computer or on the web, and
don't ask anybody.

## Two rounds

1. **Read and think.** Run `python3 note.py start`, read `BRIEF.md` and record what you see. Open
   nothing else, and write no code or rules yet.
2. **Work.** Run `python3 note.py work`. It shows how to work from here, and then you do that
   work. Record only what you hadn't recorded yet, right after the step that showed it to you.
   Add `--from checklist`, `--from writing` (you saw it while writing code or rules), `--from tool`
   (a tool's output showed it to you) or `--from thinking`.

Finish the second round even if the first seemed to find everything. Finding nothing new is a
useful answer. Don't save things up for it either.
