<!-- translation-of: docs/reference/duplicate_catch_log.md sha256:53b8596c04ab -->
<!-- Machine translation by doc_agent --translate-intent; regenerated with the Russian page, do not edit by hand. -->

**English** · [Русский](duplicate_catch_log.md)

# Catch-log: incident journal for duplicates (agent memory)

> Purpose: agent working memory, NOT a report for a human (owner decision
> 2026-07-23). Provenance for `dup_allowlist`, candidates for the false-path
> corpus, fact base for "early/late/missed/false-positive" if the value of the
> system is ever questioned.
> Honest limit: "missed" only sees accidentally discovered omissions — the journal
> gives a lower bound, not completeness. ADR: `docs/explanation/discovery_before_build.md`.

Row format: `date · project · duplicate · outcome · how caught · note`.
Outcomes: **early** (discovery before build, work saved) · **late**
(gate on commit, work spent) · **missed** (found later by hand) ·
**false-positive** (WARN not confirmed).

## Journal

- 2026-09-14 · health · `AUTO_ARTIFACTS` in `scripts/thread_finish.sh` duplicated
  `git_facts.MACHINE_REGENERATED_FILES` (home since 07.09, with its own name-liveness
  guard) · **missed** · found by AN EXTERNAL TESTER, not the gate · copies had time to
  diverge in both directions: the shell copy had an extra TESTING_CONTRACTS.md and a
  FABRICATED `docs/reference/dependency_graph.md`, while SECURITY.md was missing.
  The cost is not cosmetic: `git add` with one unmatched pathspec returns 128 and
  STAGES NOTHING, the failure was swallowed by `|| true`, and the branch was a no-op
  printing a success message. Why the gate did not see it: the duplicate gate is
  anchored to data and names in Python, and this copy lived as A STRING in shell —
  the same blind spot RN-A already recorded here for 23.07 (a procedure duplicate
  anchored to a file artifact). Fixed 2026-09-14: one home, reads fail-closed.

- 2026-09-12 · health · `task_agent.promote_memory_questions` touches `tasks`,
  which is already served by six modules (`assessment_*`, `dashboard_routers/*`) ·
  **false-positive** · duplicate gate on commit · those six work with questionnaire
  tasks and the display layer; here there is a single writer of a new kind — promoting
  a question from memory into a task. The real duplicate in this thread was found
  BEFORE the build and removed: questions lived in TWO homes (`tasks.type='question'`
  — 7 records and `memory_facts.mem_class='question'` — 280), and the plan would have
  created a third. The second home was demoted to candidates, one home remained. The
  dedicated "answer expiry" axis was also rejected on measurement — `memory_facts.temporal_class`
  already exists (**early**).

- 2026-07-23 · health · `get_active_protocols` ×2 (`protocols_db.py`,
  `hai_hypotheses.py`) · legacy reference (F-106) · found by hand BEFORE the system ·
  became the known-case oracle for discovery and gate controls; alive in the tree, the
  gate does not flag legacy (RN-E).

- 2026-07-23 · health · PROCEDURE duplicate: a warm `project_context` page was
  assembled by the agent by hand, bypassing the standard writer (`doc_agent.py --regen-intent`:
  LLM-gen + honesty-gate + review via Telegram bot + human commits) · **missed** by
  the system, caught by the owner on review · reason: gates are anchored to
  tables/names, but this capability is anchored to a file artifact (`docs/explanation/*.md`) —
  data-based discovery does not see it (RN-A in the wild). Fixed: page regenerated
  via the standard path, sent to the bot; corpus extended (C-25).

