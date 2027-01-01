---
title: Safety Notice
nav_order: 10
permalink: /safety/
---

# Important Safety Notice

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

## You are responsible for:
* Verifying configuration
* Monitoring behaviour
* Ensuring any values configured are reasonable and safe

The software is provided as-is, without warranty of any kind. **MPC Energy and its developers are not responsible for any loss or damage caused by its use.**
