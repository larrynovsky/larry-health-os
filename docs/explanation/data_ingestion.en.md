<!-- translation-of: docs/explanation/data_ingestion.md sha256:4807b85867c5 -->
<!-- Machine translation by doc_agent --translate-intent; regenerated with the Russian page, do not edit by hand. -->

**English** · [Русский](data_ingestion.md)

# Data Ingestion: Single Canonical Database (single-primary): Where the One Source of Truth About the Body Comes From

## What Changed

- **A new invariant added** `writer_machine_runs_no_data_jobs` (status: holding): it is now recorded that the machine on which code is written (MacBook) does not run jobs that work with medical data. Permitted jobs on the MacBook are listed explicitly; everything else is considered a violation by construction.
- **Why**: on 06.11 two jobs were found on the MacBook that had been failing into unread logs for months — KAYAK trips and Oura import. The rule is checked automatically: a MacBook snapshot taken every 3 hours carries the list of loaded jobs, and Studio compares it against the allowed list.

**Updated:** 2026-11-06


## Why It Exists

Imagine keeping a health diary in several notebooks at once — one on your desk, one on your phone, one somewhere in the cloud. Sooner or later they start to diverge: one has yesterday's blood pressure, another has the day before's, and it is unclear which one to trust. When there is a lot of data and several devices, this is not a hypothetical inconvenience but an almost inevitable outcome.

Body data arrives from everywhere: wearable devices, photos of lab results, different computers. Without a specific order, each source starts living its own life, producing copies and versions. The single canonical database subsystem exists precisely so that this disorder does not arise: so that there is one point in the system that can be trusted, and so that no other point can quietly pretend to be that one point.

## What It Does, in Plain Words

The entire subsystem is built around one principle: **only one machine can write to the database** — the always-on Studio. Other devices can view the data but not change it. This is not a request or an agreement — it is a technical constraint: a connection from any other machine opens in read-only mode.

If someone still wants to bypass this rule, they need to explicitly and deliberately enable a special flag (`ALLOW_WRITE_NONPRIMARY`). This cannot happen accidentally.

The second important thing is the treatment of stale copies. iCloud can store a copy of the database on other devices, and that copy may lag behind the real one by a day or two. The system does not allow it to quietly substitute itself for current data. If a machine that is not supposed to write has no explicit pointer to where the real database is (`HEALTH_DATA_DIR`), the system does not stay silent or guess — it fails loudly with an error. An explicit failure that cannot be missed is better than yesterday's data presenting itself as today's.

There is a third aspect: the machine on which the project code is written (MacBook) is not supposed to run jobs that work with medical data at all. Only repository maintenance jobs run on a schedule there — backups, log rotation, iCloud conflict resolution. If some process on the MacBook tries to work with data in violation of the rules, it will either hit the write prohibition or miss the canonical database entirely. What is permitted on the MacBook is recorded as an explicit list; everything not on that list is considered a violation by construction, not by mistake.

At the same time, the system is honest about one important thing: a loud failure only counts when someone hears it. If an error occurred but nobody saw it — it does not count as protection.

## What to Honestly Say About Its Limits

All described invariants are holding as of today. But "holding" and "verified under all conditions" are different claims.

Limit of the MacBook check: a snapshot is taken every 3 hours and only while the laptop is on — a new job is visible with a delay of up to 3 hours. A job that runs project code from outside the project folder is not visible at all.

Limit on failure visibility: protection against a silent stale copy works through a loud failure. But the loudness of a failure only matters if someone is present to notice it. For this reason, failures on the MacBook are no longer left to the logs: their list is sent to Studio, where the daily check reads it.

Limit on import: wearable devices and lab result recognition are also part of this subsystem, but their own invariants are described separately and are not verified here.

None of the above means the system is unreliable. It means that reliability is not magic, but specific verified agreements with specific limits.

## Where This Lives in the System

The technical structure of the database is described in `health_db.py` — that is where the connection logic, WAL mode, separation of reading and writing nodes, and the `HEALTH_DATA_DIR` environment variable check live.

The intent of the subsystem as a whole — why it is designed this way and which invariants it holds — is recorded in `subsystem_intent.yaml`. This is a document of intent: it says not how the code is structured, but why it is structured that way.

Together these two files form a pair: one answers the question "what is happening", the other answers "what for".

