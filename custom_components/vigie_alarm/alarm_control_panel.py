"""The alarm panels: alarm_control_panel.vigie (Vigie as the alarm) and alarm_control_panel.vigie_google.

alarm_control_panel.vigie: the engine's state (Engine.alarm_attributes: arm_mode, delay,
open_sensors, bypassed_sensors, changed_by, expires_at), shown `disarmed` during a rehearsal (the house is), and
`armed_custom_bypass` ('Visite', translations/) while a visit goes on and the house is armed (attributes `visit`,
`visit_until`, `visit_limit`; `arm_mode` still says which). Arming needs no code (the same mode again during
its exit delay skips the delay: Engine.arm)
(a code, if typed and right, names who did it), nor going from night to away or vacation; disarming, going
back to night or home and changing mode during a delay, a countdown or the alarm do. The codes are the configuration's
`alarm.codes` (core/codes.py, with its lockout); a wrong one is journalled and notified. Who did it otherwise:
the HA user of the call. A **visitor's code** never disarms: 'disarm' with it starts a visit (or, during the
countdown or the alarm it set off, stops that and starts one); arming in the mode already on with it ends the
visit through the exit delay; any other change with it is refused.

alarm_control_panel.vigie_google: the alarm as Google Assistant sees it.

Google is told about this entity, not alarm_control_panel.vigie. It mirrors it (see core/google_mirror.py): every
armed state, the exit delay included, shows as `armed_away`, the only arm level declared (HA needs one to
answer Google about a disarmed panel), and **a visit shows as disarmed**. Google **never arms or
disarms the alarm**:
- "disarm" (with the PIN) starts a **visit**, like the visitor card (card.start_visit: while someone moves,
  core/visit.py). The alarm stays armed and records the visit, silently. Disarmed already: nothing.
- "arm" ends the visit through the exit delay (the visitor leaving). With no visit going on, it does nothing
  (the alarm disarmed: the reply still says disarmed; armed: HA answers "already armed" itself).
The entity shows the requested state at once (HA answers Google's command before anything changes, and a
reply contradicting the command makes the speaker say it failed), for at most OVERRIDE_TIMEOUT s.

The code lives only in `secrets.yaml` (the configuration's `google_assistant.pin_secret`, default `google_alarm_pin`), which also feeds `secure_devices_pin` in
configuration.yaml (Google's own PIN check). This entity checks it again, against `vigie.google_pin`, read
here at startup: to change the PIN, edit secrets.yaml, then restart. A PIN that isn't 4 to 8 digits, or that is a
keypad code (alarm.codes), is refused at startup (core/google_mirror.py `check_pin`): the entity then refuses every
command, and the log says why. One without quotes works as YAML read it, with a warning."""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import TYPE_CHECKING, Any, NoReturn, Optional

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity,
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
    CodeFormat,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.util.yaml import load_yaml

from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import DATA_CONFIG, DOMAIN, SIGNAL_UPDATE
from .core import (QUIET_OFF, ARM_MODES, ARMED_AWAY, ARMED_HOME, ARMED_NIGHT, ARMED_STATES, ARMED_VACATION, AWAY_MODES, DISARMED, LOCKOUT,
                   MAX_FAILURES, VIGIE_ALARM, CodeResult)
from .core.google_mirror import GOOGLE_ARMED, check_pin, mirror_state, pin_matches, pin_warning

if TYPE_CHECKING:
    from .vigie import Vigie

_LOGGER = logging.getLogger(__name__)

