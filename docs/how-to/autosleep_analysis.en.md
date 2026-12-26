<!-- translation-of: docs/how-to/autosleep_analysis.md sha256:1d67efd2063b -->
# AutoSleep in analysis and on the home page

[Русский](autosleep_analysis.md) · **English**

> Document type: How-to. Setup for installations using direct AutoSleep snapshots.

## When the patch is needed

Use it when direct iPhone snapshots make AutoSleep the source of duration and its own deep/quality sleep estimates. Oura-only and Apple-Watch-only installations do not need it. Choosing a source does not establish superior medical accuracy.

## What the home page shows

The Sleep and recovery card is on HOME `/`. With accepted direct AutoSleep it shows source, last snapshot date, the sleep-quality conclusion from the main daily analysis, available dated HRV/resting-pulse context and comparison with AutoSleep history. It waits if fresh assessment is missing; changed evidence marks old conclusions outdated. Snapshot receipt does not prove assessment readiness or report delivery.

## Setup and verification

1. Select **Sleep Analysis** for AutoSleep’s estimates or **Sleep Stages** for Apple Watch stages, including REM. The mode changes the measurements available in **Sleep Rings**. [AutoSleep modes](https://autosleepapp.tantsissa.com/clock/sleep-stages).
2. In Shortcuts, take the **Dictionary** outputs of **Time Asleep** and **Sleep Rings**. Send them as nested `time_asleep` and `sleep_rings` objects in a POST to your receiver’s `/hae/autosleep` endpoint. Include `schema` set to `larry.autosleep.v1`, `timezone` as the IANA zone where the person slept, and `captured_at` as the current ISO 8601 timestamp with a UTC offset. If the zone changes after waking, preserve the sleep zone and the start and end offsets. Larry uses its standard timezone resolver when the sleep zone is unavailable. Use the existing ingest key in `X-API-Key` and keep it in local settings.
3. For REM, take the recorded duration from **Sleep Rings** in Sleep Stages mode. Send decimal hours in `sleep_rings.rem_hours` or retain the `REM` field if it already contains hours. Goal percentages are a separate measurement. Check the result on your iPhone because dictionary keys can depend on language and app version. [Dictionaries in Shortcuts](https://autosleepapp.tantsissa.com/today/shortcuts).
4. Verify that the accepted snapshot uses the local wake-up date. Empty and zero-duration sessions return `no_sleep` without creating a night. After installation, check the scheduled report and home card. Viewing the home page makes no model requests.

## Limits

AutoSleep quality is a duration; deep sleep is an app estimate, not Apple Watch N3. A reported REM duration is labelled Apple Sleep Stages through AutoSleep. Previous-day HRV is not necessarily this night's HRV. Short histories provide descriptive comparisons, not proven patterns. This patch does not create a clinically validated composite sleep score.