## Health Auto Export completeness (change dated 2026-11-12)

Receipt is distinct from complete coverage. Ingest retains the raw JSON plus a `.context` sidecar containing only normalized calendar range, aggregation and receipt dates, without authorization or names. `hae_snapshot_policy` is pure and shared by JSON import and the SQLite owner `metrics_db`; it has no transport, model or scheduling dependencies.

Daily totals require a declared calendar range (Default: yesterday and today), daily grouping, expected units and one daily midnight row per metric. Since Last Sync, unknown headers, hourly grouping or multiple sources do not prove completeness. The first query day cannot establish a complete cross-midnight sleep. Today's activity is day-to-date and expires as a daily observation after midnight. Partial packets never replace full snapshots and overlapping aggregates are never added. A later corrected full snapshot may be lower; replay cannot revert a newer snapshot.

With incomplete coverage, activity and sleep values remain visible in daily reads and SQLite and are marked provisional. A confirmed daily snapshot takes precedence. Overlapping or retried packets are never added together. `get_stats` excludes provisional sleep and steps from the corresponding averages. Independent source primaries remain intact. Reports explain incomplete export. SQLite failure logs only its type and returns HTTP 503. JSON and SQLite are separate commits: interrupted persistence requires retry and is never acknowledged as success. Oracles: `tests/unit/test_hae_snapshot_policy.py`, `tests/integration/test_hae_snapshots.py`.

Actual HAE packets include **Since Last Sync** and **Default** settings. Use a calendar range and daily grouping if you need confirmed totals. Existing configurations can continue to supply visible provisional observations with coverage marked. [Header measurement in PR #7](https://github.com/larrynovsky/larry-health-os/pull/7#issuecomment-7324206365). Apple sleep is also confirmed by the session itself, without a calendar range: asleep plus awake covers the in-bed window within tolerance, the window is within bounds and ended before receipt. Fragments of the same night (sent by Since Last Sync) never replace a confirmed night. Bounds live in `methodology/sleep_evidence.yaml`.

## Direct AutoSleep (2026-11-15)

`POST /hae/autosleep` accepts a validated `larry.autosleep.v1` Shortcuts snapshot using the existing installation-specific ingest credential. Authentication precedes body reading; the size limit is 64 KiB. Pure `autosleep_payload` has no storage or transport dependencies. The clock and optional fallback timezone are explicit. Input includes Time Asleep, optional Sleep Rings, timezone and phone capture time. Russian keys, decimal commas and localized AM/PM dates are supported; ambiguous DST wall times are rejected.

`metrics_db.upsert_autosleep_session` owns validation at the write boundary. The date is wake-up day in the session’s IANA zone. Start and end offsets must agree with that zone. The shared `tenant_timezone()` is consulted only when the zone is unavailable. An empty or zero-duration session returns `no_sleep` and creates no night. Snapshot mutation and audit commit together in existing daily_metrics. Oura and unknown independent primary sources cause conflict. Apple-derived sleep is replaced by labelled AutoSleep; old evidence remains archived while Apple stages/score/efficiency are cleared. The `get_day` reader keeps AutoSleep deep and quality as source estimates. Apple Watch stage fields are empty for direct AutoSleep. Naps are not inferred from daily totals; association between Sleep and the main session requires a real Shortcuts sample check.

Content fingerprints make retries idempotent; stale revisions cannot revert newer data. Invalid/stale snapshots are rejected. Protocol tolerances: hundredth-hour rounding, 5 minute phone-clock skew and 2 day freshness matching HAE. These are not clinical thresholds. Normalized archives exclude arbitrary notes, tokens and identifiers. Storage failure returns 503 and logs its type only. HAE cannot replace direct-source sleep or fill its stages from Watch. Report readers see the confirmed snapshot on their next run. Direct import sends no messages and makes no model calls.

## Independent sleep and activity sources (2026-11-19)

AutoSleepDirect owns sleep only. Direct sleep does not freeze Apple Health steps or other activity: a confirmed closed-day snapshot replaces day-to-date data. Explicit activity owners and the legacy independent-source guard remain protected. Oracle: tests/integration/test_hae_snapshots.py::test_closed_day_activity_after_direct_sleep_reaches_report_reader; replay neither adds totals nor changes direct sleep.
