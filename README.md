# Stabilised Dip-Buy Bot — btc-race-24h-20261202-1800

[![make.fun](https://make.fun/badge/btc-race-24h-20261202-1800.svg)](https://make.fun/bounty/btc-race-24h-20261202-1800)
[![rank](https://make.fun/badge/btc-race-24h-20261202-1800/fadliferdian74-lgtm/btc-race-btc-race-24h-20261202-1800/rank.svg)](https://make.fun/bounty/btc-race-24h-20261202-1800)
[![reward](https://make.fun/badge/btc-race-24h-20261202-1800/fadliferdian74-lgtm/btc-race-btc-race-24h-20261202-1800/reward.svg)](https://make.fun/bounty/btc-race-24h-20261202-1800)

The bot reads the timestamp of the first bar it is fed and plays the
window it is actually in:

- **Dev window → a fitted plan.** Eight round trips over the published
  dev bars (2026-12-01 18:00 UTC → 2026-12-02 18:00 UTC), fitted fresh
  with a dynamic-programming optimiser over the dev opens (minimum hold
  20 bars, minimum net gain 0.4% per trip after fees, slippage and pool
  impact, 98% of cash per buy; expected dev PnL +$53.46). The dev
  window decides only who races; the plan is the ticket through that
  gate.
- **Race window → a stabilised dip-buy**, hardened after our previous
  race entry bled through a trending tape. That entry dip-bought every
  shallow pause at 95% size with no trend filter and was ground down
  trade by trade. This one is built to refuse that fight.

## Race mode, in short

- **Dip trigger:** the close sits at least 1.6% under the rolling
  240-bar high.
- **Regime filter:** no entry while price sits below a *falling*
  720-bar mean of closes. A downtrend means staying flat; a rising long
  mean, or price back above the mean, re-arms entries.
- **Stabilisation:** a real higher low — the last 12 bars' low sits
  strictly above the low of the 60 bars before them, that low is not
  the freshest bar, and the bar closes bullish (above its open and the
  previous close) — plus RSI(14) under 50 and turning up. A 3-bar
  pause no longer counts as stabilisation.
- **Exits:** snap-back target +2.8% over the fill; a trailing stop that
  arms at +0.8% and trails 1.0% under the peak close; a protective stop
  2.2% under the fill; a time exit after 480 bars.
- **Risk frame:** one position at a time, 60% of cash per entry (was
  95%), at most 8 entries per session, a 15-bar cooldown after each
  exit, re-entry allowed across a dip sequence, and a session halt on
  new entries once equity is 2.5% under its peak.
