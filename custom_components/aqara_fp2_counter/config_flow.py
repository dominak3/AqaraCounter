"""Config flow and options flow for Aqara FP2 People Counter."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
    TimeSelector,
)

from .aqara_cloud import did_from_serial
from .auth import SignInFailed, parse_identities, sign_in
from .const import (
    CONF_ACCOUNT,
    CONF_APP_IDENTITIES,
    CONF_APP_IDENTITY,
    CONF_CLEAR_APP_IDENTITIES,
    CONF_COUNTRY,
    CONF_DEBOUNCE_SECONDS,
    CONF_DEVICES,
    CONF_EXCLUDE,
    CONF_EXCLUDE_EDGE,
    CONF_EXCLUDE_EDGE_GRID,
    CONF_HYBRID_IDLE_DELAY,
    CONF_STALE_TIMEOUT,
    CONF_TOKEN_CHECK_TIME,
    CONF_TRACKING_MODE,
    DEFAULT_DEBOUNCE_SECONDS,
    DEFAULT_EXCLUDE_EDGE,
    DEFAULT_EXCLUDE_EDGE_GRID,
    DEFAULT_HYBRID_IDLE_DELAY,
    DEFAULT_STALE_TIMEOUT,
    DEFAULT_TOKEN_CHECK_TIME,
    DEFAULT_TRACKING_MODE,
    DOMAIN,
    NAME,
    STATE_DIR,
    TRACKING_MODES,
)
from .regions import COUNTRIES

_LOGGER = logging.getLogger(__name__)


def _tracking_mode_selector() -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=list(TRACKING_MODES),
            mode=SelectSelectorMode.DROPDOWN,
            translation_key="tracking_mode",
        )
    )


def _sign_in_schema(*, include_initial_options: bool) -> vol.Schema:
    fields: dict[Any, Any] = {
        vol.Required(CONF_ACCOUNT): TextSelector(
            TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="username")
        ),
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(
                type=TextSelectorType.PASSWORD, autocomplete="current-password"
            )
        ),
        vol.Required(CONF_COUNTRY): SelectSelector(
            SelectSelectorConfig(
                options=[
                    SelectOptionDict(value=code, label=label)
                    for code, label, _area in COUNTRIES
                ],
                mode=SelectSelectorMode.DROPDOWN,
                sort=False,
            )
        ),
    }
    if include_initial_options:
        fields[vol.Required(CONF_TRACKING_MODE, default=DEFAULT_TRACKING_MODE)] = (
            _tracking_mode_selector()
        )
        fields[vol.Optional(CONF_APP_IDENTITY)] = TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        )
    return vol.Schema(fields)


OPTIONS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_TRACKING_MODE, default=DEFAULT_TRACKING_MODE): (
            _tracking_mode_selector()
        ),
        vol.Required(
            CONF_DEBOUNCE_SECONDS, default=DEFAULT_DEBOUNCE_SECONDS
        ): NumberSelector(
            NumberSelectorConfig(
                min=0.0,
                max=30.0,
                step=0.5,
                unit_of_measurement="s",
                mode=NumberSelectorMode.BOX,
            )
        ),
        vol.Required(CONF_STALE_TIMEOUT, default=DEFAULT_STALE_TIMEOUT): NumberSelector(
            NumberSelectorConfig(
                min=2.0,
                max=60.0,
                step=1.0,
                unit_of_measurement="s",
                mode=NumberSelectorMode.BOX,
            )
        ),
        vol.Required(CONF_EXCLUDE_EDGE, default=DEFAULT_EXCLUDE_EDGE): BooleanSelector(),
        vol.Required(
            CONF_EXCLUDE_EDGE_GRID, default=DEFAULT_EXCLUDE_EDGE_GRID
        ): BooleanSelector(),
        vol.Required(
            CONF_HYBRID_IDLE_DELAY, default=DEFAULT_HYBRID_IDLE_DELAY
        ): NumberSelector(
            NumberSelectorConfig(
                min=0,
                max=120,
                step=1,
                unit_of_measurement="s",
                mode=NumberSelectorMode.BOX,
            )
        ),
        vol.Optional(CONF_DEVICES, default=[]): TextSelector(
            TextSelectorConfig(multiple=True)
        ),
        vol.Optional(CONF_EXCLUDE, default=[]): TextSelector(
            TextSelectorConfig(multiple=True)
        ),
        vol.Optional(
            CONF_TOKEN_CHECK_TIME, default=DEFAULT_TOKEN_CHECK_TIME
        ): TimeSelector(),
        vol.Optional(CONF_APP_IDENTITIES, default=[]): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD, multiple=True)
        ),
        vol.Optional(CONF_CLEAR_APP_IDENTITIES, default=False): BooleanSelector(),
    }
)


class AqaraFp2CounterConfigFlow(ConfigFlow, domain=DOMAIN):
    """Config flow for Aqara FP2 People Counter."""

    VERSION = 1

    def __init__(self) -> None:
        self._placeholders = {"code": "", "message": ""}

    async def _async_sign_in(
        self,
        user_input: dict[str, Any],
        identities: list[list[str]],
        entry: ConfigEntry[Any] | None = None,
    ) -> dict[str, str]:
        args = (
            self.hass.config.path(STATE_DIR),
            user_input[CONF_ACCOUNT],
            user_input[CONF_PASSWORD],
            user_input[CONF_COUNTRY],
            identities,
        )
        try:
            if entry is not None and entry.state is ConfigEntryState.LOADED:
                await entry.runtime_data.async_call_locked(sign_in, *args)
            else:
                await self.hass.async_add_executor_job(sign_in, *args)
        except SignInFailed as exc:
            _LOGGER.warning(
                "Aqara sign-in failed (country=%s, reason=%s, code=%s)",
                user_input.get(CONF_COUNTRY),
                exc.reason.value,
                exc.code,
            )
            self._placeholders = {
                "code": "" if exc.code is None else str(exc.code),
                "message": exc.message,
            }
            return {"base": exc.reason.value}
        except Exception:
            _LOGGER.exception("Unexpected error signing in to Aqara Cloud")
            return {"base": "unknown"}
        _LOGGER.info(
            "Aqara sign-in succeeded (country=%s)", user_input.get(CONF_COUNTRY)
        )
        return {}

    def _defaults(self, entry: ConfigEntry[Any] | None = None) -> dict[str, Any]:
        codes = {code for code, _label, _area in COUNTRIES}
        country = (entry.data.get(CONF_COUNTRY) if entry else None) or (
            self.hass.config.country if self.hass.config.country in codes else None
        )
        out: dict[str, Any] = {}
        if entry and entry.data.get(CONF_ACCOUNT):
            out[CONF_ACCOUNT] = entry.data[CONF_ACCOUNT]
        if country:
            out[CONF_COUNTRY] = country
        if entry is None:
            out[CONF_TRACKING_MODE] = DEFAULT_TRACKING_MODE
        return out

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Initial setup: sign in to Aqara Cloud and choose tracking mode."""
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")

        errors: dict[str, str] = {}
        if user_input is not None:
            identity = str(user_input.get(CONF_APP_IDENTITY) or "").strip()
            identities = parse_identities([identity]) if identity else []
            if identity and not identities:
                errors[CONF_APP_IDENTITY] = "invalid_identity"
            else:
                errors = await self._async_sign_in(user_input, identities)
            if not errors:
                options: dict[str, Any] = {
                    CONF_TRACKING_MODE: user_input.get(
                        CONF_TRACKING_MODE, DEFAULT_TRACKING_MODE
                    ),
                }
                if identity:
                    options[CONF_APP_IDENTITIES] = [identity]
                return self.async_create_entry(
                    title=NAME,
                    data=_account_data(user_input),
                    options=options,
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                _sign_in_schema(include_initial_options=True),
                _without_password(user_input) or self._defaults(),
            ),
            errors=errors,
            description_placeholders=self._placeholders,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauthentication when Aqara revokes or expires the session."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Prompt for Aqara password again."""
        return await self._async_sign_in_again(
            "reauth_confirm", self._get_reauth_entry(), user_input
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Allow switching Aqara account or country."""
        return await self._async_sign_in_again(
            "reconfigure", self._get_reconfigure_entry(), user_input
        )

    async def _async_sign_in_again(
        self,
        step_id: str,
        entry: ConfigEntry[Any],
        user_input: dict[str, Any] | None,
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            identities = parse_identities(entry.options.get(CONF_APP_IDENTITIES, []))
            errors = await self._async_sign_in(user_input, identities, entry)
            if not errors:
                loaded = entry.state is ConfigEntryState.LOADED
                changed = self.hass.config_entries.async_update_entry(
                    entry, data={**entry.data, **_account_data(user_input)}
                )
                if not changed or not loaded:
                    self.hass.config_entries.async_schedule_reload(entry.entry_id)
                return self.async_abort(
                    reason=(
                        "reauth_successful"
                        if step_id == "reauth_confirm"
                        else "reconfigure_successful"
                    )
                )

        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                _sign_in_schema(include_initial_options=False),
                _without_password(user_input) or self._defaults(entry),
            ),
            errors=errors,
            description_placeholders=self._placeholders,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry[Any]) -> OptionsFlow:
        """Return the options flow."""
        return AqaraFp2CounterOptionsFlow()


def _account_data(user_input: dict[str, Any]) -> dict[str, Any]:
    return {
        CONF_ACCOUNT: str(user_input[CONF_ACCOUNT]).strip(),
        CONF_COUNTRY: user_input[CONF_COUNTRY],
    }


def _without_password(user_input: dict[str, Any] | None) -> dict[str, Any]:
    return {k: v for k, v in (user_input or {}).items() if k != CONF_PASSWORD}


class AqaraFp2CounterOptionsFlow(OptionsFlow):
    """Configure tracking mode, debounce, Edge filtering, and device overrides."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            for key in (CONF_DEVICES, CONF_EXCLUDE):
                if not all(_is_serial(s) for s in user_input.get(key, [])):
                    errors[key] = "invalid_serial"
            if not all(
                _is_identity(v) for v in user_input.get(CONF_APP_IDENTITIES, [])
            ):
                errors[CONF_APP_IDENTITIES] = "invalid_identity"
            if user_input.get(CONF_CLEAR_APP_IDENTITIES) and user_input.get(
                CONF_APP_IDENTITIES
            ):
                errors[CONF_CLEAR_APP_IDENTITIES] = "clear_and_replace"

            if not errors:
                data = dict(user_input)
                clear = data.pop(CONF_CLEAR_APP_IDENTITIES, False)
                if clear:
                    data[CONF_APP_IDENTITIES] = []
                elif not data.get(CONF_APP_IDENTITIES):
                    data[CONF_APP_IDENTITIES] = list(
                        self.config_entry.options.get(CONF_APP_IDENTITIES, [])
                    )
                return self.async_create_entry(data=data)

        if user_input is not None:
            suggested = user_input
        else:
            suggested = {
                key: value
                for key, value in self.config_entry.options.items()
                if key != CONF_APP_IDENTITIES
            }

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(OPTIONS_SCHEMA, suggested),
            errors=errors,
        )


def _is_serial(value: str) -> bool:
    try:
        did_from_serial(value)
    except ValueError:
        return False
    return True


def _is_identity(value: str) -> bool:
    app_id, sep, app_key = str(value).partition(":")
    return bool(sep and app_id.strip() and app_key.strip())
