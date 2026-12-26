# Personas — alt-agi for more than one strategy

alt-agi started as the intelligence service of one strategy: ALT-ORB-01, the opening-range
breakout the alt-backend worker trades. This page is the product and architecture of alt-agi
for **any** trader or investor, without changing what ALT-ORB-01 and alt-backend rely on.

## The product in one paragraph

For every person or strategy (a **profile**), alt-agi answers four questions around a
decision the person makes in their own brokerage: *what should I know* (public facts checked
against my rules), *what did I decide* (the decision record), *what happened* (the outcome
over my horizon) and *is this helping* (measured value). alt-agi never places, cancels or
sizes an order for an advisory profile. Only a **gate** profile (ALT-ORB-01 today) has its
records read by an execution system, and that system (alt-backend) owns the strategy code and
the execution.

## Two modes: advisory and autonomous

| | **Advisory profile** (the person executes) | **Autonomous strategy** (alt-backend executes) |
|---|---|---|
| Who acts | The person, in their own brokerage | alt-backend's strategy worker: **paper first, live later**, as the strategy is configured |
| alt-agi's role | Rules vs book vs facts, reviews, journal, outcomes | Decision-of-record gate records the worker reads (fail-open), measurement (levers, gate value), the experiment loop, the evidence for paper → live |
| Defined by | A stored profile from a template (`PUT /v1/profiles`) | alt-backend's strategy registry (code) — never a user-created row, so a gate can never come from data |
| Today | Built (rules, checks, reviews) | ALT-ORB-01 (paper, autonomous) |

A person may run both: a core they manage themselves (advisory) and a systematic strategy
alt-backend trades for them (autonomous), each its own profile.

## How a person actually uses it

The person never calls alt-agi, and never starts Hermes. They talk in Mattermost, in a channel or a
direct message. Hermes calls alt-agi. The brokerage is where an advisory order is clicked. ALT-ORB-01
is the one strategy that submits orders, and alt-backend owns that. One owner per install. Only
`#decisions` and `#ops-critical` notify. A clean day is silence, and silence can be trusted.

| They are trying to | Where they talk | Who answers | What they get |
|---|---|---|---|
| Know what is waiting on them | `#decisions`, or a DM with `@chief` | `@chief` | The morning brief and the evening wrap: decisions, missed work, nothing else. A card is approved with a reaction on the card. `@chief` never changes a rule or a trade |
| Understand the strategy that trades for them | `#trading` | `@pm` | After the close, the session debrief: each fill and each skip, in plain language, from the recorded outcome. A question in the channel is answered there. A write waits for their approval in the thread |
| See the public research behind that day | `#research` | `@analyst` | Posts only. Premarket check, regime review, catalyst review. They do not chat with `@analyst` |
| Run their own money | `#pot-<label>`, or a DM with `@coach` | `@coach` | The interview, the rules in their words, the check against their book, and the journal of what they already did. `@coach` never says buy, sell, or how much |
| Turn an idea into a tested strategy | `#lab` | `@quant`, with `@analyst` researching in the background | Questions until the idea is precise, an honest research note, a spec they approve in the thread, then a verdict. Nothing in `#lab` places an order |

`@product` in `#product` answers questions about the product from recorded signals. That is not a
trading journey. `@sre` in `#ops` is the operator's, not the trader's.

### Starting a pot

In the DM with `@coach` the person says what the money is for. The menu is the same for everyone,
in a fixed order, with the time, the failure mode, and a sourced base rate. Nothing is ranked for
them. They pick. They state the rules as if-then, including the loss they will tolerate and the
drawdown plan, in their own words. A number `@coach` writes into a rule must be a number they
typed. The pot is one approval card. After that, the pot has a private channel.

### Before they click in the brokerage

They say what they are considering, in the pot channel or the DM: the symbol, the side, the size
if they have one, how long they mean to hold it, and why. `@coach` evaluates that pot's rules on
the book as it would be after the trade, against fetched facts, and lists what would get worse.
It asks for their read. It does not choose. They place or decline the order in the brokerage, then
tell `@coach` what they did. That journal entry is recorded without an approval prompt and can be
undone within 24 hours. A change to a rule, a holding, or an idea is a card they approve.

