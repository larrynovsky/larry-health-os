<!-- translation-of: docs/how-to/night_repair_respond.md sha256:7f1c6d134150 -->
<!-- Hand translation (thread night-1314); form is judged by tests/consistency/test_doc_translations.py. -->

**English** · [Русский](night_repair_respond.md)

# How-to: a commit to main is blocked — handle the night repairs

A recipe for an agent session. A commit or a merge into `main` was refused with
«⛔ commit в main заблокирован: ночной ремонт ждёт решения сессии» (exit code 15). Here is what to do.
Why the lock works this way — the `night_decision_loop` record in `subsystem_intent.yaml`.

The owner takes no part in this chain: the session reads and handles the repairs. He gets only
what he alone can do or decide (an action on his phone, a change of a rule).

## See what is pending

```bash
python3.11 night_repair.py --gate; echo $?
python3.11 night_repair.py show <id>
```

`show` prints the card, the night author's diagnosis, the review and the patch. The author's and
the reviewer's words are hypotheses: measure whatever the decision rests on. Read evidence in the
owner's live database (the container), not in the frozen copy on the host.

## A card marked "HYPOTHESIS"

The decision of such a card rests on a claim the night author could not or did not measure: the
"гипотеза:" lines in the "Утверждения под решением" section, each with a command to check it. By the
owner's decision of 05.12 (option B) the measurement comes first and the decision second: run the check on
Studio yourself and record what you got.

```bash
python3.11 night_repair.py measure <id> "what was measured → what came out"
```

The measurement refutes the hypothesis — `reject` with that measurement as the reason. It confirms it —
continue as usual with `land` or `close`; without `measure` they refuse such a card. Show it to the owner
only together with the measurement.

## A repair of kind "code"

```bash
python3.11 night_repair.py land <id>
git commit
python3.11 night_repair.py close <id>
```

`land` runs the patch's tests on the stand twice — without the change (must be red) and with it
(must be green) — and stages the change in the main copy. `close` — after the commit has reached
Studio.

If the review says "rework", or the negative-control receipt was obtained by a run other than the
one it names, do not merge it as is:

```bash
python3.11 night_repair.py reject <id> "почему; доделывается в нити <имя>"
scripts/thread_start.sh <имя>
```

The patch stays on Studio in `~/health/night_repair/rejected/<id>/fix.patch` — take it as the base.
The card is closed by the thread's change, not by the rejection.

A rejection is not lost (owner's rule of 11.12). The next repair of the same card gets the review text:
the author in the evidence, the reviewer with a question on every past point, "closed by what / not closed
because". After the second rejection the night repair no longer takes the card. It becomes a "day" card,
`state.json` gets a `day_only` entry, and the post office gets the alert `night_repair_day_only` and
sends it to the alerts addressee (the DevOps agent). The card returns to the night only by a new decision, on Studio:

```bash
python3.11 night_repair.py lift '<карточка>' '<чьё решение>'
```

After lifting, rejections are counted anew: two more — and the stop is back.

## A repair waits for a decision longer than two days

Owner's decision of 12.12: a repair that has stayed in `pending/` for 47 hours without a decision is moved to
`deferred/` by the next night run. It gets no verdict: it does not go to `rejected/`, starts no retro and does not
count as a rejection. The gate looks only at `pending/`, so a deferred repair does not hold `main`. The reason is
written in its `deferred.txt`. To bring the repair back, for example to the council:

```bash
python3.11 night_repair.py undefer <id>
```

After that it is in `pending/` again and is handled the usual way: `land`, `close` or `reject`.

## A repair of kind "environment"

There is no change: `NIGHT_FIX.md` holds steps. Do them, then close with words — what was measured
and what was done:

```bash
python3.11 night_repair.py close <id> "что измерено и что сделано"
```

If only the owner can do a step, hand him one action in plain words, at once; in the closing words
name what remains with him.

## Check that the lock is open

```bash
python3.11 night_repair.py --gate; echo $?
```

Zero and empty output — `main` accepts commits from all sessions again.

## The line "review written by Claude instead of Codex"

The gate prints it when the independent reviewer did not answer and the fallback Claude wrote the review —
the same model family as the author of the fix. It does not block the commit. What to do: re-check the
verdict of such fixes yourself, and remove the cause named in the line — usually the `codex_bin` path in
`private/infra.yaml` or the Codex login on Studio (`codex exec` there). The count clears itself once
Codex answers on the next repair.

## What not to do

- Do not bypass the lock with `--no-verify`: it stands by the owner's decision of 30.09.
- Do not close a repair with the author's words — only with your own measurement.
- Before `close` and `reject` re-read the list: there is no "taken by a session" mark, and a
  neighbouring session may have handled the same id.
