# Product UX research: alt-agi for individual traders and investors

Status: research synthesis, 2026-12-20. It draws on four evidence briefs: retail investor
behaviour, the competitive product landscape, advice-vs-education regulation, and conversational
agent UX. Sources are cited inline. Confidence: **H** = peer-reviewed or regulator primary
source; **M** = industry data or a single study; **L** = weak, or extrapolated from another
domain. This page is product design input, **not legal advice**.

## 1. Summary

- **The opportunity is real and specific.** No product we found checks a person's planned decision
  against *their own written rules* and *fetched public facts* before they decide. Trading
  journals check rules afterwards, from self-report. No broker ties the move from paper to real
  money to evidence of disciplined behaviour. The AI-finance market is heading the other way:
  assistants that place trades (Robinhood Cortex, Public Agents, Composer). alt-agi's
  "process, not picks" position is both different from the market and the safer one legally.
- **The users who need it most are the hardest to serve.**
  - Novice active traders mostly lose: in Brazil, 97% of persistent day traders lost money and
    they showed no learning (Chague et al. 2020, H). In Taiwan, fewer than 1% earned reliably
    (Barber et al. 2014, H).
  - Literacy is low: only 43% of US adults answer three basic questions correctly (Lusardi, H).
  - Overconfident investors are the heaviest options traders and the most frequent scam
    victims (FINRA Foundation, M).
- **What works is structure, not information.** The interventions with measured effects are:
  - defaults and automation (401(k) participation 86% vs 37%: Madrian & Shea 2001, H);
  - pre-commitment (Save More Tomorrow);
  - concrete if-then plans (d≈0.65 across 94 tests, though from health research);
  - less prominence for whatever triggers the bias.

  Generic performance feedback *increased* trading (Meyer et al. 2015, M). Feedback has to be
  targeted at the person's own rules and known errors.
- **The legal line decides the design.**
  - Evaluating the user's *own* rules on their *own* data, with sourced facts, is the
    lower-risk side.
  - The following are personalized advice, regulated in the US, EU and UK:
    - "You should sell or trim X";
    - amounts or sizes;
    - saying a person *fits* an approach;
    - (in the EU) "hold X".
  - Founder-only use is outside the US Advisers Act. Charging others is what brings it in.

## 2. Corrections to our earlier proposals (the evidence changed them)

| We proposed | The evidence says | Now |
|---|---|---|
| Discovery interview ends with "people like you do best with a 70/30 mix" | Matching answers to an approach is the core of robo-advice suitability, the highest-risk feature (SEC IM Guidance 2017-02; IA-1092; EU 2017/565 art. 9) | Everyone sees **the same full menu of approaches with neutral trade-offs**; the person filters and chooses; no ranking and no "fits you" |
| `/approve` on every write | Approval fatigue: 93–97% approval, 13.6% catch rate, falling to about 5% after 50+ prompts (Anthropic, H) | **Tiered approvals**: diff cards, explicit for rules, limits and holdings; implicit with undo for notes; never batched across accounts |
| Monthly performance report | Generic feedback increased trading and worsened diversification (Meyer et al., M) | **Targeted feedback**: adherence per rule, disposition ratio, turnover cost, attention-driven buys |
| alt-agi "graduates" people from paper to live | No evidence any gate works, and gating real money edges toward suitability | **User-owned readiness evidence**: alt-agi shows the record; the person sets and applies their own readiness rule |
| Risk questionnaire for onboarding | Questionnaires explain less than 15% of behaviour and are sensitive to framing; 9 of 11 tools misstated risk (CFA RF 2015; FSA FG11/05, H) | **Outcome and scenario questions** plus revealed preference from the journal; flag stated-vs-revealed mismatches |

## 3. Who the users are (evidence-backed segments)

