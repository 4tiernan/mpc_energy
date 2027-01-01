---
title: Onboarding
nav_order: 2
permalink: /onboarding/
---

# Onboarding Guide

This guide takes you from nothing to a running system. Each setting is explained in [Configuration](CONFIGURATION.md).

> ⚠️ **Amber customers: do not add your battery to Amber or sign up to SmartShift.** You will lose the ability to control your battery, and it can take a long time to undo.

## 1️⃣ What You Need
- A **Sigenergy** or **GoodWe** battery system that Home Assistant can control.
- A free [Solcast Home User](https://toolkit.solcast.com.au/register) account.
- Home Assistant 2026.11 or newer, to install the integrations below from its built-in **Marketplace** (Settings → Marketplace). On older versions, install them with [HACS](https://www.hacs.xyz/) instead.
- An electricity plan, one of:
  - [Amber Electric](https://www.amber.com.au/)
  - [Flow Power (Happy Hour plan)](https://flowpower.com.au/residential/battery-happy-hour-45)
  - Any plan with fixed time-of-use prices (the **Generic** retailer)

## 2️⃣ Set Up Home Assistant

### MQTT
Set up the [MQTT integration](https://www.home-assistant.io/integrations/mqtt) and the **Mosquitto broker app** (required). Keep the username and password handy.

### Solcast
Install Solcast from the Marketplace and follow the [Solcast integration instructions](https://github.com/BJReplay/ha-solcast-solar?tab=readme-ov-file#solcast-requirements), then enable the **Forecast Day 3, 4, 5, 6 and 7** entities. MPC Energy won't start without them.

### Recorder history (recommended)
Forecasts learn from up to 28 days of history, but Home Assistant only keeps 10 by default. MPC Energy [saves its own copy](HOW_IT_WORKS.md#saved-history), which builds up over time. Keeping more in Home Assistant gives you a backup, in case MPC Energy is reinstalled or off for a long time. To do that, add this to `configuration.yaml` and restart Home Assistant:
```yaml
recorder:
  purge_keep_days: 28
```
This uses more disk space. MPC Energy notifies you if the setting is lower than 28.

### Your battery system
<details markdown="1">
<summary><b>Sigenergy</b></summary>

From the Marketplace, install the [Sigenergy integration](https://github.com/TypQxQ/Sigenergy-Local-Modbus?tab=readme-ov-file). Its controls are disabled by default for safety, so follow its instructions to enable them. Then enable these entities:

| Section | Entities |
|---|---|
| Controls | Remote EMS (Controlled by Home Assistant), Remote EMS Control Mode |
| Configuration | ESS Backup State of Charge, ESS Charge Cut-Off State of Charge, ESS Max Charging Limit, ESS Max Discharging Limit, Grid Export Limitation, Grid Import Limitation, PV Max Power Limit |
| Diagnostic | Rated Energy Capacity, Max Active Power, Available Max Charging Capacity, Available Max Discharging Capacity, ESS Rated Charging Power, ESS Rated Discharging Power |

State of charge (SOC) is how full the battery is, in %. ESS Discharge Cut-Off State of Charge is only needed for the example dashboards.
</details>

<details markdown="1">
<summary><b>GoodWe</b></summary>

You need an integration that provides these controls. The [experimental community integration](https://github.com/mletenay/home-assistant-goodwe-inverter) is a good place to start; Home Assistant's built-in one may not have them all.

- An **EMS mode** select with the options `auto`, `discharge_pv`, `buy_power`, `sell_power` and `battery_standby`
- An **EMS power limit** number
- A **grid export limit** number and its **switch**

You also need daily grid import and export energy sensors (kWh). If your integration doesn't have them, create them with [Utility Meter](https://www.home-assistant.io/integrations/utility_meter/) helpers that reset daily.
</details>

### Your retailer
- **Amber:** enable developer mode in your Amber settings, open the [Developers page](https://app.amber.com.au/developers/) and generate a token. New keys can take up to 4 business days to start working.
- **Flow Power:** install the [Flow Power HA integration](https://github.com/bolagnaise/Flow-Power-HA) (you may need to add it to the Marketplace as a custom repository). Use AEMO pricing and enter your exact tariff details. MPC Energy needs a full day of export price history before it can run, and prices can take up to 4 business days to come through.
- **Generic:** just have your import and export prices and times ready. Import prices need to include GST, which many bills leave out of their price list.

## 3️⃣ Install MPC Energy
[![Open your Home Assistant instance and show the add app repository dialog with a specific repository URL pre-filled.](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2F4tiernan%2Fmpc_energy)

1. Click the button above, or go to **Settings → Add-ons (Apps) → Store → ⋮ → Repositories** and add `https://github.com/4tiernan/mpc_energy`.
2. Find **MPC Energy** in the store and click **Install**. This can take 10+ minutes, especially on a Raspberry Pi.
3. Enable **Start on boot** and **Watchdog**. You can also enable **Show in sidebar**.
4. Click **Start**, then **Open Web UI**.

## 4️⃣ Run the Setup Wizard
Setup is done in the web UI, not the app's Configuration tab. The wizard takes you through each page in order:

1. **[General](CONFIGURATION.md#general)**: read the [safety notice](SAFETY.md), accept the risks and enter your MQTT login.
2. **[Plant](CONFIGURATION.md#plant)**: choose your brand, then check the entities and enter your power limits.
3. **[Retailer](CONFIGURATION.md#retailer)**: enter your price source, and your demand tariff if you have one.
4. **[Solar Forecast](CONFIGURATION.md#solar-forecast)**: check the Solcast entities.
5. **[Optional Loads](OPTIONAL_LOADS.md)**: add an EV, hot water or timed load, or click **Finish Setup** to skip.

Save each page, then click **Restart Now** at the end.

> **Upgrading from 0.7 or earlier?** Click **Sync from HA Options** on the General page to copy your old settings across.

## 5️⃣ Check It, Then Turn It On
1. Watch the app's log. The first start can take a few minutes while recent history is loaded. Older history is then read in the background, so the first plans use less of it.
2. Open the dashboard and check the plan looks right for your system. If not, recheck your entities and units.
3. In Home Assistant, go to **Settings → Devices & Services → MQTT** and open the **MPC Energy Manager Device**.
4. Turn on the **[Automatic Control](DESCRIPTION.md#automatic-control)** switch. It's off after a new install, and **MPC Energy won't control your battery until it's on**.

Having trouble? See [Troubleshooting](FAQ.md#troubleshooting).

## 6️⃣ Extras
- **[Example dashboard](https://github.com/4tiernan/mpc_energy/blob/main/yaml_examples/mpc_energy_dashboard.yaml)** with the main MPC Energy and Sigenergy entities. It's a whole dashboard view; the steps are at the top of the file.
- **[Power flow card example](https://github.com/4tiernan/mpc_energy/blob/main/yaml_examples/sunsynk_power_flow_card_example.yaml)** for Sigenergy. The example dashboard uses this card too. It needs the [Sunsynk Power Flow Card](https://github.com/slipx06/sunsynk-power-flow-card) by slipx06, which you can install from the Marketplace.
- **[Offline monitor blueprint](https://github.com/4tiernan/mpc_energy/blob/main/yaml_examples/alive_time_monitor_blueprint.yaml)** for Sigenergy. It notifies your phone and turns off Remote EMS if MPC Energy stops for 10 minutes, so the inverter goes back to its own operating mode. To add it, go to **Settings → Automations & scenes → Blueprints → Import Blueprint** and paste the link. Remote EMS is left alone if Automatic Control is off.
