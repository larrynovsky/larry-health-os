<!-- translation-of: docs/explanation/hypothesis_factors.md sha256:8d016792ed38 -->
<!-- Machine translation by doc_agent --translate-intent; regenerated with the Russian page, do not edit by hand. -->

**English** · [Русский](hypothesis_factors.md)

# The hypothesis relies only on what is known about the person, and asks first about everything else: explanation

## What changed

- **The invariant `named_day_read_before_asking` with status `holds` has been added.** It did not exist before; it is now recorded as holding. This is a separate rule: before asking a question, the system looks through the data for the specific day in question — sleep, steps, time in motion — and only after confirming that the answer is nowhere to be found does it ask the question.

**Updated:** 2026-12-30


## Why it exists

When the system tries to understand what is happening with a person, it is easy to be tempted by explanations that sound plausible but rest on nothing. "You probably don't sleep enough," "most likely a sedentary job" — such phrases seem reasonable, but if the person has not reported anything of the sort and there is no data on it, they are simply made up. This is not harmless: a made-up cause ends up in the text, the person reads it, agrees or argues — and both are now talking not about reality but about the system's fantasy.

This is exactly what happened: the system was filling in lifestyle factors, naming them in hypotheses as something known, when in fact it knew nothing about them and had never once asked. The owner noticed this and on 27 December 2026 decided: this cannot continue. Everything a hypothesis relies on must either be genuinely recorded — in test results, measurements, the person's own words — or must first be asked of them.

There is another subtlety behind this rule. If the system invents an explanation and then treats its own guess as evidence, it is confirming itself. This is a closed loop that looks like reasoning but is not reasoning. For this reason, the model's own output does not count as evidence: evidence is only what came from outside.

## What it does, in plain terms

When a new hypothesis is born, it first remains a draft that no one sees. The system checks: is everything it relies on actually known? Only something for which a concrete excerpt can be found in the data counts as known — a fragment of a record, a measurement result, something the person said. A mere "logical assumption" is not enough.

If something is unknown, the system asks a question. Before asking, it reviews everything available one more time: weight over the year, training logs, the full treatment list. If the question concerns a specific day, it looks at exactly that day: sleep, steps, time in motion. Only after confirming that the answer is genuinely nowhere to be found does it send the question.

This same rule applies to symptoms and bodily sensations — things the person may notice themselves. The system does not silently assume they are present or absent: it asks. If something can only be verified by a lab test or a device, it is not cut from the hypothesis but remains as a separate item marked "not verified."

The person's answer enters the hypothesis text before it truly begins. If the person answered, the factor is accounted for in their own words. If they declined to answer, the factor is removed from the hypothesis and does not recur. If the answer is unclear or contradicts what is already known, the system will ask once more — one question covering all hypotheses at once — and will wait. Something the person has already explained is not asked about a second time.

A single brief answer cannot overwrite what was recorded earlier: the system sees the full picture, not just the last phrase. Items about the state of the body can only be added to — not erased.

If something in this verification process broke down, the hypothesis remains a draft. The failure is logged and the system signals that something is standing still for an unknown reason.

The same rule applies in a consultation and in a council. Participants see the person's words with dates. If something unverified appears in a coordinator's response, they rewrite it once, and what remains unknown is named explicitly and turned into a question. What is said in conversation counts as evidence and is preserved — the end of a conversation, a pause, or a restart does not erase it.

## What is honest to say about its limits

All invariants of this subsystem are holding at the time of writing. On 28 December 2026 the owner went through the full path from questions to started hypotheses live on a deployed version: answered 10 questions, the texts were checked against the answers by eye, all 19 hypotheses started. This is a real check — not a theoretical one.

But "holds" and "verified under all conditions" are different claims. This check took place in one session, with one person, on a specific day. How the system behaves with unusual combinations of data, with a very long history, with borderline or contradictory answers — this was not verified under all conditions. Confidence exists, but not absolute confidence.

## Where this lives in the system

The verification logic lives in `hypothesis_factors.py` — that is where it is decided what counts as known, what needs to be asked, and how the person's answer enters the text. The intent and the rules that govern the entire mechanism are described in `subsystem_intent.yaml` — this is a kind of written agreement about why the subsystem exists and what it must not do.
