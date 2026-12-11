#!/usr/bin/env python3
"""Doorway Pyramid: a reserve-survivor bot for the Pump.fun paper sprint.

The bonding curve pays the patient and taxes the curious.  A coin that has
already attracted a broad crowd, survived its first real dip, and keeps
pulling fresh SOL into the curve is a different animal from a newborn mint
with three wallets shouting at each other.  This bot therefore buys proof,
not promises:

* a small probe only after many distinct buyers have shown up;
* larger tranches only when the real reserve climbs to a new shelf;
* a full harvest before the curve completes, because the door is where
  the easy multiple ends and the write-off risk begins;
* an immediate exit when one seller takes a large bite out of the reserve,
  since that is usually the first page of the rug, not the last.

Everything is integer lamports, every tie is broken by mint address, and
the same event stream always produces the same order stream.
"""

import json
import bisect
import math
import sys
from collections import deque

LAMPORTS = 1_000_000_000
MIN_ROUND_TRIP = 10_000_000          # 0.01 SOL, the guardrail's yardstick
DOOR_RESERVE = 74 * LAMPORTS         # harvest before the 85 SOL completion
MAX_POSITIONS = 5
MAX_ORDERS = 16
ORDER_CAP_BPS = 98                   # stay a breath under the 1% order cap


def as_int(value, default=0):
    """Protocol integers arrive as decimal strings; never trust them."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class Coin:
    """Everything the bot remembers about one mint's short, loud life."""

    __slots__ = (
        "mint", "creator", "born_slot", "first_slot", "first_real",
        "real", "virtual_quote", "virtual_token", "peak_real", "peak_price",
        "trades", "buys", "sells", "buy_volume", "sell_volume", "buyers",
        "sellers", "buyer_volume", "creator_bought", "creator_sold",
        "history", "history_slots", "last_trade_slot", "shock_slot", "completed",
        "entered_slot", "entry_real", "last_add_real", "tranches",
        "peak_value", "cost_seen", "cooldown_until", "ever_held",
        "exited_peak", "failed_until", "desired_stake", "last_buy_slot", "banked", "fresh_volume",
    )

    def __init__(self, mint, slot):
        self.mint = mint
        self.creator = None
        self.born_slot = None
        self.first_slot = slot
        self.first_real = None
        self.real = 0
        self.virtual_quote = 0
        self.virtual_token = 0
        self.peak_real = 0
        self.peak_price = 0.0
        self.trades = 0
        self.buys = 0
        self.sells = 0
        self.buy_volume = 0
        self.sell_volume = 0
        self.buyers = set()
        self.sellers = set()
        self.buyer_volume = {}
        self.creator_bought = 0
        self.creator_sold = 0
        self.history = []
        self.history_slots = []
        self.last_trade_slot = slot
        self.shock_slot = -10 ** 9
        self.completed = False
        self.entered_slot = None
        self.entry_real = 0
        self.last_add_real = 0
        self.tranches = 0
        self.peak_value = 0.0
        self.cost_seen = 0
        self.cooldown_until = -1
        self.ever_held = False
        self.exited_peak = 0
        self.failed_until = -1
        self.desired_stake = 0
        self.last_buy_slot = -10 ** 9
        self.banked = False
        self.fresh_volume = 0

    @property
    def price(self):
        if self.virtual_token <= 0:
            return 0.0
        return self.virtual_quote / self.virtual_token

    def note_reserves(self, slot, real, virtual_quote, virtual_token):
        if self.first_real is None:
            self.first_real = real
        self.real = real
        self.virtual_quote = virtual_quote
        self.virtual_token = virtual_token
        self.peak_real = max(self.peak_real, real)
        self.peak_price = max(self.peak_price, self.price)
        if not self.history_slots or self.history_slots[-1] != slot:
            self.history_slots.append(slot)
            self.history.append(real)
        else:
            self.history[-1] = real
        cut = bisect.bisect_left(self.history_slots, slot - 2400)
        if cut > 64:
            del self.history_slots[:cut]
            del self.history[:cut]

    def reserve_delta(self, slot, lookback):
        """Real-reserve change over roughly the last `lookback` slots."""
        if not self.history:
            return 0
        target = slot - lookback
        index = bisect.bisect_right(self.history_slots, target) - 1
        older = self.history[max(0, index)]
        return self.real - older

    def top_buyer_share(self):
        if self.buy_volume <= 0 or not self.buyer_volume:
            return 1.0
        return max(self.buyer_volume.values()) / self.buy_volume

    def creator_share(self):
        if self.buy_volume <= 0:
            return 0.0
        return self.creator_bought / self.buy_volume


