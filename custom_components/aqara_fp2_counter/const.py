"""Constants for the Aqara FP2 People Counter integration."""

from __future__ import annotations

DOMAIN = "aqara_fp2_counter"
NAME = "Aqara FP2 People Counter"

# Config entry data keys (password is never persisted).
CONF_ACCOUNT = "account"
CONF_COUNTRY = "country"
CONF_APP_IDENTITY = "app_identity"

# Options keys.
CONF_TRACKING_MODE = "tracking_mode"
CONF_DEBOUNCE_SECONDS = "debounce_seconds"
CONF_STALE_TIMEOUT = "stale_timeout"
CONF_EXCLUDE_EDGE = "exclude_edge"
CONF_EXCLUDE_EDGE_GRID = "exclude_edge_grid"
CONF_HYBRID_IDLE_DELAY = "hybrid_idle_delay"
CONF_DEVICES = "devices"
CONF_EXCLUDE = "exclude"
CONF_TOKEN_CHECK_TIME = "token_check_time"
CONF_APP_IDENTITIES = "app_identities"
CONF_CLEAR_APP_IDENTITIES = "clear_app_identities"

# Tracking modes.
MODE_HYBRID = "hybrid"
MODE_ALWAYS_ON = "always_on"
TRACKING_MODES = (MODE_HYBRID, MODE_ALWAYS_ON)

# Defaults.
DEFAULT_TRACKING_MODE = MODE_HYBRID
DEFAULT_DEBOUNCE_SECONDS = 2.0
DEFAULT_STALE_TIMEOUT = 5.0
DEFAULT_EXCLUDE_EDGE = True
DEFAULT_EXCLUDE_EDGE_GRID = True
DEFAULT_HYBRID_IDLE_DELAY = 15
DEFAULT_TOKEN_CHECK_TIME = "04:10:00"

# Storage directory under Home Assistant config dir (mode 0700, session 0600).
STATE_DIR = ".storage/aqara_fp2_counter"
SESSION_NAME = "session.json"

# HomeKit discovery models for Aqara FP2.
HOMEKIT_DOMAIN = "homekit_controller"
FP2_MODELS = ("PS-S02D", "PS-S02E", "PS-T02E")
FP2_MODEL_FAMILIES = ("PS-S02", "PS-T02")

# Refresh zones periodically to pick up edits made in the Aqara app.
ZONES_REFRESH_HOURS = 6

# Service names.
SERVICE_REFRESH_ZONES = "refresh_zones"
