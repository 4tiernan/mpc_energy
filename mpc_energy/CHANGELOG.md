## 2.1.0
* Added a Bill Forecast page, which predicts your bill from your billing period, billing frequency, daily charge, other fees and government grants. It's only an estimate, so use it as an approximate guide and don't rely on it.
* The Bill Forecast page also shows when your grid power cost the most during the billing period, and what you could have saved by using it at a cheaper time.
* Much faster restarts. MPC Energy now saves the history its forecasts use in its own database, so it only asks Home Assistant for what's new. The first start after this update still has to read all of it, but now does most of that in the background while it runs.
* Forecasts can now use up to 28 days of history (or 8 weeks for Plugged In Forecasting) even if Home Assistant keeps less, as MPC Energy saves its own copy. This builds up over time.
* Fixed the battery staying in its last mode while history loaded on startup, which could be importing or exporting for several minutes. With Automatic Control on, it's now put into Self Consumption first.


## 2.0.0
* <font color="red">**Breaking (For existing automations):**</font> `Next Grid Interaction` is now positive for import and negative for export. <font color="red">Check any automations that use it.</font>
* Split the EV current limit and three phase setting into separate charger and car settings. Existing loads are converted automatically, with both set to the old value. Check them on the Optional Loads page.
* Guest EVs are now limited by the charger's settings rather than your car's.
* Generic Binary EV chargers now support three phase.
* Single phase guest EVs are now detected automatically on three phase SigEnergy chargers, so they're planned at their real charge rate.
* Fixed the battery being switched to Self Consumption when Amber prices weren't confirmed for 10 minutes, even with Automatic Control off.
* Fixed the `Remaining API Calls` sensor always showing 0 for Amber.
* Fixed Timed loads and Generic Binary EV chargers being switched while Automatic Control is off.
* Generic Binary EV chargers can now be controlled manually while in Charging Disabled mode.
* Timed loads now work out how long they've run from their switch, so a power entity is no longer needed.
* Fixed the System Log Level in the Web UI having no effect.
* Added the Debias Load setting to hot water loads.
* Added a W / kW unit setting for the power entity of EV and Timed loads. Existing loads stay on kW, <font color="red">so check yours if the entity is in W</font>.
* Entities are now checked for the expected unit when you save settings and on startup, with an error if one is wrong or can't be found.
* Recent warnings and errors are now shown as banners on the dashboard.
* Added a Decision Explainer page, which explains why the plan is doing something (or did in the last 24 hours) by comparing it with the alternative. Open it with `Why is it doing this?` on the dashboard.
* Added a Bill Forecast page, which predicts your bill from your billing period, daily charge, other fees and government grants. It's only an estimate, so use it as an approximate guide and don't rely on it.
* The Bill Forecast page also shows when your grid power cost the most during the billing period, and what you could have saved by using it at a cheaper time.
* Each day's grid energy and cost is now kept in `/data`, as Home Assistant deletes its history before the end of most billing periods.
* Fixed debiased optional loads being taken out of the current house load for 10 to 15 minutes after they turned off, which could make it negative.
* The warning for a negative house load now says which optional loads caused it.
* Added links to the [online docs](https://4tiernan.github.io/mpc_energy/) to each page of the Web UI.
* Fixed the offline monitor blueprint not notifying the selected phone. It now also works after a Home Assistant restart and lets you choose the entities. <font color="red">Re-import the blueprint to get the fix.</font>
* Updated the example dashboard with the newer sensors.
* Fixed entities going back to old values after a Home Assistant restart and staying there until they next changed.
* If the Solcast day 5, 6 or 7 entities can't be read on startup, you now get a Home Assistant notification, and the battery is put into Self Consumption if Automatic Control is on. They're checked again every minute, so MPC Energy starts by itself once they're available.

## 1.0.0
* <font color="red">**Breaking:**</font> Increased the MPC forecast horizon from 72 hours to 7 days. Enable the Solcast `Forecast Day 5`, `Forecast Day 6` and `Forecast Day 7` entities in Home Assistant before updating; MPC Energy won't start without them. They're filled in on the Solar Forecast Configuration page automatically once found.
* Household load forecast now learns each day of the week separately, from up to 4 weeks of history (previously the last 3 days averaged). Home Assistant keeps 10 days of history by default; <font color="red">increase the recorder's `purge_keep_days` to 28 or more for the best forecast</font>.
* MPC Energy now reads the recorder's `purge_keep_days` from your Home Assistant configuration (read only) and shows a Home Assistant notification if it's less than 28 days.
* MPC now follows semantic versioning (MAJOR.MINOR.DEV)
    * MAJOR changes come with breaking changes or significant usage changes. 
    * MINOR changes are backwards compatible new features, functionalities and bug fixes. 
    * DEV changes are reserved for the dev branch and are not part of the main releases.
* Added Guest Solar Smart and Guest Force On EV charging modes for charging visitors' EVs.
* Fixed SigEnergy charger repeatedly trying to start charging when the EV won't charge.
* Reduced EV charger rate limiting log spam.
* Fixed Generic Binary charger never charging when no plugged in entity is configured.
* Fixed EV SOC drain forecast overestimating losses after charging away from home or SOC sensor glitches.
* Added EV Charge Override to set an EV charger to Full Power, Min Power, Excess Solar or Off for a selected time.
* Fixed SigEnergy live grid power ignoring the "- Import, + Export" sign convention.
* Added EV Plugged In Forecasting, which learns the weekly plugged in pattern so the EV is charged enough to stay above its minimum SOC while away.
* EV SOC drain forecast now learns each day of the week separately, from 4 weeks of history.
* Added the plugged in forecast and day of the week drain profile to the Opt Load Debugger page.
* Added `Excess Solar Remaining Today`, `Excess Solar Tomorrow` and `Excess Solar Day After Tomorrow` sensors showing the planned solar that isn't used on site.
* Fixed optional load loss profiles counting days before Home Assistant's history starts as days with no losses.
* Fixed optional load power history treating unavailable readings as the last power reading, which could count long idle periods as charging (hiding EV usage from the drain forecast) and overstate charged energy.
* Fixed optional loads appearing to keep running long after they switched off, which hid EV driving from the drain forecast, overstated charged energy and took too much out of the household load forecast.
* Fixed optional load power not being removed from the household load forecast on days the load finished before midday.
* Fixed simultaneous import and export errors and slow solves when an EV charge target couldn't be met, and stopped the plan trying to meet EV charge targets or draining the EV below empty while it's unplugged and ignored.
* Fixed issue when house load went below 50w causing planning errors.
* Error notifications now only fire when 3 or more errors occour within 10 mintues to stop random errors. 
* Removed unnessesary import and export limitations to reduce wasted excess solar power. 
* Added switch to turn off control mode shadings in MPC plot.
* Added a Days to Show selector to the MPC plot (1, 2, 3 or 7 days).
* Replaced the Profit Tomorrow figure on the dashboard with a table of the forecast profit for each day of the plan.
* Added `day_3_profit` to `day_7_profit` attributes (and their dates) to the Profit Tomorrow sensor.
* Added the Load Energy page (replacing the Load Debugger) showing each day's household energy use, day of the week averages and the forecast load profile.
* Renamed the Opt Load Debugger page to Opt Load Energy and added each day's energy use and day of the week averages.
* Effective Price is now the cost of running an extra 1 kW load for the next hour, found by solving the plan again with that load, instead of the price of the next grid interaction. It includes battery wear and demand charges.
* Added a Hot Water System Type setting (Conventional Electric, Heat Pump or Solar with Electric Booster). Only solar tanks are forecast to heat up on their own, and heat pumps use a COP setting. <font color="red">Existing hot water loads are treated as Conventional Electric until changed on the Optional Loads page</font>.
* Solar hot water heating is now forecast from each day's solar production forecast, learned by comparing past solar forecasts with how much the tank heated up on those days.
* Added Hot Water Automatic Control (off by default) and a Heater Switch to hot water loads, so MPC Energy can turn the heater on and off. The next 24 hours are planned as full power on/off runs, with the battery, EV and grid planned around them.
* Added Weekly Sanitisation to hot water loads, which heats the tank to a chosen temperature (65°C or more) at least once a week at the cheapest or sunniest time. It's turned on by default with Hot Water Automatic Control.
* The dashboard now says when an optional load is unplugged or unavailable, so it's clear why it isn't in the plan.
* Hot water forecasts are now built during startup, rather than delaying the first plan.
* History requests to Home Assistant no longer include attributes, to make them faster.
* Changed the main solver from ECOS to CLARABEL, which is faster and stops the frequent "ECOS returned optimal_inaccurate" warnings with an EV load.
* Fixed the hot water Rated Power setting being ignored, with 3.6 kW always used instead.
* Fixed the hot water forecast overestimating heat losses, by taking the heater's energy out of the temperature history instead of ignoring the times it was heating.
* Fixed the hot water forecast treating a heater with a power sensor in W as always heating if it used any standby power.
* Fixed the hot water power unit defaulting to W for new loads.
* Fixed a hot water tank below its Min Tank Temp being planned and plotted as if it was at the minimum, so it wasn't heated back up. It's now heated straight away.
* Optional loads now have required fields (marked *), and can't be saved until they're filled in with valid values.

## 0.10.0
* Changed Generic TOU retailer to native 5 minute time windows.
* Added support for new flow pricing.
* Fixed bug with GoodWe buying too much power.
* Fixed bug with SigEnergy not exporting and charging simultaneously.
* Removed grid import penalty. 
* Changed sigenergy states to suit v2.0 integration update

## 0.9.0
* Improved EV charging logic. 
* Stopped effective price from going to zero overnight.
* Changed SigEnergy Charger to not require additional helper.
* Improved Effective Price and Next Grid Interaction calculations.
* Fixed Grid Import Mode for GoodWe Systems.
* Fixed issue with Export Excess Solar that limited solar power.
* Added Timed Optional Load.
* Added Generic Energy Retailer Option.
* Added abiity to handle new and old flow data timestamps
* Updated to work with latest forecast timestamps in FlowPower HA integration.
* Improved Effective Price Calculations.
* Added Profit to energy segment displays.
* Added opperating mode and manual override status to web ui.

## 0.8.0
* **!!!Please enter the general config page to sync old config through HA with new web dashboard config!!!**.
* Added ability to setup Plant and multiple optional loads including EV's, through Web UI
* Added support for GoodWe batteries
* Improved Streamlit crashing detection
* Resolved bug causing grid import mode to curtail solar
* Added support for Sigenergy EV AC charger and Tesla API charger. 
* Added optimal ev charge level to keep ev's charged during low solar production
* Improved Flow Energy Price Forecasting
* Reduced 'Unable to Determine Control Mode' error from occouring
* Changed config to occour through streamlit dashboard with a configuration flow.
* Added Load Profile and Optional Load Loss debugger pages to the dashboard
* Added manual 'Sync from HA Options' trigger in the General configuration to transistion from HA options to dashboard setup.

## 0.7.0
* Added net grid interaction kWh sensor to aid automations.
* Added EV charging with target charge rate sensor. (Currently requires HA automation to control EV charger) 
* Added EV charging control modes. 
* Removed support for RBC controller due to lack of development.
* Removed base load and target dispatch price sensors (RBC dependancies).
* Fixed issue with grid import mode importing more than planned. 
* Added Notification channel for android users. 
* Removed PV Daily Generation sensor data use (resolves error that occoured overnight since Sigenergy Integration v1.2.2).
* Fixed issue where system would perform the most recently selected control overide upon HA restart.

## 0.6.0
* Adding flow power as retailer option
* Added 2, 4, 6hr control override options

## 0.5.0
* Increased MPC forecast horizon to 72hrs
* Implemented warm start for MPC to improve solve time (for RPI, solve times went from 25 sec to <1 sec!! with 48hr horizon, approx 1-2 sec for 72hr)
* Added price forecast uncertainty consideration in MPC plan.
* Fixed issue causing battery discharge cost input not adjusting MPC behaviour
* Added SolCast day 3 and 4 forecast to configuration page (required for 72hr forecast, please enable these entities in the solcast integration)
* Improved solar EOD detection and vailidation
* Improved Streamlit refresh rate to line up with MPC data update rate
* Increased Amber forecast horizon to use as much as the API returns (can vary between 12-48 hours).
* Added Amber API Site ID check
* Fixed issue where prices didn't update after HA restart
* Added configurable log level
* Fixed issue when MPC started with Remote EMS off the system would fail to start
* Reduced delay when retrieving new price
* Stopped profit sensor calculations from throwing error at midnight
* Added historical data caching for profit sensor (reduced sensor update time from 11s to <0.1s)
* Added persistent HA notification if error occours
* Added mobile notifications for error and spike as well as a HA persistent notification for spikes
* Major decrease to loading time for MPC plot on Streamlit dashboard (23 sec to 5 sec on RPI)

## 0.4.0
* Added Solar Curtailment Sensor to show when the system is likely curtailing and why
* Fixed issue where no controller action was taken when controller initalised to MPC after install
* Changed Amber delayed price Safe Mode trigger from 5 to 10 minutes
* Increased MPC grid import penalty and decreased EOD charge reward to reduce unnecessary grid charging 
* Fixed issue where inconsistent Sigenergy load data caused an error
* Fixed bad entity data retrival causing system exit
* Added detection and improved logging if Sigenergy system goes offline
* Fixed issue casuing Streamlit dashboard to get started twice

## 0.3.0
* Added manual control option with price change trigger
* Improved Amber API auth logging
* Added fallback to safemode when error occours or Amber price remains estimated for more than 5 minutes
* Improved missing load data detection and repair
* Checking required entities before full startup
* Inproved management for missing data from Amber API
* Added load data vaildation to stop MPC from failing infeasible 


## 0.2.50
* Added new sensors for forecast daily profit
* Added Timezone awareness
* Fixed bug where demand window and forecast prices weren't lined up to the correct timestamps when more than 1 hr in the future
* Improved error handling during inital setup
* Corrected spelling for 'remote ems controlled by home assistant' from 'controled' in line with the Sigenergy Integration update for the config defaults
* Changed main loop to 10 seconds from 2 seconds and improved efficency
* Implemented MQTT sensors for Control Mode Override feature (full implementation coming next release)