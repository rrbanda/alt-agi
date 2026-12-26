---
title: One evening in Mattermost
description: The closed-evening journey that was actually walked — questions, one swing pot, a journal entry, and a rule check.
---

# One evening in Mattermost

The person never calls the API. They talk in Mattermost, and Hermes calls alt-agi. This page is the journey walked as the user `raghu` on the evening of 25 December 2026, a NYSE holiday. The last completed trading session on record was 24 December. Every line below is something that was asked and answered, or a record that was read back afterward.

The map of who speaks where is [How a person actually uses it](../concepts/personas.md#how-a-person-actually-uses-it). This page is one pass through that map.

## Where to talk

| They want | Where | Who answers |
|---|---|---|
| The strategy alt-backend trades for them | `#trading` | `@pm` |
| An idea that is not a strategy yet | `#lab` | `@quant` |
| Their own pot: rules, cash, a journal, a check before they click | the direct message with `@coach` | `@coach` |

`@analyst` posts in `#research` and does not chat. A question in the wrong room gets the wrong voice. On this evening `#trading` stayed the ALT-ORB-01 day, `#lab` stayed the NVDA idea, and the new pot never left the `@coach` thread.

The person's Mattermost user id has to be on `MATTERMOST_ALLOWED_USERS` for `coach`, `pm`, and `quant`. A missing id is dropped, and the notice names the profile file to edit. Hermes has to be running. Both were true before the replies below.

## What was already there

`@coach` was asked what pots exist. The answer was one: ALT-ORB-01, autonomous, paper, executed by alt-backend. No advisory pot.

`@pm` was asked what the last completed session did. The answer was 24 December, from the stored regime, ranking, and fills. One sentence in a later reply called the holiday a Saturday. In US/Eastern it was still Friday evening.

`@quant` was asked where the NVDA idea stands. Idea `idea_64ab5bc7636e5930` is in FEEDBACK. The research verdict is `already_failed`. Four choices are waiting on the owner. None was picked. Nothing in `#lab` places an order.

## Starting a pot

Still in the direct message, `@coach` was asked for the approach menu and told not to create a pot yet. The reply was the same menu everyone sees: the notice, the six questions, and the approaches in a fixed order. ALT-ORB-01 was listed as the autonomous strategy already running. No pot was written.

The pot started when the person answered in their own words. The message named the purpose, a two-year horizon, about three hours a week, the loss scenario, a drawdown plan triggered at 15% below the high of the last 63 sessions, the approach Swing trader, the label Fun money, and two rules: no single name over 15% of the pot, and flat in a name when earnings are within one day.

`@coach` repeated that as a draft and asked for the window. The person confirmed it, including 63 trading days.

The first approval card used rule names alt-agi does not store (`concentration`, `earnings_flat`). That card was denied. Nothing was created. The next card was approved. Its arguments were `template` `swing_trader`, label Fun money, `max_weight` at 15, and `flat_into_events` for earnings within 1 day. The plan carried the purpose, the loss scenario, and the drawdown trigger. A card is safe to approve only when those fields are the words already sent. The post in the thread truncates the arguments, so `template` can be hidden even when the call includes it.

The stored pot is `FOUNDER-FUN-MONEY`, owner `founder`, paper, label Fun money. It sits next to ALT-ORB-01. Questions stay in the `@coach` thread. The office sync later created the private channel `#pot-fun-money-nmoney` and recorded its id on the pot, so the evening review has its own room and does not fall back to `#trading`.

## The journal

The person asked `@coach` to journal a declined buy of AAPL: no order, no shares. That was written at once, with no approval card. The snapshot is `PROFILE_DECISION` `person-change:chg_ee2f4249d6224953a43c`, action declined, side none.

A second message added the reason: no size had been chosen, and a name would not be added until it had been checked against the 15% rule. Notes are a journal card, `chg_d2e012edf5a94cf0bc29`, not another snapshot. Both can be undone until about 04:51 UTC on 27 December.

## Cash, then a check

A check of 10 shares of AAPL was asked while the book was empty. The reply said every rule was clean. That was not a pass. The imagined buy was priced at $345.67, about $3,456.70, against $0 of cash, so the book value became $0 and the 15% rule had no weight to measure. The "$3,585.40 peak" was ten shares times an AAPL high, not money that had been in the pot. The person told `@coach` not to journal a buy and not to record an idea. Nothing was written.

The starting cash was then stated as 2000, with no positions. A placeholder is refused. `@coach` will not invent the amount. The holdings card showed cash from 0 to 2000 on `FOUNDER-FUN-MONEY` and was approved. The book snapshot `person-change:chg_9a1303ff984f4e6fa39e` reads cash 2000 and no positions. Fifteen percent of 2000 is 300.

A check of 1 share of AAPL, not yet bought, came back a breach: $345.67 is 17.28% of the $2,000 book, over the 15% rule. The earnings rule was clean. The drawdown line compared that one share with the 27 November high of $358.54, which is 3.59% under the high and inside the 15% trigger. The person said they were not buying. No trade was journaled. The book is still cash 2000 and no positions.

A buy that costs more than the cash still makes the book value zero, and that check still returns ok. That is a defect in the weight rule, not a clean bill of health.

## What this evening did not do

No order was sent anywhere. No AAPL idea was stored. The NVDA choice in `#lab` was not made. `@chief` and `@product` were not asked a new question. The first pot card used rule names alt-agi does not store; it was denied before the call ran. An approved card with an unknown kind already gets a 422 that lists the real kinds.
