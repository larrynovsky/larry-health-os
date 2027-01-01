<!-- translation-of: docs/reference/data_ingestion_paths.md sha256:e104c8c3faf3 -->
**English** · [Русский](data_ingestion_paths.md)

# Data ingestion — paths, trigger conditions, schedules

> **Document type:** Reference (Diátaxis). Facts, not explanations.
> Subsystem intent — `subsystem_intent.yaml::data_ingestion`.
> Pitfalls — `lessons.yaml` C-32…C-34 (printed by `preflight`).
>
> Moved from BLUEPRINT (the “Data ingestion subsystem” section) on 2026-08-02:
> six out of six facts had no second home
> (measured by grepping `docs/explanation/data_ingestion.md` — none were there).

## Where the paths are defined

The installation's cloud folder is `infra_config.CLOUD_HEALTH_DIR` (the `cloud_health_dir` key in
`private/infra.yaml`). Modules obtain paths inside it through `infra_config.cloud_dir(...)`:
`CR/` (reports the owner places there manually), `data/hae_archive/`, `data/Fitdays*.csv`,
`data/reports/`, `reports/`. No key (new installation) → the same paths in the process's data directory
(`HEALTH_DATA_DIR`); documents arrive through the bot in `incoming/`.
The Health Auto Export app folder is `infra_config.HAE_APP_DIR`. A literal cloud path outside
`infra_config` and the guards makes `test_cloud_literal_only_in_home` fail (since 2026-09-24, BL-PUB-12).

## Orchestrator

`import_all.py`. After a successful import, each module calls
`health_db.set_import_status(source)` — this is conit C1, used to calculate source freshness.

## Apple Health (HAE)

Daily JSON files are in `HAE_DAILY_DIR`:

```
~/Library/Mobile Documents/iCloud~com~ifunography~HealthExport/Documents/Health/
```

The `New Automation/` folder in the same container **is not used** — see C-32.

Processed files are archived with `shutil.copy2()` into `hae_archive/`.
`os.rename()` does not work across iCloud containers (C-33).

**Blood pressure.** Included in JSON only if Blood Pressure is enabled in
Settings → Metrics in the HAE app. The workaround is parsing the binary `.hae`
from AutoSync: regex on the ASCII markers `systol` / `iastol`, a cutoff range of
60–200 mmHg (C-34).

### Sleep reads and late exports (contract 2026-11-08)

`metrics_db` owns the read/write boundary, exposed through the `health_db` facade.
When `raw.sleep` is absent, `get_day()` reconstructs sleep from flat columns in
hours, with unknown stages left as `None`. Its source is `AppleHealth` when the
Apple witness matches the total, otherwise `flat`. An existing Oura block stays
unchanged. HAE can replace its own previous sleep values, but cannot replace an
Oura sleep block. The daily JSON format is unchanged. `migrate_all_json()` passes the complete
file in one upsert: Oura if the file or sleep block has `source=Oura`, sleep has
`contributors`, or any of `readiness_score`, `resilience`, `stress`, `hrv_balance`,
`body_temperature`, `recovery_index`, `breathing_disturbance` is present;
otherwise AppleHealth. Mixed files retain the Oura path.
Previously mislabelled database rows are not repaired automatically.

`get_day()` reads current SQLite data on every call. Replacing partial Apple
sleep makes fresh data visible to the next consumer without a dirty flag,
report rewrite, or automatic resend. SQLite failures roll back the write;
the importer logs a warning and retains the JSON archive for replay.

Oracle: `tests/integration/test_uc_a_03_hae_merge.py::test_apple_sleep_read_late_update_and_oura_shape`.

### Workouts from the watch (since 2026-11-11)

In HAE one automation sends one data type. Metrics and workouts are two automations
posting to the same `POST /hae/ingest` with the same token. A workouts packet carries
`data.workouts` (no `metrics`); `import_apple_health.parse_hae_workouts` writes them into
`workouts` with `source='AppleHealth'`. The Oura app itself writes its workouts into
Apple Health — such records (source `com.ouraring.*`) are skipped, they arrive through the
Oura API. Energy in kJ is converted to kcal; the device name is not stored.
Sync of the workouts automation is not judged by workouts: with no new workouts the
Workouts automation sends nothing (empty workouts packets: 0 of 538, measured 2026-12-06),
and absence of workouts is never an alarm (owner decision 2026-12-06). Stream sync is guarded by
`import_watchdog.py` via the `last_import_apple_health` mark (conit limit 30 h). The watcher
`check_hae_workouts_automation` (2026-11-12 … 2026-12-06) is removed.
Oracle: `tests/unit/test_activity_temp.py`.

## Oura: workout duration and temperature (since 2026-11-11)

- `workout` in API v2 carries no `duration`: the writer `workouts_db.upsert_workout`
  computes it from start/end via `julianday` (UTC, so the switch to winter time does not
  shift it). History is repaired by the migration `health_db._migrate_workouts_duration`.
- `daily_readiness.temperature_deviation` / `temperature_trend_deviation` (°C from the
  personal baseline) → columns `daily_metrics.temp_deviation` / `temp_trend_deviation`.
  The contributor score `readiness_body_temp` is a different, non-linear quantity.
- The signal limit's parameters live in `absolute_thresholds` (metric `temp_deviation`, variant `temp_pct`,
  `temp_window_days`, `temp_min_nights`). Watcher `integrity_tests.check_temperature_arrives`: a run of nights
  "sleep present, no degrees" longer than the longest in a year → WARN.

## Lab reports (JPEG/PDF)

`import_all.py` classifies a file as a lab report if **≥3 signals** match:

| Signal | What it looks for |
|---|---|
| analyte markers | `WBC` / `RBC` / `HGB` |
| numeric range | `\d+\.\d+\s*[-–]\s*\d+\.\d+` |
| source | clinic name from the tenant's `doc_patterns` |

On a match, `classify()` returns `"lab"` → `lab_intake_watcher.force_lab()` →
recognition → `lab_results_staging` → review → `lab_promote`, the only writer of
`lab_results` (steps are in the [lab pipeline](../how-to/lab_pipeline.md)). The former path
`lab_extractor` → `data/pending_labs/` → `import_from_pending()` was removed on 2027-01-01.

Manual entry (`LAB_DATA` in `import_medical_docs.py`) remains a backup path
for historical data without a digital original.

## Atomicity and resilience

- Writing: temp file → `os.replace()` (Tanenbaum §7.3.1).
- iCloud-evicted files are skipped with a warning (graceful eviction) without failing the import.

## Schedules around ingestion

| What | Where | Frequency |
|---|---|---|
| `icloud_conflict_check.sh` | LaunchAgent on MacBook | every 6 hours; looks for `*(conflicted copy)*`, skips `.DS_Store` and `.tmp_*.json` |
| `watch_and_test.sh` | fswatch on Studio | `*.py`/`*.sh`, 10-second debounce → smoke → integrity |

The full launchd schedule is in `ARCH_SNAPSHOT.md § РАСПИСАНИЕ` (generated by `gen_schedule.py`).
