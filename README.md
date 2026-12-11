# Doorway Pyramid — Pump.fun 6h Paper Sprint bot

[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81?ref=wndavenznchole)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/wandavenus/pump-sprint-bot/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81?ref=wndavenznchole)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/wandavenus/pump-sprint-bot/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81?ref=wndavenznchole)

A deterministic paper-trading bot for make.fun's `pumpfun-replay` template,
entered in the [Pump.fun 6h Paper Sprint](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81?ref=wndavenznchole).

## Strategy

The bonding curve pays the patient and taxes the curious. This bot buys
proof, not promises, through three lanes:

- **Dip-proof lane** — a coin with a broad crowd (110+ distinct buyers) that
  already pulled real SOL into the curve, pulled back to 52–78% of its peak
  reserve, and shows the first sign of recovery. This is the main lane.
- **Surge lane** — a young coin whose reserve is exploding right now with
  buy-dominated flow; smaller, faster, and exited without sentiment.
- **Organic lane** — slower proven demand near its high.

Sizing is a pyramid: one cap-sized tranche per batch toward a target stake,
and the target only grows when the real reserve climbs to a new shelf.
Winners get harvested before the curve completes at 85 SOL, half the bag is
banked on the first real reserve dip after a good run, and a single seller
removing a tenth of the curve triggers an immediate full exit.

## Protocol

`main.py` speaks `agent-fun/replay/v2`: newline-delimited JSON on stdin
(hello, batches with events/marks/fills/account), one reply per batch on
stdout. Integer lamports everywhere, ties broken by mint address, no
network, no randomness — the same stream always yields the same orders.