class DoorwayPyramid:
    def __init__(self):
        self.coins = {}
        self.cash = 10 * LAMPORTS
        self.positions = {}
        self.pending = {}
        self.pending_buys = set()
        self.pending_sells = set()
        self.active = set()
        self.wallet_mints = {}
        self.loose = False
        self.order_counter = 0
        self.first_slot = None
        self.round_trips = set()
        self.bought_mints = {}
        self.peak_equity = float(10 * LAMPORTS)
        self.last_scan_slot = -10 ** 9

    # -- bookkeeping -----------------------------------------------------
    def coin(self, mint, slot):
        found = self.coins.get(mint)
        if found is None:
            found = Coin(mint, slot)
            self.coins[mint] = found
        return found

    def observe(self, event, slot):
        kind = event.get("event")
        mint = event.get("mint")
        if not mint:
            return
        coin = self.coin(mint, slot)
        if kind == "CreateEvent":
            coin.creator = event.get("creator") or event.get("user")
            coin.born_slot = slot
            coin.note_reserves(
                slot, 0,
                as_int(event.get("virtual_quote_reserves") or
                       event.get("virtual_sol_reserves")),
                as_int(event.get("virtual_token_reserves")),
            )
            return
        if kind == "CompleteEvent":
            coin.completed = True
            return
        if kind != "TradeEvent":
            return
        real_before = coin.real
        amount = as_int(event.get("quote_amount") or event.get("sol_amount"))
        coin.trades += 1
        coin.last_trade_slot = slot
        user = event.get("user") or ""
        if event.get("is_buy"):
            coin.buys += 1
            coin.buy_volume += amount
            seen_elsewhere = self.wallet_mints.get(user, set()) - {mint}
            if not seen_elsewhere:
                coin.fresh_volume += amount
            self.wallet_mints.setdefault(user, set()).add(mint)
            coin.buyers.add(user)
            coin.buyer_volume[user] = coin.buyer_volume.get(user, 0) + amount
            if user == coin.creator:
                coin.creator_bought += amount
        else:
            coin.sells += 1
            coin.sell_volume += amount
            coin.sellers.add(user)
            if user == coin.creator:
                coin.creator_sold += amount
            # One seller removing a sixth of the curve is the fire alarm.
            reference = max(real_before, as_int(event.get("real_quote_reserves")
                                                or event.get("real_sol_reserves")))
            if reference > 0 and amount >= reference * 0.06:
                coin.shock_slot = slot
        if coin.real >= 5 * LAMPORTS or True:
            pass
        coin.note_reserves(
            slot,
            as_int(event.get("real_quote_reserves") or
                   event.get("real_sol_reserves")),
            as_int(event.get("virtual_quote_reserves") or
                   event.get("virtual_sol_reserves")),
            as_int(event.get("virtual_token_reserves")),
        )

        if coin.real >= 5 * LAMPORTS:
            self.active.add(mint)

    def absorb_fills(self, fills):
        for fill in fills or []:
            gone = self.pending.pop(fill.get("client_id"), None)
            if gone:
                self.pending_buys.discard(gone[0])
                self.pending_sells.discard(gone[0])
            if fill.get("status") != "filled":
                coin = self.coins.get(fill.get("mint"))
                if coin is not None and fill.get("side") == "buy":
                    coin.failed_until = coin.last_trade_slot + 400
                continue
            mint = fill.get("mint")
            quote = as_int(fill.get("quote_lamports"))
            if fill.get("side") == "buy" and quote >= MIN_ROUND_TRIP:
                self.bought_mints[mint] = self.bought_mints.get(mint, 0) + quote
            if fill.get("side") == "sell" and mint in self.bought_mints:
                self.round_trips.add(mint)

    def absorb_account(self, account, slot):
        if not account:
            return
        self.cash = as_int(account.get("cash_lamports"), self.cash)
        fresh = {}
        for item in account.get("positions") or []:
            mint = item.get("mint")
            tokens = as_int(item.get("token_amount"))
            if mint and tokens > 0:
                fresh[mint] = {
                    "tokens": tokens,
                    "cost": as_int(item.get("cost_lamports")),
                }
                coin = self.coin(mint, slot)
                if coin.entered_slot is None:
                    coin.entered_slot = slot
                    coin.entry_real = coin.real
                    coin.last_add_real = coin.real
                    coin.ever_held = True
                coin.cost_seen = max(coin.cost_seen, fresh[mint]["cost"])
        for mint in self.positions:
            if mint not in fresh:
                coin = self.coins.get(mint)
                if coin is not None:
                    coin.cooldown_until = slot + 4000
                    coin.exited_peak = max(coin.exited_peak, coin.peak_real)
                    coin.desired_stake = 0
                    coin.banked = False
                    coin.entered_slot = None
                    coin.tranches = 0
                    coin.peak_value = 0.0
                    coin.cost_seen = 0
        self.positions = fresh

    def position_value(self, mint):
        """What the curve would pay for the whole bag, before sell fees."""
        position = self.positions.get(mint)
        coin = self.coins.get(mint)
        if not position or coin is None or coin.virtual_token <= 0:
            return 0.0
        tokens = position["tokens"]
        return coin.virtual_quote * tokens / (coin.virtual_token + tokens)

    def equity(self):
        total = float(self.cash)
        for mint in self.positions:
            total += self.position_value(mint) * 0.9875
        self.peak_equity = max(self.peak_equity, total)
        return total

    # -- judgement -------------------------------------------------------
    def demand_score(self, coin, slot):
        """Higher is a broader, fresher, better-survived crowd."""
        if coin.completed or coin.real <= 0:
            return -1e18
        buyers = len(coin.buyers)
        flow = coin.reserve_delta(slot, 300)
        slower = coin.reserve_delta(slot, 1200)
        buy_share = coin.buy_volume / max(1, coin.buy_volume + coin.sell_volume)
        dip_ratio = coin.real / coin.peak_real if coin.peak_real else 0.0
        score = 0.0
        score += math.log1p(coin.real / LAMPORTS) * 2.2
        score += math.log1p(buyers) * 1.7
        score += max(-2.0, min(3.0, flow / (4 * LAMPORTS))) * 1.5
        score += max(-2.0, min(3.0, slower / (10 * LAMPORTS)))
        score += (buy_share - 0.5) * 4.0
        score += dip_ratio * 1.4
        score -= coin.top_buyer_share() * 3.0
        score -= coin.creator_share() * 2.0
        if slot - coin.shock_slot < 900:
            score -= 6.0
        return score

    def surge_worthy(self, coin, slot):
        """A bundled launch still climbing: the door-or-death lane."""
        real_sol = coin.real / LAMPORTS
        age = slot - (coin.born_slot if coin.born_slot is not None
                      else coin.first_slot)
        if coin.completed or slot < coin.cooldown_until or slot < coin.failed_until:
            return False
        if coin.exited_peak and coin.real < coin.exited_peak * 1.20:
            return False
        if coin.mint in self.positions or self.pending_buy(coin.mint):
            return False
        floor = 12.0 if self.loose else 15.0
        if real_sol < floor or real_sol > 52.0 or age > 240:
            return False
        burst = coin.reserve_delta(slot, 60)
        climb = coin.reserve_delta(slot, 300)
        need_burst = 5 if self.loose else 8
        need_climb = 12 if self.loose else 18
        if burst < need_burst * LAMPORTS and climb < need_climb * LAMPORTS:
            return False
        total = coin.buy_volume + coin.sell_volume
        if total <= 0 or coin.buy_volume / total < 0.85:
            return False
        if coin.buy_volume <= 0 or coin.fresh_volume / coin.buy_volume < 0.65:
            return False
        if slot - coin.shock_slot < 120:
            return False
        return True

    def dip_worthy(self, coin, slot):
        """Proven crowd, real pullback, first sign of recovery."""
        if coin.completed or slot < coin.cooldown_until or slot < coin.failed_until:
            return False
        if coin.exited_peak and coin.real < coin.exited_peak * 1.20:
            return False
        if coin.mint in self.positions or self.pending_buy(coin.mint):
            return False
        age = slot - (coin.born_slot if coin.born_slot is not None
                      else coin.first_slot)
        if age > 900 or coin.peak_real < 28 * LAMPORTS:
            return False
        ratio = coin.real / coin.peak_real if coin.peak_real else 0
        if ratio < 0.52 or ratio > 0.78 or coin.real < 14 * LAMPORTS:
            return False
        if len(coin.buyers) < 110 or coin.trades < 220:
            return False
        total = coin.buy_volume + coin.sell_volume
        if total <= 0 or coin.buy_volume / total < 0.53:
            return False
        if coin.top_buyer_share() > 0.15 or coin.creator_share() > 0.20:
            return False
        if coin.reserve_delta(slot, 120) <= 0:
            return False
        if slot - coin.shock_slot < 300:
            return False
        return True

    def probe_worthy(self, coin, slot, hungry):
        if self.surge_worthy(coin, slot):
            return True
        real_sol = coin.real / LAMPORTS
        age = slot - (coin.born_slot if coin.born_slot is not None
                      else coin.first_slot)
        buyers = len(coin.buyers)
        if coin.completed or slot < coin.cooldown_until or slot < coin.failed_until:
            return False
        if coin.exited_peak and coin.real < coin.exited_peak * 1.20:
            return False
        if coin.mint in self.positions or self.pending_buy(coin.mint):
            return False
        if real_sol < (10.0 if hungry else 15.0) or real_sol > 55.0:
            return False
        if buyers < (36 if hungry else 10000) or coin.trades < (70 if hungry else 160):
            return False
        if age < 120:
            return False
        if coin.first_real and coin.first_real > 45 * LAMPORTS:
            if coin.peak_real < coin.first_real * 1.08:
                return False
        if coin.peak_real and coin.real < coin.peak_real * 0.70:
            return False
        if coin.top_buyer_share() > 0.18 or coin.creator_share() > 0.25:
            return False
        if coin.buy_volume < coin.sell_volume * 1.55:
            return False
        if coin.reserve_delta(slot, 300) < 0:
            return False
        if slot - coin.shock_slot < 900:
            return False
        return True

    def pending_buy(self, mint):
        return mint in self.pending_buys

    def pending_sell(self, mint):
        return mint in self.pending_sells

    # -- order shaping ---------------------------------------------------
    def next_id(self, tag):
        self.order_counter += 1
        return "%s-%d" % (tag, self.order_counter)

    def buy_orders(self, coin, target, orders, tag):
        """Split a target into cap-sized tranches the harness will accept."""
        cap = int(coin.real * ORDER_CAP_BPS / 10_000)
        if cap < MIN_ROUND_TRIP:
            return 0
        spent = 0
        while target - spent >= MIN_ROUND_TRIP and len(orders) < MAX_ORDERS \
                and spent == 0:
            amount = min(cap, target - spent)
            if amount < MIN_ROUND_TRIP:
                break
            client_id = self.next_id(tag)
            orders.append({
                "side": "buy",
                "client_id": client_id,
                "mint": coin.mint,
                "quote_lamports": str(amount),
                "max_slippage_bps": 2600,
            })
            self.pending[client_id] = (coin.mint, "buy")
            self.pending_buys.add(coin.mint)
            coin.last_buy_slot = coin.last_trade_slot
            spent += amount
            if spent >= target:
                break
        return spent

    def sell_order(self, mint, orders, slippage=3000):
        position = self.positions.get(mint)
        if not position or self.pending_sell(mint) or len(orders) >= MAX_ORDERS:
            return False
        client_id = self.next_id("exit")
        orders.append({
            "side": "sell",
            "client_id": client_id,
            "mint": mint,
            "token_amount": str(position["tokens"]),
            "max_slippage_bps": slippage,
        })
        self.pending[client_id] = (mint, "sell")
        self.pending_sells.add(mint)
        return True

    def bank_order(self, mint, orders, fraction=0.5):
        position = self.positions.get(mint)
        coin = self.coins.get(mint)
        if not position or coin is None or coin.banked:
            return False
        if self.pending_sell(mint) or len(orders) >= MAX_ORDERS:
            return False
        amount = int(position["tokens"] * fraction)
        if amount <= 0:
            return False
        client_id = self.next_id("bank")
        orders.append({
            "side": "sell",
            "client_id": client_id,
            "mint": mint,
            "token_amount": str(amount),
            "max_slippage_bps": 3000,
        })
        self.pending[client_id] = (mint, "sell")
        self.pending_sells.add(mint)
        coin.banked = True
        return True

    # -- the actual trading brain ---------------------------------------
    def decide(self, slot):
        orders = []
        equity = self.equity()
        elapsed = slot - (self.first_slot or slot)
        hungry = len(self.round_trips) < 25 and elapsed > 18_000
        # The guardrail wants twenty round trips; if the clock is winning,
        # widen the surge gate rather than finish below the bar.
        self.loose = False

        # Exits first: a freed slot is worth more than a fresh opinion.
        for mint in sorted(self.positions):
            coin = self.coins.get(mint)
            if coin is None:
                continue
            value = self.position_value(mint) * 0.9875
            coin.peak_value = max(coin.peak_value, value)
            cost = max(1, self.positions[mint]["cost"])
            held = slot - (coin.entered_slot or slot)
            reason = False
            slippage = 3000
            if coin.completed or coin.real >= DOOR_RESERVE:
                reason = True
            elif slot - coin.shock_slot <= 3:
                reason, slippage = True, 4000
            elif coin.peak_real and coin.real < coin.peak_real * 0.74:
                reason = True
            elif coin.peak_value > cost * 1.35 and value < coin.peak_value * 0.78:
                reason = True
            elif value < cost * 0.88 and held > 40:
                reason = True
            elif held > 220 and coin.real < coin.entry_real * 1.25 \
                    and value < cost * 1.35:
                reason = True
            elif (coin.creator_bought > 0 and
                  coin.creator_sold > coin.creator_bought * 0.45 and
                  value < cost * 1.25):
                reason = True
            elif held > 1600 and value < cost * 1.30:
                reason = True
            elif slot - coin.last_trade_slot > 3600 and value < cost:
                reason = True
            if reason:
                self.sell_order(mint, orders, slippage)

        if len(orders) >= MAX_ORDERS:
            return orders

        # Pyramid adds: only up the stairs, never down into the basement.
        held_mints = [m for m in self.positions if not self.pending_sell(m)]
        for mint in sorted(held_mints,
                           key=lambda m: -self.demand_score(self.coins[m], slot)):
            coin = self.coins[mint]
            if coin.real >= DOOR_RESERVE or coin.completed:
                continue
            shelf = max(coin.last_add_real * 1.16,
                        coin.last_add_real + 5 * LAMPORTS)
            if coin.real >= shelf:
                coin.desired_stake = int(min(equity * 0.70,
                                             max(coin.desired_stake * 1.8,
                                                 equity * 0.30)))
                coin.last_add_real = coin.real
            if self.pending_buy(mint) or slot - coin.last_buy_slot < 2:
                continue
            if self.positions[mint]["cost"] >= coin.desired_stake:
                continue
            if coin.tranches >= 14:
                continue
            if self.position_value(mint) < self.positions[mint]["cost"] * 1.10:
                continue
            if coin.reserve_delta(slot, 300) < 0:
                continue
            current = self.position_value(mint)
            room = equity * 0.70 - current
            if room < MIN_ROUND_TRIP:
                continue
            tranche = min(room, coin.desired_stake - self.positions[mint]["cost"])
            cash_room = self.cash - equity * 0.04
            tranche = int(min(tranche, cash_room))
            if tranche >= MIN_ROUND_TRIP:
                spent = self.buy_orders(coin, tranche, orders, "add")
                if spent:
                    coin.tranches += 1
            if len(orders) >= MAX_ORDERS:
                return orders

        # Fresh probes, best crowd first, while a seat is free.
        if slot - self.last_scan_slot < 6:
            return orders
        self.last_scan_slot = slot
        open_seats = MAX_POSITIONS - len(self.positions) - sum(
            1 for item in self.pending.values() if item[1] == "buy")
        if open_seats <= 0:
            return orders
        candidates = [self.coins[m] for m in self.active
                      if slot - self.coins[m].last_trade_slot <= 1500
                      and self.probe_worthy(self.coins[m], slot, hungry)]
        candidates.sort(key=lambda c: (0 if self.surge_worthy(c, slot) else 1,
                                      -self.demand_score(c, slot), c.mint))
        for coin in candidates[:open_seats]:
            if self.surge_worthy(coin, slot):
                probe = int(min(equity * 0.30, coin.real * 0.14,
                                self.cash * 0.55))
            else:
                probe = int(min(max(0.18 * LAMPORTS, equity * 0.022),
                                equity * 0.055))
            cash_room = int(self.cash - equity * 0.05)
            probe = min(probe, cash_room)
            if probe < MIN_ROUND_TRIP:
                break
            spent = self.buy_orders(coin, probe, orders, "probe")
            if spent:
                coin.desired_stake = probe
                coin.entered_slot = slot
                coin.entry_real = coin.real
                coin.last_add_real = coin.real
                coin.tranches = 1
                coin.ever_held = True
            if len(orders) >= MAX_ORDERS:
                break
        return orders

    def handle(self, message):
        kind = message.get("type")
        if kind == "hello":
            capital = message.get("capital") or {}
            self.cash = as_int(capital.get("lamports"), self.cash)
            self.peak_equity = float(self.cash)
            return None
        if kind != "batch":
            return None
        slot = as_int(message.get("slot"))
        if self.first_slot is None:
            self.first_slot = slot
        for event in message.get("events") or []:
            self.observe(event, slot)
        for mark in message.get("marks") or []:
            coin = self.coin(mark.get("mint"), slot)
            coin.note_reserves(
                slot,
                as_int(mark.get("real_quote_reserves")),
                as_int(mark.get("virtual_quote_reserves")),
                as_int(mark.get("virtual_token_reserves")),
            )
        self.absorb_fills(message.get("fills"))
        self.absorb_account(message.get("account"), slot)
        return {
            "type": "reply",
            "seq": message.get("seq"),
            "orders": self.decide(slot),
        }


def main():
    bot = DoorwayPyramid()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        reply = bot.handle(message)
        if reply is not None:
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()


if __name__ == "__main__":
    main()
