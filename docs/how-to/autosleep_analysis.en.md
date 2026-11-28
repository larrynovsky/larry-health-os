<!-- translation-of: docs/how-to/autosleep_analysis.md sha256:79e846bfeba4 -->
# AutoSleep in analysis and on the home page

[Русский](autosleep_analysis.md) · **English**

> Document type: How-to. Setup for installations using direct AutoSleep snapshots.

## When the patch is needed

Use it when direct iPhone snapshots make AutoSleep the source of duration and its own deep/quality sleep estimates. Oura-only and Apple-Watch-only installations do not need it. Choosing a source does not establish superior medical accuracy.

## What the home page shows

The Sleep and recovery card is on HOME `/`. With accepted direct AutoSleep it shows source, last snapshot date, the sleep-quality conclusion from the main daily analysis, available dated HRV/resting-pulse context and comparison with AutoSleep history. It waits if fresh assessment is missing; changed evidence marks old conclusions outdated. Snapshot receipt does not prove assessment readiness or report delivery.

## Setup and verification

1. Select **Sleep Analysis** mode in AutoSleep to use the app’s estimates. The iPhone Larry AutoSleep Direct shortcut must send Time Asleep and Sleep Rings. This is separate from Health Auto Export carrying Apple Watch data.
2. In Shortcuts, take the **Dictionary** outputs of **Time Asleep** and **Sleep Rings**. Send them as nested `time_asleep` and `sleep_rings` objects in a POST to your receiver’s `/hae/autosleep` endpoint. Include `schema` set to `larry.autosleep.v1`, `timezone` as the IANA zone configured in Larry, and `captured_at` as the current ISO 8601 timestamp with a UTC offset. Use the existing ingest key in `X-API-Key` and keep it in local settings.
3. Check successful acceptance for the required date. If rejected, the card cannot reconstruct app estimates from another device's stages.
4. After review and installation, wait for the scheduled daily report. Opening the home page will not make an extra paid request.

## Limits

AutoSleep quality is a duration; deep sleep is an app estimate, not Apple Watch N3. The direct channel does not supply REM. Previous-day HRV is not necessarily this night's HRV. Short histories provide descriptive comparisons, not proven patterns. This patch does not create a clinically validated composite sleep score.
