<!-- translation-of: docs/how-to/set_goal.md sha256:940eee0cec05 -->
**English** · [Русский](set_goal.md)

# How to set a goal and run a trial

> **Document type:** How-to (Diátaxis). For the person who uses the bot. Why it exists and how the
> result is computed: [goals and trials](../explanation/goal_trials.md).

You name a wish, for example "I want good sleep". The bot chooses what to measure and what to aim
for, and proposes one change at a time. Whether it helped is decided by a calculation on your data.

This is not for acute complaints and does not replace a doctor. If you feel bad right now, call your
doctor or an ambulance.

## What you need

- Nights or days with device data: a ring, a watch, a blood pressure monitor. About half
  a year of history is needed: from it the bot learns your usual fluctuations. If there is too little, it says so.
- Goals switched on. They are off by default: the feature is new, and no result has yet been verified on live data.

To switch them on in an image-based installation (terminal, `~/health-docker` folder):

```bash
docker compose exec cron python3 -c "import config_db; config_db.upsert_config('goals.enabled', value_num=1, category='goals')"
```

No restart is needed. To switch off, run the same command with `value_num=0`: a running trial freezes, it is not erased.

## 1. Name your wish

Send the bot `/goal` and what you want, in your own words: `/goal I want good sleep`. A card arrives
in a few minutes: the measure, the target and the data behind it.

- **"Yes, that's my goal"**: the bot starts looking for the first trial.
- **"Change it"**: write what is wrong, and it proposes another one.

One goal at a time: with two at once there is no telling what helped.

## 2. Decide on the trial

The trial card says what to do, for how many nights, what shift counts as success and when to stop early.

- **"Start"**: the trial runs from this evening. To begin another day, press it on that day; the card will wait.
- **"Ask my doctor"** replaces "Start" if a medicine, a dose or a risk is involved. The bot gives you
  a text for the doctor; the trial starts only when you mark that the doctor agreed.
- **"Another option"**: write why this one does not suit you.
- **"No, thanks"**: the bot goes quiet until you call it.

## 3. Live as usual

Make this one change and leave the rest alone. The bot takes the nights from the device itself.

- The first nights may not count: the effect needs time. The card says how many.
- Nights in another time zone and the three nights after them do not count. The trial waits and continues at home.
- Missed an evening? Carry on. At the end the bot asks how often you managed it.
- If you start something else, such as a new medicine, the result may become "unclear".

If the effect is reversible, the bot then asks you to go back to the old way for as many nights, to see whether the improvement goes away.

## 4. Read the result

| Result | What it means |
|---|---|
| helped | The shift is larger than your usual fluctuations and went away after you returned to the old way. You can press "Keep it for good" |
| did not help | No shift in the right direction |
| got worse | A shift in the opposite direction, larger than the usual fluctuations |
| unclear | The shift is weak, you rarely managed to follow it, or something else changed. This is an honest answer, not a failure |

After the result the bot proposes the next trial, until the goal is reached.

## Where to look

- In the bot: `/goal` with no words shows what is running, with "Stop the trial" and "Close the goal" buttons.
- On the dashboard: the **"Цели"** (Goals) page, `/goals`, shows trial progress, the earliest day of the
  result, and past trials with their numbers. The page is read-only. It leaves out the averages of a
  running trial on purpose: a number seen too early itself affects sleep and answers.

## If something is wrong

| What you see | What to do |
|---|---|
| "Goals are not turned on in this installation yet" | Switch them on with the command above |
| "There is nothing to compare with yet" | Too few nights at home with data. Press "Start" in a few days |
| "I could not find a good option yet" | Nothing: the bot tries again by itself, the first time after a day |
| The trial "dragged on too long" | There were not enough nights at home with data, so there will be no result. Check that device data is arriving |
