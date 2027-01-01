---
title: Home
nav_order: 1
permalink: /
---

# MPC Energy

A Home Assistant app that maximises profit from your home battery by planning 7 days ahead using electricity prices, solar and household load forecasts.

<img alt="MPC Energy dashboard" src="https://github.com/user-attachments/assets/0f053133-56cd-49b7-815b-8fd2dbcb6717" />

## Features
- Re-plans every 5 minutes over a 7 day horizon, then controls the inverter to follow the plan.
- Forecasts household load from your own history, learned separately for each day of the week.
- Plans EV charging, hot water (including weekly sanitisation) and timed loads alongside the battery.
- Supports demand tariffs, manual overrides, and price spike and error notifications.
- Publishes sensors for your own automations, such as **Effective Price** and **Excess Solar**.

## Supported Systems

| | Supported |
|---|---|
| **Inverter / battery** | Sigenergy, GoodWe |
| **Retailer** | Amber Electric, Flow Power, or any fixed time-of-use tariff (Generic) |
| **Solar forecast** | Solcast |
| **EV charger** | Tesla API, SigEnergy AC Charger, any on/off switch (Generic Binary) |
| **Hot water** | Conventional electric, heat pump, solar with electric booster |
| **Home Assistant hardware** | `amd64` and `aarch64` |

## Getting Started
Follow the [onboarding guide](ONBOARDING.md).

[![Open your Home Assistant instance and show the add app repository dialog with a specific repository URL pre-filled.](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2F4tiernan%2Fmpc_energy)

> ⚠️ MPC Energy automatically controls your battery and other devices. Read the [safety notice](SAFETY.md) before you install it.

## Documentation

| Page | What's in it |
|---|---|
| [Onboarding](ONBOARDING.md) | Requirements, installation and first-time setup |
| [Configuration](CONFIGURATION.md) | Every general, plant, retailer and solar setting |
| [Optional Loads](OPTIONAL_LOADS.md) | EV, hot water and timed load setup and behaviour |
| [Dashboard](DASHBOARD.md) | The web interface and how to read the plan |
| [Sensors & Controls](DESCRIPTION.md) | Every Home Assistant entity, and the working modes |
| [How It Works](HOW_IT_WORKS.md) | Forecasts, what the plan optimises, and safety fallbacks |
| [FAQ & Troubleshooting](FAQ.md) | Common questions, errors and fixes |
| [Development](DEVELOPMENT.md) | Code layout, MQTT payload and tests |
| [Safety Notice](SAFETY.md) | Risks, and what you're responsible for |
| [Changelog](https://github.com/4tiernan/mpc_energy/blob/main/mpc_energy/CHANGELOG.md) | What changed in each version |
