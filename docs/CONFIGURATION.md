---
title: Configuration
nav_order: 3
permalink: /configuration/
---

# Configuration

All settings are in the web UI's sidebar. Changes take effect after you click **🔄 Restart MPC Energy**, so you can edit several pages first. Optional loads have [their own page](OPTIONAL_LOADS.md), and billing settings are on the [Bill Forecast](DASHBOARD.md#bill-forecast) page.

Settings saved in the web UI replace those in the app's **Configuration** tab in Home Assistant, which remain only for older installs.

**SOC** means state of charge: how full a battery is, in %.

- [General](#general)
- [Plant](#plant)
- [Retailer](#retailer)
- [Solar Forecast](#solar-forecast)

## General

| Setting | Description |
|---|---|
| **Risk acknowledgement** | Must be accepted before MPC Energy will run. |
| **MQTT Username / Password** | Login for your Mosquitto broker. |
| **Spike Price Warning Level** (c/kWh) | Warns you when the feed-in price is forecast to reach this in the next hour. Use `999` to turn it off. Amber only, as the other retailers' export prices follow the same pattern each day and don't spike. |
| **System Log Level** | How much detail is written to the app's log. `info` is recommended, `debug` shows the most and `warning` the least. |
| **Notification Target** | Your phone's notify service, e.g. `notify.mobile_app_pixel_10_pro`. Leave blank for none. |
| **Notification Types** | What to send to your phone: `none`, `price_spike_warning`, `error_warning` or `both`. |

**Sync from HA Options** copies settings from the app's Configuration tab into the web UI, overwriting any that differ. It's only for upgrading from 0.7 or earlier.

### When notifications are sent

| | Sent when | Phone limit |
|---|---|---|
| **Price spike** | The spike has stayed in the forecast for 9 minutes | One per hour |
| **Error** | 3 or more errors occur within 10 minutes | One per hour |

Both also appear as Home Assistant notifications, whatever the Notification Types setting.

## Plant

**Entity or value** settings accept an entity ID or a fixed number. Numbers for power are always in kW. Default entity IDs are filled in for your brand, so check they match yours. **Reset Configuration to Defaults** deletes the saved plant settings.

### General

| Setting | Description |
|---|---|
| **Plant Brand** | `Sigenergy` or `Goodwe`. |
| **Estimated Daily Load** (kWh) | Only used until there's at least one full day of load history. |
| **Battery Discharge Cost** (c/kWh) | The cost of battery wear, 7 by default. Higher values use the battery less. See the [example](#battery-discharge-cost). |

#### Battery discharge cost
Divide the price of the battery packs (without the inverter or solar) by the total energy their warranty covers.

For example, a SigEnergy stack with 5 x 8 kWh packs costs $8,320 total, each pack is covered for 23.77MWh thus:
- Energy covered: 5 × 23.77 MWh = 118.85 MWh = 118,850 kWh
- Cost: $8,320 ÷ 118,850 kWh = $0.07 per kWh = **7 c/kWh**

### Power limits (entity or value)

| Setting | What to enter |
|---|---|
| **PV Max Power** | The inverter's maximum DC solar input, not the size of your panels. See "Max. PV power" on the [Sigenergy datasheet](https://wwwstatic.sigenergy.com/content/assets/uploads/au_download/1762776304777117.pdf). |
| **Import Max Power** | Based on your main breaker, see below. |
| **Export Max Power** | Your connection's export limit or the inverter's AC limit, whichever is lower. Often 5 kW per phase. |
| **Battery Max Discharge / Charge** | The battery's rated power. |
| **Inverter Max Power** | The inverter's rated AC power. **On Sigenergy, use an entity**, as a number causes errors in the curtailment check. |

**Import limit:** single phase kW = `230 × A / 1000`, three phase kW = `3 × 230 × A / 1000`. Round down by about 10%, or more if your breaker trips.

| Main breaker | Single phase | Three phase |
|---|---|---|
| 32 A | – | 22 kW |
| 40 A | 7 kW | 27 kW |
| 63 A | 14 kW | 43 kW |
| 80 A | 18 kW | 55 kW |
| 100 A | 23 kW | 68 kW |

### Sensors

| Setting | Description |
|---|---|
| **Load, Solar, Battery, Grid Power** | Live power sensors. |
| **Inverter Power** | Sigenergy only. |
| **Power Sensor Units** | `kW` or `W`. Applies to all power sensors, control entities and power limit entities on this page. |
| **Battery / Grid Power Sign Convention** | Whether your sensors use positive or negative numbers for each direction. See [below](#sign-conventions). |
| **Battery SOC** (%) | Current state of charge. |
| **Backup SOC** (entity or %) | The plan won't discharge below this. |
| **Charge Cutoff SOC** (entity or %) | The maximum state of charge the battery will charge to. |
| **Battery Rated Capacity** (entity or kWh) | Total battery storage capacity in kWh. |
| **Battery kWh Till Full** | kWh needed until the battery is full. Sigenergy only. |
| **Battery Stored Energy** | kWh of energy currently stored in the battery. Sigenergy only. |
| **Daily Import / Export kWh** | Energy totals that reset each day, used for today's profit. |

#### Sign conventions
Look at each sensor in Home Assistant while you know what the system is doing, then choose the option that matches.

| Sensor | While this is happening | Sensor shows | Choose |
|---|---|---|---|
| **Battery** | Charging at 5 kW | `-5` | `- Charge, + Discharge` |
| **Battery** | Charging at 5 kW | `5` | `+ Charge, - Discharge` |
| **Grid** | Importing (buying) 3 kW | `3` | `+ Import, - Export` |
| **Grid** | Importing (buying) 3 kW | `-3` | `- Import, + Export` |

### Controls
MPC Energy changes these entities to control the inverter, so don't let another automation change them.

- **Sigenergy:** EMS control switch, EMS control mode, and the PV, charge, discharge, import and export limiters.
- **GoodWe:** EMS control mode, EMS power limit, grid export limit and its switch.

## Retailer

### Amber

| Setting | Description |
|---|---|
| **API Key** | From the [Developers page](https://app.amber.com.au/developers/) on Amber's website. |
| **Site ID** | Leave blank and restart to have your sites listed in the log, then copy yours in here and restart again. |

### Flow Power

| Setting | Example |
|---|---|
| **Import Price Entity** | `sensor.flow_power_qld1_import_price` |
| **Export Price Entity** | `sensor.flow_power_qld1_export_price` |
| **Price Forecast Entity** | `sensor.flow_power_qld1_price_forecast` |

The import and export price sensors must be in c/kWh or $/kWh. After you first install the integration, prices can take up to 4 business days to come through.

### Generic
For fixed time-of-use tariffs. Enter up to 12 import and 12 export windows, which repeat every day.

- **Enter import prices including GST.** Many bills list them without GST and add it at the end. If yours does, multiply them by 1.1, e.g. 30 c/kWh becomes 33 c/kWh.
- Solar feed-in usually has no GST, so enter export prices as they are on your bill.
- Times are 24-hour `HH:MM`, and prices are in c/kWh.
- **End times are inclusive.** For a price change at 16:00, end one window at `15:59` and start the next at `16:00`.
- Windows can cross midnight (e.g. `22:00` to `05:59`), but together must cover the whole day with no gaps or overlaps.

The plan rounds prices to the nearest cent. The [Bill Forecast](DASHBOARD.md#bill-forecast) uses them exactly for recorded days.

### Demand tariff
Turn on **Enable demand tariff** if you're charged for your peak import.

| Setting | Description |
|---|---|
| **Demand Price** | In **$/kW** of peak demand, not per kWh, including GST. Your network operator usually publishes it, e.g. [Energex](https://www.energex.com.au/manage-your-energy/ways-to-save-for-businesses-and-farms/tariffs/residential-tariffs). |
| **Window Start / End** | When the charge applies. The end time is not included. Ignored for Amber, which provides its own times. |

If Amber reports that your site has a demand tariff, MPC Energy won't start until you turn this on and enter a price.

## Solar Forecast

| Setting | Description |
|---|---|
| **Today, Tomorrow, Day 3, Day 4** | Solcast daily forecast entities. |
| **Day 5, 6, 7** | Leave empty to have them worked out from the Day 4 entity. They're filled in here once they've been checked at startup. |
| **Remaining Today** | Solar energy left in today's forecast. |
| **Power This Hour** | Not currently used. |

## Where settings are stored
Settings are kept in the app's `/data` folder, so they survive updates.

| File | Contents |
|---|---|
| `mpc_config.json` | General, retailer, solar and billing settings |
| `plant_config.json` | Plant settings |
| `optional_loads.json` | Optional loads |
| `billing_history.json` | Each day's grid energy and cost, for the [Bill Forecast](DASHBOARD.md#bill-forecast) |
| `entity_history.db` | [Saved history](HOW_IT_WORKS.md#saved-history) for the forecasts. It's safe to delete while the app is stopped, but history older than Home Assistant keeps is lost. |
| `options.json` | The app's Configuration tab in Home Assistant |
