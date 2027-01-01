<!-- translation-of: docs/how-to/add_llm_call.md sha256:039a1eb0e245 -->
**English** · [Русский](add_llm_call.md)

# How to add a new model call

1. Get the client via `llm_client.guarded_client()` (or `hai_core.get_client()`). There is no other
   way out to a model: the secrets guard sits on this client.
   It also records every call in `logs/agent_api_spend.log` (since 23.10 including non-thinking calls,
   `mode: plain`): do not add your own `api_spend_log.log_call` next to the call — it would write a second line for the same call.
2. Name the task in the call and set the answer length:

   ```python
   resp = client.messages.create(task="my_module.my_function",
                                 model=hai_core.get_model("sonnet"),
                                 max_tokens=800, messages=[...])
   text = llm_client.answer_text(resp)
   ```

   `max_tokens` is the answer length. Do not add room for thinking: the wrapper adds it.
   Take the text only through `llm_client.answer_text` — the first block of an answer can be reasoning.
   An async call that needs a deadline passes `deadline="measured"`, not `asyncio.wait_for` with a
   number: the deadline is computed from the model's measurement and includes thinking.
3. Add the task to `methodology/llm_task_modes.json`:

   ```json
   "my_module.my_function": {"mode": "think", "why": "judgement: ..."}
   ```

   `think` — there is inference between input and answer; `read` — the answer comes from reading.
   In doubt and there is reference data — `disputed`, and decide by measurement.
4. Run `pytest tests/unit/test_llm_task_modes.py`. It is red if a call has no key, if the key is not
   in the table, or if a key in the table has no call.

5. If one job makes several calls (a consilium, a consultation), wrap its entry point with
   `@api_spend_log.run("name")`: an exception marks the run as failed. If the job ends with nothing and
   no exception, call `api_spend_log.run_failed("reason")`.
6. If the call is scheduled and its input may stay the same, do not ask the same thing again: remember
   the answer by the request fingerprint (examples: `memory_consolidation._answered`, `night_investigator._ask`).
   If the request holds a list, remember the answer per item, not per batch: one new item shifts the
   batches and the request looks different. Wrap the call in `with api_spend_log.items([item fingerprints]):`,
   and `api_waste` will see a batch whose every item was already answered.

Repeats, cut answers and failed runs are counted once a week by `api_waste`: the line arrives in the
Monday digest, and `python3.11 api_waste.py` shows it by task. If the same question is asked on
purpose, add the task to `api_waste.DELIBERATE`. The price of a new model goes to
`methodology/llm_prices.json`.

Fields of the table and of the model profile are in the [reference](../reference/llm_thinking.md).