| Segment | Evidence | What they need | Priority |
|---|---|---|---|
| **Passive savers** (the majority): retirement core, rarely trade | 67% of Vanguard 401(k) money is in managed allocations; 95% of non-advised participants made no trade in a year (Vanguard HAS 2025, M/H) | A drift check, a contribution plan, and protection from panic in drawdowns | Medium: low engagement, real value in drawdowns |
| **Core + satellite** self-directed: core plus a small active account | 49% of AAII members have 2–3 brokerage accounts; about 13% have separate accounts per strategy (L); predicted by mental accounting (Thaler) but no representative survey (gap) | Rules per pot, combined risk across pots, satellite caps | **High: the likely early adopters** |
| **Active traders** (small group, mostly losing) | Brazil, Taiwan, US day-trading and retail-options losses (H); overconfidence; attention-driven buying -4.7% over 20 days (Barber et al. 2022, H) | Checks against rules before the decision, loss limits, honest base rates, targeted error feedback | High value, high risk; paper first |
| **Novice starters**: small amounts, mobile, low literacy | Two-thirds put in $2,000 or less; average 1.4/5 on a knowledge quiz; only 23% consulted a professional (FINRA/NORC 2021, H); 45% of new UK investors didn't know losing money is a risk (FCA 2021, H) | Plain language, education in context, paper practice, base rates, no jargon | High, needs the education layer |
| **Advisors** (later) | Shared channels bring recordkeeping duties (17a-4 / FINRA); thin evidence | A channel per household; the client approves their own records | Later |

Real people split money by purpose into one to three pots (a core and a satellite, sometimes an
income pot). They don't switch identities. Changing style on the same money after losses is a
known harm pattern; the agent points it out.

## 3b. The autonomous mode (strategies alt-backend trades)

Some users don't want to place trades at all; they want a configured strategy traded for them
— on paper first, live once it has earned it. alt-backend executes; alt-agi supplies the gate
records, the measurement, the experiment loop and the paper → live evidence (ALT-ORB-01 today).

- **Journey:** pick a strategy alt-backend offers → set its parameters inside the published
  bounds (with a plain explanation of each) → backtest and out-of-sample verdicts → autonomous
  paper trading → the daily review shows what the strategy did and why (gate tiers, levers, skips)
  → after the forward window, alt-agi shows the evidence against the person's own live criteria →
  the person decides; live starts with risk limits and a kill switch, and can be paused from chat.
- **Evidence matters most here:** a backtest is not a forward record (Composer's live results
  trailed backtests by 6–15 pts in short tests, M); alt-agi's existing verdict rules (minimum
  trades, out-of-sample, replication, corner agreement, forward window) are the guard.
- **Legal:** trading for someone else is managing money — investment adviser / discretionary
  management (and broker rules if orders are routed for others), a much higher bar than advice.
  Founder-only until counsel reviews it; never offered to others by accident.
- **Novices:** an autonomous strategy does not remove the base-rate problem; it automates it. The
  same honesty applies — base rates, paper first, evidence before live, the person decides.

## 4. Positioning

**Vision.** Every trader and investor has a tireless, evidence-backed second mind that holds them
to their own rules and shows them what actually works for them.

**Mission.** Turn each person's own rules, holdings and decisions into a fact-checked check before
they decide, a quiet daily review and honest feedback, without ever making the decision for them.

**What we are not.** Not an advisor and not a stock picker. Trading happens only in alt-backend, for strategies the person configured and chose to run (paper first, live only on evidence and a human decision). We never name a security
to buy, sell or hold, never size anything, never say an approach "fits" someone, and never place
an order. (Trading for ALT-ORB-01 stays in alt-backend.)

## 5. User journeys (target experience in Mattermost)

All in one DM with `@analyst`. Every answer and write card shows the account / pot label.

