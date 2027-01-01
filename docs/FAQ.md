---
title: FAQ & Troubleshooting
nav_order: 8
permalink: /faq/
---

# FAQ & Troubleshooting

- [Behaviour](#behaviour)
- [Log messages](#log-messages)
- [Troubleshooting](#troubleshooting)
- [Getting help](#getting-help)

## Behaviour
For questions about your own system, the [Decision Explainer](DASHBOARD.md#decision-explainer) compares what the plan is doing with the alternative, using your prices and forecasts.

### How does it know how much power my house uses?
It learns from up to 28 days of your load history, separately for each day of the week. Until it has one full day, it uses your **Estimated Daily Load**. Check the forecast on the [Load Energy](DASHBOARD.md#load-energy) page.

---

### Can I set a minimum price to discharge the battery?
Indirectly, with **Battery Discharge Cost** on the Plant page. The battery is only used when it's worth at least this much. The default is 7 c/kWh. Setting it too high means the battery is rarely used.

---

### Why is it using grid power when my battery is nearly full?
The import price is probably lower than your Battery Discharge Cost, so buying a little power costs less than the battery wear. This is common in the middle of the day.

---

### Why did it empty my battery in the evening, then import overnight?
Selling at the evening feed-in price earned more than buying back overnight will cost. If you're on a demand tariff, make sure it's [set up](CONFIGURATION.md#demand-tariff) so the plan avoids importing in the demand window unless it's worth the charge.

---

### Why didn't I make the forecast profit?
The profit forecast relies on three others: your retailer's price forecast, the solar forecast and your household load forecast. If any of them turns out different, so will your profit.

Prices are often the biggest cause on Amber. Its forecasts aren't very accurate more than an hour or so ahead, and once they end, past prices are used instead.

---

### Why do Amber prices update 30 seconds into each period?
AEMO sets wholesale prices, and it takes about 30 seconds for each new one to reach Amber. MPC Energy starts checking then.

---

### Why isn't my EV or hot water in the plan?
Check for a notice on the dashboard. The EV may be unplugged, or an entity may be unavailable. For an EV, also check it isn't set to Charging Disabled.

---

### Why did my EV's charging mode change?
It returns to Solar Smart each time MPC Energy restarts.

## Log messages

### `Able to connect to HA API but the entity '...' was not found. Is it disabled?`
Check the entity is enabled in Home Assistant and spelt correctly in your settings. If it's `switch.sigen_plant_remote_ems_controled_by_home_assistant`, the Sigenergy integration has since corrected the spelling to `controlled`. Update **EMS Control Switch** on the Plant page.

---

### `MPC Energy plans 7 days ahead and needs the Solcast Forecast Day 5, 6 and 7 entities`
Enable them in the Solcast integration. MPC Energy checks again every minute and starts once it can read them. Until then you'll see a Home Assistant notification, and the battery is put into Self Consumption if Automatic Control is on.

---

### `Home Assistant's recorder only keeps ... days of history`
You don't have to change anything. MPC Energy saves its own copy, so the history builds up to 28 days over time. Keeping more in Home Assistant is a backup. See [Recorder history](ONBOARDING.md#recorder-history-recommended).

---

### `Couldn't use the saved entity history`
MPC Energy can't read or write its [saved history](HOW_IT_WORKS.md#saved-history), so it's reading from Home Assistant instead. It still works, but starts more slowly. Check Home Assistant has free disk space. It tries again every 10 minutes. If the file was damaged, it's rebuilt automatically.

---

### `Couldn't read some history from Home Assistant in the background`
Forecasts use the history they have, and the rest is tried again every 5 minutes. Check Home Assistant is running and not overloaded if it keeps happening.

---

### `Amber extrapolated forecast required gap fill`
Amber didn't return enough data, so [cautious default prices](HOW_IT_WORKS.md#prices) fill the gaps.

---

### `Exceeded AmazonAWS Amber API request rate limit`
Too many people are calling Amber at once. It's harmless, and tries again after 1 second.

---

### `No complete-day history found for Flow Power export price entity`
A full day of past export prices is needed for the forecast. If you've just installed the Flow Power integration, prices can take up to 4 business days to come through, then MPC Energy needs a full day of them.

---

### `The Amber API has specified that you are on a demand tarrif but no demand price has been entered`
Enter your price under [Demand tariff](CONFIGURATION.md#demand-tariff), then restart the app from its page in Home Assistant.

---

### `... is in W, but kW is expected`
An entity isn't in the unit its setting expects, so its values are read incorrectly. For a power entity, change the unit next to it on the Optional Loads page, or **Power Sensor Units** on the Plant page. Otherwise, choose an entity in the expected unit. Then save and restart. Units are checked when you save and each time the app starts. Entities without a unit can't be checked.

### `The current house load is ... after taking out optional loads`
An optional load with [Debias Load](OPTIONAL_LOADS.md#debias-load) on is using more power than the whole house, so the plan uses a house load of 0 kW. The message lists the loads. Check the unit of their power entities, and turn off Debias Load for any that aren't part of your house load. It can also appear briefly when a large load turns on or off.

### `Buy price is below sell price`
The import price is raised to 10 c/kWh above the export price for those times, as the plan would otherwise buy and sell at once. Check your prices if you see this often.

## Troubleshooting

| Problem | Try |
|---|---|
| **Nothing is being controlled** | Turn on **Automatic Control**, and check **Energy Controller** is set to `MPC`. |
| **Restart button does nothing** | Some errors, such as a rejected Amber API key, stop the app from responding. Restart it from its page in Home Assistant. |
| **"Waiting for MQTT data"** | Check the log for errors. The first plan can take a few minutes, mostly on the first start after installing or updating to 2.1.0. |
| **MQTT login error, or entities missing** | Check the MQTT login on the General page, and that the Mosquitto broker is running. |
| **"Required entities are missing or unavailable"** | The log lists each one. Check it's enabled, and that your inverter is online. |
| **Plot values look wrong** | Check **Power Sensor Units** and the sign conventions on the Plant page. |
| **Changed settings have no effect** | Restart MPC Energy after saving. |
| **App crashes on Proxmox** | Set the virtual machine's CPU type to `host`, not `kvm64`. |

## Getting help
If the problem isn't covered above, open a [GitHub issue](https://github.com/4tiernan/mpc_energy/issues/new/choose).

> ⚠️ **Info level logs are required for all bug reports.** Without them, the problem can't be investigated.

1. On the web UI's **General Configuration** page, set **System Log Level** to `info`. Save, then restart MPC Energy.
2. Wait for the problem to happen again.
3. Copy the log from the app's **Log** tab in Home Assistant, from startup until after the problem. If the app won't start, include the Supervisor log too.
4. Remove private details, such as API keys, your Amber Site ID and your NMI.
5. Open the issue with your MPC Energy version, what happened and when, and the log. For problems with the plan, add a screenshot of the dashboard.

You can also open an issue to suggest a feature, or if something in these docs is unclear. Those don't need logs.