### What arrives without them asking

The check is computed whether or not they speak. `@coach` speaks only when that check is not
clean, on the cadence of the template they picked.

| Persona | Before the open | When they change the book or an idea | After the close | On a longer clock |
|---|---|---|---|---|
| Discretionary day trader, index futures day trader | `@coach` speaks by 09:28 ET only if the loss limit, a stand-down name, or a macro print is not clean. A clean morning is silence | The check runs again immediately | A review only if the day's check is not clean | Monthly feedback |
| Swing trader, event-driven trader, short seller | Silence | The check runs again immediately | A review only if not clean | Weekly heartbeat, monthly feedback |
| Directional options trader, premium seller | Silence | The check runs again immediately | A review only if not clean | Monthly feedback |
| Fundamental investor, equity-income investor | Silence | Silence. A fill does not by itself re-check the pot | A review only if a filing, a dividend, or a weight is not clean | Monthly feedback |
| Strategic asset allocator, tactical asset allocator, retirement investor | Silence | Silence | A review only if a band or the plan is not clean | Monthly contribution check, quarterly rebalance and re-confirmation of the rules |
| Investment advisor (household) | Silence | Silence | A review only if the household check is not clean | Weekly, monthly, and quarterly across the member pots |

The systematic day trader does not have this voice. Their session is `#trading`: `@pm` after the
close, `@analyst` posting the public checks into `#research`, and a card in `#decisions` when a
measured change to ALT-ORB-01 is ready for them to accept or leave.

### A strategy that does not exist yet

In `#lab` they say the idea in their own words. `@quant` asks until the universe, the cadence, the
entries, the exits, the risk, and the goal are theirs. `@analyst` checks it against recorded
findings and the published cost model and does not chat. `@quant` brings the verdict back into
the thread: promising, doubtful, already failed, or infeasible. A spec is shown in the thread and
runs only after they approve it. The trial verdict comes back as numbers. Live trading is not a
step in this journey.

**Paper → live for an autonomous strategy** is never automatic. It needs the evidence alt-agi
already produces for ALT-ORB-01's experiments — backtest, out-of-sample and replication verdicts,
fidelity, a forward paper record over a minimum window and its outcome versus the baseline — plus
pre-set risk limits, a kill switch, and a human decision recorded as a merged change in
alt-backend (the promotion-PR pattern). alt-agi never switches a strategy to live by itself.

**Configuring a strategy** means choosing an implementation alt-backend has and setting its
parameters inside the bounds its catalog publishes (the experiment catalog pattern). A new kind of
strategy is new alt-backend code, reviewed like any other.

## Split of responsibilities

| | alt-backend | alt-agi | Hermes (agent harness) |
|---|---|---|---|
| Strategy code, execution, brokerage | ✔ | — | — |
| Profile (who, rules), book copy, decisions, outcomes | exports what it executes | ✔ stores, validates | — |
| Public facts (prices, earnings, filings, halts, dividends, macro) | — | ✔ fetches (one provider layer) | reads via MCP |
| Deterministic checks (rules vs book vs facts) | — | ✔ | — |
| Agent work (reviews, briefs, chat) and when it runs | — | tools, record, verifier | ✔ |

## Domain model

- **Profile** (`persona_profiles`, one JSON document per `strategy_id`): identity (persona,
  category, horizon, decision right), a **template**, and a list of typed **rules**. A new
  persona is a profile record, not code. Builtin profiles — ALT-ORB-01 and one per template —
  are code; custom profiles live in the table. ALT-ORB-01's identity never depends on the table.
- **Rules** (discriminated by `kind`): `loss_limit`, `stand_down_names`, `flat_into_events`,
  `macro_blackout`, `max_weight`, `target_allocation`, `min_income`, `covered_calls_only`,
  `premium_budget`, `trend_filter`, `contribution_plan`. Ideas carry their own implicit rules
  (invalidation level, events inside the planned hold, new filings since the idea).
- **Templates** (code): the common personas — day trader, swing, event, short seller,
  options, premium seller, fundamental, income, allocator, tactical, retirement — each a
  default rule set and the skills that fit. A profile = template + its own values.
