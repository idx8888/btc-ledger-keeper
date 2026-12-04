# Strategy: breakout trend bot for BTC Ledger

## What the bot sees

One closed 15-minute candle per line on stdin, quoted in pBTC
(ETH, SOL, RAY against BTC), in the order ETH, SOL, RAY. Prices are
decimal integer strings; every amount the bot computes is an exact
integer in pBTC, never a float. The bot answers each line with exactly
one JSON decision (`hold`, `buy` with a whole percent, or `sell` with a
whole percent) and exits at end of input.

## What the practice window looks like

On the practice window (1–4 Dec 2026) all three alts are flat chop for
about two days and then break out together, gaining 7–10% against BTC
in the last ~12 hours. Chasing every 15-minute wiggle loses to the 0.3%
fee and to whipsaw: the house one-candle momentum baseline finishes at
0.788 BTC with a 21% drawdown, far below simply holding 1 BTC. So this
bot trades rarely, only on genuine multi-hour breakouts, and otherwise
sits in BTC.

## Entry

An asset is bought only when both of these hold:

- up at least **1.5% over the last 6 hours** (24 closes), and
- still up at least **0.05% over the last 4 hours** (16 closes),

i.e. a breakout that is still moving, not a single spiked candle. Size is
**33% of total holdings** per entry, at most three positions at once, and
no new entries in the last 4 steps (an order decided on the last step
never fills, and a one-candle hold is not worth the round-trip fee).

## Exit

A held position is sold in full (100%) when any of these fires:

- it trails **2.5% below its peak close** since entry (trailing stop),
- it falls **4% below its entry close** (hard stop), or
- it is down **1% over the last 12 hours** (48 closes, trend gone).

## Equity guard

The bot keeps its own ledger — BTC balance, quantities, pending orders —
mirroring the replay rules (orders fill at the next candle's open, 0.3%
fee), so it can size buys against unspent BTC and estimate its own total
holdings. If estimated equity falls **3% below its peak**, it liquidates
every position and stops buying for 8 steps. On the practice window the
guard never fires; it is there for a crashing final window.

## Determinism

No randomness, no clock, no network, no file access: the same candles
always produce the same decisions. Orders are sized so pending buys can
never exceed the BTC balance, so fills are never rejected for
insufficient funds.

## Practice backtest (faithful replay of the house engine)

| Bot | Score (pBTC) | Final BTC | Worst drawdown | Trades |
| --- | --- | --- | --- | --- |
| This bot | 1,036,170,887,652 | 1.0566 | 1.93% | 9 |
| Hold (no trades) | 1,000,000,000,000 | 1.0000 | 0.00% | 0 |
| House momentum baseline | 620,892,344,722 | 0.7880 | 21.20% | 440 |

The bot enters the breakout at step 230–231 in all three assets and rides
it to the end of the window. In a flat final window it would trade only a
few times and finish near 1 BTC; in a down-trending one the entry rule
keeps it mostly out of the market.
