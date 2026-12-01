<!-- translation-of: docs/explanation/morning_brief.md sha256:8d07db3048d3 -->
<!-- Machine translation by doc_agent --translate-intent; regenerated with the Russian page, do not edit by hand. -->

**English** · [Русский](morning_brief.md)

# Morning Brief — Anti-Repeat: Why the Brief Does Not Turn into White Noise

## What Changed

- **Invariant `food_kb_not_assessed` added (status=holds):** it is recorded that the clinical basis for personal food recommendations may not be established; in this case the system explicitly reports the absence of recommendations rather than substituting an approximation. This is a limit, now explicitly accounted for, not a finished feature.

**Updated:** 2026-10-28

**Updated:** 2026-11-08


## Why It Exists

Imagine the same letter arriving every morning. At first you read it. Then you start skimming it. Then you stop opening it altogether — and on exactly the day something important was in there, you miss it.

The morning brief lives and dies by attention. If it repeats the same thing every day, it stops being a brief and becomes background noise. The anti-repeat subsystem exists precisely to prevent that: it ensures only what has actually changed, or what you have not heard about in long enough, makes it into the brief.

At the same time the system has one hard condition: "do not repeat" must never suppress something genuinely important for safety. These are different tasks — and they are solved independently of each other.

## What It Does, in Plain Terms

**Shows changes, not state.** The brief is built around what has shifted relative to your personal band — not relative to some abstract norm, but specifically yours. What has not changed does not become news.

**Chronic items are not daily news.** If something is a permanent part of your picture — a chronic finding, a long-term context — the system will not remind you of it every day. Such a card appears no more than once a month, in full and with an explanation: not a fragment, but complete meaning. This is a deliberate decision — not suppression, but respect for your attention.

**Recency and importance are not the same thing.** Every suppression has a reason. The system does not collapse "how much of a novelty this is" and "how important this is for safety" into a single combined score — otherwise a signal with low novelty but high importance could simply disappear. These two considerations live on separate tracks and are not multiplied together.

**Genomic context is not a separate daily topic.** Genetic context — for example, the influence of a gene variant on sleep quality — is embedded inside the card it belongs to, rather than appearing as a standalone line every morning. One cooldown, one occasion.

**Environment — by deviation, not by absolute value.** Typical summer heat for your location is not news. News is an anomaly relative to what normally occurs here at this time of year. The system knows where you are right now, not where your registered address is. If you are travelling, the logic is slightly different, because the system does not have a seasonal baseline for an unfamiliar place, and this is honestly accounted for. If the environmental data source is unavailable, there will be no card at all: silence is preferable to fabrication.

**The decision is made by code; the text is written by the model.** What enters the brief is determined deterministically — before the language model is involved at all. The model only renders the selected content into live prose. This means filtering does not depend on the mood of the wording.

**The brief is not lost on a repeated run.** If the system launches twice for some reason, you receive exactly one brief, not two. Cooldowns and counters advance only after delivery is confirmed, not at the moment the text was generated.

**Nutrition — personal and safe.** The food profile is built separately for each person: your genome and medical record do not influence another family member's recommendations. At the same time the medical picture always takes precedence over genetic preferences — where the health condition requires it, genetic constraints yield.

**Trips — in advance, not in the stream.** If your calendar contains an upcoming trip, the system will mention it one day ahead — once, in a dedicated slot. The entire calendar is not poured onto the screen.

## What to Honestly Say About Its Limits

**Not built: delivery reliability under network failures.** This must be stated plainly: resilience to temporary connectivity failures with Telegram remains an open question — the invariant is recorded as unresolved. The intent is clear: if the connection dropped or flood control triggered before a delivery confirmation arrived, the brief should retry with an increasing interval, and after exhausting retries should write the failure to the log that the nightly repair process reads. Failures of a different kind — invalid markup, invalid token, invalid chat — are not fixed by retrying and should not retry, otherwise the system will simply hide a permanent breakage. Every attempt outcome is recorded in the tenant settings. But at the time of writing this, the mechanism in this form is not yet fully implemented. This is an honest limit, not a finished feature.

**Silence when data is unavailable is a deliberate choice, not a failure.** If the environmental data source is unavailable, there will be no environmental card. The system prefers to stay silent rather than present stale data as fresh. This may sometimes feel like a gap, but it is an intentional decision.

**The old module has been removed.** Until the end of September 2026, the morning text was also being generated in parallel by a separate, standalone script. That script has been retired: the brief is now written by one subsystem only. If you see anything resembling double output, that is a reason for diagnosis, not normal behaviour.

**The clinical basis may not be established.** If the clinical package is not installed, personal food recommendations will be unavailable — the system will explicitly report this rather than substituting something that approximates the truth.