- **Person-owned records** (snapshots, account environments only): `EQUITY_BOOK` (cash,
  positions, fills, cash flows — never orders), `PROFILE_IDEA` (thesis, side, planned hold,
  invalidation, benchmark), `PROFILE_DECISION` (taken / declined), `PROFILE_OUTCOME`
  (decision + book + window; P&L computed on read).
- **Public facts** are never typed in by a person: alt-agi fetches them per symbol and day
  (close, trend, next earnings, trailing dividends, new SEC filings, halt status, macro prints)
  through the same providers as `/v1/market-data/*`, with per-fact source and data status.
- **ProfileCheck** (one typed output, deterministic producer): every rule evaluated against
  the book, the ideas and the facts → `ok | attention | breach | unknown` per rule, with the
  values and sources used. A fact a rule needs but could not be fetched is `unknown` and named,
  never silently clean. `clean` = every rule `ok`.

## Persons and pots

Most people split their money into one to three pots (a retirement account, a taxable account, a
strategy run for them). A **person** (`PUT /v1/persons/{id}`, admin) lists the principals that act for
them and the autonomous strategies run for them; each advisory profile names its `owner` and a pot
`label`. `GET /v1/persons/me` and the MCP tool `get_my_pots` resolve the person from the authenticated
principal, never from text the agent supplies, and return the pots: autonomous (stage, executed by
alt-backend) and advisory (template, environment). One principal acts for one person.

## Starting out: the menu and the person's plan

`GET /v1/onboarding` (MCP `get_approach_menu`) returns the same thing to everyone: what alt-agi does
and never does, the interview questions (purpose, horizon, time, a loss scenario, a drawdown plan,
rules as if-then statements) and every approach in a fixed order — what it is, the time it takes,
what can go wrong and, for active styles, the base rate once with its source
(`contracts/approach_menu.py`). Nothing is ranked or filtered for a person, and alt-agi never says an
approach suits anyone.

The person picks; the agent drafts the rules from their words and shows the draft. The pot is created
by one explicit card, `create_pot` / `POST /v1/persons/me/changes/pot` (template, label, rules, and the
`plan` — purpose, loss scenario, drawdown plan — in their own words; the strategy_id is minted from the
person and the label). **Thresholds are the person's**: when an agent writes a rule (`create_pot`,
`change_profile`), every number in it must appear in `source_message`, otherwise 422
`THRESHOLD_NOT_STATED` (`analytics/rule_words.py`); the agent asks instead of choosing. The plan is shown
back to them later (a sell-off, a quarterly re-confirmation) and changes only as a card.

## The drawdown plan, shown back

The person writes their drawdown plan while the market is calm, with their own trigger
(`plan.drawdown_trigger_pct`, over `drawdown_window_sessions`, default 63). The daily check values their
current stock holdings at each fetched close over that window; at or past the trigger it carries a
`plan:drawdown` result (attention) and the review quotes their plan verbatim (`analytics/profile_plan.py`).
Before any trade that reduces risk, the decision check returns `your_plan`. An agent may set the trigger
only from a number the person stated.

## Before a decision

"I'm thinking of buying NVDA": `GET /v1/persons/me/decision-check` (MCP `check_decision`, owner only,
read-only) evaluates the pot's own rules on the book **as it would be** after that trade — the
position added at the latest fetched close, cash moved, and an idea carrying the planned hold and
the person's written reason — against freshly fetched facts, and lists what the trade would make
worse or create (`changes`: concentration against their maximum weight, earnings or a new filing
inside the planned hold, stand-down names, event rules), worst first, with the data gaps.
`reason_missing` and `needs_quantity` tell the agent what to ask. The agent asks for the person's
read first and never says whether to trade (`services/decision_check.py`, `analytics/decision_check.py`).

## The quiet daily review

After the 16:05 deterministic checks, Hermes' cron job `altagi-pot-reviews` (weekdays 18:05 ET,
`agent-profiles/hermes/altagi/cron-jobs.yaml`) calls `get_pot_reviews` (`GET /v1/profiles/reviews`):
every advisory pot's stored checks over the window, whether its review ran, and `due` — the pots
whose latest check is not clean and not yet reviewed. It begins one `profile-review` run per due pot
(`begin_run(skill="profile-review", subject=<the pot>)`, which still refuses without a stored check
and dedupes per pot and session). A clean day starts no run and the job replies `[SILENT]`, which
Hermes does not deliver. On the week's last trading day (`heartbeat_due`) it adds one line of weekly
totals, so silence can be trusted.