OVERRIDE_TIMEOUT = 15  # s: the state Google asked for is shown at most this long


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    vigie = hass.data[DOMAIN]
    pin_secret = vigie.cfg.google_pin_secret  # the configuration's google_assistant.pin_secret; "": no Google entity
    if not pin_secret:
        async_add_entities([VigieAlarm(vigie)])
        return
    try:
        secrets = await hass.async_add_executor_job(load_yaml, hass.config.path("secrets.yaml"))
        pin = (secrets.get(pin_secret) or "") if isinstance(secrets, dict) else ""
    except Exception as err:  # noqa: BLE001 - missing file, bad YAML
        _LOGGER.error("vigie_alarm: cannot read %s from secrets.yaml: %s", pin_secret, err)
        pin = ""
    if not pin:
        _LOGGER.error("vigie_alarm: no %s in secrets.yaml, the Google alarm entity will refuse every command", pin_secret)
    else:
        try:
            warning = pin_warning(pin, pin_secret)
            pin = check_pin(pin, vigie.cfg.alarm.typed())
            if warning:
                _LOGGER.warning("vigie_alarm: %s", warning)
                hass.data[DATA_CONFIG].pin_warning = warning
        except ValueError as err:
            _LOGGER.error("vigie_alarm: %s in secrets.yaml refused (%s), the Google alarm entity will refuse every command",
                          pin_secret, err)
            pin = ""
    vigie.google_pin = pin
    async_add_entities([VigieAlarm(vigie), GoogleAlarm(vigie)])


REFUSALS = {  # translations/*.json's exceptions, and the dashboard keypads' words (cards/vigie-alarm-cards.js REFUSED): the text
    "code_wrong": "Wrong code",
    "code_locked": "Code locked, try again later",
    "code_visitor": "A visitor's code can't do that",
    "not_armed": "The alarm is off: no visit needed",
}


def _refusal(key: str) -> ServiceValidationError:
    """A refused request: its key, which the dashboards recognise and translate, and its English text."""
    return ServiceValidationError(REFUSALS[key], translation_domain=DOMAIN, translation_key=key)


async def _refuse(v: Any, res: CodeResult, what: str, user: Optional[str]) -> NoReturn:
    """A wrong, missing or locked code: journalled, notified (not a missing one), refused."""
    await v._log(f"🔐 {what}: code {res.reason}" + (f" ({user})" if user else "")
                 + (" — every code locked for a while" if res.locked_until else ""), detail=False)
    if res.reason != "missing":
        v._emit("code_refused", {"what": what, "reason": res.reason, "user": user, "locked": bool(res.locked_until)})
    if res.reason != "missing":
        body = (v.cfg.t("journal.code_locked", what=what, n=MAX_FAILURES, seconds=LOCKOUT) if res.locked_until
                else v.cfg.t("journal.code_refused", what=what))
        await v._notify(v.cfg.t("journal.code_refused_title"), body, {"tag": "vigie_code", "level": "important"},
                        "code_refused", {"what": what})
    raise _refusal("code_locked" if res.reason == "locked" else "code_wrong")


