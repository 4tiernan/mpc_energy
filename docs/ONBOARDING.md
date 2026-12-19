# MPC Energy Onboarding Guide

Welcome to **MPC Energy**, a Home Assistant app that optimizes home battery control based on [Amber](https://www.amber.com.au/) wholesale electricity pricing. This guide will walk you through installation, configuration, and first-time setup.

## Prerequisites
You must use Amber Electric or Flow Power as your electricity retailer to use this app.<br>
To utilise this Home Assistant App you will need the following accounts:
* [Amber Electric](https://www.amber.com.au/)  or [Flow Power (Happy Hour plan only)](https://flowpower.com.au/residential/battery-happy-hour-45)
* [Solcast Home User](https://toolkit.solcast.com.au/register)

Please create these accounts before continuing with the onboarding process.<br><br>
You will also need [HACS](https://www.hacs.xyz/) setup to install the required integrations

## Warning ⚠️: Do not add your battery device to Amber or sign up to the SmartShift automation. This will result in you loosing the ability to control your battery system and it can be a lengthy process to undo.

<br>


## 1️⃣ Amber API (If using Amber)
Amber Wholesale Prices: Open the [Amber Developer](https://app.amber.com.au/developers/?_gl=1*1szghuy*_gcl_au*ODg1NzE4MjA5LjE3NzEzMTY0NTc.*_ga*MTE1ODI1NDY2Ny4xNzcxMzE2NDU3*_ga_YRCQDZ4F7P*czE3NzEzMTY0NTckbzEkZzEkdDE3NzEzMTY0NTkkajU4JGwwJGgw&_ga=2.115523334.1611969294.1771316457-1158254667.1771316457) tab, you will need to enable developer mode in settings if you haven't already.

Click the 'Generate a new Token' button, give it a name and take note of the API key. (In some cicumstances it can take up to 4 business days for the api key to begin to funciton and return your site ID)

<br>

## 2️⃣ Required Integrations
#### Solcast Solar Forecasting (HACS):
* Follow Instructions Provided [here](https://github.com/BJReplay/ha-solcast-solar?tab=readme-ov-file#solcast-requirements).

##### You will need to enable the following entities in the Solcast Integration:
* Forecast Day 3
* Forecast Day 4
* Forecast Day 5
* Forecast Day 6
* Forecast Day 7

If the Day 5, 6 and 7 entities are left empty on the Solar Forecast Configuration page, MPC Energy works them out by changing the day number in your Day 4 entity, and fills them in on that page once it has checked them in Home Assistant. It won't start until it can read all three.

#### Flow-Power-HA Integration (HACS)(If using flow power):
* Follow Instructions Provided [here](https://github.com/bolagnaise/Flow-Power-HA).
* You will likely need to add this as a custom repo to HACS to allow HACS to view and download the integration.
* Please setup using AEMO pricing and enter your exact tariff information otherwise behaviour may be incorrect.

#### Home Assistant MQTT Integration and Mosquitto Broker App: <br>
* Setup the [MQTT](https://www.home-assistant.io/integrations/mqtt) integration and the **required mosquito broker app**. Keep the MQTT login details handy to enter into the app config.

#### Home Assistant Recorder History (Recommended):<br>
* The load and EV forecasts learn each day of the week from up to 4 weeks of history, but Home Assistant only keeps 10 days by default. For the best forecasts, add this to your `configuration.yaml` and restart Home Assistant:
```yaml
recorder:
  purge_keep_days: 28
```

#### Sigenergy (HACS):<br>
* Setup the [Sigenergy](https://github.com/TypQxQ/Sigenergy-Local-Modbus?tab=readme-ov-file) integration.
* **Note: The controls are disabled by default for saftey, please enable them as per the integration's instructions.**

<br>
<br>

#### You will need to enable the following entities in the Sigenergy Integration:
Controls:
* Remote EMS (Controlled by Home Assistant)
* Remote EMS Control Mode

Configuration:
* ESS Backup State of Charge
* ESS Charge Cut-Off State of Charge
* ESS Discharge Cut-Off State of Charge
* ESS Max Charging Limit
* ESS Max Discharging Limit
* Grid Export Limitation
* Grid Import Limitation
* PV Max Power Limit

Diagnostic:
* Rated Energy Capacity
* Max Active Power
* Available Max Charging Capacity
* Available Max Discharging Capacity
* ESS Rated Charging Power
* ESS Rated Discharging Power




<br>

## 3️⃣ Installation

### Add the repository
[![Open your Home Assistant instance and show the add app repository dialog with a specific repository URL pre-filled.](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2F4tiernan%2Fmpc_energy)
Click the button above or follow the instructions below:

1. Open **Home Assistant → Settings → Add-on Store → ⋮ → Repositories**.
2. Add the following URL:  `https://github.com/4tiernan/mpc_energy`
3. Click **Add**.

### Install the add-on

1. Find **MPC Energy** in the HA App Store.
2. Click **Install**.
3. Wait for the installation to complete, (This can take 10+ minutes, especially on a RPI).

<br>

## 4️⃣ Configuring the App
### In the App's Configuration Tab you will find the following settings:<br><br>
### Risk Acknowledgement:
After reading the risks associated with use of this app in the [readme](https://github.com/4tiernan/mpc_energy?tab=readme-ov-file#%EF%B8%8F-important-safety-notice), confirm you accept and understand them by switching on the accept terms switch in the configuration tab.
<br>

### Credentials:
Enter your Amber API key, MQTT username and password as setup before.
<br>

### Demand Price: 
If you are on a demand tarrif, please enter the price per kW (not kWh) for peak consumption for the month. Also ensure to enter the start and end times (24hr format, ie '16:00' and '21:00') These values can usually be found through your network opperator, ie, [Energex Tarrif Information](https://www.energex.com.au/manage-your-energy/ways-to-save-for-businesses-and-farms/tariffs/residential-tariffs#:~:text=Residential%20TOU%20Demand%20%26%20Energy%20(NTC3900)2)<br>

## If using Amber:

### Amber Site ID: 
Start the app without configuring this if you don't know your site id. After starting the app check the logs and select your site id from the list returned by amber and enter it in the configuration.
<br>

## If using Flow Power:

* Enter the import and export price entities that have values in c/kWh.
* Enter the price forecast entity id with values in c/kWh.

My entites for example are (sensor.flow_power_qld1_import_price, sensor.flow_power_qld1_export_price, sensor.flow_power_qld1_price_forecast)


### Battery Discharge Cost:
If you desire, you may set the battery discharge cost according to the cost of your battery (not solar, inverter or other included system costs) divided by the total discharge energy the battery is warranted for. This ensures the battery will only be used when it makes financial sense to do so. You can set this value higher or lower to adjust the system behaviour though.
<br>

### Notification Settings:
* Spike Price Warning Level: Set this to the value of a spike you would like to be notified about that is forecast within the next hour.

* Notification Target: If desired, enter the notification entity ID of your mobile app and MPC will send a notification based on your settings if something occours. 

* Notification Target Option: Use this setting to determine what MPC notifications you would like to be alearted for. Select None or remove your mobile notification entity ID to disable. 

### System Limits:
Some of the system limits are exposed by the Sigenergy Integration but a few are not.

The PV Max Power Limit is the 'Max. PV power' listed under DC Input for your inverter model: <br>
[Single Phase](https://www.sigenergy.com/uploads/en_download/1729071058291440.pdf)<br>
[Three Phase](https://www.sigenergy.com/uploads/en_download/1693469427819336.pdf)<br>

The Max Import Power is limited by your main breaker rating (A - Amps).
* Single Phase Max Power (kW): (230 X A) / 1000
* Three Phase Max Power (kW): (3 X 230 X A) / 1000

Round this number down a bit to allow for some headroom, 10% should do, more if you find your breaker is popping.<br>

Examples:
* Single Phase 63A: 14 kW
* Single Phase 80A: 17 kW
* Single Phase 100A: 20 kW
* Three Phase 32A: 20 kW
* Three Phase 63A: 40 kW
* Three Phase 80A: 50 kW

<br>
The Max Export Power is set by your inverter max AC power or you connection export limit. This is normally 5kW per phase, ie, 5 kW for Single Phase or 15 kW for three phase.

<br><br>

## 5️⃣ Starting the Add-on

1. Open the MPC Energy add-on page.
2. Enable **Start on boot** and the **watch dog**
3. Click **Start**.
4. Verify logs to ensure the app starts correctly, this can take a minute or two.
5. If the app throws an error regarding an entity, check that the default entity exists and if not correct it according. If the app throws another error check the FAQs and issues to try and resolve, else create a issue to get it looked into.

<br>

## 6️⃣ Data Visualisation

MPC Energy uses **Streamlit** for its web interface:

1. Access via **Open Webui** from the add-on page. Or add it to the sidebar
2. This interface shows:
   - Real-time battery, solar, and grid metrics
   - Forecasted optimization
3. Validate the plotted data is feasible for your system, if it's not, check all the relevant entities in the configuration.


### Sunsynk Power Flow Card
slipx06 has created a wonderful card to be able to display all relevant data for your energy system. The hacs repo can be found [here](https://github.com/slipx06/sunsynk-power-flow-card) or you can add it to your Home Assitant instance here -> [![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=slipx06&repository=sunsynk-power-flow-card&category=plugin)

.<br>
An example yaml for a Sigenergy system can be found 
<a href="https://github.com/4tiernan/mpc_energy/blob/main/yaml_examples/sunsynk_power_flow_card_example.yaml"  target="_blank" rel="noreferrer noopener">here</a>.

### Example Dashboard
An example dashboard showing all the relevant MPC Energy App and Sigenergy Integration entites can be found [here](https://github.com/4tiernan/mpc_energy/blob/main/yaml_examples/mpc_energy_dashboard.yaml).

<br>


## 7️⃣ MQTT Discovery
All the sensors from the app should automatically be discovered by the MQTT integration. Check for a new device in the MQTT integration to see the sensors reported by the MPC Energy app.

**mqtt sensor description**

<br>

## 8️⃣ Troubleshooting
  
- **Missing sensors** → verify all entity_ids are correct.  
- **MQTT not publishing** → check HA broker credentials.  
- **Streamlit not loading** → check app logs and Supervisor logs.

<br>

## 9️⃣ Support
- Most of the logs will show in the app's log tab, otherwise look in the home assistant logs and select supervisor rather than core in the top right.
- GitHub: [https://github.com/4tiernan/mpc_energy](https://github.com/4tiernan/mpc_energy)  
- Issues: Use the GitHub Issues page for bug reports and feature requests.
