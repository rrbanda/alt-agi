---
id: "0008"
title: "Bridge lists pots for channel reconciliation"
status: draft
areas:
  - alt_agi/api/auth.py
contracts:
  - api
done_when:
  - tests/integration/test_role_confinement.py::test_the_bridge_can_list_pots_for_channel_reconciliation
non_goals:
  - creating Mattermost channels (alt-infra I3)
  - any new endpoint or field (GET /v1/profiles/reviews already returns each pot's strategy_id, label and channel_id)
  - widening the bridge to other reads (profiles, books, checks, persons)
---

# 0008 — Bridge lists pots for channel reconciliation

## Problem and evidence
- Spec 0001's persona layer gives every advisory pot its own private `#pot-<label>` channel. alt-infra's
  bridge (the run-reader principal, `altinfra-bridge`) creates the channel and records its id with
  `PUT /v1/profiles/{id}/channel` (spec 0004, merged).
- The bridge cannot find out which pots exist. Its confined allow-list has the `PUT` but no read of
  the pots, so alt-infra task I3 is blocked. Found by the spec 0004 review and the 2026-12-21
  Mattermost inventory.
- Until I3 runs, the 18:05 pot reviews post into `#trading`, and `hermes-cron-sync --roles` keeps the
  single pot-review job because no pot has a channel (spec 0002).

## Scope
Add `GET /v1/profiles/reviews` to the run-reader role's confined allow-list in `alt_agi/api/auth.py`.
That endpoint already lists every advisory pot visible to the caller with its `strategy_id`, `label` and
`channel_id`, honouring the token's `environments`. Nothing else changes: the bridge still cannot read
profiles, books, checks or persons, and every other run-reader rule stays as it is.

## Done when
`test_the_bridge_can_list_pots_for_channel_reconciliation`: the run-reader principal gets 200 from
`GET /v1/profiles/reviews` with each pot's `strategy_id`, `label` and `channel_id`; an
environment-restricted bridge token sees only its environments' pots; the run-reader still gets 403
`ROLE_PRINCIPAL_FORBIDDEN` on `GET /v1/profiles`, `GET /v1/profiles/{id}` and `GET /v1/persons/me`.

## Risks and rollback
- The bridge learns each pot's label and review status (due, heartbeat, reconfirm), which it needs to
  name channels and which it already posts about. No book, P&L or rule content is exposed.
- Revert = this spec's commit; the bridge then can't list pots again.
