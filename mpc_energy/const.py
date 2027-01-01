import os

# Get the supervisor token to connect to the ha api (automatically set in HA add-ons)
HA_TOKEN = os.environ.get("SUPERVISOR_TOKEN")
if not HA_TOKEN:
    raise RuntimeError("SUPERVISOR_TOKEN not set!")


HA_API_URL = "http://supervisor/core"


# Fetch MQTT credentials automatically
MQTT_HOST = "core-mosquitto"  # internal mqtt hostname
MQTT_PORT = 1883


# ---------- MPC tuning ----------
MPC_HORIZON_HOURS = 7*24            # How far ahead the MPC plans. Solcast only covers today + 6 days, so the end of the
                                    # last day is filled by repeating the day before (see forecast_solar_power).
ON_OFF_PLAN_HOURS = 36              # How far ahead to look when choosing when to run loads that can only be on or off
ON_OFF_TIME_LIMIT_SECONDS = 20      # Longest to spend choosing. The best schedule found so far is then used.
SOLCAST_FORECAST_DAYS = 7           # Solcast day entities used: today, tomorrow and days 3 to 7

# Tolerance (kW) when comparing power values from the MPC plan. Plan values are rounded to 2 dp, so this only
# needs to absorb rounding/solver noise (~0.01-0.02 kW). Keep it well below typical house load: if it exceeds the
# load, "battery idle, grid supplies load" becomes indistinguishable from "battery supplies load".
POWER_THRESHOLD_KW = 0.05

LOAD_FORECAST_HISTORY_DAYS = 28     # Days of household load history used for the load forecast (4 of each day of the week).
                                    # Home Assistant keeps 10 days by default; the forecast uses whatever full days it has.
LOAD_FORECAST_WEEKDAY_PRIOR_DAYS = 1.0 # Days of the all-days average blended into each day of the week's load profile
LOAD_INFLATION_PERCENTAGE = 20     # Percentage to inflate the load forecast by to ensure we don't run out in the morning
LOAD_CORRECTION_RAMP_HOURS = 2      # Hours for actual-vs-forecast correction to fade back to 100% forecast
LOAD_CORRECTION_RATIO_MIN = 0.25    # Minimum multiplier allowed when current load is below forecast
LOAD_CORRECTION_RATIO_MAX = 2.0     # Maximum multiplier allowed when current load is above forecast
LOAD_CORRECTION_DEADBAND_KW = 0.5   # Ignore tiny differences between current actual and forecast load

DISCHARGE_EFFICIENCY = 0.95
GRID_IMPORT_PENALTY_COST = 0.00     # $/kWh penalty for using grid power
FULL_BATTERY_REWARD = 0.03          # $/kWh, encourages the battery to be full by the end of the solar day

# The effective price is the cost of adding this load to the plan, starting now
EFFECTIVE_PRICE_EXTRA_LOAD_KW = 1.0
EFFECTIVE_PRICE_EXTRA_LOAD_HOURS = 1.0


# ---------- Bill forecast ----------
BILLING_BACKFILL_DAYS = 100         # Days to look back in Home Assistant's history for any not recorded yet. Covers a quarterly bill.
BILLING_HISTORY_KEEP_DAYS = 400     # Days of recorded grid costs to keep
BILLING_MIN_AVERAGE_DAYS = 7        # Days without a plan or a record use the bill's average recorded day. With fewer than this, days from the nearest bills are added.
BILLING_PRICE_STALE_S = 30*60       # Prices aren't used once MPC Energy has been stopped for this long
BILLING_MAX_UNPRICED_KWH = 0.5      # Estimate the day instead if more than this was bought or sold while it was stopped
BILLING_CHEAPEST_SLOTS = 4          # Savings compare with the average of this many of the day's cheapest half hours
BILLING_MAX_GRID_KW = 100           # An energy reading that needs more power than this is a sensor glitch
BILLING_RETRY_S = 30*60             # Wait this long after failing to record a day before trying another
BILLING_RETRY_DAY_S = 6*60*60       # Wait this long before trying the day that failed, so it can't hold up the others


# ---------- Saved entity history ----------
HISTORY_KEEP_DAYS = 63              # Days of history to keep in the database. Forecasts use up to 8 weeks.
HISTORY_STARTUP_LOAD_DAYS = 3       # Days of household load history to wait for on startup. The rest is read in the background.
HISTORY_SETTLE_S = 60*60            # Only save history older than this, as Home Assistant can be slow to save readings (e.g. during its nightly purge)
HISTORY_TOP_UP_S = 60*60            # Time between adding new history to the database
HISTORY_BACKFILL_PAUSE_S = 0.5      # Pause after each day read in the background
HISTORY_BACKFILL_RETRY_S = 5*60     # Wait this long after a failure
HISTORY_RECHECK_S = 24*60*60        # Ask again this often for times Home Assistant had no history for...
HISTORY_RECHECK_RECENT_S = 60*60    # ...or this often for the last 2 days
HISTORY_DB_RETRY_S = 10*60          # Use Home Assistant directly for this long after a database error


# ---------- Notifications ----------
# Only notify about errors that keep happening. A single failure (e.g. the plant dropping off for a second) is
# logged but not sent to notification channels unless it recurs this many times within the window.
# The General Configuration page reads these to describe the rule. The add-on option description in
# translations/en.yaml is static text: update it if these change.
ERROR_NOTIFICATION_MIN_COUNT = 3
ERROR_NOTIFICATION_WINDOW_S = 10*60
ERROR_MOBILE_NOTIFICATION_COOLDOWN_S = 60*60    # Minimum time between error notifications sent to the mobile target
SPIKE_WARNING_COOLDOWN_S = 60*60                # Minimum time between feed-in price spike warnings
SPIKE_PERSISTENCE_BEFORE_NOTIFY_S = 9*60        # A spike must stay in the forecast this long before notifying
NEGATIVE_LOAD_WARNING_KW = 0.3                  # Warn when optional loads take the house load this far below 0. Smaller amounts are normal, as the sensors update at different times