class VigieAlarm(AlarmControlPanelEntity):
    _attr_unique_id = "vigie_alarm"
    _attr_translation_key = "alarm"  # armed_custom_bypass reads "Visite" (translations/*.json)
    _attr_should_poll = False
    _attr_code_format = CodeFormat.NUMBER
    _attr_code_arm_required = False
    _attr_supported_features = (AlarmControlPanelEntityFeature.ARM_HOME | AlarmControlPanelEntityFeature.ARM_NIGHT
                                | AlarmControlPanelEntityFeature.ARM_AWAY
                                | AlarmControlPanelEntityFeature.ARM_VACATION | AlarmControlPanelEntityFeature.TRIGGER)

    def __init__(self, vigie: "Vigie") -> None:
        self._vigie = vigie
        self.entity_id = VIGIE_ALARM
        self._attr_name = vigie.cfg.t("entities.alarm")

    async def async_added_to_hass(self) -> None:
        self._read()
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_UPDATE, self._write))

    def _read(self) -> None:
        """The engine's state and attributes (a rehearsal: disarmed, the house is), before each write."""
        e = self._vigie.engine
        if self._vigie.drill is not None:
            self._attr_alarm_state = AlarmControlPanelState.DISARMED
            self._attr_extra_state_attributes = {"changed_by": e.changed_by, "rehearsal": True}
            return
        v = self._vigie
        visiting = v.quiet.visit and e.state in ARMED_STATES
        try:
            self._attr_alarm_state = (AlarmControlPanelState.ARMED_CUSTOM_BYPASS if visiting
                                      else AlarmControlPanelState(e.state) if e.state else None)
        except ValueError:
            self._attr_alarm_state = None
        self._attr_extra_state_attributes = {**e.alarm_attributes(), "visit": bool(v.quiet.visit),
                                             "visit_until": v.quiet.until if v.quiet.visit else None,
                                             "visit_limit": v.quiet.ceiling}

    @callback
    def _write(self) -> None:
        self._read()
        self.async_write_ha_state()

    async def _user(self) -> str | None:
        ctx = self._context
        user = await self.hass.auth.async_get_user(ctx.user_id) if ctx is not None and ctx.user_id else None
        return user.name if user is not None and user.name else None

    async def _who(self, code: str | None, what: str, required: bool) -> str | None:
        """The name of who asked: the code's (required: a right code, else refused), or the HA user's."""
        res = await self._check(code, what, required)
        return res.name if res is not None and res.ok else await self._user()

    def _typed(self, code: str | None) -> CodeResult:
        """The code checked. A duress code asks for help first (duress.py), then counts as its owner's."""
        res = self._vigie.codes.check(code)
        if res.duress:
            self._vigie.duress_start(who=res.duress)
        return res

    async def _check(self, code: str | None, what: str, required: bool) -> CodeResult | None:
        """The code's result (None: no code, not required); required, a wrong or missing one is journalled,
        notified and refused. A visitor's code is never enough for what needs a code (refused too)."""
        v = self._vigie
        if not required:
            return self._typed(code) if code else None
        res = self._typed(code)
        if res.ok and res.visitor is not None and what != "disarm":
            await v._log(f"🔐 {what}: {res.name}'s code is a visitor's, it can't do that", detail=False)
            raise _refusal("code_visitor")
        if res.ok:
            return res
        await _refuse(v, res, what, await self._user())

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        v = self._vigie
        res = await self._check(code, "disarm", required=True)
        if res is not None and res.visitor is not None:  # a visitor's code: a visit, never a disarm
            if v.quiet.visit:
                await v._log(f"🔑 {res.name}'s visitor code: the visit goes on", detail=False)
            until = time.time() + res.visitor if res.visitor else None
            if not await v.start_visit(f"🔑 {res.name}'s visitor code", res.name or "", until):
                raise _refusal("code_visitor" if v.engine.home_alarm else "not_armed")
            return
        await v.alarm_request("disarm", by=res.name if res is not None else await self._user(),
                              how="code" if res is not None else "")

    async def _arm(self, mode: str, code: str | None) -> None:
        """A code is needed to change mode, except from a steady armed state to away or vacation (more
        protective). To night or home, or any change during the exit delay, a countdown or the alarm (it would
        end it): a code."""
        v, e = self._vigie, self._vigie.engine
        if v.quiet.visit and e.arm_mode == mode and e.state in ARMED_STATES:
            res = await self._check(code, mode, required=False)  # the visitor leaving: armed again after the exit delay
            await v.set_quiet(QUIET_OFF, exit_delay=True,
                               source=(res.name if res is not None and res.ok else await self._user()) or "")
            return
        required = not (v.drill is not None or e.state in (DISARMED, None) or e.arm_mode == mode
                        or (mode in AWAY_MODES and e.state in ARM_MODES))
        await v.alarm_request("arm", mode, by=await self._who(code, mode, required=required))

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        await self._arm(ARMED_HOME, code)

    async def async_alarm_arm_night(self, code: str | None = None) -> None:
        await self._arm(ARMED_NIGHT, code)

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        await self._arm(ARMED_AWAY, code)

    async def async_alarm_arm_vacation(self, code: str | None = None) -> None:
        await self._arm(ARMED_VACATION, code)

    async def async_alarm_trigger(self, code: str | None = None) -> None:
        user = await self._user()
        if self._vigie.quiet.visit:  # an alarm asked for during a visit: the visit is over
            await self._vigie.set_quiet(QUIET_OFF, source=user or "Home Assistant")
        await self._vigie.alarm_request("trigger", reason=self._vigie.cfg.t("engine.trigger_manual",
                                                                            who=user or "Home Assistant"))