## Cadence by template

Every template declares when its pots are looked at (`contracts/profile.py::Cadence`, required on
`ProfileTemplate`, shown by `GET /v1/profiles/templates`; a pot follows its template's cadence):

| Templates | Pre-open (08:45 ET) | Re-check on a change | Post-close | Periodic |
|---|---|---|---|---|
| day_trader, futures_day_trader | yes | yes | review if not clean | monthly |
| swing_trader, event_trader, short_seller | — | yes | review if not clean | weekly, monthly |
| options_trader, premium_seller | — | yes | review if not clean | monthly |
| fundamental_investor, income_investor | — | — | review if not clean | monthly |
| asset_allocator, tactical_allocator, retirement_investor | — | — | review if not clean | monthly, quarterly |
| advisor (the default cadence) | — | — | review if not clean | weekly, monthly, quarterly |

The default cadence is what every pot got before cadences existed: the 16:05 check, a review only
when it is not clean, the weekly heartbeat, the monthly feedback and the quarterly re-confirmation.

- **Pre-open check.** The scheduler job `profile.pre_open_checks` (08:45 ET, NYSE trading days)
  publishes the ProfileCheck of every pot whose cadence has a pre-open check (stand-down names,
  macro blackout, loss limit; `producer_run_id profile-check-pre-open-<date>`). The 16:05 check
  supersedes it the same day. Removing the job returns those pots to the 16:05 check only. The macro
  blackout rule warns about the *next* session's prints (right for the evening check); in the
  pre-open check that one rule is evaluated for *today's* prints instead (same facts, every other
  rule unchanged), so a print at 08:30 shows up before the open. An event re-check of such a pot made
  before that session's close (early-close aware) does the same, so a 09:10 fill does not replace the
  morning warning with tomorrow's prints.
- **The pre-open voice** (spec 0007). @coach's `pot-preopen` skill speaks in the pot's own channel
  before the open — only when that check is not clean (a PROFILE_REVIEW under the no-personal-advice
  check); a clean pre-open or event check of the session is a justified no-op (`clean_pre_open`), the
  post-close check never is. Its job (`altagi-preopen-<slug>-<hash>`, 09:05 ET staggered, retries +5 /
  +10 min, deadline 09:28) exists for each pot with a recorded channel and a pre-open cadence; `begin_run`
  waits for the stored pre-open check, and the run times out after 240 s. The profile skills read the
  pot's `cadence` (from `get_pot_reviews`) and `persona` (from `get_profile`) to set their language.
- **Re-check on a change.** On a pot whose cadence re-checks on events, a holdings or idea change runs
  the pot's check again right away (`producer_run_id profile-check-event-<date>`, superseding the
  day's earlier check). The change itself (snapshot, `person_changes` row, card) is recorded first,
  under the pot-change lock, with a `check` line `{"status": "pending"}`; the re-check runs after the
  lock is released, bounded to 20 s overall (`RECHECK_TIMEOUT_SECONDS`), so a slow data provider never
  holds up anyone else's change. The card returned to the person carries the result as its `check`
  diff line — the check before → the check now (`status: done`, `check_id`, `clean`, `counts`, and
  every rule that is not ok), e.g. "Realized P&L -600.00 is past the 500.00 daily loss limit." The
  stored card keeps `pending` (the change ledger has no card update); the result is the pot's
  ProfileCheck for the session. A failed or timed-out re-check (`status: failed | timeout`) never
  fails the change and stores nothing (publishing comes after the bounded evaluation); the session's
  ProfileCheck is the truth, and an earlier check that could not be read shows as `unknown`. The 20 s bounds the
  evaluation only, not the wait for the pot's lock.
