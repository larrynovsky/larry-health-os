<!-- translation-of: docs/explanation/night_cycle.md sha256:f312f9188d22 -->
<!-- Machine translation by doc_agent --translate-intent; regenerated with the Russian page, do not edit by hand. -->

**English** · [Русский](night_cycle.md)

# Nightly Decision Pipeline: a Finding Gets a Name, a Class, and a Deadline

## What Changed

- **A non-answer no longer moves the deadline** (`agent_reply_is_not_a_result`, claim edit, owner decision 31.12; the invariant is open). Example: four nights in a row the agent wrote "not done, task not closed", and each note restarted the three days — the owner heard nothing. Now only a named obstacle moves the deadline: waiting for the owner, for an outside party, or for another thread. Each one counts once per task. Limit: the guard does not judge whether the obstacle is true. (This item was written by hand.)

- **A report card can also close without a fix, but it says so plainly** (`bug_card_closed_by_fix`, claim edit). Two cases: the cause was not established because reports from an old release carry no evidence — the card returns with the first report that has it; the model provider refused the installation's key — there is nothing for us to repair, and the person gets a line about it. (This item was written by hand.)

- **A failed source of findings becomes a finding itself, and thread dates are available without git** (`absence_of_events_is_a_finding`, claim edit). Example: since 30 September the "stalled thread" source had failed every night because the container has no git, and for 90 nights only a log line said so. Now the rollout puts the dates into the image, and a source that fails two nights in a row gets an engineering-queue card. No more than five thread questions are on the table at once. Limits: a source that ran and returned emptiness instead of the truth is not visible this way; the dates stand still while the rollout does. (This item was written by hand.)

- **Cards about a second person go to the DevOps agent** (`agent_reply_is_not_a_result`, claim fix, owner decision 27.12). The previous keyword-based filter has been removed along with its boundary.
- **An agent reply is not a result** (`agent_reply_is_not_a_result`, new invariant, open). Technical messages now go to the DevOps agent. Example: the agent replied "acknowledged" to a message about a broken check — the task stays open until its card is closed with a result; no reply or no news — the owner is notified. Limit: whether the fix was correct is not for the guard to judge — the next nightly check will see that. Open until the first week of live operation has passed. (This item was written by hand.)

- **Fifth closing author — "fixed"** (`decision_has_an_author`). A `/bug` report card can now be closed by a fix from the `bug_fixes.yaml` registry: this is neither the owner's word nor silence, so the author is recorded separately. It was present in the code since release v0.2.7; the registry has now caught up with the code. (This item was written by hand.)

- **A report card is closed by a fix; a recurrence is judged by the failure version** (`bug_card_closed_by_fix`, new invariant, holds). Example: the failure arrived from v0.2.6, the fix was released in v0.2.7 — card closed; the same failure arrived again from v0.2.6 — the card is not reopened, the old version is still running for that person; it arrived from v0.2.7 — the card is reopened, the fix did not work. Limit: failure version is carried only by reports from v0.2.7. (This item was written by hand.)

**Updated:** 2026-12-31


## Why It Exists

Imagine that every day you receive a message: "A pressure problem has been detected." Yesterday you got one too. And the day before. But you cannot tell — is this the same problem you already resolved, or a new one? Did you resolve anything at all? Who resolved it?

That is what the pipeline protects against. Without it, the stream of signals is just noise: every new signal looks like a new problem, old resolutions get lost, and after a month it is impossible to reconstruct what was done and by whom.

The pipeline gives every finding a stable identity: a name (one, permanent), a place (a card with a status), a class (who should resolve it), and a deadline (how long to wait before the system decides on its own — or defers to a person). Without this, findings cannot be managed: what has no name does not exist as a subject of decision.

## What It Does, in Plain Terms

At night the system collects everything that happened during the day: errors, warnings, and — separately — silence where there should be none (a project with no activity for a long time also becomes a finding).

Every finding is assigned a **name** — one name, for its entire lifecycle, from a single place. This is fundamental: if a name is stored in two places, sooner or later one copy will be closed while the second keeps ringing as if nothing was resolved.

The finding then receives a **class** — one of three:

- *The system fixes it on its own* — and does so that same night, without owner involvement.
- *Into the digest* — an engineering matter that a person will see once a week as a single line.
- *Owner decision* — the finding lands on the table: with a question phrased in human terms, a closed list of options, and the cost of each. If any of those three fields is missing, the card does not reach the table — it goes to the engineering queue with a note. The system does not pretend it has formulated things well when a card is missing fields.

While a card is on the table, a call comes once a day: not just "you have N questions," but each question — as a single line, with its human name, with the nearest deadline.

If the owner is silent for two weeks, the system may close the card by **default** — but only under very strict conditions: there is a specific action option, there is a rollback, there is a date, there is an assignee who has already carried out the action, the action is not irreversible, and it does not touch the owner's personal data. If even one condition is not met, the card waits for a person indefinitely. It is important to understand: "default" here is not something that happens on its own. Each card receives the right to close silently explicitly, individually. The baseline is: do not close.

Every closed decision has a recorded **author**: owner, default, thread closure, or system cycle. Without an author, "resolved" a month later looks like the owner's word — and that substitution is the most dangerous kind precisely because it is invisible.

The system cannot promote its own finding class: an autonomous cycle can only downgrade an action to "defer to owner," but can never resolve a medical question on its own. This is not a matter of the system's confidence — its confidence is not calibrated. This is a structural limit: promotion is simply impossible by design.

Four kinds of silent failures are especially dangerous here — and they all look like silence from the outside, while silence is a normal state in the system:

1. The system resolved a medical question on its own, without the right to do so.
2. A card was closed by default where a default should not exist.
3. One finding received two names in two places; one copy was closed — the second keeps calling.
4. A sensor stopped watching but did not say so — and "no errors" became indistinguishable from "I checked nothing."

Against the fourth: a separate rule — a sensor cannot be silent because of blindness. If it cannot see its subject, it must say so out loud. The sensor liveness check runs before data collection — otherwise the collection itself would make any reading appear "fresh" and hide the problem.

There is one more case in which a finding does not become an owner question: if the sensor simply cannot judge in this environment — for example, the system is running in a container and cannot see what exists only on the host machine. In that case it says so explicitly, and the finding goes into the weekly digest rather than onto the table.

The decision table does not forget what has been resolved. The number of cards only grows — keys are never deleted. If after a system migration there are suddenly fewer cards than were remembered, the table has lost its memory: in that case nothing is placed on the table, and the owner receives a single message about this instead of a list of questions.

## What to Honestly Say About Its Limits

All described commitments hold as of today. But "holds" and "verified everywhere" are different statements.

**Default resolves nothing in practice yet.** The default commitment is structured correctly, but the assignee registry is empty: as long as it contains not a single assignee with a test, default can only record a decision but not carry it out. This is named, not hidden.

**The bell is silent without a repair-session marker.** If the marker indicating that a repair session has been prepared is absent, the bell does not ring at all — including the case where the table has lost its memory. Cards are preserved in that case, but the owner does not learn about them.

**A missing finding can mean two different events.** If a finding existed yesterday and is gone today, it may mean the problem was fixed. It may also mean the check went silent on its own. There are separate liveness sensors against the second case, but there is no full guarantee. In addition, a check that does not run every day removes the card the following day — and the card's age resets on a recurrence.

**If both the table and the database disappear simultaneously, the protection is silent.** The system detects memory loss by comparing the table with the database. If both disappear together, there is nothing to compare, and no alert will fire.

**The system sees thread status but does not verify how it was set.** A thread is considered closed if the registry shows the status `closed`. The rule that only the owner closes a thread is maintained by convention — not by code. A thread with no registry entry (for example, one that was renamed) does not lose its card: removing it would be guesswork.

**A sensor that described an inability to judge in its own words will become a question again.** The system recognizes "cannot check here" by exact text from a single place. A sensor that deviates from that text will not be recognized.

**The engineering queue is visible once a week and only as a line.** It has no separate age guard: if the queue grows and the owner does not open the table, the system does not signal this.

**A stalled-work card leaves the desk by itself.** Closing the thread or new movement on it removes the card, and the record says which. At most five such cards are on the desk, old ones included.

**A failure of a source of findings is caught by its error.** A source that ran without an error but saw nothing gets no card. And thread dates inside the container are a snapshot taken at rollout: while the rollout stands still, so do they.

**Nightly repair holds, but with caveats.** Liveness
