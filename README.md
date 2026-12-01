# MSE + HA bot (gold) → Telegram

Python copies of **MSE Scalp v1.3** (5m, London) and **HA Zones AUTO v5** (15m, London + NY). GitHub runs it every 5 minutes from 3pm to 6am PH, Mon–Fri. Messages are tagged [MSE] or [HA].

HA weekly levels go in config.json under `ha.weekly_levels` and need updating every week. HA signals are **market** entries, so check the price before you enter.

## Setup
1. **Telegram:** create a bot in @BotFather (`/newbot`) and copy the token. Make a private channel, add the bot as **admin**, and post any message in the channel.
2. **Twelve Data:** sign up free at twelvedata.com and copy your API key.
3. **GitHub:** make this repo **public** (that keeps Actions free and unlimited). Go to Settings → Secrets and variables → Actions → New repository secret:
   - `TG_TOKEN` = bot token
   - `TD_API_KEY` = Twelve Data key
4. Go to Actions → MSE bot → **Run workflow**. With no chat id set yet, the bot posts your chat id into the channel.
5. Add a secret `TG_CHAT_ID` with that number, then run the workflow again. You should get "🤖 MSE bot online".

## Settings
Edit `config.json` to change these:
- balance
- risk %
- news times (PH time)
- rules

Keep the balance up to date yourself.

## Messages
- 🟢/🔴 limit order to place
- ✅ filled
- ⚪ cancel the pending order
- 🏁 win / ❌ loss
- 📊 daily summary
