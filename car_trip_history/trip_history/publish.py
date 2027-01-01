"""The sensor in Home Assistant that tells when the last run succeeded, through MQTT."""

import datetime as dt
import json
import logging
import os
import urllib.error
import urllib.request

LOG = logging.getLogger(__name__)
TOPIC = "homeassistant/sensor/car_trip_history_last_run"


def last_run(at: dt.datetime) -> None:
    """Home Assistant passes it to the broker, so the app needs no account there. Failing is not fatal."""
    config = {
        "name": "Last successful run",
        "unique_id": "car_trip_history_last_run",
        "default_entity_id": "sensor.car_trip_history_last_run",
        "state_topic": f"{TOPIC}/state",
        "device_class": "timestamp",
        "entity_category": "diagnostic",
        "device": {"identifiers": ["car_trip_history"], "name": "Car Trip History"},
    }
    try:
        _publish(f"{TOPIC}/config", json.dumps(config))
        _publish(f"{TOPIC}/state", at.isoformat(timespec="seconds"))
    except (KeyError, OSError, urllib.error.URLError) as error:
        LOG.warning("Could not publish the last run through MQTT: %r", error)


def _publish(topic: str, payload: str) -> None:
    # Retained: the sensor is still there after a restart of Home Assistant.
    body = json.dumps({"topic": topic, "payload": payload, "retain": True}).encode()
    request = urllib.request.Request(
        "http://supervisor/core/api/services/mqtt/publish",
        body,
        {"Authorization": f"Bearer {os.environ['SUPERVISOR_TOKEN']}", "Content-Type": "application/json"},
    )
    urllib.request.urlopen(request, timeout=10).close()
