<!-- translation-of: docs/explanation/lab_canon_units.md sha256:3ed2e62a4744 -->
<!-- Machine translation by doc_agent --translate-intent; regenerated with the Russian page, do not edit by hand. -->

**English** · [Русский](lab_canon_units.md)

# Lab Test Dictionary: Names and Units of Canon — Why the System Needs a Common Language for Lab Reports

## What Changed

First version of this section.

**Updated:** 2026-12-21


## Why It Exists

Imagine you have spent years keeping a notebook of your lab results — and then you notice that one laboratory calls a marker "Glucose", another calls it "Blood Glucose", a third calls it "GLU (serum)", and a fourth even measures it in different units. If you simply pile all those strings into one table, you get a mess: the system will see a "spike" where there is none, or conversely miss a real change.

This is exactly what happens when lab reports arrive from different countries and laboratories. The same measurement appears under different names and on different scales. And similar-sounding names sometimes hide fundamentally different things — and mixing them is not allowed.

The lab test dictionary exists so that every marker in your history has one home: one name, one specimen type, one scale. Only then does a series of numbers over time mean anything.

## What It Does, in Plain Words

When a new lab report enters the system, the dictionary looks at each line and asks three questions.

**Is this name familiar?** If a line is called something the dictionary has never seen, it does not go into your history automatically. It stops and waits until a person looks at it and decides what to do with it. Meanwhile, the other lines from the same report continue to be processed — one unfamiliar entry does not block everything else. Once a person resolves a new spelling, the dictionary remembers it — and next time a report like that will pass on its own.

**Are the units correct?** Every marker in your history already has its own scale — the one in which the first data point arrived. If a new value arrived in a different scale and the dictionary knows how to convert it, it will convert it. If it does not know how — that data point also goes to review rather than breaking the series. The first data point for a marker that has no history is simply recorded as-is: there is nothing to compare it against yet.

**Have similar but different things been mixed up?** Some names sound almost identical but measure different things. Blood urea nitrogen and urea are not the same thing. Active vitamin B12 and total vitamin B12 are not the same thing. The dictionary ensures that such markers never end up in the same series.

All of this together means one thing: only those data points whose cleanliness the system is confident in enter your history. The rest wait in a queue rather than quietly distorting the picture.

## Honestly Stating Its Limits

It is important not to gloss over this.

**A single unified dictionary is not yet closed.** By design, everything concerning marker names and unit conversion should be resolved in only one place — the dictionary. Other parts of the system — promote, nightly sensors, reports — should refer to it rather than keeping their own lists of names or conversion multipliers. This rule has been stated and recorded as a goal, but as of today it has not yet been achieved. This is an open limit, not a ready guarantee. Until it is closed, it cannot be ruled out that somewhere in the system a name or unit is interpreted slightly differently than in the dictionary.

The other properties described here — stopping unfamiliar lines, converting units according to a marker's history, protection against mixing similar analytes — hold and are confirmed by tests. But "holds" and "verified under any conditions" are different claims. The system is live, lab reports can be unexpected, and new spellings will keep appearing.

## Where This Lives in the System

The dictionary logic lives in the file **`lab_canon.py`** — that is where the rules for normalising names and converting units are defined. The intentions and boundaries of the subsystem are described in **`subsystem_intent.yaml`** — this is a declaration of what the system promises to do and what it does not promise. If you want to understand why a specific line in a report stopped or how the system decided that two names refer to the same thing, that is where to look.
