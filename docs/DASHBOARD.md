---
title: Dashboard
nav_order: 5
permalink: /dashboard/
---

# Dashboard

Open it with **Open Web UI** on the app's page. If setup isn't finished, it opens the next setup page instead.

| Page | Purpose |
|---|---|
| **Dashboard** | The current plan |
| **Decision Explainer** | [Why the plan makes its choices](#decision-explainer) |
| **Bill Forecast** | [Your predicted bill, and when your power cost the most](#bill-forecast) |
| **General / Plant / Retailer Configuration, Solar Forecast** | [Settings](CONFIGURATION.md) |
| **Optional Loads** | [EV, hot water and timed loads](OPTIONAL_LOADS.md) |
| **Load Energy** | Household energy history and forecast |
| **Opt Load Energy** | Energy history and forecasts for each optional load |

The sidebar also has the **Restart MPC Energy** button, which applies saved settings.

## The Plan
The dashboard refreshes after each 5 minute price update.

**Warnings and errors** from the last hour are shown above the plan, with repeats grouped together. Wrong units and missing entities stay until you restart MPC Energy. **Dismiss** hides them until they happen again. The full history is in the app's log.

**At the top:**
- **Profit Already Today** and **Profit Remaining Today**. A negative value is a cost. Daily supply charges and retailer fees aren't included, see the [Bill Forecast](#bill-forecast) for those.
- **Peak Demand**, the highest planned import in the demand window (demand tariffs only).
- **Operating Mode** and **Override Remaining**, with a link to the [Decision Explainer](#decision-explainer).
- **Forecast Profit** for each coming day.
- Notices for any optional load that's unplugged or unavailable.

**Controls:** show or hide the control mode shading, and choose to view 1, 2, 3 or 7 days. The plan always covers 7 days.

**The plot**, from top to bottom:

| Row | Shows |
|---|---|
| **1. Power and price** | Battery (+ discharge, − charge), load, each optional load, available and used solar, inverter, and grid (+ buy, − sell) in kW. Buy and sell prices are on the right axis in c/kWh. |
| **2. State of charge (SOC)** | How full each battery or tank is. Home battery in kWh, with dashed lines for its limits. EV charge, tank level and tank temperature are on the right axis. Demand windows are red. |
| **3. Control mode** | The planned [working mode](DESCRIPTION.md#working-modes), with grid energy for each block (green for export, red for import). Hover to see its profit. |

- **Load** includes the planned optional loads and the 20% safety margin.
- Click a legend item to show or hide it. **Effective Buy / Sell Price** are hidden by default. They're the prices the plan uses after [allowing for uncertainty](HOW_IT_WORKS.md#price-uncertainty), and aren't the same as the Effective Price sensor.
- Available solar above used solar means solar is being curtailed.

| Shading | Mode |
|---|---|
| Pink | Grid Import |
| Light pink | Partial Grid Import |
| Blue | Self Consumption |
| Light green | Solar To Load |
| Green | Exporting Excess Solar |
| Dark green | Exporting All Solar |
| Yellow | Dispatching |
| Red | Unable to determine |

## Decision Explainer
Use this to find out why the plan is doing something, such as selling your battery in the evening then using the grid overnight. Open it with **Why is it doing this?** on the dashboard.

1. **When?** Choose now, a later part of the plan (up to about 36 hours ahead), or a decision from the last 24 hours.
2. **What do you want to know?** Only questions that suit that time are shown.
3. **Compare it with:** what it could have done instead, if there's more than one option.
4. Press **Explain**.

MPC Energy then makes the plan again with that choice forced, and shows what each option buys, sells and costs. The comparison runs until both options are back in the same place, which is often the next morning. It also shows what would change the decision, and what could go wrong.

- It usually takes a few seconds. If the plan is being updated, it waits for that first.
- Earlier decisions use the plan and forecasts from that time, not what happened afterwards. They're kept until MPC Energy restarts.
- Optional loads run at their planned times in both options.
- If Automatic Control was off, or there was a manual override, it tells you and explains what the plan would have done.
- Changes of mode shorter than 15 minutes are left out, unless it's what's happening now.

## Bill Forecast
Use this to predict your bill, and find the times that cost you the most.

**This is only an estimate.** Use the costs and savings as an approximate guide, and don't rely on them. Your real bill may be different, so check it with your retailer.

### Billing settings
Open **Billing settings** on the page. They apply as soon as you save them, without a restart.

**Enter every amount including GST.** Many bills list prices without GST and add it at the end. If yours does, multiply them by 1.1, e.g. a $1.50 daily charge becomes 165 c. Your [import prices](CONFIGURATION.md#generic) need to include it too.

| Setting | Description |
|---|---|
| **First Day of a Bill** | The first day of any billing period, such as on your last bill. The others are worked out from it. |
| **Billing Frequency** | Weekly, fortnightly, monthly, every 2 months or quarterly. |
| **Daily Charge** (c/day) | Your daily supply or usage charge, including GST. |
| **Other fees** | Up to 10, such as a subscription. Each is per bill, day, month, quarter or year. |
| **Government grants** | Up to 10, such as rebates and concessions. These are taken off the bill. If your bill adds GST to them, include it. |

Fees and grants are shared out to suit your billing period, e.g. a $75 per quarter grant takes $25 off a monthly bill.

### How the bill is predicted
- **Recorded** days use your actual imports and exports, at the prices at the time.
- **Planned** days are today and the next 6, from the plan. It allows for your house using 20% more than forecast, so they can look a little expensive.
- **Later** days use the average of this bill's recorded days. If it has fewer than 7, the nearest days from other bills are added.
- **Estimated** days are past days without a record, and use the same average. This includes days when MPC Energy was stopped while you were buying or selling, as it doesn't know the prices. Generic prices are fixed, so those days are still recorded.
- **Demand charge** is added for Flow Power and Generic if you have a [demand tariff](CONFIGURATION.md#demand-tariff). It uses your highest half hour so far in the demand window, and charges that peak for each month of the bill. Amber's demand times aren't recorded, so add an estimate to your other fees.

Your real bill will differ, as the forecasts can be wrong, recorded prices are rounded to the nearest cent (except for Generic) and your inverter's measurements won't exactly match your meter.

Since the 2.1.0 update, MPC Energy records each day after midnight and keeps it for 400 days. At first it can only go back as far as Home Assistant's history, which is 10 days by default.

### When your power cost the most
- **The table** lists the 5 most expensive times of the billing period. **Possible saving** is what you'd have saved by buying that energy in the cheapest 2 hours of the same day.
- **The chart** shows the cost of each half hour. A dark band across many days is a good habit to shift.

Energy used to charge your battery from the grid is included, which usually has a low possible saving. Choose an earlier **Billing period** to look back at it.

## Load Energy
Use this to check the household load forecast.

**Optional loads only appear here if [Debias Load](OPTIONAL_LOADS.md#debias-load) is on.** Loads that aren't part of your house power, such as some EV chargers, should have it off, so they aren't shown. See [Opt Load Energy](#opt-load-energy) for those.

- **Daily Usage:** each day's energy, with debiased optional loads shown separately.
- **Average by day of the week:** bars are your history, and the diamond is the forecast.
- **Time of Day Profile:** past days compared with the forecast for the day you choose.

The forecast shown doesn't include the 20% safety margin.

## Opt Load Energy
Choose a load to see its daily energy, day of the week averages and the loss profile used to forecast it. It also shows:

- **EV:** the plugged in forecast, even if Plugged In Forecasting is off, so you can check it first.
- **Solar hot water:** the predicted solar heating for each coming day.

This page needs level history, so it isn't useful for timed loads.
