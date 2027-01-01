---
title: Sensors & Controls
nav_order: 6
permalink: /sensors/
---

# Sensors & Controls

MPC Energy creates these entities through MQTT, under the device **MPC Energy Manager Device**. Entity IDs look like `sensor.mpc_energy_manager_device_effective_price`.

**SOC** means state of charge: how full a battery is, in %.

- [Controls](#controls)
- [Sensors](#sensors)
- [Working modes](#working-modes)
- [Using Effective Price](#using-effective-price)
- [What counts as excess solar](#what-counts-as-excess-solar)

## Controls

| Entity | Type | Description |
|---|---|---|
| **Automatic Control** | Switch | The main on/off switch for MPC Energy. See [below](#automatic-control). |
| **Energy Controller** | Select | `MPC` (recommended) follows the plan. `Safe Mode` stays in Self Consumption. |
| **Control Mode Override** | Select | Forces a [working mode](#working-modes) for a while, then returns to `Disabled`. Needs Automatic Control on. |
| **Control Mode Override Duration** | Select | 5, 15, 30, 60, 120, 240 or 360 minutes, or `Till Price Change`. |

`Till Price Change` watches the import price for Grid Import, and the feed-in price for other modes. Overrides are cleared by a restart.

### Automatic Control
Find this switch in Home Assistant under **Settings → Devices & Services → MQTT → MPC Energy Manager Device**. It's off after a new install.

- **On:** MPC Energy controls your battery and [optional loads](OPTIONAL_LOADS.md) to follow the plan.
- **Off:** MPC Energy keeps planning and updating its sensors, but doesn't follow the plan. Your battery and optional loads stay as they were, so set them how you want them.

### EV controls
Each EV also adds these. See [EV](OPTIONAL_LOADS.md#ev) for details.

| Entity | Type |
|---|---|
| **`<EV name>` Charging Mode** | Select |
| **`<EV name>` Ready By Time** | Select |
| **`<EV name>` Charge Override** | Select |
| **`<EV name>` Charge Override Duration** | Select |

## Sensors

### Prices

| Sensor | Unit | Description |
|---|---|---|
| **General Price** | c/kWh | Current import price. |
| **Feed In Price** | c/kWh | Current export price. |
| **Effective Price** | c/kWh | The real cost of using more power now. See [below](#using-effective-price). |
| **Max Forecasted 12hr Feed In** | c/kWh | Highest forecast export price in the next 12 hours (the next 7 days for Generic). |
| **Estimated Price** | 0/1 | `1` while Amber hasn't confirmed the current price. |

### Profit
Negative means a net cost. Daily supply charges and retailer fees aren't included, see the [Bill Forecast](DASHBOARD.md#bill-forecast) for those.

| Sensor | Unit | Description |
|---|---|---|
| **Import Costs Today** | $ | Cost of energy imported so far today. |
| **Export Profits Today** | $ | Earnings from exports so far today. |
| **Net Profits Today** | $ | Exports minus imports so far today. |
| **Profit Remaining Today** | $ | Forecast profit for the rest of today. |
| **Profit Tomorrow** | $ | Forecast for tomorrow. The attributes `day_3_profit` to `day_7_profit`, with `day_3_date` to `day_7_date`, cover later days. Today is day 1. |

### Energy

| Sensor | Unit | Description |
|---|---|---|
| **kWh Remaining** | kWh | Stored energy available above the backup SOC. |
| **kWh Discharged** | kWh | Energy needed to fill the battery to its charge cutoff. |
| **kWh Required Overnight** | kWh | Forecast household load from now until 6 am. |
| **kWh Till Sundown** | kWh | Forecast household load from now until 6 pm. |
| **Average Daily Load** | kWh | Average household load, without debiased optional loads. |
| **Next Grid Interaction** | kWh | The next planned import or export of at least 0.5 kWh. Positive for import, negative for export. |
| **Excess Solar Remaining Today** | kWh | Planned spare solar. See [below](#what-counts-as-excess-solar). |
| **Excess Solar Tomorrow** | kWh | As above, for tomorrow. |
| **Excess Solar Day After Tomorrow** | kWh | As above, for the day after. |

These load sensors don't include the plan's 20% safety margin.

### Status

| Sensor | Unit | Description |
|---|---|---|
| **Working Mode** | – | Current [working mode](#working-modes). |
| **System State** | – | Summary of mode, grid power (`E` export, `I` import), price and today's profit. |
| **Curtailment Status** | 0/1 | `1` if solar is likely being curtailed. Sigenergy only, with Remote EMS on. |
| **Curtailment Limit** | – | What's limiting solar, and at what power. Often slightly below the inverter's limit, to allow for derating. Sigenergy only. |
| **Alive Time** | s | Time since MPC Energy started. If it stops updating, the app has stopped. |
| **Remaining API Calls** | calls | How many more requests Amber will accept before its limit resets. Amber only, `0` for other retailers. |

## Working modes
Set by the plan, or by you with **Control Mode Override**.

| Mode | Behaviour | Typically used when |
|---|---|---|
| **Self Consumption** | Solar and battery supply the house, and spare solar charges the battery. Imports only if the battery runs out. | Prices are average |
| **Exporting Excess Solar** | Charges the battery at a limited rate and exports the rest of the solar. | The battery is full, or will easily fill |
| **Exporting All Solar** | Exports all solar left after supplying the house, rather than charging the battery. Solar above the inverter's limit can still charge it. | Feed-in prices are better now than later |
| **Dispatching** | Discharges the battery to the grid. | Feed-in prices are high |
| **Grid Import** | Imports to charge the battery and supply the house. | Import prices are low |
| **Partial Grid Import** | The grid covers what solar can't, and the battery isn't discharged. | Importing costs less than using the battery |
| **Solar To Load** | Solar supplies the house only. The battery isn't charged. | Export prices are negative and the battery is better filled later |

In Self Consumption, both import modes and Solar To Load, solar with nowhere else to go is exported unless the feed-in price is negative, in which case it's curtailed.

**Unable to determine** can appear on the plot if part of the plan doesn't match a mode. If it happens now, Self Consumption is used.

## Using Effective Price
Effective Price is the cost per kWh of running an extra 1 kW load for the next hour. It counts the profit lost over the whole 7 day plan, plus battery wear and any extra demand charge. This makes it better for automations than the import price, which is irrelevant if you're running on solar or battery.

- For example, run the dishwasher when it's below 10 c/kWh.
- Use a higher price to turn a load off than to turn it on, as the load itself can change the price.
- For loads MPC Energy can plan itself, use an [optional load](OPTIONAL_LOADS.md) instead.

## What counts as excess solar
The **Excess Solar** sensors show forecast solar you could use for something extra without taking it from anything already planned.

**Included:**
- Solar the plan exports, even if you're paid for it.
- Solar the plan curtails, e.g. when feed-in prices are negative or the export limit is reached.

**Not included (already taken out):**
- Household load, including the 20% safety margin.
- Solar planned to charge the home battery.
- Planned optional loads.
- Energy exported from the home battery.

**EV charging is only taken out if the plan expects to charge the EV:**

| Situation | EV charging taken out? |
|---|---|
| Plugged in | Yes, assuming it stays plugged in |
| Not plugged in | No |
| Plugged In Forecasting on | Only for times it's expected to be plugged in |
| Charging Disabled | No |

The values change as the forecasts, prices and plan update.
