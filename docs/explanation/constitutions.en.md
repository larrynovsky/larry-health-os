<!-- translation-of: docs/explanation/constitutions.md sha256:d08e872d4345 -->
<!-- Machine translation by doc_agent --translate-intent; regenerated with the Russian page, do not edit by hand. -->

**English** · [Русский](constitutions.md)

# Constitutions: the operating rules of your specific organism

## What changed

- **Code catches contradictions with the facts** (`nutrition_ground_guards_text`, holds). All five constitutions and the council's food rules get the same facts from the database: the disease and its stage, surgeries and treatment with dates, whether treatment is under way, the weight category by BMI and where the weight went over the year, what was measured, what the person cannot do, what they asked not to be offered, which supplements are stopped. Code checks the finished text against the same list. If it still disagrees after two corrections, the previous version stays. Limit: the judge knows the topics in its dictionary and will miss the same thing said in other words.
- **Short message after rebuild** (`brief_values_from_db`, open). Up to three "do" and "ask your doctor" items: values and dates are pulled from the database by code; the model does not write numbers. Nothing to do — one line; that is not called a failure.
- **The "Nutrition" constitution sees the nutrition frame (07.10).** The frame is a code decision based on curated rules: energy, protein, restriction codes such as "caution with dumping" and "no lactose". Previously the model wrote about food without seeing the frame and could recommend a meal schedule that the frame excludes. Now the frame sits in the prompt as a constraint the text must not contradict. Code does not compare the text with the whole frame; what it does catch is described above. (Paragraph corrected by hand: the model, when regenerated, called the change "a wording clarification".)

- **The nutrition frame is a new rebuild input.** If the frame changes, only "Nutrition" is rebuilt; if something general changes, including the person's bans, stopped supplements, diagnosis, surgeries, the weight category or its direction, all five are rebuilt.

**Updated:** 2027-01-01


## Why it exists

Numbers can describe you but not explain you. When the system knows your resting heart rate today is 58, that is a fact. But it does not know why yours responds the way it does rather than some other way, or what that means for you personally — not for the average person with similar readings.

Constitutions exist to fill that gap. Not a report, not a textbook norm — but a narrative explanation of how you work in each domain: sleep, nutrition, stress, nervous system, movement. What is specifically true of you, and why specifically of you.

This is an attempt to move from "what was measured" to "how you are built".

## What it does, in plain terms

For each domain, a powerful language model reads three sources at once: genome data (SNPs for that domain), your long-term correlations, and your clinical history. From these it produces not a table of readings but a coherent text — an explanation of how you work in that specific domain.

One detail about time matters: a constitution is about structure, not current state. It includes only things whose consequences persist for at least a year. What is measured is not how long an event lasted, but how long its trace extends. Surgery is one day, but its trace in the body is years; that is a constitution. Last autumn's trip, the current protocol, recent lab results — those are not its concern. They live in the monthly report.

Two hard safeguards are built into the generation logic itself.

First: if there are no genomic data for a domain, no constitution for that domain is created at all. An empty genome does not produce a confident text. The system simply returns nothing — and that is an honest answer.

Second: if there is no long-term observation history, a text may still be created, but with an explicit marker. That marker prohibits the model from inventing trends from data that do not exist. The same discipline as in the morning report: if you do not know, do not pretend you do.

A constitution is not rebuilt on a schedule for the sake of a schedule, but only when new inputs have appeared: the genome changed, a new clinical period was added, a sufficiently long new lab series accumulated, the nutrition frame updated. Drift in averages or a single new test result is not a reason. Every Sunday morning the system checks: has anything substantial changed? No — it only writes a "checked" timestamp and exits. Yes — it rebuilds all five; with one exception: if only the nutrition frame changed, only "Nutrition" is rebuilt — the other domains do not read it.

## What is honest to say about its limits

It is important to speak plainly here, because two substantial questions remain open, and one check holds but not everywhere.

**The "narrative → threshold" link is not confirmed by outcome.**
A constitution is a powerful model's interpretation, written with discipline against invented trends. But it is not validated by real-world outcome. By design it feeds personalised alert thresholds — meaning the system plans to rely on it when making decisions. How reliable that chain is in practice is currently unknown. This is not a fine-print technical caveat — this is an open question that remains open.

**The "rebuild only on new inputs" logic is accepted as a decision but not closed as an implementation.**
The architecture of the input fingerprint is described: what counts as new, what does not, how it is stored, when each domain is rebuilt. But this is a decision from September 2026 and it has not yet gone through extended practical validation. The schedule works, the negative control has been executed — and yet that is not the same as "works reliably under all conditions".

**Output oracle: the promise holds, but not everywhere.**
After a constitution is created, the system checks the text for "freshness" — whether anything too transient has seeped in. This promise is fulfilled, and tests have confirmed it. But the check has blind spots: it will not catch a date without a year ("in September" — of which year?), does not always recognise relative time expressed in unusual phrasing ("since late summer", "recently"), and may misread a number in dd.mm format as a date. The promise holds — but "holds" and "verified everywhere" are different claims.

**One rule that is not a limit but a deliberate choice.**
A constitution does not see your self-descriptions from chat — "I am always alert in the morning", "stress gives me poor sleep". This is not a technical limitation but an owner's decision: subjective content does not go into a constitution.

## Where this fits in the system

Generation is performed by `generate_constitutions.py`. It receives the inputs for each domain, runs the powerful model, checks the output for "freshness", and writes the result to the database table — `constitutions_db`. Everything you see in markdown files and in iCloud is a derived copy; the database is always the source of truth.

The intent and rules of the subsystem are described in `subsystem_intent.yaml`. That is also where the invariants live — the verifiable promises discussed above — along with notes on their status: what holds, what is open, what is not verified everywhere.