- **One check of a pot at a time.** Every path that publishes a pot's check — the 08:45 pre-open job,
  the 16:05 job, the admin `POST /v1/profiles/{id}/check` and the event re-check — takes the pot's
  check lock (never inside the change lock), uses the pot as stored now and, just before publishing,
  re-reads the pot's latest book and ideas: a result whose inputs a newer change overtook is not
  published (`reason: superseded`; on a card `status: superseded`, "superseded by a newer change").
  The scheduled jobs log the skip and go on; the newer change's re-check becomes the current check.
- **What is due.** `get_pot_reviews` lists per pot its `template`, `cadence`, `channel_id` and
  `due_by_cadence` (`pre_open`: the date is a trading day; `daily`: the post-close review is due;
  `weekly`: the week's last trading day; `monthly`: the month's first trading day; `quarterly`: the
  quarter's first trading day — each only when the pot's cadence has it), and at the top level the
  pots per moment (`due_by_cadence.{pre_open,daily,weekly,monthly,quarterly}`). `due`,
  `heartbeat_due`, `feedback_due` and `reconfirm` are unchanged.

## Pot channels

Each pot can have its own chat channel. alt-infra's bridge creates it and records its id with
`PUT /v1/profiles/{strategy_id}/channel {"channel_id": "<id>" | null}` — read scope at the policy
layer plus a named check: only `RUN_READER_PRINCIPALS` (the bridge, `altinfra-bridge`) may call it;
anyone else, admins included, gets 403 `PRINCIPAL_NOT_ALLOWED`. The id is stored on the profile
document (`channel_id`, no migration), kept when a UI rewrites the profile, and returned per pot by
`get_pot_reviews`. ALT-ORB-01 has no pot channel (422).

## How am I doing? Targeted feedback

`GET /v1/persons/me/habits?strategy_id&window_days` (MCP `get_habits`, owner only, read-only) works
from the pot's own records over the last trading days (default 21): round trips from the book's
fills (FIFO), how long winners were held versus losers (`loss_to_win_holding_ratio` > 1 is the
disposition effect), the disposition ratio in Odean's form (on each sale day every holding counts as a
realized or paper gain or loss: `pgr`, `plr`, `pgr_to_plr` > 1 = gains taken more readily than losses),
turnover, and per rule the results of trips held while that rule showed a
breach versus trips without one — what breaking it cost. `not_measured` names what the data cannot
show: costs (fills carry no fees). Attention buys come from the stored premarket gap scan
(PremktScanResult): buys made the day the name was on the scan and how those trips did vs the others;
buys on days with no stored scan are counted, not classified (`services/attention.py`). The decision check
carries the same neutral flag, `on_attention_list`. Numbers, not
verdicts; the agent asks what the person makes of them (`analytics/habits.py`).

## Quarterly re-confirmation

Commitments decay. Each pot keeps `rules_confirmed_on`, set when the pot is created, when its rules
change, and by `confirm_rules` (`POST /v1/persons/me/changes/confirm`, implicit tier: the person says
their rules still hold, in their words). Once it is 91 days old (or was never set), `get_pot_reviews`
lists the pot in `reconfirm` and the weekly heartbeat adds one line asking — weekly until confirmed.
Every rule change is a card in `person_changes` with the person's own words as its reason.

## Monthly feedback and all pots together