## Where This Lives in the System

The anti-repeat logic lives in **`brief_pipeline.py`** — that is where decisions are made about what enters the brief, and what is suppressed and why. The intentions and principles of the subsystem are described in **`subsystem_intent.yaml`**: this is a kind of constitution explaining the design in human language. Both files are read together: the first says *how*, the second says *why*.

## AutoSleep estimates in reports (2026-11-17)

A separate factual footer after the narrative shows deep/quality sleep durations reported by AutoSleep. These are the app's own estimates: quality is hours rather than a score. Apple Watch stages and their thresholds are not substituted. Prompts, model calls, clinical rules and statistical columns remain unchanged; no additional API calls.

The data owner metrics_db exposes a bounded read model only when the selected canonical AutoSleepDirect sleep agrees with the same-day snapshot and session boundaries. autosleep_payload renders facts without I/O. gp_agent appends the facts after normal text processing, including the no-other-agent branch. It reads before lifestyle evaluation and checks fingerprint/source again before returning; changes defer the footer with an explicit explanation. Storage failure keeps the independent main report available and logs only its type. Missing values are omitted; explicit zero remains zero. Rounded decimal-hour exports are displayed as approximate minutes.

Only the daily report is extended: old reports are not rewritten or resent. Existing limitations around AutoSleep night/nap scope remain. Oracles: tests/integration/test_autosleep_report_data.py.

## AutoSleep before reasoning — candidate 2026-11-22

The previous change appended estimates after the model answer. This candidate passes them before the answer: metrics_db.get_day returns bounded sleep_source_estimates only for coherent selected AutoSleepDirect sleep; SleepAgent includes them in the main and MDT briefs; gp_context.build_gp_context includes dated estimates in period-report context. The model gateway, roles and call count are unchanged; context grows. New health measurements leave the machine through the existing external provider during analysis, so local storage is not local processing.

AutoSleep deep sleep remains an app estimate. Quality is a duration, not a readiness score. These values are not written to Watch-stage columns, do not inherit their thresholds, and are not compared with their historical means. A reported REM duration is labelled Apple Sleep Stages through AutoSleep. Existing stage trends remain a separate data family. Missing or incoherent estimates do not become zeros. Source observations are not clinical validation.

The candidate is tested with synthetic records: tests capture actual inputs to fake daily and MDT models; another test exercises the public period-context builder. This does not establish clinical quality or AutoSleep superiority over Apple Watch. The code is a review candidate requiring maintainer approval under CONTRIBUTING.md; it has not changed the live installation. Oracle: tests/integration/test_autosleep_report_data.py.

## Analytical AutoSleep home card — candidate 2026-11-22

This patch is only for installations using direct AutoSleep. Without accepted AutoSleepDirect the legacy Oura card remains; a newer explicitly selected Oura source also retains legacy behavior. Oura-only or Apple-Watch-only installations do not need this extension. The Sleep and recovery card is on the home page `/`; its stable oura id is retained for compatibility.

This is more than setup status. The existing daily model call receives coherent AutoSleep observations, descriptive means for the previous 7/30 days from AutoSleep only, per-field counts, and previous-day HRV/resting pulse with explicit dates and units. Unconfirmed units are not relabelled. Reported REM retains its Apple Sleep Stages through AutoSleep label. The model compares HRV only with earlier personal history from the same source. It describes observations without attributing awakenings, prognostic claims or medication and supplement advice. Alerts are limited to already configured thresholds.

A bounded sleep-analysis paragraph is extracted from that same GP response after existing sanitizers. No model calls are added to report generation or page viewing. agent_reports_db stores a separate type in existing agent_reports with has_findings=0, schema version, source, evidence/context fingerprints and generation time. BEGIN IMMEDIATE serializes deduplication and insertion; the immutable record is its audit. Regeneration with changed clinical context creates a revision. This confirms generation, not delivery.

The home page reads the cached paragraph through its owner and autoescapes it. Source and analysis dates are separate; changed sleep/HRV/history makes it outdated, and missing assessment means waiting. Freshness covers sleep/HRV/history, not every medical-record change between reports. GET does not ask a model to re-evaluate data. Optional persistence failure or missing markers does not block the main report, and the card does not claim assessment readiness.

No schema migration or data replacement is needed. This candidate is not installed. New evidence and analysis wording may change medical conclusions, so maintainer review under CONTRIBUTING.md is required before acceptance. Engineering semantics come from larry.autosleep.v1; clinical quality and AutoSleep superiority are not claimed. User guide: [AutoSleep in analysis and on the home page](../how-to/autosleep_analysis.md).
