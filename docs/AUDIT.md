# Audit: the silent failures

Session 20's red-team of the build (2026-11-16, at v0.28.0). A silent failure is one that loses
money or protection without an error, an alert or a red test. The ten most probable are ranked
by probability times the euros at stake on a small account; each names the test that fails when
its guard is removed. Three were real and are fixed; seven were guarded, and the guard was proven
by breaking it. Session 20a (2027-01-01) crossed every state an order waits in with what can change
meanwhile, and made the mutation pass of the order path. Nothing here is evidence of returns (DECISIONS D62).

## Method

- **Read-only first.** The money-path modules were read against the failure modes the prompt
  lists; a suspected gap was confirmed by a failing test before any fix.
- **A guard is proven by removing it** (lite's rule, `docs/knowledge/legacy-findings.md`): the
  guarding line was changed on a copy of the tree and the tests named below were run. Every
  mutant in the table was killed; the tests are the proof, and each can be repeated by hand.
- **Mutation pass.** One operator changed per mutant (a comparison, `and`/`or`, `not`, `is`,
  `in`, a sign, `min`/`max`, a boolean, a value's fallback), and the tests that cover the mutated line run
  against it: by Session 20 over six packages, by Session 20a over the order path alone.

## The ten

| # | Failure | Before | Guard, and the test that fails without it |
|---|---|---|---|
| 1 | **New risk on an account nobody reconciled.** The freeze read "the latest run is not green": a machine that had never reconciled, or whose last green run was days old (an outage, a failing heartbeat), cleared buys and conversions | real | `execution/freeze.py` (D179): no run, a run not green, or a green one older than `execution.reconcile.max_age_seconds` freezes new risk at the gate, the executor's staging and both rebalancers. `tests/unit/test_execution_freeze.py`; `test_service_jobs.py::test_a_cycle_with_no_recent_reconciliation_reconciles_before_it_decides`; `test_paper_order_test.py::test_a_machine_whose_reconciliation_has_aged_reconciles_before_it_places` |
| 2 | **A deposit that reads as a loss.** An owner's flow was placed in the return on the day he dated it, not the day the broker credited it: a transfer of 30 % of the book credited two days late read as −30 % on one day and +30 % on another, leaving −9 % in the month and a fall the breakers measure | real | `capital/twr.py: reached_on` (D184): the day the account's cash showed it. `test_capital_units.py::test_a_transfer_credited_after_its_date_is_never_a_loss_and_then_a_gain`; `test_book_breakers.py::test_the_books_flows_are_the_capped_books_or_the_accounts` |
| 3 | **An update that leaves the machine on a version nobody judged.** `update.sh` ran under `set -e`: a unit that failed to start, or a closed terminal during the 15-minute wait, ended it on the new tag with no rollback and no alert | real | one rollback on every failure and signal (D182). `test_deploy_scripts.py::test_a_new_version_that_does_not_start_is_rolled_back`, `::test_units_that_do_not_stop_leave_the_previous_version_running`, `::test_an_interrupted_update_is_rolled_back` |
| 4 | **IBKR's no-market-data warning (`o354`) confirmed on a quote it should not rest on**: real-time-only classes, a stale or undated delayed quote, a limit outside the collar; or any unknown warning confirmed | guarded | `execution/replies.py`, `execution/quotes.py`. Four mutants of the reply policy and one of the freshness check, all killed by `test_execution_replies.py` and `test_execution_quotes.py`; none of the reply policy's 31 mutants survived the pass, and one of the quote policy's does (the collar's ceiling at exact equality) |
| 5 | **A second order after a restart or an unanswered placement** | guarded | the cOID is looked up before every placement (`ibkr/orders.py`) and an unknown outcome waits out the grace period (`execution/executor.py`). Killed by `test_ibkr_orders.py` and `test_execution_executor.py` |
| 6 | **A position left without its stop, or with a stop larger than the position, after a partial fill or beside an exit** | guarded | `execution/protective.py` (coverage is the position less the exits working beside it). Killed by `test_execution_protective.py` and `test_exits.py` |
| 7 | **The kill switch cancelling protective stops, or reading as off when it cannot be read** | guarded | `execution/killswitch.py` (a sell of a security is kept; any read failure is ON). Killed by `test_execution_killswitch.py` |
| 8 | **A conversion in the wrong direction, or a foreign balance driven negative** | guarded | `execution/fx.py`, the gate's `margin_use` checks on a buy and on a conversion, reconciliation's `negative_cash`. Killed by `test_execution_currency.py`, `test_pretrade_commitments.py`, `test_pretrade_reasons.py`, `test_execution_reconcile.py`; every mutant of a leg's direction was killed |
| 9 | **The paper guard bypassed**: a write on an account without a paper prefix under profile `paper` | guarded | `ibkr/guard.py`, checked by the client, the gate and the write boundary. Killed by `test_order_path_guards.py`, `test_pretrade_reasons.py`, `test_execution_boundary.py` |
| 10 | **An option left to expire, or traded past its last session**, because the last tradable session was computed from the wrong venue or ignored a holiday | guarded, two tests added | `calendars/service.py: last_tradable_session` and the gate's date checks. The pass found the gate's two boundaries untested (the last session itself, the first day of the mandatory-close window); `test_pretrade_reasons.py::test_an_option_trades_on_its_last_session_and_not_the_day_after` and `::test_the_mandatory_close_window_opens_on_its_first_day` close them. Killed with `test_calendars_service.py`, `test_calendars_breaker.py` |

Item 1 changed three owner commands: the paper order test and the execution test reconcile
before they place (a `reconciliation` step in their reports), and a decision cycle that finds
no run in force reconciles before it plans. A dry run, which writes nothing, plans as that
cycle would.

## The other candidates

Read and found guarded, with what the mutation pass says of the module that guards each.

| Candidate | Guard |
|---|---|
| A delayed quote treated as fresh; an option on a delayed quote or underlying | `execution/quotes.py` (one surviving mutant, the collar's ceiling at exact equality) |
| A competing session, or a lost Gateway login, leaving the bot silently disconnected | the keepalive's `tickle`, re-login and alerts (`ibkr/session.py`), a config check that a failed re-login alerts within one heartbeat, the heartbeat's `session` line; outside the six packages |
| An eligibility bypass through a new universe row or stock candidate | the gate asks the jurisdiction's policy for every buy and refuses an instrument nobody describes (`execution/pretrade.py`, `jurisdiction/`) |
| A point-in-time leak | every store read is bounded by `as_of` (`tests/unit/test_store_guards.py`, `test_store_point_in_time.py`); the research harness's own tests perturb data after `as_of` |
| A research run on an unlocked or edited pre-registration | the lock holds the file's SHA-256 and its merge commit (`research/prereg.py`, `research/registry.py`) |
| LLM injection altering a hypothesis or an owner command | `llm/` cannot import `decision/`, `execution/` or `ibkr/` (import contract); commands are parsed by a deterministic grammar and confirmed |
| The release workflow tagging twice or publishing without notes | `release.yml` leaves an existing release alone and fails on a missing or empty changelog section (`tests/unit/test_changelog.py`, `test_workflows.py`) |
| A market-wide halt ignored, or one stock's halt blocking a venue | `calendars/incidents.py`, `calendars/halt_feeds.py` (in the pass) |
| Integer rounding breaching the cash floor | the gate's cash check counts the whatif's own cost, every open commitment and the floor |

## While an order waits

Session 20a (2027-01-01, DECISIONS D252). An order waits in six places, and five things can change meanwhile. Each cell is
one case of `tests/unit/test_order_waiting.py`, for a buy (`test_a_buy_waits_while_something_changes[<state>-<change>]`), for a
sale (`test_a_sale_waits_while_something_changes[…]`) and for the stop that rests beside them
(`test_a_resting_stop_outlives_every_change[<change>]`). Every case ends with the same check: no buy goes out against the
change, and what a sale does not sell is under a stop.

**A buy**

| It is | A brake trips | The book's cash runs out | The mode is lowered | The kill switch | The quote expires |
|---|---|---|---|---|---|
| planned, staged, or sent without an answer | waits | waits | waits | waits | waits |
| resting | cancelled | rests (it was paid for when it was cleared) | cancelled | cancelled | rests at its price |
| filled in part | cancelled; what filled is kept and gets its stop | rests; likewise | cancelled; likewise | cancelled; likewise | rests; its stop waits for a quote |
| being cancelled | ends, and none follows | ends | ends | ends | ends |

**A sale**

| It is | A brake trips | The book's cash runs out | The mode is lowered | The kill switch | The quote expires |
|---|---|---|---|---|---|
| planned or staged | goes out | goes out | waits under the stop | goes out | waits under the stop |
| sent without an answer | goes out | goes out | ends, and its stop comes back | goes out | **without a stop** until there is a quote; the owner is told |
| resting or filled in part | is repriced | is repriced | rests | is repriced | rests at its price |
| being cancelled | its stop comes back once the cancel is final | likewise | likewise | likewise | **without a stop** until there is a quote; the owner is told |

**A resting stop** outlives all five untouched.

The two bare cells are the rule that no order is sent without a fresh quote (§5.11), which holds for a stop too: the alerts
`RESTORE_FAILED` and `STOP_MISSING` repeat each heartbeat, and the stop goes out with the first quote.

**What the table found.** Each was reproduced by a test that failed on v1.37.0.

| Fault | Guard, and the test that fails without it |
|---|---|
| A positions reading in the second of a purchase, or that did not show it yet, held the store's position down for days: its stop and its sale were refused as a short | `execution/exposure.py: store_position`; `test_one_reading_that_misses_a_fill_does_not_leave_it_without_a_stop` |
| One empty positions reading cancelled every stop | `execution/protective.py`; `test_a_position_that_reads_smaller_keeps_its_stop_until_read_so_again` |
| A sale whose sending failed and could not be repeated kept its stop cut until it expired | `execution/executor.py`; `test_a_sale_that_never_left_gives_its_stop_back_when_the_window_ends` |
| An order at the broker whose intent had ended was followed by nobody, and reconciliation stayed green | `execution/executor.py`, `execution/reconcile.py`; `test_an_order_listed_after_its_intent_expired_is_cancelled`, `test_an_order_that_outlives_its_intent_is_drift_and_heard_of` |
| A buy resting at the broker stayed when the mode was lowered | `execution/executor.py`; the two `mode` cells of a buy |
| A buy of another live level took this one's money | `execution/executor.py`; `test_no_money_is_converted_for_a_buy_of_another_level` |
| A buy or a conversion cancelled half done left the book's cash too high until IBKR listed its trades | `execution/pretrade.py`; `tests/unit/test_execution_book_cash.py` |

## The mutation pass

Session 20a, second part (2027-01-01): the 22 files that size, check, send, cancel or protect an order, the three that
turn real money on and off among them, as they stand in v1.37.4. Each small change is made alone, in memory, and the
tests that reach its line run against it, every one of them if need be. With no change made, all of them pass.

| | |
|---|---:|
| Changes tried | 3,018 |
| A test fails | 2,845 |
| No test fails, and nothing that matters changes | 173 |

On the first pass 243 went unseen, 6 had no test and 181 were doubtful. New tests, 179 of them, close those that touched
money, a refusal, an exit or what the owner is told; each change was made again and a test fails. The 173 left are of five kinds:

- **instant** (47): the exact second of an expiry or a wait, or an amount equal to its limit to the cent. Either side is right.
- **words** (25): a log line or its level, the wording of a report or an alert.
- **default** (14): the default of a parameter or field that every caller gives.
- **never** (32): a case ruled out before it gets there, by the type or an earlier check.
- **same** (55): both ways end alike: another check refuses it, or the number is the same.

| File | Changes | Left | Where, by kind |
|---|---:|---:|---|
| `capital/allocation.py` | 75 | 1 | never 1: `unfilled` |
| `capital/managed.py` | 90 | 5 | instant 1: `compose`; default 1: signatures; never 1: `_marked`; same 2: `compose` 2 |
| `capital/planner.py` | 386 | 24 | instant 5: `_select`, `_protected_question`, `_raised` 3; words 1: `_schedule`; never 5: `_working`, `_opened`, `_candidates`, `_after_year_end`, `_reserve_holdings`; same 13: `_candidates` 2, `_plan_line` 2, `_pace`, `_schedule` 4, `_later_date_question`, `_raised` 3 |
| `decision/book_cash.py` | 52 | 1 | instant 1: `pending` |
| `decision/breakers.py` | 196 | 8 | instant 3: `judge`, `_held`, `_ideas_brake`; words 1: `stored_report`; default 2: signatures 2; never 1: `_reading`; same 1: `read` |
| `decision/rebalance_thesis.py` | 373 | 14 | instant 2: `_enter`, `_trip`; words 2: `_candidate` 2; never 3: `_home_shares`, `_spend`, `_resolve`; same 7: `__init__`, `_currency` 2, `_in_base`, `_decide`, `_enter`, `_listing` |
| `execution/book_holdings.py` | 37 | 2 | instant 1: `expected_units`; same 1: `out_of_step` |
| `execution/boundary.py` | 76 | 6 | words 4: `_move` 4; default 1: signatures; never 1: `_settle_placement` |
| `execution/brake.py` | 19 | 0 | none |
| `execution/capped_book.py` | 62 | 1 | instant 1: `_own_part` |
| `execution/currency.py` | 178 | 15 | instant 6: `_fund_currency`, `repatriate` 3, `_pays_to_come_home`, `_await_fill`; words 3: `_cost_home`, `_limit` 2; default 1: signatures; never 3: `_need`, `_open`, `repatriate`; same 2: `_reference`, `_convert` |
| `execution/executor.py` | 210 | 15 | instant 4: `_moved_within_grace`, `_follow`, `_closing`, `_retry`; words 6: `_cancel_all` 3, `_place_one` 3; default 1: signatures; same 4: `_work_one`, `_place_one` 3 |
| `execution/exits.py` | 108 | 3 | instant 1: `_replace`; never 2: `_settle_one`, `_replace` |
| `execution/exposure.py` | 92 | 3 | instant 2: `_modify_sizes`, `count_sells`; same 1: `count_sells` |
| `execution/freeze.py` | 9 | 0 | none |
| `execution/modes.py` | 66 | 2 | same 2: `_release_forced` 2 |
| `execution/pretrade.py` | 515 | 44 | instant 9: `_unit_mismatch` 2, `_shape`, `_incoming`, `_currency_cap`, `_commitments`, `_caps_check` 2, `_issue`; words 4: `_evaluate`, `_no_short`, `_cash_and_caps`, `_conversion_cash`; default 5: signatures 5; never 10: `_local`, `_calendar_checks`, `_commit`, `_no_short`, `_cash_and_caps`, `_conversion_cash`, `_incoming`, `_currency_cap`, `_unfilled`, `_issue`; same 16: `_unit_mismatch` 2, `_local`, `_calendar_checks`, `_book_rates`, `_read_conversion`, `_no_short`, `_cash_and_caps`, `_conversion_cash`, `_currency_cap`, `_book_check`, `_book_committed`, `_commitments` 3, `_caps_check` |
| `execution/protective.py` | 237 | 18 | instant 5: `_stop`, `_unanswered`, `_unexplained_drop`, `_gap_step` 2; words 2: `limit_offset`, `_gap_step`; default 3: signatures 3; never 2: `_open`, `verify`; same 6: `_survey`, `_unanswered`, `_cover`, `_cut`, `reprice_gaps`, `_gap_step` |
| `execution/reconcile.py` | 175 | 10 | instant 6: `_recorded`, `_recent`, `_fresh` 2, `_book_cash`, `_match`; words 2: `_cash` 2; never 2: `_cash`, `_match` |
| `execution/runtime.py` | 13 | 1 | never 1: `open_order_path` |
| `store/breakers.py` | 19 | 0 | none |
| `store/live_store.py` | 30 | 0 | none |

**A real fault came out of it, the eighth of this session.** When the reserve sells to pay for an idea, the sale is enlarged by
its own costs. The enlargement was added to what was needed, not to what the first count of whole units brought, and tried
once. When rounding up had covered between a half and the whole of the costs, the second count sold the same units and the
planner gave up with plenty left in the reserve: the idea waited. In a simulation of one holding this met 1 to 2 % of the sales at
EUR 110 a unit, 4 to 7 % at EUR 30 and 26 to 43 % at EUR 5. `capital/planner.py: spread_funding` now raises the sale until it pays, or
says that the whole reserve would not; `test_a_funding_sale_raises_its_need_whenever_the_holdings_can` holds it.

**Session 20's pass** (v0.28.0) took six packages: 3,392 changes, 2,629 seen, 391 unseen (32 of them closed then), 337
doubtful, 33 without a test, two ended in an error of the tool. What it left open in the files above is closed by this one. The rest is not
pursued: the owner's tests on paper (`execution/live_test.py`, `capability_probe.py`, `paper_test.py`), option ideas
(`decision/thesis_options.py`, `vehicle_selector.py`), tax and calendars. None of it is claimed harmless.

## Observations left as they are

- The currency manager sizes a conversion against the base cash less the conversions already
  working out of it, not less the open buys in the base currency. The gate then counts every
  commitment and refuses a conversion the cash cannot cover, so the trade waits with an alert
  instead of converting less. It fails closed.
- `engines/risk` has no reader until a stock book exists (D181).
- A credit that arrives after the day's last NAV reading and is matched before midnight UTC is
  still counted in that reading (D184).
