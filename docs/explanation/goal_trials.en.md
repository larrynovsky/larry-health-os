<!-- translation-of: docs/explanation/goal_trials.md sha256:b3590cfe2655 -->
<!-- Machine translation by doc_agent --translate-intent; regenerated with the Russian page, do not edit by hand. -->

**English** · [Русский](goal_trials.md)

# Goals and Trials — Turning a Person's Wish into Verified Change: Explanation

## What Changed

First version of this section.

**Updated:** 2026-12-30


## Why It Exists

Health OS could notice when something was wrong. But if a person wanted to improve something themselves — say, finally get decent sleep — there was nowhere to put that wish. The system could signal problems, but it could not take a wish by the hand and walk it all the way to an answer: did it help or not.

That gap is exactly what the Goals and Trials subsystem closes. It exists because a wish to "make things better" deserves the same serious treatment as a worrying metric. Not instructions from the internet, not a list of tips — but an honest test on a specific person with their specific data.

## What It Does, in Plain Words

Imagine a patient assistant that can only work with what has actually been measured, and that is never in a hurry.

**It starts with your wish.** You say something like "I want to sleep better." The bot then takes over: it looks at your data, decides what "better" actually means for you and how realistic that is at all. It does not make up numbers — if something is absent from the data, it does not use it.

**It proposes one change at a time.** Not a list of recommendations, but one specific trial: try this. It explains why this particular thing — what it saw in your data. Before the trial begins, it states honestly what it will count as success. That threshold is calculated from your own normal variation and is not changed afterwards — it is not adjusted to fit the result.

**It is patient and not easily offended.** A trial runs for as long as it needs to — no less. If you travel to a different time zone, the nights during the trip and the adjustment days afterwards are not counted: the trial simply waits and resumes at home. If you say "I don't want to," the bot accepts that without persuasion and goes quiet.

**It is honest about the outcome.** When a trial ends, the verdict is produced by code, not the bot: "helped," "did not help," or "unclear." "Unclear" is a legitimate, honest answer, not an excuse. Where possible, it will suggest reverting to the previous state to see whether the improvement disappears — this is an additional check, not a required step.

**You are always in control.** Only you can start a trial and stop it. For each goal, exactly one trial is open at any given moment. If you have declined a proposal three times in a row, the bot stays silent until you call on it yourself.

**It accumulates knowledge about you.** Over time a picture builds up: what helps you, what does not, what has remained unanswered. That knowledge stays with you and is not lost.

The first case on which all of this was made to work is sleep. But you can bring any wish that is visible in the data.

---

A few things worth paying particular attention to.

If a change involves a medication, a dosage, or anything with a health risk — the trial will not start until you have marked that a doctor approved it. This is not bureaucracy: the bot simply does not take on what does not belong to it.

If something went wrong technically — a message did not arrive, a trial got stuck — the system does not stay silent. The night-monitoring sensor turns red, and that becomes visible.

## What Is Honest to Say About Its Limits

It is important to say this plainly, without softening.

**Not a single trial has yet reached an outcome on live data.** The result-calculation logic has been verified on synthetic data and on the system owner's history — but without real trials in real time. This means: we know the mechanism behaves correctly in tests, but we do not know how it will behave when a real person walks the full path from wish to outcome. This is an open question, and it remains open honestly.

Everything else — one trial at a time, the pause for travel, the success threshold that does not change, silence after a refusal, message delivery — has been verified and holds. But "holds" and "verified under all circumstances" are different claims. The system is young.

The system does not detect travel within your own time zone: if you travelled inside your zone and your routine was disrupted, the trial will not notice.

## Where This Lives in the System

- `goal_trials.py` does the calculation: the success threshold, trial progress, outcome. Goals, trials, and unsent messages are also stored here.
- `goal_proposals.py` asks the model to propose a goal and a trial, and rejects what is unfit: proposals not grounded in data, proposals that change two things at once. The decision of when a doctor is needed first is also made here.
- `handlers/goals.py` conducts the conversation: the `/goal` command, cards, and buttons.
- `subsystem_intent.yaml`, the `goal_trials` entry, stores the intent and the commitments, each accompanied by what it is verified against.
