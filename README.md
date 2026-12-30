# Interactive Brokers for Securo

A [Securo](https://github.com/securo-finance/securo) plugin that syncs your Interactive Brokers account through the **Flex Web Service**. It is read-only: it can't place trades or move money.

It works like the banks Securo connects to itself: you connect it from **+ Connect Bank**, it shows under **Bank Connections**, and its records carry the synced badge. Securo writes them, matching each one by its IBKR id, so a sync never duplicates anything.

**It needs Securo 0.30.0 or later**, the first release that lets plugins notify you. An older Securo is offered the plugin's 0.4.0.

Each sync brings in:

- **Cash**: one investment account per currency, with IBKR's ending cash as the balance
- **Cash activity**: deposits, withdrawals, dividends, interest, fees and taxes from the Statement of Funds (trades are left out of spending)
- **Open positions**: one asset per position, valued at IBKR's position value on the statement date
- **Trades**: the buys and sells behind each position, in the asset's transaction history. What you held before the first statement becomes one opening buy, priced at IBKR's cost basis.
- **Closed positions**: an instrument you sold out keeps its trades and realized gain, and stays listed as sold in Securo. Needs the Trades section.

![The IBKR connection on Securo's Accounts page, with one cash account per currency](docs/screenshots/accounts.png)

![Synced IBKR positions on Securo's Assets page, with a sold position listed under Sold Assets](docs/screenshots/assets.png)

Every name, id and amount in these screenshots is made up.

Short positions (such as written options) get an asset and a value, but no trade history: Securo's ledger doesn't hold short positions.

The first sync covers the last 365 days. Later syncs pick up from the last statement. IBKR finalizes Flex data once a day, so the newest day you'll see is yesterday.

Trades are dated by the day they were made in your workspace's timezone, as Securo has it set, from the trade's Date/Time (without that field, IBKR's trade date, which for an overnight trade can be the next day). IBKR doesn't say which timezone its times are in; the plugin reads them as US Eastern, which is what US accounts show. IBKR shows Australian and Japanese accounts in their own timezone: for those, fill in **Statement timezone** on the connection (for example `Asia/Tokyo` or `Australia/Sydney`; check one trade's time in IBKR against the Flex statement if unsure). Cash activity keeps IBKR's date, since IBKR gives it no time of day. A record keeps the date it was first synced with: changing a timezone, or updating from an earlier version of this plugin, dates only what is synced afterwards.

## Notifications

A sync that works can still have something to tell you, so the plugin raises three notifications in Securo:

- **Flex token about to expire**: from 14 days before your token expires. IBKR doesn't tell the plugin that date, so it needs the **Token expiry date** on the connection. If you connected before this field existed, edit the connection under the plugin and fill it in; the other fields can stay blank. Each new token needs its own date: leaving the field blank keeps the old token's. You are also told when the date looks wrong, because it was given for an earlier token or has passed while the token still works. Enter `none` to stop using a date.
- **Flex Query to fix**: some trades couldn't sync properly because your Flex Query has no Trades section, lists trades without the Execution option, or leaves out a field they need. It says what to change. Once you fix the query, it goes away with the next trade that syncs, or right away if you connect another query. Days already synced aren't read again. To bring in trades they missed, you can disconnect and connect again, but that reads only the last 365 days, and disconnecting deletes the accounts with all their transactions, including older ones and your edits, unless you choose to keep them.
- **Position changed without a trade**: the units of a position changed and no trade explains it, as with a split, a transfer between brokers or an option that expired. Securo shows the new units and value, but it only takes trades that add up to the position. So the average price and gain may be wrong, and later trades of that position may not show either. You hear about each statement's changes once, together, including those in the first 365 days. Short positions are left out.

Turn any of them off in Securo's notification preferences.

## Set up IBKR

1. In the IBKR Portal, go to **Performance & Reports → Flex Queries**.
2. Under **Flex Web Service Configuration**, enable the service and generate a **token**. Under **Should Expire After**, pick how long it lasts: IBKR's default is only 6 hours. Note the day it expires. If you restrict it by IP, allow your Securo server's public IP.
3. Create an **Activity Flex Query** with these settings:
   - **Format: XML** (Text/CSV won't work)
   - **Period: Last 365 Calendar Days.** The plugin sends its own date range with each request, and its first sync asks for that year.
   - Sections and fields:

| Section | Options | Fields to select |
|---|---|---|
| Account Information | | Account ID, Currency, Account Alias or Name |
| Cash Report | Currency breakout | Currency, Ending Cash |
| Statement of Funds | Base Currency Summary | Currency, Date, Amount (or Debit and Credit), Activity Description (or Activity Code), Transaction ID, Trade ID, Symbol, Balance |
| Open Positions | **Summary** level of detail, not lots | Conid, Symbol, Description, Asset Class, Sub Category, Currency, Quantity, Multiplier, Mark Price, Position Value, Cost Basis Money, ISIN, Side, Open Date Time |
| Trades (recommended) | Execution level | Conid, Symbol, Description, Asset Class, Sub Category, Currency, Trade ID, Trade Date, Date/Time, Quantity, TradePrice, Multiplier, Buy/Sell, Open/Close Indicator, Proceeds, Net Cash, IB Commission, IB Commission Currency, Taxes, Realized P/L |

   If your account uses models, also select **Model** under both Open Positions and Trades. Without it, a trade in an instrument that several models hold can't be matched to one of them.

4. Save the query and note its **Query ID**.

## Set up Securo

Your Securo instance needs plugins with code turned on (`PLUGINS_ENABLED=true` and the `plugins` Compose profile). See [Securo's plugin docs](https://docs.usesecuro.com/docs/features/plugins).

This version needs a Securo that syncs plugins as banks ([securo-finance/securo#1461](https://github.com/securo-finance/securo/issues/1461)).

1. As the workspace owner, install **Interactive Brokers** from the plugin catalog.
2. On **Accounts**, click **+ Connect Bank**, pick **IBKR Flex Query** under "From your plugins", and enter the **Flex Web Service token** and the **Activity Flex Query ID**. Fill in the **Token expiry date** (year-month-day, such as `2027-01-31`) to be notified 14 days before. Leave **Statement timezone** blank unless your account is Australian or Japanese (see the dates note above).

   ![IBKR Flex Query under From your plugins in Securo's connector list](docs/screenshots/connect-bank.png)

   ![The Connect Interactive Brokers form, asking for the token and the query ID](docs/screenshots/connect-form.png)

3. The first sync starts on its own. A large statement can take IBKR a few minutes to generate; if it isn't ready, the next sync collects it. **Sync now** under Bank Connections asks again.

IBKR publishes each day's activity some hours after that day ends, so the plugin asks for a day from 06:00 UTC the next day. If IBKR is later than that, a sync brings in the days before it and reports nothing wrong; the newest day follows a few hours later.

If the token stops working, the connection shows as **Expired**. Use **Reconnect** under Bank Connections and enter a new one, with its expiry date.

![An IBKR connection marked Expired, with the reconnect icon in orange](docs/screenshots/reconnect.png)

Disconnecting removes the accounts and archives the assets, as for any connected bank.

## What it can reach

- `ndcdyn.interactivebrokers.com` and `gdcdyn.interactivebrokers.com`, to request and download your statement

It has no access to your Securo data: it hands the statement's records back, and Securo writes them.

Your token is stored encrypted by Securo and only passed to this plugin.

## Development

```bash
uv run --python 3.14 --group dev pytest -q
```

The plugin itself uses only the Python standard library. [DESIGN.md](DESIGN.md) explains how it maps a statement onto Securo's records and why. The notifications' texts are in `securo_ibkr/locales/`, one JSON file per language; to add one, copy `en.json` to its code (such as `es.json` or `es-MX.json`) and translate it.

## License

MIT
