---
title: How It Works
nav_order: 7
permalink: /how-it-works/
---

# How It Works

MPC Energy uses Model Predictive Control (MPC). It plans the next 7 days in 5 minute steps, applies the first step, then plans again with fresh data.

## The cycle
1. **Every 5 minutes**, about 30 seconds after the price period starts, it gets the latest prices and forecasts.
2. It solves for the most profitable plan.
3. It turns the first step into a [working mode](DESCRIPTION.md#working-modes) and sets the inverter's controls.
4. It solves again with an extra 1 kW load to get the [Effective Price](DESCRIPTION.md#using-effective-price).

In between, it checks your system and updates sensors about every 10 seconds. It also plans again if you change an EV's mode, ready by time or override, or if a [single phase guest EV](OPTIONAL_LOADS.md#charging-modes) is detected.

## Forecasts

| Forecast | Source |
|---|---|
| **Solar** | Solcast, in 30 minute steps. Solcast ends at midnight on day 7, so the last few hours repeat the day before. |
| **Household load** | Up to 28 days of your history, averaged for each day of the week and time of day. Each weekday is blended with one day's worth of the overall average, so one unusual day doesn't dominate. |
| **EV and hot water** | Learned from your history. See [Optional Loads](OPTIONAL_LOADS.md). |

The plan adds **20%** to the household load, so you don't run out overnight. For the current step, it uses measured load, and the average of measured and forecast solar.

### Prices

| Retailer | Near term | Later |
|---|---|---|
| **Amber** | Amber's own forecast, usually 12 or more hours | Recent past prices at the same time of day |
| **Flow Power** import | The integration's forecast | Average of the last 3 days at the same time of day |
| **Flow Power** export | Yesterday's prices, repeated | Same |
| **Generic** | Your price windows | Same |

If Amber data is missing, 50 c/kWh import and −10 c/kWh export are used, which discourages using the grid at those times.

### Price uncertainty
Distant prices are less reliable, so the plan adjusts them to favour acting sooner. Reported profits use the real prices.

| Retailer | Import price | Export price | Limit |
|---|---|---|---|
| **Amber** | +1% per hour ahead | −1% per hour ahead | 30% |
| **Flow Power** | −0.01% per hour ahead | −0.5% per hour ahead | 20% |
| **Generic** | −0.01% per hour ahead | No change | 1% |

## What the plan optimises
It minimises the total of:
- the cost of imports, less earnings from exports
- battery wear: your **Battery Discharge Cost** for every kWh discharged
- your demand charge, for the highest import planned in a demand window
- penalties for missing optional load targets, less any rewards you've set

It also gets a small reward for having a full battery at the end of the solar day, today and tomorrow.

It stays within your power limits, never plans to go below the backup SOC, and allows for 5% losses when charging and again when discharging.

> The demand charge is based only on the plan. It doesn't know about a peak you've already reached this month.

## When things go wrong

| Problem | Response |
|---|---|
| An error occurs | Switches to Self Consumption if Automatic Control is on, then tries again after 30 seconds |
| Amber's price isn't confirmed | Checks again every 5 seconds, and switches to Self Consumption after 10 minutes |
| An optional load is unavailable | It's left out of the plan and the dashboard tells you |
| The plan can't be solved | Tries again without optional loads |
| Home Assistant is unreachable | Tries again every 30 seconds |

If the app itself stops, the inverter stays in its last mode. The [offline monitor blueprint](https://github.com/4tiernan/mpc_energy/blob/main/yaml_examples/alive_time_monitor_blueprint.yaml) can handle this for Sigenergy.