On the month's first session (`get_pot_reviews` `feedback_due`) the daily job also begins one
`profile-feedback` run per pot (`skills/profile-feedback`, kind PROFILE_FEEDBACK): it reads `get_habits`
and publishes the one or two patterns that matter as numbers plus questions for the person; a month with
no fills and no closed trips is a justified no-op (`no_activity`, re-checked against the run's ledger).
The Hermes cron principal acts for no person, so pot reads are allowed to an agent only inside its run
for that pot (`pot_for_read`).

`GET /v1/persons/me/overview` (MCP `get_person_overview`, owner only) shows all advisory pots together at
fresh closes: each pot's value and holdings, combined holdings across pots (`in_several_pots`, weight of
everything — a name under each pot's limit can be large in total), and per pot the drawdown trigger the
person stated next to what their current holdings did over the window (`revealed`: deepest fall, distance
from the high).

## Approval health

`GET /v1/persons/me/approvals?window_days=30` (owner): chat actions, explicit cards approved (a verified run
with its change) vs declined or not written (a run that ended without one), implicit entries, undos, the
approve rate and `rubber_stamp_risk` (every explicit card approved over 20 or more). alt-agi does not see the
approve / decline click — that is Hermes' gate — only its outcome. A rising approve-everything rate means
fewer, better prompts (`services/approval_health.py`).

## Guardrails

- **No personal advice in agent text.** Every PROFILE_REVIEW, PROFILE_ANSWER and CHAT_NOTE an agent
  writes is refused (422) if it reads as advice: "you should / I recommend", a trade instruction
  ("Sell MSFT"), a size ("buy 50 shares"), "consider buying", or that something suits the person
  (`agent_tier/advice_phrasing.py`, checked on write and again at run verification). Quoted text is
  exempt only when it appears in the run's own evidence — the person's rule, thesis or reason as stored.
- **Thresholds are the person's** (`THRESHOLD_NOT_STATED`), **old values are verified** (`STALE_CHANGE`),
  **pots are the owner's** (`POT_FORBIDDEN`), and agents write pots only in a chat-action run.
- The approach menu and the skills are neutral: the same menu for everyone, base rates with sources,
  no suitability language. `tests/integration/test_guardrails.py` pins these.

## Changing a pot: diff cards

A person tells the agent about their own money ("bought 50 MSFT at 452", "tighten my max position to
20%"). Each change is a **diff card**: the value it replaces (`old`) and the value it writes (`new`),
plus the person's own words. alt-agi refuses a card whose `old` is not what is stored now and returns
the current value, so what the person approves is the true before → after.

| Change | Tool / endpoint | Tier | Written as |
|---|---|---|---|
| A new pot (onboarding) | `create_pot` / `POST /v1/persons/me/changes/pot` | explicit | a new advisory profile |
| Rules, pot label, plan | `change_profile` / `POST /v1/persons/me/changes/profile` | explicit | the profile document |
| Positions, cash, fills | `change_holdings` / `…/holdings` | explicit | a new EQUITY_BOOK snapshot |
| An idea (new, replaced, closed) | `change_idea` / `…/idea` | explicit | a new PROFILE_IDEA snapshot |
| What they did or declined | `record_decision` / `…/decision` | implicit | a PROFILE_DECISION snapshot |
| A note in their own words (tags, symbol) | `record_note` / `…/note` | implicit | the change ledger |
| Rules still hold as written | `confirm_rules` / `…/confirm` | implicit | `rules_confirmed_on` |
| Undo a decision or note (24 h) | `undo_change` / `…/undo` | implicit | the snapshot is quarantined / the note marked undone |

Explicit changes wait for the person's approval in the thread (Hermes' untrusted chat write server);
implicit ones are written at once and can be undone, because asking to approve everything produces
rubber-stamping (docs/product/ux-research.md). Every change is kept in `person_changes`
(`GET /v1/persons/me/changes?kind=&strategy_id=`, MCP `list_my_changes`). In chat the change runs as one `chat-action` run begun with
`subject=<the pot>`; only the pot's owner can change it, and ALT-ORB-01 is never changed this way.

## Data in

1. **What alt-backend executes** (gate strategies today, any strategy it runs later): its
   provenance-verified export → snapshots, as ALT-ORB-01's import does.
2. **What a person does elsewhere**: the person tells the agent in Mattermost; the write is
   held for their approval in the thread (Hermes) and recorded as person-reported. Profiles
   and rules can also be set through `PUT /v1/profiles/{strategy_id}` by a UI.
3. **Public facts**: fetched by alt-agi. No broker credentials live in alt-agi.

## Agents

Two generic skills read the profile and its check through MCP and adapt to the persona:
`profile-review` (after the daily check: what broke, what changed, what to look at) and
`profile-copilot` (one question about one profile, through the Copilot API). Every claim is
grounded in the run's evidence ledger like any other agent record. A clean check is a
justified no-op. Hermes owns when reviews run (one cron job per active profile, silent when
there is nothing to review).

## ALT-ORB-01 guarantees

ALT-ORB-01 keeps its identity, skills, pipeline, levers and gate reports in code; the opening-
range chain ranks every CANDIDATES snapshot except builtin advisory profiles'; the API and
MCP changes are additive. `tests/integration/test_orb_independent_of_profiles.py` drops the
profile table and checks all of it.
