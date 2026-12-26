# MPC Energy
A Home Assistant app that maximises profit from your home battery by planning 7 days ahead using electricity prices, solar and household load forecasts.
<img width="2614" height="1465" alt="MPC Energy dashboard" src="https://github.com/user-attachments/assets/0f053133-56cd-49b7-815b-8fd2dbcb6717" />

## ✨ Features
- Re-plans every 5 minutes over a 7 day horizon, then controls the inverter to follow the plan.
- Forecasts household load from your own history, learned separately for each day of the week.
- Plans EV charging, hot water (including weekly sanitisation) and timed loads alongside the battery.
- Supports demand tariffs, manual overrides, and price spike and error notifications.
- Publishes sensors for your own automations, such as **Effective Price** and **Excess Solar**.

## 🔌 Supported Systems
| | Supported |
|---|---|
| **Inverter / battery** | Sigenergy, GoodWe |
| **Retailer** | Amber Electric, Flow Power, or any fixed time-of-use tariff (Generic) |
| **Solar forecast** | Solcast |
| **EV charger** | Tesla API, SigEnergy AC Charger, any on/off switch (Generic Binary) |
| **Hot water** | Conventional electric, heat pump, solar with electric booster |
| **Home Assistant hardware** | `amd64` and `aarch64` |

## 🚀 Getting Started
Follow the [onboarding guide](https://4tiernan.github.io/mpc_energy/onboarding/).

[![Open your Home Assistant instance and show the add app repository dialog with a specific repository URL pre-filled.](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2F4tiernan%2Fmpc_energy)

## 📚 Documentation
Read the docs at **[4tiernan.github.io/mpc_energy](https://4tiernan.github.io/mpc_energy/)**.

| Page | What's in it |
|---|---|
| [Onboarding](https://4tiernan.github.io/mpc_energy/onboarding/) | Requirements, installation and first-time setup |
| [Configuration](https://4tiernan.github.io/mpc_energy/configuration/) | Every general, plant, retailer and solar setting |
| [Optional Loads](https://4tiernan.github.io/mpc_energy/optional-loads/) | EV, hot water and timed load setup and behaviour |
| [Dashboard](https://4tiernan.github.io/mpc_energy/dashboard/) | The web interface and how to read the plan |
| [Sensors & Controls](https://4tiernan.github.io/mpc_energy/sensors/) | Every Home Assistant entity, and the working modes |
| [How It Works](https://4tiernan.github.io/mpc_energy/how-it-works/) | Forecasts, what the plan optimises, and safety fallbacks |
| [FAQ & Troubleshooting](https://4tiernan.github.io/mpc_energy/faq/) | Common questions, errors and fixes |
| [Development](https://4tiernan.github.io/mpc_energy/development/) | Code layout, MQTT payload and tests |
| [Changelog](mpc_energy/CHANGELOG.md) | What changed in each version |

## ⚠️ Important Safety Notice
This app automatically controls energy systems such as batteries, inverters, EV chargers, hot water heaters, and grid import/export.

While it is designed to be conservative and safe-by-default, it can still make decisions that appear incorrect, suboptimal, or outright dumb, due to:

* Bad, stale, or missing forecasts (price, solar, load)
* Incorrect configuration or unrealistic constraints
* Edge cases in optimisation logic
* Plain old bugs

As a result, the app may:

* Charge or discharge the battery, import or export, or run your loads at unexpected times
* Increase energy costs

This app will, by design, use your battery to try to decrease electricity costs. This will increase wear on your battery.

**Do not rely on this app as your sole safety mechanism.**

### You are responsible for:
* Verifying configuration
* Monitoring behaviour
* Ensuring any values configured are reasonable and safe

The software is provided as-is, without warranty of any kind. **MPC Energy and its developers are not responsible for any loss or damage caused by its use.**

## 🐛 Reporting a Problem
Check the [FAQ & Troubleshooting](https://4tiernan.github.io/mpc_energy/faq/) page first, then open a [GitHub issue](https://github.com/4tiernan/mpc_energy/issues/new/choose). **Bug reports must include info level logs.** See [how to get them](https://4tiernan.github.io/mpc_energy/faq/#getting-help).

## 🤝 Contributing
Contributions are welcome! Whether you're fixing bugs, improving the optimisation logic, or enhancing documentation, please open a Pull Request. For major changes, please open an issue first to discuss what you would like to change. See [Development](https://4tiernan.github.io/mpc_energy/development/) to get started.

## 📄 License
This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.