1. **Start (5–8 questions, editable draft at the end).**
   - The agent states up front what it does, what it never does, and that it can be wrong.
   - It asks about purpose, horizon, time available, ability to absorb a loss, and an outcome
     scenario ("your $10k is $7k after three months, what do you do?"). These are
     Distribution-Builder style questions, not a risk questionnaire.
   - Everyone sees the same menu of approaches (long-term core, income, allocation with
     rebalancing, active swing on paper, …) with neutral trade-offs and costs.
   - For active styles it shows the base rate once, with its source ("most day traders lose
     money; 97% in one large study").
   - The person picks and states their rules as if-then statements. The agent drafts the rules
     from their words, never setting the thresholds itself.
   - It also captures the person's **drawdown plan** while the market is calm.
2. **Feed it (tiered approvals).**
   - "Bought 50 MSFT at 452, thesis …, out below 420, hold to Feb" produces one diff card
     (account, fields, old → new, source message) and `/approve`.
   - Notes and tags apply immediately, with undo.
3. **Before a decision ("I'm thinking of buying NVDA").**
   - The agent checks the person's rules and fetched facts: concentration vs their max weight,
     earnings inside the planned hold, a new filing, a macro print.
   - It asks for the written reason tied to a stated rule, and asks "what's your read?" before
     giving its view.
   - If the name is trending or a top mover, it says so neutrally. It never says buy or don't.
4. **Daily after the close (quiet unless needed).**
   - One root post per day and follow-ups in its thread. Breaches first, then items that need
     attention, then what couldn't be checked.
   - Nothing on clean days, with a one-line weekly heartbeat so silence can be trusted.
5. **Drawdown.** In a sell-off, before any big de-risking, it shows the person their own plan
   from step 1 ("you wrote: …").
6. **Monthly (targeted, not performance theatre).**
   - Adherence per rule × outcome, and what rule-breaking cost.
   - Disposition ratio (gains realised vs losses realised), turnover cost, trades bought from
     attention lists, combined risk across pots, stated vs revealed risk.
7. **Quarterly.** Re-confirm rules (commitments decay: Ashraf et al., H). Every rule change is
   logged with its reason.
8. **Paper → real money.** alt-agi shows the person's paper record against *their own* readiness
   rule. The person decides.

## 6. Design principles

1. Process, not picks: evaluate only rules the user wrote, and show the rule text, the data and
   the source.
2. Facts are fetched, never typed; missing data is named, never guessed.
3. Every fact is checkable (record id, timestamp, value inline). Citations that don't support the
   claim harm trust.
4. Ask the fewest questions that make the first review useful; ask the rest when they become
   relevant; end with an editable draft.
5. Writes are diff cards, with approval in proportion to risk. A rising approve-everything rate
   means fewer and better prompts, not more of them.
6. Quiet by default: one daily thread, a digest rather than pings, a visible heartbeat, and the
   user controls cadence and snooze.
7. Ask "what's your read?" before giving a view; keep a human decision step.
8. Teach in context and fade explanations per concept as competence shows; the user can dismiss
   them.
9. Label the account on everything; ambiguity gets a clarifying question with buttons; no
   cross-account writes.
10. Show base rates for risky styles honestly, once, with a source; don't moralise.
11. More checks for high self-rated skill, not fewer (overconfidence).
12. Measure outcomes and harm, never engagement.

## 7. Anti-patterns (do not build)

- Gamification: streaks, badges, confetti, top-mover or trending lists (+14% trading in a
  randomised trial: OSC 2022, H; worst for low literacy).
- "Approve?" on everything; long interrogations; repeated questions.
- Real-time pings for non-urgent events; @channel; holdings in shared channels.
- Sycophancy: relaxing a rule because the user pushes, or validating impulsive trades.
- "You should…", amounts, "this fits you", "hold X"; marketing as an "AI advisor" or "regulated"
  (SEC AI-washing cases 2024, H).
- Optimising on message volume, active users or thumbs-up (the GPT-4o sycophancy lesson, H).

## 8. Legal bright lines

1. Evaluate only rules the user wrote, and show the rule, the data and the source.
2. Never name, rank, screen or suggest a security, fund or ticker to buy, sell or hold.
3. Never suggest amounts, percentages, sizes or timing.
4. Never say a user fits an approach; show the full menu and let them choose.
5. Help users write their own rules from neutral templates; the tool never sets the thresholds.
6. alt-agi holds no broker credentials and never executes; trading happens only in alt-backend, for strategies the person configured and chose to run (paper first, live only on evidence and a human decision).
7. Fixed, tested refusals for buy / sell / size / "which approach is best for me"; fetched text is
   untrusted data.
8. No gamification or trade nudges.
9. Honest marketing: no "AI advisor", no "regulated", no performance claims.
10. Security to FTC Safeguards level and immutable logs from day one.
11. **Founder-only and free until a lawyer reviews it** (compensation and being "in the business"
    are what bring the Advisers Act in).
12. A plain disclaimer, not relied on as the only defence.

Open questions for counsel: does rule-breach alerting meet "analyses concerning securities" once
users pay? Can the approach menu avoid IM 2017-02 suitability? State-level exposure? Is the
product a GLBA financial institution if users type their holdings in? EU/UK perimeter (art. 9
"hold"; PERG 8.30A)?

## 9. Success metrics (HEART, plus harm)

- **Time to value:** onboarding completed in under 10 minutes; first useful review within 1
  session.
- **Task success:** share of reviews acted on or marked useful; rule breaches caught on the day
  (target ≥ 90%); zero false "clean" from missing data.
- **Approval health:** edit/reject rate above zero (all-approve means rubber-stamping).
- **Harm (target 0):** wrong facts, wrong account, messages after opt-out, any recommendation
  phrasing in outputs.
- **Outcomes over time:** rule adherence trend, disposition ratio trend, user-reported confidence
  and competence (quarterly).
- **Not used as goals:** messages, active users, thumbs-up. Fewer messages with outcomes held
  steady is success.

## 10. What alt-agi has and what it needs

| Capability | Today (main) | Needed |
|---|---|---|
| Profiles as rules, a check from fetched facts, ideas, journal, outcomes | ✔ (#78) | Pots per person (accounts), combined risk across pots |
| Chat reads and agent explanations, grounded citations | ✔ | Plain-language explanations that fade per concept |
| Chat writes behind approval | ORB experiments and notes only | Profile, holdings, ideas and decisions as **diff cards with tiered approval** |
| Onboarding | — | 5–8 question interview, the approach menu, base rates, drawdown plan, if-then rule drafting |
| Check before a decision | — | "I'm thinking of …" check against rules and facts, with written reason and "your read?" |
| Daily review delivery | alt-agi can start one on demand | One thread per day, quiet unless needed, weekly heartbeat, user-set cadence (Hermes) |
| Targeted feedback | Outcome scoring (basic) | Adherence × outcome per rule, disposition ratio, turnover cost, attention-buy flag |
| Person ↔ profile ownership | — | Mattermost identity → pots; who may read and approve |
| Refusals and recommendation filter | Advisory-only contracts | Tested refusal set; an output check for recommendation phrasing |

**Suggested order:**
1. Pots and ownership, plus diff-card writes in chat.
2. The onboarding interview and approach menu.
3. The check before a decision.
4. Daily review delivery.
5. Targeted monthly feedback.
6. Readiness evidence for paper → live.
7. Autonomous strategies beyond ALT-ORB-01: an alt-backend strategy registry and per-strategy
   configuration (alt-backend), gate profiles derived from it (alt-agi), a paper → live evidence
   card per strategy, and pause / kill from chat.

Run the product's own opt-in measurements (for example, whether a cooling-off delay helps)
rather than claiming effects the literature hasn't established.

## 11. Evidence gaps and caveats

- No representative data on how common core + satellite accounts are; no field randomised trial
  of cooling-off delays for retail traders; no controlled study of chat-based financial
  coaching. These are inferred from neighbouring evidence.
- The size of the behaviour gap is disputed (Morningstar 1.2 pts vs Fulkerson et al. 2026 about
  0.10 pts).
- Several competitor and notification figures come from vendors; several 2026 items come from
  secondary sources; the approval-fatigue figures are from a coding agent, not finance.

Key sources: Chague, De-Losso & Giovannetti (2020); Barber, Lee, Liu & Odean (2009, 2014);
Barber & Odean (2000); Bryzgalova, Pavlova & Sikorskaya (2023); Odean (1998); Barber, Huang,
Odean & Schwarz (2022); OSC Staff Notice 11-796 (2022); Madrian & Shea (2001); Thaler & Benartzi
(2004); Ashraf, Karlan & Yin (2006); Gollwitzer & Sheeran (2006); Meyer, Urban & Ahlswede (2015);
Goldstein, Johnson & Sharpe (2008); FSA FG11/05; FINRA Foundation NFCS 2024 and Investing 2020;
FCA self-directed investors (2021); Vanguard How America Saves 2025/2026; SEC IA-1092, IM Guidance
2017-02, Lowe v. SEC (1985), SEC press release 2024-36; EU Delegated Regulation 2017/565 art. 9;
FCA PERG 8.30A, PS25/22; Anthropic auto-mode research; NN/g confirmation dialogs; Lee & See
(2004); Logg et al. (2019); Dietvorst et al. (2015, 2018); Buçinca et al. (2021); Google HEART.