class GoogleAlarm(AlarmControlPanelEntity):
    _attr_unique_id = "vigie_google"
    _attr_should_poll = False
    _attr_code_format = CodeFormat.NUMBER
    _attr_code_arm_required = False
    # One arm level, or HA's reply about a disarmed panel fails ("ce mode n'est pas disponible").
    # Arming only ends visitor mode, so no code is asked for.
    _attr_supported_features = AlarmControlPanelEntityFeature.ARM_AWAY

    def __init__(self, vigie: "Vigie") -> None:
        self._vigie = vigie
        self.entity_id = "alarm_control_panel.vigie_google"
        self._attr_name = vigie.cfg.t("entities.google_alarm")
        self._source = VIGIE_ALARM
        self._override: str | None = None
        self._cancel_override: CALLBACK_TYPE | None = None

    async def async_added_to_hass(self) -> None:
        self._read()
        self.async_on_remove(async_track_state_change_event(self.hass, [self._source], self._source_changed))
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_UPDATE, self._write))

    async def async_will_remove_from_hass(self) -> None:
        self._clear_override()

    def _read(self) -> None:
        """The alarm's state as Google sees it (mirror_state), and the alarm entity's availability."""
        source = self.hass.states.get(self._source)
        value = mirror_state(source.state if source else None, self._override, self._visiting())
        try:
            self._attr_alarm_state = AlarmControlPanelState(value) if value else None
        except ValueError:
            self._attr_alarm_state = None
        self._attr_available = source is not None and source.state != "unavailable"

    @callback
    def _write(self) -> None:
        self._read()
        self.async_write_ha_state()

    def _visiting(self) -> bool:
        return bool(self._vigie.quiet.visit)

    @callback
    def _source_changed(self, event: Event[EventStateChangedData]) -> None:
        old, new = event.data.get("old_state"), event.data.get("new_state")
        if self._override and (old is None or new is None or old.state != new.state):
            self._clear_override()  # the alarm followed: show what it says
        self._write()

    @callback
    def _clear_override(self, *_) -> None:
        self._override = None
        if self._cancel_override:
            self._cancel_override()
            self._cancel_override = None

    @callback
    def _expire_override(self, _now) -> None:
        self._cancel_override = None
        self._override = None
        self._write()

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        """Visitor mode for an hour (never shortened), the alarm untouched. With a `google` code in alarm.codes
        the PIN goes through the codes' check (journalled, notified, the shared lockout)."""
        v = self._vigie
        if v.cfg.alarm.google_code() is not None:
            res = v.codes.check(code, google_pin=v.google_pin, via_google=True)
            if not res.ok:
                await _refuse(v, res, "Google Home disarm", "Google Home")
        elif not pin_matches(code, v.google_pin):
            _LOGGER.warning("vigie_alarm: Google alarm command refused (wrong or missing code)")
            raise _refusal("code_wrong")
        # Show "disarmed" first, synchronously: HA builds Google's reply right after this starts.
        self._show("disarmed")
        self.hass.async_create_task(self._visitor())

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        """Visitor mode off, the alarm untouched."""
        if not self._visiting():
            await self._vigie._log("🗣️ Google Home 'armer': no visit going on, nothing to do"
                                   " (Google never arms the alarm)", detail=False)
            return  # the reply shows the real state: Google tells the user it didn't work
        source = self.hass.states.get(self._source)
        if mirror_state(source.state if source else None, None) == GOOGLE_ARMED:
            self._show(GOOGLE_ARMED)  # the alarm is armed: that's what the user gets back
        await self._vigie._log("🗣️ Google Home 'armer': visitor mode off", detail=False)
        await self._vigie.set_quiet(QUIET_OFF, source="Google Home", exit_delay=True)

    @callback
    def _show(self, state: str) -> None:
        self._clear_override()
        self._override = state
        self._cancel_override = async_call_later(self.hass, timedelta(seconds=OVERRIDE_TIMEOUT),
                                                 self._expire_override)
        self._write()

    async def _visitor(self) -> None:
        await self._vigie.start_visit("🗣️ Google Home 'désarmer'", "Google Home")
