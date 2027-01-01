import requests
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from typing import Optional, Any, List, Dict, Union, Type
import time
from mpc_logger import logger
from exceptions import *
import config_manager


@dataclass
class History:
    """A single Home Assistant state record converted into a typed Python object."""
    state: float | None
    time: datetime

DEFAULT_TZ = ZoneInfo("Australia/Brisbane")


class HomeAssistantAPI:
    """Thin wrapper around the Home Assistant REST API used by the MPC app."""

    def __init__(self, base_url: str, token: str):
        self.base_url = base_url.rstrip('/')
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        }

        self.session = requests.Session()
        self.session.headers.update(self.headers)

        self.local_tz = self.get_timezone()
        self.ha_went_down_flag = False

        # Saved history, used by entity_history.get_binned_history. Set by whoever creates this, otherwise history always comes from Home Assistant.
        self.history_store = None
        self.history_backfill = None

    def get_timezone(self) -> ZoneInfo:
        url = f"{self.base_url}/api/config"
        try:
            response = self.ha_request(url=url, method='get')
            timezone_name = response.get("time_zone")
            if timezone_name:
                logger.info(f"Timezone from HA config: {timezone_name}")
                return ZoneInfo(timezone_name)
        except ZoneInfoNotFoundError:
            logger.error("Timezone returned by HA is invalid. Falling back to Australia/Brisbane.")
        except Exception:
            logger.error("Unable to get timezone from HA config. Falling back to Australia/Brisbane.")

        return DEFAULT_TZ
    
    def ha_api_went_down(self) -> bool:
        """Return whether Home Assistant was previously unreachable and has recovered."""
        if(self.ha_went_down_flag):
            self.ha_went_down_flag = False
            return True
        return False

    def check_api_running(self) -> bool:
        """Check whether the Home Assistant REST API is reachable."""
        url = f"{self.base_url}/api/"
        try:
            r = self.session.get(url, headers=self.headers, params=None)
            response = r.json()
        except:
            return False
        
        api_running = response.get("message") == "API running."
        if(not api_running): 
            self.ha_went_down_flag = True
        return api_running

    def ha_request(
        self,
        url: str,
        method: str,
        data: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """Send an authenticated request to the Home Assistant REST API."""

        def log_status(r: requests.Response) -> None:
            status_code = r.status_code
            if(status_code == 401):
                raise HAAPIAuthenticationError("Unauthorized when connecting to HA API. Please check your token and ensure it has the necessary permissions.") from None

        try:
            if(method =='get'):
                r = self.session.get(url, headers=self.headers, params=params)
                log_status(r)
                r.raise_for_status()
                return r.json()
            elif(method == 'post'):
                r = self.session.post(url, json=data, headers=self.headers)
                log_status(r)
                r.raise_for_status()
                return r.json()
            else: 
                raise Exception(f"Method not get or post: {method}")
        except Exception as e:
            if(self.check_api_running()):
                entity_id = None
                if data and isinstance(data, dict):
                    entity_id = data.get("entity_id")

                if "/api/services/" in url:
                    service_path = url.split("/api/services/")[-1]
                    response_text = ""
                    status_code = None
                    if isinstance(e, requests.exceptions.HTTPError) and e.response is not None:
                        status_code = e.response.status_code
                        response_text = e.response.text

                    raise HAAPIError(
                        f"HA call url: '{url}' with method: '{method}' and data: '{data}' failed for entity '{entity_id}'"
                        f" with status '{status_code}'. Error details: '{str(e)}'"
                        f" Response body: '{response_text}'"
                    )
                else:
                    entity_id = entity_id or url.split("/api/states/")[-1]
                    raise HAAPIError(
                        f"Able to connect to HA API but the entity '{entity_id}' was not found."
                        f" Is it disabled? Error details: '{str(e)}'"
                    )
            else:
                while(not self.check_api_running()): # If we can't connect to the HA API, wait and retry until we can. This is to handle the case where the add-on starts before HA is fully up and running.
                    logger.error(f"Unable to connect to HA API, retrying in 30 seconds")
                    self.ha_went_down_flag = True
                    time.sleep(30)
                    
                return self.ha_request(url, method, data, params)

    def get_state(self, entity_id: str) -> Dict[str, Any]:
        url = f"{self.base_url}/api/states/{entity_id}"
        return self.ha_request(url=url, method='get')
    
    def get_numeric_state(self, entity_id: str) -> float:
        json_resp = self.get_state(entity_id)
        if not json_resp:
            raise HAAPIError(f"No response returned for '{entity_id}'. Please check if the entity_id is correct")
        
        state = json_resp.get("state")
        try:
            return float(state)
        except (TypeError, ValueError):
            raise HAAPIError(f"Unable to convert state '{state}' for entity '{entity_id}' to float.") from None
    
    def get_boolean_state(self, entity_id: str, default: bool = False) -> bool:
        if not entity_id:
            logger.warning("Boolean state requested but entity_id is empty. Returning default value: "+str(default))
            return default
        try:
            state_payload = self.get_state(entity_id)
            state = str(state_payload.get("state", "")).strip().lower()
            true_states = {"on", "true", "home", "connected", "plugged", "plugged_in", "yes"}
            return state in true_states
        except Exception as e:
            logger.warning(f"Unable to get boolean state for '{entity_id}' Exception '{str(e)}'. Returning default value: "+str(default))
            return default

    def get_select_options(self, entity_id: str) -> list[str]:
        """Fetches the list of available options for a select or input_select entity."""
        state_payload = self.get_state(entity_id)
        if isinstance(state_payload, dict):
            attributes = state_payload.get("attributes", {})
            options = attributes.get("options", [])
            if isinstance(options, list):
                return options
        return []

    def call_service(self, domain: str, service: str, data: Dict[str, Any]) -> Dict[str, Any]:
        url = f"{self.base_url}/api/services/{domain}/{service}"
        return self.ha_request(url=url, data=data, method='post')

    def send_notification(self, title: str, message: str, target: str, channel: Optional[str] = None) -> None:
        if not target:
            raise HAAPIError("Notification target is empty. Please set a valid Home Assistant notify service.")

        # Supports both "mobile_app_phone_name" and "notify.mobile_app_phone_name".
        target = str(target).strip()
        if target.startswith("notify."):
            service = target.split(".", 1)[1]
        else:
            service = target

        if not service:
            raise HAAPIError(
                f"Invalid notification target '{target}'. Expected format like "
                "'mobile_app_pixel_10_pro' or 'notify.mobile_app_pixel_10_pro'."
            )
        
        payload = {
            "title": title,
            "message": message,
        }
        
        if channel:
            payload["data"] = {
                "channel": channel
            }
        
        self.call_service("notify", service, payload)

    def create_persistent_notification(self, title: str, message: str, notification_id: str = "mpc_energy_error") -> Dict[str, Any]:
        return self.call_service(
            "persistent_notification",
            "create",
            {
                "title": title,
                "message": message,
                "notification_id": notification_id
            }
        )
    
    def get_history(self, entity_id: str, start_time: Optional[datetime] = None, end_time: Optional[datetime] = None, type: Type = float, warn_if_empty: bool = True) -> List[History]:
        """Fetch history for a specific entity.
        Home Assistant requires:
        /api/history/period/<start>?end_time=...&filter_entity_id=...
        """
        if not start_time:
            raise ValueError("start_time is required for history endpoint")

        url = self.base_url+f"/api/history/period/{start_time.isoformat()}"
        params = {"filter_entity_id": entity_id, "no_attributes": ""} # Only the state and time are used. HA only checks that the flag is present.
        if end_time:
            params["end_time"] = end_time

        response = self.ha_request(url=url, method='get', params=params)
        history = []
        date_format = "%Y-%m-%dT%H:%M:%S"
        
        if not response:
            if warn_if_empty:
                logger.warning(f"No history returned for '{entity_id}' between the times of Start: {start_time} and End: {end_time}. If sensor is new, please wait until history can fill up.")
            return history
        
        for i in response[0]:
            state_time = datetime.fromisoformat(i["last_updated"])
            state_time = state_time.astimezone(self.local_tz)
            if(type == float):
                try:
                    state_value = float(i["state"])
                except:
                    state_value = None
            elif(type == str):
                try:
                    state_value = str(i["state"])
                except:
                    state_value = None
                
            history.append(History(state=state_value, time=state_time))
        return history
    
    def set_switch_state(self, entity_id: str, state: bool):
        if(state == True):
            self.call_service("switch", "turn_on", {"entity_id": entity_id})
        elif(state == False):
            self.call_service("switch", "turn_off", {"entity_id": entity_id})
        else:
            if(self.errors):
                raise("Switch state must be True or False not: "+str(state))

    def set_number(self, entity_id: str, value: float) -> Dict[str, Any]:
        return self.call_service("number", "set_value", {
            "entity_id": entity_id,
            "value": value
        })

    def set_input_number(self, entity_id: str, value: float) -> Dict[str, Any]:
        return self.call_service("input_number", "set_value", {
            "entity_id": entity_id,
            "value": value
        })
    
    def set_select(self, entity_id: str, option: str) -> Dict[str, Any]:
        if entity_id.startswith("input_select."):
            domain = "input_select"
        else:
            domain = "select"

        service = "select_option"
        data = {
            "entity_id": entity_id,
            "option": option,
        }
        return self.call_service(domain, service, data)

    def fire_event(self, event_type, data=None):
        data = data or {}
        url = f"{self.base_url}/api/events/{event_type}"
        return self.ha_request(url=url, method='post', data=data)
    
#ha.check_required_entities()
#print(ha.get_numeric_state("number.sigen_plant_ess_backup_state_of_charge"))