- 2026-07-23 · neighbouring project · false-positive by_name: `scripts/<neighbour script>.py::get_conn`
  suspected as a duplicate/side-door §B.7 during intent-registry annotation
  (that script's entry) · the body turned out to be a thin wrapper over the standard
  `models.get_conn` (hardening Phase 1, 2026-07-02: "was direct `sqlite3.connect`" —
  fixed at that time) · lesson: a by_name suspicion without reading the body is noisy
  (RN confirmation) · no fixes required.

- 2026-07-24 · engine (the loop itself) · **missed**: a basename-keyed index lost
  same-named files — in a neighbouring project 5×`runner.py`, 4×`loader.py`; the index
  saw ONE of each group, discovery reported wrong file:line (`run_<…>` →
  someone else's `runner.py`). Found by EXTERNAL review of the spec document, not by
  the system or its controls: the units lived in a flat health repo and had no
  collisions · lesson: engine controls must include the structure of the TARGET repo
  (packages, same-named files) — fixed in `cdefa8b`
  (relpath key + `tmp_path` fixtures with packages; also F2: data files/directories
  as anchors, by syntactic position + one-hop through constants).

- 2026-07-24 · engine (the loop itself), external-review round 3 · **missed**: the
  engine excluded ITSELF from the index (`project_context` in SKIP) —
  `capabilities canonical_token` on the root health repo returned empty with a live
  function in `indexer.py`; the second anti-duplicate circuit would have been invisible
  to discovery (a "Phase 0 spec" class hole). Found by oracle O1 of the review handoff,
  which the author INCLUDED WITHOUT RUNNING — the oracle happened to be sighted where
  the author was blind ·
  lesson ×2: (a) tool self-exclusions are a verifiable surface, not a convenience;
  (b) an oracle not executed by the author before delivery is the same assumption
  inheritance, but here it worked IN favour: not knowing the answer in advance makes
  the oracle more honest · fixed: SKIP without `project_context`, noise measured
  (0 SQL garbage, 5 genuine file anchors), guard `test_engine_sees_itself`.

- 2026-07-26 · thread "one-time-use" iteration 2 (sidecar contracts) · **caught by discovery, early**:
  a duplicate reader of ONE format before it even existed. The plan was to write a
  reader for `contracts/*.json` in `check_contracts.py`, but the same sidecar must
  also read the engine's `dispgate` (check K1). Two readers of the same format — a
  duplicate of value, not a replica: the format would have diverged silently.
  Solution: ONE reader, in the engine (`indexer.contract_sidecars`), `check_contracts`
  only adapts to `{import-name: [functions]}` · the duplicate gate independently
  confirmed this after the fact with a WARN "``contract_sidecars`` touches `contracts/`,
  which is already served by: `check_contracts`" — a true positive by data, resolved
  by the same diff (old reader deleted, not left alongside) · lesson: "two consumers
  of the same format" is as much a single-source trigger as "two writers of one table".

- 2026-07-26 · thread iterations 3/5 · **false-positive ×2, class named**: the duplicate
  gate twice issued WARNs for "touches `contracts/` / `scripts/`, which is already
  served by …" — on `evaluate_new_modules` (dispgate) and `check_dispgate_liveness`
  (integrity_tests). Both times the path appears not as a data anchor but inside
  TEXT FOR A HUMAN: `f"no sidecar contracts/{key}.json"` and the path to the canonical
  hook in an unwiring message. Neither function accesses that data — sidecars are read
  through the engine's single reader. Class: **the file-anchor heuristic cannot
  distinguish a data path from a path mentioned in an error message.** Not fixing:
  narrowing the heuristic (ignoring literals inside f-strings going to print/warn)
  would weaken data-based detection for the sake of cosmetic WARN cleanup, and the
  WARN does not block. Known cost: every gate/message containing a path will produce
  noise. Revisit if such false positives start outnumbering true positives — measure
  then, don't guess.

- 2026-07-26 · review R4 of the validation gate · **false-positive, but useful: one
  object — two different questions**.
  The duplicate gate WARNed on `quarantine_db.quarantine_schema_guarded`: "touches
  `sqlite_master`, which is already served by `db_regression`, `health_db`,
  `integrity_tests`, `pharmaco_pipeline`, `prs_context`, `brief_shadow`". Checked all
  readers: EVERY one asks `sqlite_master` one thing — does a table/index EXIST
  (`WHERE name='...'`, `WHERE type='table'`). None reads the `sql` column, i.e. none
  asks about CONSTRAINTS. My reader asks exactly that: does the live table's DDL carry
  CHECKs. Same object, different question — not a value duplicate.
  Class not previously in the log: **the data heuristic catches the object, but what
  makes something a duplicate is the QUESTION posed to the object.** `sqlite_master`
  is whole-database metadata; any new schema reader will touch all previous ones. Not
  fixing: distinguishing "question" would require parsing SELECT columns, which would
  narrow data-based detection precisely where it works. Cost — noise on every schema
  reader; low, because such readers are few and WARN does not block.
  Worth recording separately why the function exists at all: `CREATE TABLE IF NOT EXISTS`
  does not add constraints to an already-created table, and SQLite cannot
  `ALTER ADD CONSTRAINT`. So the production `passset_quarantine` (created 2026-07-26,
  before review) does NOT carry CHECKs, even though the DDL declares them. Staying
  silent about this would be exactly "claim stronger than mechanism" — the very thing
  the review was criticising in the subsystem. The sensor says it out loud: the
  protection rests not on the schema but on itself.

- 2026-07-28 · photo-intake branch for test results · **real second home, partially
  resolved, remainder named**.
  The duplicate gate issued two WARNs on `doc_intake.tenant_inbox`: touches `incoming/`
  (already served by `handlers/messages`, `lab_backfill`, `lab_intake_watcher`) and
  `health/`.
  Checked all four. The inbox path is computed by THREE different formulas:
  `handlers/messages._tenant_inbox` and mine — from `HEALTH_DATA_DIR`; `lab_intake_watcher._incoming`
  — from `Path(health_db.DB_PATH).parent.parent`; `lab_backfill._resolve` iterates
  candidates including both variants. The result matches only because the database
  lives at `<tenant>/data/health.db`.
  This is not a false positive: one concept, three computations, and the match is
  protected by nothing except directory structure. Move the database and they will
  diverge silently and differently.
  Partially resolved: `doc_intake.tenant_inbox` is public so the intake branch has
  one home. Not resolved with the watcher: it is a production daemon on the other
  side of the pipeline; touching it would expand the branch's perimeter from intake
  to recognition. Recorded in `contracts/doc_intake.json` (D6, honest about the
  remainder).
  Class for the log: **the data heuristic caught a shared DIRECTORY, and the duplicate
  turned out to be the FORMULA for the path to it.** The WARN fired for the right
  reason and pointed exactly where it needed to.

- 2026-07-29 · thread `validation-gate-repair` · **false-positive, but useful: heuristic
  caught the NAME, not the access.**
  The duplicate gate WARNed on `dispgate.touches_canon`: "touches `health.db`, which
  is already served by `backfill_hae_coverage`, `check_contracts`, `constitution_analysis`,
  `dashboard`, `dashboard_db`, `dashboard_routers/api_lab_review`". Checked: the
  function does not open the database and cannot — it parses another file's AST and
  looks for mentions of `health_db`. The string `"health_db"` lives in data
  (`perimeter.json::_canon_access.modules`), and in code it appears only as a
  parameter name. It has exactly zero in common with the listed six: they read the
  canon, it reads syntax.
  Class not previously in the log: **the data heuristic cannot distinguish a MODULE
  that works with a table from a module that works with MENTIONS of that table.**
  The irony is that the miss happened on the very tool that itself finds canon
  accesses by mention — so we now have two detectors with the same blind spot, and
  mine honestly named it in its docstring (`known_hole`: dynamic import and
  subprocess).
  Not fixing: to distinguish this, the duplicate gate would need to understand WHAT
  the module does with the name, which is the same meaning-parsing it deliberately
  avoids. Cost — one WARN on a rare module class (code analysers), and WARN does not
  block.

## 2026-07-29 · `check_promotion_backlog_stale` × `lab_results_staging` — FALSE POSITIVE

**What the gate said.** The new check touches `lab_results_staging`, which is already
served by `api_lab_review`, `lab_backfill`, `lab_backfill_report`, `lab_intake_watcher`,
`lab_promote`, `lab_review_sheet` — six modules.

**Verdict: false positive, but useful.** All six genuinely PRODUCE or CONSUME the
table (write rows, promote, render the review sheet). The new check does neither: it
poses one question about the table's own state over time — "is there a (date, name)
pair that is here and has not reached canon, and how many days has it been here". This
is an observation capability, not a processing one; there is nothing to duplicate,
because until today this table had no observer at all.

**Why it was useful.** The list revealed `lab_intake_watcher` — a module I did not
know about, written 2026-07-28. The check showed: no plist in the repository, not in
`launchctl list`, no log, inbox `~/health/incoming` empty since 1 July. That is, the
automatic entry point for the new route exists and is not connected. Without the gate's
warning I was planning to build it from scratch — that would not have been "a similar
function" but a complete duplicate of an entire subsystem.

**Second trigger in the same commit:** `propose` is already taken in
`memory_consolidation.py:120` — renamed to `propose_mappings` by the same rule. Two
generic verbs in one module (`record`, `propose`) — a signal that the module was naming
actions rather than subjects.

**Lesson for the gate family.** The value of the warning here is not that it pointed
to a duplicate (there is none), but that it showed the DATA NEIGHBOURS. The list of
serving modules is a cheap map of what has already been built around the table. Cf.
[[feedback_duplicate_value_splitbrain]].

## 2026-07-29 · `loinc_match.record` × `location_signal.record` — NAME COLLISION, renamed

**What the gate said.** The name `record` is already defined in `location_signal.py:77`.

**Verdict: not a capability duplicate, but the gate was right anyway.** The functions
are about different things — one writes a location signal, the other writes a match
between an analyte name and a LOINC code. However, the name `record` says NOTHING: in
six months a traceback saying "record" will not hint at what was being recorded.
Renamed to `record_mapping` instead of adding to `dup_allowlist` — the allowlist
would have cost one line less and left two equally unnamed verbs in the project.

**Second trigger in the same commit:** `propose` is already taken in
`memory_consolidation.py:120` — renamed to `propose_mappings` by the same rule. Two
generic verbs in one module (`record`, `propose`) — a signal that the module was naming
actions rather than subjects.

**Lesson for the gate family.** The value of this trigger is not the duplicate
prevented but the fact that a name collision is a cheap detector of AN OVERLY GENERIC
NAME. The rule "rename if the name fits both" is more practical than arguing about
whether it is a duplicate.

**Third trigger of the same commit — by DATA:** `propose_mappings` touches
`lab_results_staging`, which is served by six modules. **False positive:** the other
six produce or consume it in substance, while the matcher only READS (name, unit)
pairs to sort a human's work by weight. Useful, as before, not by pointing to a
duplicate but by mapping the table's neighbours.

## 2026-07-29 — `loinc_match.clinical_facts` × `patient_profile`: REAL duplicate

Duplicate gate by DATA: `clinical_facts` touched `patient_profile` with its own
SELECT, even though the table is already served by `profile_db`, `gp_context`,
`profile_reconciler`, `dashboard_routers/api_profile`, `dashboard_routers/views`.

**Verdict: gate is correct, this is a read duplicate.** The profile has a home —
`profile_db` — and a dedicated SELECT in the matcher created a second path to the
same data. In six months, when the `patient_profile` schema changes (for example,
if date of birth is moved to a separate table), exactly this path would break, and
it would break silently: the filter test runs on fixture data and does not open the
database.

Fixed by reusing `profile_db.get_patient_profile()`. The "adult / fasting"
projection stayed in the matcher — that is its interpretation, not a shared fact;
it has no place in the profile's home.

**Difference from the three previous triggers.** Those were false positives, useful
as a neighbour map. This is the first where the gate pointed to a genuine second
path to data. The difference lies in the question to ask: not "do the modules do
the same thing" but "does this table have a designated owner that I am bypassing".

## 2026-07-29 — `check_reference_tables_not_in_canon` × `loinc.db`: false positive, but useful

Duplicate gate by data: the sensor touches `loinc.db`, which "is already served by"
`health_db`.

**Verdict: false positive.** `health_db` owns the CONNECTION to the reference database
(`attach_reference`, paths, table list); the sensor checks that the reference database
is NOT where it should not be — in the canon. What they share is exactly one thing:
both rely on `health_db.REFERENCE_TABLES`, i.e. on one list, not two copies of it.
That is precisely what the gate is after.

**Why it was useful.** It confirmed that the reference table list has ONE home. Had I
put a second literal inside the sensor, the gate would have stayed silent (it catches
tables, not constants), and six months later, when a fourth reference table were added,
the sensor would silently stop guarding it. The trigger is best read as the question
"are you looking at the same list", and here the answer is yes.


## 2026-07-29 — trend reader × `lab_name_loinc` / `loinc_terms`: false positive, but it checked exactly what it needed to

Five triggers on one commit (`5e3f5ab`): `labs_db.get_lab_trend_by_component`
and `integrity_tests.check_loinc_decisions_possible` touch `lab_name_loinc`,
`loinc_terms` and the `ref` schema, which "are already served by" `loinc_match` and
`loinc_loader`.

**Verdict: false positive on all five.** The single record owner remained single:
only `loinc_match.record_mapping` writes to `lab_name_loinc`, only `loinc_loader`
populates the reference database. The two new parties are READERS, and the appearance
of the first reader was the goal of the commit: until now the table accumulated the
owner's verdicts while nobody built a trend from it.

**Where a duplicate would have been real — and is not.** The sensor asks "does the
recorded decision contradict the filter based on facts about the person". The
temptation was to write this condition fresh inside the sensor: it is only two lines
about `^bldco` and `^`. That would have put the rule "what is impossible for an adult"
in two homes and they would have diverged silently — the matcher would be taught a
new fact while the sensor judged by the old one. Instead the judge itself is reused,
`loinc_match.impossible_for`; the sensor brings it data and does not know what
criteria it uses to judge.

**Why the trigger was useful.** It separates the question "how many modules read the
table" (many, and that is normal) from the question "how many instances of one
JUDGEMENT exist" (must be one). The gate sees the first and not the second — so the
second remains the human's responsibility, and in this commit the answer to it
mattered more.

---

## 2026-07-31 · `lab_promote.conflict_spread` ↔ `system_config` · **REAL DUPLICATE, RESOLVED**

**What the gate said.** `conflict_spread` touches `system_config`, which is already
served by `config_db`, `health_db`, `integrity_tests`, `patient_context` and two
seed scripts.

**Verdict: the duplicate is real, but not the one the gate was pointing at.** The
number of table readers is irrelevant — there should be many. The real duplicate was
in one line: I wrote MY OWN `SELECT value_num FROM system_config WHERE key=?` because
`config_db.get_config` did not accept a connection, and the integrity sensor needs to
read from a specific tenant's database. That is, the duplicate appeared as a workaround
for a neighbour's inflexibility — the most common way to introduce one.

**What was done instead of justifying it.** `config_db.get_config` was given
`conn=None`; `lab_promote` always calls it. No second SQL against `system_config`
remains. The same fix for the same reason was made an hour earlier for
`labs_db.get_confirmed_aliases` — both cases stem from the same root: the domain
reader could not work with an external connection, which is mandatory for a
multi-tenant sensor.

**Lesson for the next trigger.** If a duplicate arose to work around a narrow
neighbour API — fix the neighbour's API, do not document the duplicate as intentional.


---

## 2026-07-31 · `check_sleep_stage_provenance` ↔ `data_repair_log` · FALSE POSITIVE (with a caveat)

**What the gate said.** The new sensor touches `data_repair_log`, which is already
served by `belief_contract` and `health_db`.

**Verdict: not a capability duplicate.** The three accesses pose three different
questions to the same table:

| who | question | what it computes |
|---|---|---|
| `health_db` | write and rollback | `log_repair`, `revert_repairs` — the sole writer |
| `belief_contract._last_data_change` | *when* data changed | `max(repaired_at ∪ reverted_at)` for belief age |
| `integrity_tests.check_sleep_stage_provenance` | was *this* repaired before | `COUNT` of live records for its own cause — recurrence |

There is no shared computation: last-change time and own-cause count do not derive
from each other, and merging them into one function would create an abstraction for
the sake of one property — "both access the same table".

**Caveat, stated explicitly.** There are now TWO readers of the log, and both compute
their own thing over the same table with their own SQL. While the questions differ,
this is not a duplicate. If a third reader appears asking the same question as one of
these, that will be a real duplicate, and the fix should go through `health_db`, not
a third SQL. The lesson from the previous trigger ("duplicate to work around a narrow
neighbour API — fix the API") does not yet apply: there is no narrowness, `health_db`
simply does not offer readers because there were none.

**Verified:** `project_context capabilities data_repair_log` (earlier in this thread) —
besides `_ensure_data_repair_log` in `health_db`, no other capabilities by name exist.

| 2026-07-31 | `integrity_tests.check_glossary_targets_known` × `lab_name_aliases` | **real** | The sensor made its own SELECT against a domain table. The gate named the neighbours (`labs_db`), and this was not a false positive: the table's form would have gained a second home in the monitor. Fixed by moving the read into `labs_db.confirmed_alias_targets`, not by documenting a workaround. |
| 2026-08-01 | `labs_db.domain_verdicts` × `lab_domain_verdicts` | **false positive** | The gate correctly named `health_db` as a data neighbour: `health_db._migrate_lab_domain_verdicts` CREATES and seeds the table. But this is not two homes for the same question; it is the separation of "who creates the schema" and "who answers questions about the content" — the same arrangement as `lab_name_aliases` one row above, where the read was moved to `labs_db` on the strength of exactly that earlier gate trigger. There is exactly one reader, and it is here; there are no writers at runtime — the table is edited by a human. If a second SELECT to it appears bypassing `labs_db` — that will be a real duplicate. **Verified:** `capabilities lab_domain_verdicts` (by name — only migration in `health_db`) + grep by table name. |
| 2026-08-01 | `lab_intake_watcher.heartbeat_for` × `data/` | **false positive** | The gate named six neighbours by the `data/` directory (`dashboard_db`, `calendar_client`, `backfill_hae_coverage`, …). What they share is the DIRECTORY, not the subject: each touches its own file within it. The path formula for `lab_intake_state.json` was one and lived as a private `_state_path`; the fix simply made it public as `heartbeat_for`, called from `_state_path`. So the number of homes did not become two — it remains one, now also visible to the pulse sensor that needs the path of ANOTHER tenant. If a second assembler of this path appears (e.g. a sensor assembles `data/lab_intake_state.json` itself) — that will be a real duplicate, and that is exactly what was prevented here. **Verified:** grep for `lab_intake_state.json` — two occurrences, both in `lab_intake_watcher.py` (constant `STATE_NAME` and its sole consumer). |

| 2026-08-04 | `integrity_tests.check_brief_does_not_retell_owner` × `reports/` | **false positive** | The gate named six neighbours by directory: `jobs/scheduled` (writes the delivered brief), `morning_report` (retired, its `REPORTS_DIR` points to iCloud and has been dead since 13.07), `check_contracts` (path map), `consult_prep`, `gen_arch_blocks` and `morning_test_summary` (the last three concern `tests/reports/`, a different directory with the same name). What they share is the directory NAME, not the subject: there is one writer (`jobs/scheduled`), and until now there was not a single reader of the delivered brief — this sensor is the first. It poses a new question: "what has the human actually read", unlike all existing ones which ask "was it generated". If a second reader of `data/reports/*.md` appears — that will be a duplicate, and the fix should be a shared accessor, not a third `glob`. **Verified:** `capabilities context_cards` (in this thread) + grep `data/reports` across the repository: three occurrences, two live — the writer in `jobs/scheduled` and this sensor. |

| 2026-08-07 | intentgate: receipt completeness (F-01, P1) | **missed** | An empty dict and a subset of `invariants` passed the full hook with exit 0 — "zero can be presented". Thirty authorial controls (22 units + mutations R3/R4 + sabotage + liveness) did not see the class: they distinguished "key absent" and "status forged", but not "fewer items presented than the live set". Found by external review (charter audit `intent-receipt-gate@91285fc`), by execution through the real hook. Fixed @`30e3699`: R6 equality of sets, empty/subset fail by name, R6 mutation reddens its tests. Lesson — the class "valid by type, empty by content" must always be checked with a dedicated negative. |
| 2026-08-07 | intentgate: receipt format home (F-02, P2) | **missed** | The reference "format — letitbe §" pointed to a document outside the repository with no schema, plus a third out-of-sync copy of the skill in `~/.codex`. The substring guard checked the section name, not the content. Found by the same external review. Fixed @`30e3699`: normative home `docs/reference/intent_receipt_format.md`, its examples are EXECUTED by a contract test with a live judge; skills reference it, they do not normalise. |

| 2026-09-01 | `integrity_tests.check_logrotate_liveness` × `docs/how-to/rotate_logs.md` | **false positive** | The gate correctly named `log_rotate` as a neighbour: both functions mention the same how-to page. But the mention is an ADDRESS in the docstring, not a capability: the log-rotation mechanism has one page and both modules point to it, neither serves it independently (the reader entry-point required by `test_doc_reader_path` must be named from code). The split is exactly the one for which duplicates are caught: facts live in `log_rotate` (`receipt_status`, `unlisted_logs`), thresholds and judgement live in `integrity_tests`, as with `check_db_size`. If a second module appears that itself parses the rotation config or itself assembles the receipt form — that will be a real duplicate. **Verified:** `capabilities docs/how-to/rotate_logs.md` + grep for `logrotate.log`: one path formula, in `log_rotate.receipt_status`. |
| 2026-09-02 | `integrity_tests.check_norm_kind_unclassified` × `absolute_thresholds` (`health_db`, `rules_db`) | **false positive** | The gate correctly named the table as shared: `health_db` seeds and migrates it, `rules_db` reads threshold values for runtime. The sensor reads ONE counter (`COUNT(*) WHERE norm_kind='unclassified'`) in ro mode across all tenants and passes no judgement on values — this is the form of all `check_*` over foreign tables (`check_family_names_resolve`, `check_clinical_kb_populated`). A real duplicate would be a second writer of `norm_kind` or a second runtime reader of thresholds besides `rules_db.get_threshold`. **Verified:** `capabilities absolute_thresholds` — writers `health_db._seed_*`/`_migrate_*`/`_classify_norm_kinds` (one module), runtime reader `rules_db`. |
| 2026-09-02 | `integrity_tests.check_norm_documents_fresh` × `norm_documents` (`health_db`) | **false positive with a caveat** | The gate is correct that there are two writers: `health_db._migrate_norm_documents` writes the REGISTRY (id, version, url, sha256, next_check_days — that the document exists), the sensor writes CHECK STATE (last_check, next_check, remote_state — when it was last looked at and what was found). The columns do not overlap, and the meaning differs: the registry is code in the repo, the state is the result of a pull. A real duplicate would be a second writer of sha256/url or a second sensor deciding "did it change". **Verified:** `capabilities norm_documents` — `health_db` (the registry) and `integrity_tests` (the state). If a third writer appears, move `record_check` into norm_documents as the only entry point. |
| 2026-09-02 | `labs_db.compute_bank_refs` × `sqlite_master` (db_regression, health_db, integrity_tests, lab_specialized, pharmaco_pipeline, prs_context) | **false positive** | The gate saw the line `SELECT 1 FROM sqlite_master WHERE name='lab_results'` — this is a “does the table exist?” guard, not a capability over the catalogue: none of the listed functions “serves” `sqlite_master`, all read it with the same one-liner for their own table. The module's capability is the mode of the form's references over `lab_results.{ref_low,ref_high}`, and it has one home (a generalisation of `get_modal_reference` from the same file). A real duplicate would be a second calculator of the form's mode or a second writer of `system_config.lab_refs`. **Checked:** `capabilities lab_results` — readers of the reference are `labs_db.get_modal_reference`/`compute_bank_refs`, `safety_net._resolve_thresholds` (a consumer, not a calculator); the writer of `lab_refs` is only `health_db._refresh_lab_refs`. |
| 2026-09-05 | `weekly_digest.render` × `gen_testing_contracts.render` | **real, resolved by renaming** | Two different `render` functions in one repository — class F-106. Renamed to `render_digest`; the allowlist is untouched. |
| 2026-09-05 | `weekly_digest.tenant_lexicon` × `problem_list`/`medications`/`doc_patterns` (problems_db, treatment_db, config_db …) | **real, removed** | The first version read three tables with its own SQL — a third reader of each. Moved to the existing readers `problems_db.get_problem_list`, `treatment_db.get_medications`, `config_db.get_doc_patterns`; the module has no SQL of its own. **Checked:** `capabilities problem_list|medications|doc_patterns`. |
| 2026-09-05 | `integrity_tests.check_weekly_digest_delivered` / `jobs.scheduled.weekly_digest_outbox` × `docs/how-to/weekly_digest.md` | **false positive** | The same class as `rotate_logs.md` on 01.09: the how-to path is named in the alert text and in the sensor message as the READER'S ENTRY (`test_doc_reader_path` requires it); nobody “serves” the page. A real duplicate would be a second parser of outbox files besides `weekly_digest.read_digest/verdicts`. |

| 2026-09-14 | `integrity_tests.check_reco_repeats_fresh_lab` × `hypotheses_cbcr` (hypotheses_db, lab_drytest) | **false positive** | The gate named the neighbours correctly: the table is served by `hypotheses_db` (writes and reads the hypothesis payload), `lab_drytest` reads it for its own analysis. The sensor does not serve it at all: it takes the day's `payload` as TEXT and judges it with two predicates from `gp_context` — the same way it reads `agent_reports` and `tasks`. This is the shape of every `check_*` over someone else's tables (cf. `check_norm_kind_unclassified` on 02.09). A real duplicate would be a second parser of the payload structure (patient_view, consensus) besides `hypotheses_db`, or a second judge of text besides `gp_context`. **Checked:** `capabilities hypotheses_cbcr` + reading both neighbours: the sensor does not parse the structure, only takes `payload` as a string. |
| 2026-09-23 | `scripts/clean_clone_probe.probe` × `data/`, `health/`, `scripts/` (health_db, assessment_*, daemon_liveness …) | **false positive** | The probe copies the public zone into a temporary directory and creates an empty installer home there; the path strings matched the homes of live data, but the probe neither reads nor writes them — isolated by temporary HOME/HEALTH_DATA_DIR. |
| 2026-09-23 | `scripts/install.plan_install` × `data/` (health_db, bot/helpers, dashboard_db …) | **false positive** | The installer creates an empty data directory for a new installation and templates in the repo; it does not overlap with live data (on an existing installation it is an empty run, there is a test). The first name `plan` matched `brief_state.plan`/`lab_promote.plan` — renamed. |
| 2026-09-24 | `pii_census.is_public_export` × `private/infra.yaml` (dashboard, gen_key_paths, health_db, scripts/install) | **false positive** | The path `private/infra.yaml` appears only in the docstring, as an example of a file the installer creates but does not put in git. The function reads the zone list (`publication_zones.yaml`) and `git ls-files`; it does not open the main machine's config. **Checked:** read the function body, 3 lines. |
| 2026-09-24 | `genome_intake.run_one` × `raw_snps` (genome_parser, genome_pipeline, genome_annotator, genome_db …) | **false positive** | `run_one` only COUNTS the table (`COUNT(*)`: whether the tenant's genome is empty — a second one is not loaded over the first). It is still written only by `genome_parser.import_raw_genome`, called by `genome_pipeline` (S1) — `run_one` hands the pipeline a normalised file. A real duplicate would be its own INSERT into `raw_snps` or its own genotype parsing besides S1. **Checked:** `grep raw_snps genome_intake.py` — one line, SELECT COUNT. |
| 2026-09-24 | `infra_config.cloud_dir` × `health/` (assessment_*, calendar_client, api_hae_ingest, api_lab_review) | **false positive** | The function neither reads nor writes data: it COMPUTES the path of the installation's cloud folder (or of the data directory if there is no cloud) and became the only home of a value that used to live as a literal in 27 files (BL-PUB-12). The match on the string `health/` is a common prefix of project paths. A real duplicate would be a second calculator of the same path. **Checked:** the function body is 3 lines; `test_cloud_literal_only_in_home` goes red on a second literal. |
| 2026-09-25 | `integrity_tests.check_public_genotype_profile` × `raw_snps` (genome_parser, genome_pipeline, genome_annotator, genome_db …) | **false positive** | The judge only READS the table: tenants' genotypes are needed to learn whose profile lies in the public zone. There are no writing paths; the profile guard is not a second home of the genome. |
| 2026-09-28 | `doc_translation.translations` × `docs/` (integrity_tests, lexicon_registry, night_cycle) | **false positive** | The function lists only `docs/**/*.en.md` — translations, to judge their form and freshness; the neighbours read `docs/` for their own purposes (guards, lexicon, night cycle), and none touches translations. A real duplicate would be a second lister of translations. **Checked:** `grep 'en\.md\|translation'` over the three modules — empty. |
| 2026-09-28 | `project_context.lessons.selftest` × `docs/`, `docs/x.md` (doc_translation, integrity_tests, lexicon_registry, night_cycle, owner_nag, weekly_digest) | **false positive** | The lessons engine's selftest writes `docs/x.md` only into a temporary directory `tempfile.TemporaryDirectory` — it is the evidence of a synthetic lesson, to check the “evidence exists” branch. It neither reads nor writes the project's real `docs/`. |
| 2026-09-29 | `pilot_shadow.compare` × `data/`, `data/health.db`, `health.db` (doc_intake, integrity_tests, scripts/install, dashboard …) | **false positive** | The guard writes only ITS OWN copy of the snapshot (`~/health_shadow/health/data/health.db` and `/home/health/shadow/…` in the volume) and judges that; it neither reads nor writes the tenant's working database and serves no data. The string match is the common path tail `data/health.db`. A real duplicate would be a second judge of alerts — there is none, the guard calls `safety_net.run_safety_net`. **Checked:** test bench 29.09 — after the runs the guard had written nothing to the live database (the snapshot is the backup API from the volume). |
| 2026-09-29 | `scripts/install.render_docker` × `data/health.db` (doc_intake, pilot_shadow, secrets_paths) | **false positive** | The render names the database path in the container volume (the “file exists” healthcheck); it neither opens nor writes the database; the home of the layout is health_db. |
| 2026-09-29 | `scripts/install.render_owner_override` × `private/` (cpic_reference_db, infra_config, integrity_tests, region_pack, vcf_import_pipeline) | **false positive** | The override lists the NAMES of private/ files to mount into the container read-only; it does not read the contents; its own infra.yaml is just one primary_host. |
| 2026-09-30 | `scripts/install.install_facts` × `bot/` (weekly_digest) | **false positive** | Install facts parse the AST of `bot/filters.py` for TWO names of startup secrets (without executing the module, so as not to resolve the machine's secrets directory); they do not start the bot or touch its data. weekly_digest reads `bot/` as git history — a different subject. |
| 2026-10-02 | `hai_core.default_model` × `llm_client.provider` × `methodology/llm_providers.json` | **false positive** | The profile file is read by one home — `llm_client.profiles()`; `hai_core.default_model` takes `role_defaults` through it and does not open the file. The match is a mention of the path in a docstring. |
| 2026-10-02 | `llm_admission.run_provider_admission` × `hai_core.admitted_models` × `methodology/llm_admission_table.json` | **false positive** | The writer and the reader of one table: admission writes verdicts, `hai_core.get_model` reads them on a provider's installation. There is no second admission judge and no second writer. |
| 2026-10-02 | `secrets_paths.referenced_via_provider_profiles` × `llm_client.profiles` × `methodology/llm_providers.json` | **real, kept** | A second reader of the same profile file. The scanner judges the TREE at `root` (a test sandbox, a thread's tree), `profiles()` reads only its own directory; importing `llm_client` in `secrets_paths` would create a cycle (`llm_client` → `secret_guard` → `secrets_paths`). It reads only `key_file` as evidence of the reading form; it does not serve providers. `methodology/` as a whole is a match by directory. |
| 2026-10-02 | `llm_admission.owner_verdicts` × `system_config` (config_db, health_db …) | **real, kept** | Reads the rows `llm.admission.claude-%` with a direct SELECT past `config_db`: the facade can read by key but not by prefix. The writer is the same (`upsert_config`), the values are the same; there is no second writer. Add a prefix read to `config_db` when a second such reader appears. |
| 2026-10-15 | `integrity_tests.check_chain_models_thinking_known` × `methodology/llm_providers.json` (hai_core, llm_client, secrets_paths) | **false positive** | The sensor does not open the file: it reads profiles and the reserve through `llm_client.thinking_profile` / `reasoning_reserve`, and chains through `hai_core.model_chain`. The data match is a path in a docstring. |
| 2026-11-02 | `pgs_reference.import_room` × `pgs_catalog` (genome_weights, integrity_tests, jobs/scheduled, pgs_discovery) | **false positive** | Reads only `COUNT(*)` of the reference to compute the average model size for the space estimate; the catalogue has one writer (`genome_weights`), and there are no other space estimates on this table. |
| 2026-11-02 | `pgs_reference.rejected` × `pgs_rejected` (pgs_discovery) | **false positive** | The reader and the writer of one table: only `pgs_discovery._prune_model` writes, `pgs_reference.rejected` reads (for known_ids and for reviewing rejections). There is no second writer. |
| 2026-11-02 | `pgs_reference.writer_alarm` × `discovery_runs` (pgs_discovery) | **false positive** | The sensor reads receipts written only by the download writer (`pgs_discovery`, the `blocked is None` branch). There is no second writer. |

- 2026-11-05 · health · `agent_mail.send` / `bug_outbox.send` · **false positive** by name,
  found by discovery before the code, confirmed by the duplicate gate · the first publishes a bridge
  request and writes `agent_mail`; the second sends a bug report over HTTP and keeps a JSONL queue.
  They share no data and no implementation. The name `send` is set by the interface in the owner's task.
  `send` was added to `dup_allowlist`. The mechanism's limit: the exception applies
  to the name across the whole project, not to a pair of modules; the gate has no narrower format
  (checked 2026-11-05). A new universal transport for two different protocols
  is not introduced. The mail contract is `docs/reference/agent_mail_bridge.md`.
| 2026-11-10 | `protocol_outcomes.hypothesis_lines` × `protocols` (api_status_actions, views, integrity_tests, protocols_db, smoke_tests) | **false positive** | Only reads the protocol numbers of a hypothesis (`linked_hypothesis_id`) for the consilium block; protocols have one writer — `protocols_db.save_protocol`, and `protocols_db` has no “protocols by hypothesis” query. |
| 2026-11-10 | `protocol_outcomes.attach_prediction` × `lab_results` (assessment_importer, constitution_analysis, views, doc_reviews_db, events_db …) | **false positive** | Reads one baseline point of the analyte before the protocol and one point after — to score the prediction; the name goes through `lab_canon.normalize`, the unit by equality. Not a trend and not a second writer; listed in the ratchet `KNOWN_NAME_READERS` with the reason. |
| 2026-11-11 | `protocol_fit.overdue` × `sqlite_master` (dashboard_db, db_regression, getting_started, health_db, integrity_tests, lab_specialized) | **false positive** | One “does the protocol_fit_checks table exist” check, so that on a database without the migration the sensor answers “nothing to guard” (like `protocol_outcomes.scoring_liveness`). It does not own the schema. |
| 2026-11-11 | `protocol_fit.record_from_letter` × `protocol_outcomes.record_from_letter` (exact name) | **real name duplicate — renamed** | Different rows and different homes (adherence versus “will it fit”); the name was made honest: `record_fit_from_letter`. |
| 2026-11-11 | `prediction_core.observed` × `lab_results` (assessment_importer, constitution_analysis, views, doc_reviews_db, events_db …) | **false positive** | Moved from `protocol_outcomes._observed` unchanged: one analyte point after the prediction date in the same unit — for judging the prediction, not a trend and not a second writer; listed in the ratchet `KNOWN_NAME_READERS` with the reason. |
| 2026-11-11 | `prediction_core.validate` × `brief_validator.validate`, `validate_uc_index.validate` (exact name) | **real name duplicate — renamed** | Different subjects; the name was made honest: `accept_prediction`. |
| 2026-11-11 | `prediction_core.observed` × `daily_metrics` (brief_pipeline, checkin_agent, gp_agent, gp_context …) | **false positive** | Moved from `protocol_outcomes._observed`: the average of a metric in the window before the prediction horizon — a judgement, not a trend or a daily summary. |
| 2026-11-11 | `hypothesis_verdict.verdict` × `taste.verdict` (exact name) | **real name duplicate — renamed** | Different subjects; the name was made honest: `code_verdict`. |
| 2026-12-27 | `hypothesis_factors.judge` × `pii_census.judge`, `.ask` × `bot.actions.ask`, `.stuck` × `bug_outbox.stuck` (exact name) | **real name duplicate — renamed** | Different subjects, no shared code; the names became `judge_factors`, `ask_about`, `stuck_drafts` |
| 2026-12-27 | `hypothesis_factors.evidence/ask_about/drafts/recheck/stuck_drafts` × `tasks`, `memory` (by table) | **false positive** | Questions are written by the shared `save_task`, the hypothesis by the shared `save_cbcr_payload`; its own part is only reading drafts and changing the category |
| 2026-12-30 | `goal_trials.start/verdict/advance/defer/stuck/cfg`, `handlers/goals.render/deliver` (exact name) | **real name duplicate — renamed** | Different subjects, no shared code: `start_trial`, `trial_verdict`, `advance_trials`, `defer_proposal`, `stuck_trials`, `goal_setting`, `render_message`, `deliver_messages`. |
| 2026-12-30 | `goal_trials.series` × `daily_metrics`, `goal_trials.other_changes` × `protocols` (by table) | **false positive** | A series without nights in another time zone and without daytime sleep, with wake time in minutes — nobody else has such a read; protocols are read only for “what else changed during the trial”. |
| 2026-12-31 | `tasks_db.audit_task_pairs` × `sqlite_master` (dashboard_db, db_regression, getting_started, health_db, integrity_tests) | **false positive** | The line is a “does the journal table exist?” check before writing, not a capability over the catalogue. A real duplicate would be a second writer of `task_guard_journal`: there is one writer, `tasks_db._guard_rows`, called both by the guard with a model and by the insert without it. |
| 2027-01-01 | `nutrition_ground.collect` × `bug_report.collect` (exact name) | **real duplicate name — renamed** | Different subjects, no shared code: `gather_ground`. |
| 2027-01-01 | `nutrition_ground.gather_ground` × `daily_metrics`, `medications` (by table) | **false positive** | The latest weight and the list of stopped supplements for checking a text about food, not a capability over the tables. |
