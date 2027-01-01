---
title: Optional Loads
nav_order: 4
permalink: /optional-loads/
---

# Optional Loads

Optional loads are devices MPC Energy plans alongside your battery. Add them on the **Optional Loads** page, then restart. Each needs a unique name, and fields marked * are required.

**SOC** means state of charge: how full a battery is, in %.

- [EV](#ev)
- [Hot Water](#hot-water)
- [Timed](#timed)

### Settings shared by all loads

| Setting | Description |
|---|---|
| **Charge / Run Reward** (c/kWh) | What running the load is worth to you. As well as any running it needs, the load runs when electricity costs **less** than this. For example, at 10 c/kWh it runs when the import price is below 10 c/kWh, or on solar you'd be paid less than 10 c/kWh to export. `0` means it only runs as much as it needs to. |
| **Debias Load** | Turn on if this device's power consumption is included in your whole house power consumption. See [below](#debias-load). |

### Debias Load
This takes the device's use out of the household load forecast, so it isn't counted twice. It needs a power entity.

- **Turn it on** if the house power goes up when the device runs. For example, your hot water turns on and the house power consumption goes up by its rated power.
- **Turn it off** if it doesn't. For example, you charge your EV and the house power doesn't go up by the EV's charging power.

Usually, EV chargers are the only devices that should have this off.

### When Automatic Control is off
**Automatic Control** is the main on/off switch for MPC Energy. It's a [switch entity in Home Assistant](DESCRIPTION.md#automatic-control), on the **MPC Energy Manager Device** under the MQTT integration.

While it's off, your optional loads are still planned but never switched. Each one **stays as it was**, so a device that was on stays on until you turn it off.

---

## EV

### Settings

| Setting | Description |
|---|---|
| **Battery SOC Entity** (%) * | The EV's state of charge. |
| **Battery Capacity** (kWh) * | The EV's battery size. |
| **Charger Model** | See [Chargers](#chargers). |
| **Min Battery SOC** (%) | Below this, the EV charges as soon as possible, whatever the price. |
| **Optimal Daily Min SOC** (%) | The plan aims to have the EV at or above this in 48 hours' time. `0` turns it off. |
| **Max Battery SOC** (%) * | The charge limit. |
| **Plugged In Forecasting** | See [below](#plugged-in-forecasting). |

### Charging modes
Set with the `<EV name> Charging Mode` select in Home Assistant.

| Mode | Behaviour |
|---|---|
| **Charging Disabled** | No charging is planned, and MPC Energy leaves the charger alone. Use this to control the charger yourself without MPC Energy overriding you. |
| **Solar Smart** (default) | Charges when it's cheapest and most optimal to do so, factoring in all constraints. |
| **Ready by Time** | Charges the car to the Max SOC by the time set in the `<EV name> Ready By Time` select, or 7 am if that's `NA`. |
| **Force On** | Charges at full power to Max SOC. |
| **Guest Solar Smart** | Solar Smart for a visitor's EV. |
| **Guest Force On** | Full power for a visitor's EV. |

- **The mode returns to Solar Smart, and the time to `NA`, each time MPC Energy restarts.**
- **Charging Disabled:** if the EV is charging when you select this, a Generic Binary charger is stopped once. Other chargers carry on as they were, so check yours.
- Within 5% of Max SOC, the charger is held at its minimum power.
- **Guest modes** ignore your EV's SOC and assume the visitor's EV is empty and the same size as yours. It's assumed to be plugged in unless you have a SigEnergy charger, which can detect it. A Tesla API charger can't charge a guest, as it controls your car and not the charger.
- **Single phase guests** are detected on a three phase SigEnergy charger after about 90 seconds of charging, and planned at their real rate until unplugged. Until then, three phases are assumed. This works by measuring the charge power, so the **Charger Power Entity** must be set.

### Charge override
Use the `<EV name> Charge Override` select to take over for a while. It needs **Automatic Control** to be on.

| Override | Behaviour |
|---|---|
| **Full Power** / **Min Power** | Charges at the charger's maximum or minimum. |
| **Excess Solar** | Uses only solar that would otherwise be exported. Starts after 1 minute of enough for the charger's minimum power, and stops after 2 minutes without. |
| **Off** | Stops charging. |

`<EV name> Charge Override Duration` can be 15 minutes to 12 hours, or `Until Unplugged`. The override also ends if the EV is unplugged or MPC Energy restarts.

### Plugged In Forecasting
Learns when your EV is usually plugged in on each day of the week. The plan then charges it enough before it leaves to stay above Min SOC while it's away.

- The EV counts as plugged in at times when it was in at least half of past weeks. Its real state always applies now.
- Needs a plugged in entity with at least 7 days of history. Choose 2, 4, 6 or 8 weeks. If Home Assistant keeps less than that, it builds up over time in MPC Energy's [saved history](HOW_IT_WORKS.md#saved-history).
- When off, the plan assumes the EV stays as it is now, plugged in or not.

EV energy use is also forecast for each day of the week, from the last 28 days of SOC history.

### Charger and car limits
All chargers have separate limits for the charger and your car. Your car charges at the lower of the two currents, and on three phases only if both support it.

| Setting | Description |
|---|---|
| **Charger Max Current** (A) * | The most the charger can supply per phase. Don't set it above what its circuit allows. Called **Charger Rated Current** for Generic Binary. |
| **Car Max Current** (A) * | The most your car can draw per phase, often 16 A for three phase cars and 32 A for single phase. |
| **Charger is Three Phase** | Turn on if the charger is wired for three phase. |
| **Car is Three Phase** | Turn on if your car can charge on three phases. |

- Guest EVs use only the charger's limits, as the visitor's car is unknown.
- **Updating from an older version?** Both sides are set to your old single limit, so check they're right.

### Chargers
All need a **Nominal AC Voltage** and the [limits above](#charger-and-car-limits). Set **Unit** to match the power entity, `kW` or `W`.

| Setting | Tesla API | SigEnergy AC Charger | Generic Binary |
|---|---|---|---|
| **Min Charge Current** (A) | Yes | Yes | – |
| **Charge Current Entity** | Required | Required | – |
| **On/off control** | Charge Enable switch * | Start **and** Stop buttons, or a switch on older integration versions | Switch * |
| **Plugged in** | Plugged In Entity * | Charger State Entity * | Optional, otherwise always plugged in |
| **Charger Power Entity** and **Unit** | Optional, needed for [Debias Load](#debias-load) | Optional, needed for Debias Load and to detect single phase guests | Optional, needed for Debias Load |
| **Three Phase Available Entity** | Optional, used instead of the three phase checkboxes | – | – |
| **Shortest time between commands** | 30 seconds | 60 seconds | 30 seconds |

- A Generic Binary charger is either off or at full power, which is worked out from its [limits](#charger-and-car-limits).
- If a SigEnergy charger doesn't start after 3 attempts (e.g. the EV is full), it's retried every 15 minutes.

---

## Hot Water

### Settings

| Setting | Description |
|---|---|
| **System Type** | See [below](#system-types). |
| **Heat Pump COP** | Heat added per kWh of electricity, usually 3 to 4.5. Heat pumps only. |
| **Min / Max Tank Temp** (°C) * | The range to plan within. Below the minimum, the tank is heated straight away. |
| **Tank Temperature Entity** * | A sensor entity that measures the tank temperature in °C. |
| **Tank Volume** (L) * | The physical water storage capacity of your hot water tank. |
| **Rated Power** (kW) * | Electricity used while heating. For a heat pump, that's the electrical input and not the heat output. |
| **Heater Power Entity** and **Unit** | Optional but recommended, as it makes the heat loss forecast more accurate. |
| **Hot Water Automatic Control** | See [below](#automatic-control). |
| **Heater Switch Entity** | A `switch` or `input_boolean`. Required for automatic control. |
| **Weekly Sanitisation** | See [below](#weekly-sanitisation). |

### System types

| Type | How it's forecast |
|---|---|
| **Conventional Electric** | The tank only cools down on its own. |
| **Heat Pump** | As above, but each kWh of electricity adds more heat, set by the COP. |
| **Solar with Electric Booster** | The sun also heats the tank. MPC Energy learns how much from past Solcast forecasts, so it expects less on cloudy days. Uses up to 28 days of history, and an average day until it has 3 full days. |

Hot water use and heat loss are learned from tank temperature history: 28 days for solar, and 14 for the others.

### Automatic control
Off by default, so the heater is planned but never switched. When it's on, and the main **Automatic Control** switch is also on:

- The heater runs at full power in blocks for the next 24 hours, with everything else planned around it.
- It stays on for at least 15 minutes (30 for heat pumps) and off for at least 10.
- It turns off at Max Tank Temp.

> ⚠️ The switch or contactor must be rated for the heater. Keep the tank's own thermostat and safety devices in place. If you turn control off, the switch stays as it was, so check it's on if the tank should heat by itself.

### Weekly sanitisation
Heats the tank to at least 65°C once a week, at the cheapest or sunniest time, to control legionella, a bacteria that can cause serious illness. It's turned on when you turn on Hot Water Automatic Control.

> ⚠️ **Controlling legionella is a legal requirement.** Australian plumbing rules require stored hot water to be kept in [conditions that avoid legionella growth](https://ncc.abcb.gov.au/editions/ncc-2022/adopted/volume-three/b-water-services/part-b2-heated-water-services), usually by [storing it at 60°C or more](https://www.vba.vic.gov.au/__data/assets/pdf_file/0011/170597/Plumbing-HW-01-Installation-of-tempering-valves-and-heat-retention-for-hot-water-piping-CURRENT-25-Sep-2023.pdf). As MPC Energy can let the tank cool below that, leave weekly sanitisation on. Rules vary by location and system, so check yours with a plumber.

- Set the tank's thermostat **higher** than the sanitisation temperature, and Max Tank Temp at least as high.
- No extra heating is added if the tank gets hot enough by itself.
- If the temperature isn't reached, you get a notification and it's tried again in about a day.
- **If automatic control is off, sanitisation is only planned. The heater won't be turned on.**

---

## Timed
For a device that needs to run for a set time in each period, such as a pool pump for 4 hours every day.

| Setting | Description |
|---|---|
| **Device Power** (kW) * | Power while running. |
| **Required Runtime** (hrs) * | Total time to run in each cycle. |
| **Cycle Period** (days) * | The period the runtime applies to. |
| **Switch Entity** | The `switch` that controls the device. Its history is also used to work out how long the device has run. Without it, the load is only planned. |
| **Power Entity** and **Unit** | Optional. Set the unit to match the entity, `kW` or `W`. Needed for [Debias Load](#debias-load), and to work out the runtime of a device without a switch. |

- Runtime is how long the switch has been on over the last cycle, including when you turn it on yourself. The [recorder](ONBOARDING.md#recorder-history-recommended) must keep enough history to cover the cycle.
- The remaining time is planned at the cheapest points in the 7 day plan. It can be split up, or fall later than the end of the cycle.
