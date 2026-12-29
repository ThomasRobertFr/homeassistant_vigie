"""Typing only: what Vigie's mixins use from each other, declared once for pyright.

The mixins (listeners, journal, cameras, cloud, privacy, tts, testing) are only ever
combined in `vigie.Vigie`; this base declares the attributes set in `Vigie.__init__` that a mixin
uses, and the methods one mixin calls on another. Nothing here exists at runtime. A method only its
own mixin (or `vigie.py`) calls needs no line here: declaring it would only add a copy of its
signature to keep in step.
"""

from __future__ import annotations

import asyncio
from collections import deque
from typing import TYPE_CHECKING, Any, Callable, Iterable, Optional, Sequence

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.storage import Store

    from .capture import CamState
    from .core import CamMetrics, HealthCache, CaptureIndex, CodeCheck, LiveHub, Command, GroupGate, Config, Engine, Quiet, RoomCheck, SessionManager, TestMode, Uplink, Verdict, VisitorWatch
    from .core.live_image import SourceWatch
    from .core.cam_ping import PingWatch
    from .core.clients import ApiError, Drive, Frigate, VisionClient
    from .core.frigate import FrigateRef
    from .core.duress import Duress
    from .core.hazards import Hazards
    from .core.sensor_health import Companions, SensorLife
    from .core.whatsapp import Waha
    from .sirens import Sirens


class VigieBase:
    hass: HomeAssistant
    cfg: Config
    engine: Engine
    test_mode: TestMode
    house_privacy: bool
    private_rooms: set[str]
    _timers: dict[str, Callable[[], None]]
    _unsubs: list[Callable[[], None]]
    _checking_rooms: set[str]
    _save_handle: Optional[Callable[[], None]]
    _save_at: float
    _saves_stopped: bool
    _last_alive: Optional[float]
    _checking_garden: bool
    _automation_ctx: dict[str, str]
    sessions: SessionManager
    history: dict[str, deque]
    last_check: Optional[dict]
    llm_calls: deque
    prompts: dict[str, str]
    _cams: dict[str, CamState]
    live: LiveHub
    area_events: dict[str, deque]
    _capture: Optional[dict]
    _capture_pending: dict[str, tuple]
    hazards: Hazards
    _hazard_opened: set[str]
    duress: Duress
    resident_left: dict[str, float]
    _duress_opened: set[str]
    _capture_wait: bool
    capture_index: CaptureIndex
    _purging: bool
    _measuring: bool
    storage_stats: Optional[dict]
    health: CamMetrics
    sources: SourceWatch
    _judged_from: dict[str, float]
    _health_cache: HealthCache
    sensor_life: SensorLife
    companions: dict[str, Companions]
    _companions_unsub: Optional[Callable[[], None]]
    _health_owners: dict[str, list[str]]
    weak_told: Optional[dict]
    siren_tests: dict[str, dict]
    _health_failing: bool
    health_late: list[dict]
    frigate_api: Optional[Frigate]
    _frigate_known: dict[str, str]
    _frigate_refusal: str
    _footage_failing: dict[str, float]
    _incident_files: dict[str, set[str]]
    _uplink: Uplink
    _held: dict[str, dict[str, None]]
    _late_reports: set[str]
    _late_sent: Optional[int]
    _resending: Optional[asyncio.Task]
    _reports: dict[str, dict]
    _last_frame: dict[str, tuple[str, float]]
    _trusted_at: dict[str, float]
    _store: Store
    _journal_root: str
    _journal_layout: int
    _moved_note: str
    events_feed: Any  # bus.py's EventFeed: the public events, the last ones kept
    vision: Optional[VisionClient]  # the vision model (None: none configured)
    drive: Optional[Drive]
    _upload_sem: asyncio.Semaphore
    _backfill_sem: asyncio.Semaphore
    _upload_refresh: Optional[Callable[[], None]]
    sirens: Sirens
    llm_stats: dict
    uploads: dict
    _ping_rooms: dict[str, str]
    ping_hosts: dict[str, str]
    ping_watch: PingWatch
    ping_failing: Optional[str]
    _pinging: bool
    link_watch: PingWatch
    _link_pinging: bool
    _siren_keys: dict[str, str]
    _person_rooms: dict[str, str]
    _privacy_tasks: dict[str, asyncio.Task]
    _privacy_want: dict[str, bool]
    _privacy_situation: Optional[str]
    _last_trigger_reason: str
    _leds_task: Optional[asyncio.Task]
    _leds_want: Optional[bool]
    door_events: dict[str, deque]
    _door_busy: set[str]
    _door_last: dict[str, dict]
    _person_busy: set[str]
    _sensor_on: dict[str, tuple[float, Optional[float]]]
    _outage: Optional[dict]
    _outage_task: Optional[asyncio.Task]
    _outage_ready: bool
    _outage_resumed: bool
    _rec_seen: dict[str, set[str]]
    clips_known: dict[str, str]
    _discovered: set[str]
    _scanning_recordings: bool
    _frame_tried: set[str]
    _span_tried: set[str]
    _ffmpeg_missing: bool
    quiet: Quiet  # off or a visit, and until when (core/visit.py)
    _saved_visit: Optional[dict]  # the visit in the Store, for start() (Engine.resume_visit)
    visitor_watch: VisitorWatch
    _visit_endings_done: set[tuple[str, int]]
    _card_at: float
    wa_stats: dict
    waha: Optional[Waha]
    _wa_gate: GroupGate
    drill: Optional[dict]
    _drill_leftover: Optional[dict]
    last_summary: Optional[dict]
    _summarizing: bool
    _saved_alarm: Optional[dict]
    codes: CodeCheck

    if TYPE_CHECKING:
        @property
        def sounds_on(self) -> bool:
            ...

        async def set_test_mode(self, on: bool, noise: Optional[str]=None, source: str="") -> None:
            ...

        def use_test_mode(self, test: TestMode) -> None:
            ...

        async def _hazard_sirens(self, on: bool) -> None:
            ...

        def _alarm_audible(self) -> bool:
            ...

        async def _log_muted(self, cmd: Command) -> None:
            ...

        def silent_is_old(self, what: str) -> None:
            ...

        def internet_changed(self, ping: Optional[bool], other: bool=False) -> list:
            ...

        def _load_outage(self, saved: Any) -> None:
            ...

        def _cancel(self, name: str) -> None:
            ...

        async def alarm_request(self, action: str, mode: Optional[str]=None, by: Optional[str]=None,
                                reason: str="", how: str="") -> None:
            ...

        def _labels(self, sensors: Any) -> dict[str, str]:
            ...

        async def set_quiet(self, mode: str, until: Optional[float]=None, chat: str="", *,
                              source: str="", by_wifi: bool=False, exit_delay: bool=False) -> bool:
            ...

        def _schedule_visit_end(self) -> None:
            ...

        async def visit_not_expected(self) -> None:
            ...

        async def start_visit(self, who: str, source: str, until: Optional[float]=None) -> bool:
            ...

        def visitors_sync(self) -> None:
            ...

        def _visitors_mode_changed(self, by_wifi: bool) -> None:
            ...

        def _group_messages(self, post: Any) -> list[tuple[str, tuple]]:
            ...

        async def _wa_send_all(self, chat: str, messages: list[tuple[str, tuple]], prefix: str="") -> int:
            ...

        def _drill_abort(self, why: str) -> None:
            ...

        def drill_state(self) -> Optional[dict]:
            ...

        async def drill_stop(self, reason: str="stopped") -> None:
            ...

        async def summarize(self, incident: str, test: bool=False) -> None:
            ...

        def strong_models(self) -> tuple:
            ...

        async def _room_check(self, room: str, paths: list[str], gap: Optional[float], before_alarm: bool,
                              situation: str, ctx: Optional[dict]=None, budget: float=75, images: Optional[str]=None) -> Optional[RoomCheck]:
            ...

        def _history_add(self, room: str, entry: dict, *, record_session: bool=True) -> dict:
            ...

        def _history_finish(self, entry: dict) -> dict:
            ...

        def _history_changed(self, entry: dict) -> None:
            ...

        def _detection_lasted(self, room: str, sensor: str) -> None:
            ...

        def _on_session_alarm(self, old: Optional[str], new: Optional[str], attrs: dict,
                              *, startup: bool=False, bypass_labels: Optional[list[str]]=None) -> None:
            ...

        async def _llm_verdict(self, models: tuple, images: list[str], n_frames: int, hd: bool,
                               ctx: Optional[dict]=None, phrase: Optional[str]=None) -> Optional[Verdict]:
            ...

        async def _log(self, message: str, *, detail: bool=True, action: Optional[str]=None,
                       rooms: Optional[Sequence[Optional[str]]]=None) -> None:
            ...

        async def _notify(self, title: str, message: str, data: Optional[dict]=None, kind: str="",
                          fields: Optional[dict]=None, targets: Optional[tuple]=None) -> None:
            ...

        def _emit(self, etype: str, data: dict) -> None:
            ...

        def _fire_events(self) -> None:
            ...

        def vacation_alarm_changed(self, old: Optional[str], new: str) -> None:
            ...

        def vacation_is_own(self, context: Any) -> bool:
            ...

        def is_capturing(self, room: str) -> bool:
            ...

        def _private(self, room: str) -> bool:
            ...

        def last_picture(self, room: str) -> Optional[dict]:
            ...

        def forget_images(self, room: str) -> None:
            ...

        def image_is_frigates(self, room: str) -> bool:
            ...

        def _shut(self, room: str) -> bool:
            ...

        def _on_backup(self, room: str) -> bool:
            ...

        def _checks_frozen(self, room: str) -> bool:
            ...

        def frigate_privacy_changed(self, room: str) -> None:
            ...

        def set_logical_privacy(self, room: str, on: bool) -> None:
            ...

        def _contact_room(self, entity: str) -> Optional[str]:
            ...

        def incident_capture(self) -> Optional[dict]:
            ...

        def incident_captures(self) -> list[dict]:
            ...

        async def start_capture(self, folder: str, rooms: Optional[list]=None, seconds: Optional[float]=None,
                                slot: str="incident") -> None:
            ...

        async def stop_capture(self, slot: str="incident") -> None:
            ...

        async def upload_recent(self, folder: str, seconds: int) -> None:
            ...

        def hazard_seen(self, by: str="") -> None:
            ...

        def hazard_keeps_open(self, close: list[str]) -> list[str]:
            ...

        def duress_start(self, who: str="", reason: str="") -> bool:
            ...

        def duress_residents(self) -> None:
            ...

        def duress_quiet(self) -> bool:
            ...

        async def duress_handled(self, action: str, user_id: Optional[str]) -> None:
            ...

        def duress_keeps_open(self, close: list[str]) -> list[str]:
            ...

        def event_context(self) -> dict:
            ...

        def _privacy_now(self, c: Any) -> Optional[bool]:
            ...

        def _request_privacy(self, cams: list, on: bool, why: str) -> None:
            ...

        async def _wa_send(self, chat: str, text: str, images: tuple=(), hidden: bool=False) -> bool:
            ...

        def capture_paths(self, since: float, until: float, rooms: Any=None) -> list[tuple[float, str, str, bool]]:
            ...

        def _send_to_incident(self, files: list[str], folder: str, quiet: bool=False,
                              sem: Optional[asyncio.Semaphore]=None) -> None:
            ...

        def _evidence(self, files: list[str], quiet: bool=False) -> None:
            ...

        def prune_journal(self, now: Optional[float]=None) -> int:
            ...

        def _door_event(self, entity: str, state: str) -> None:
            ...


        def _save(self, delay: float=10) -> None:
            ...

        def _cam(self, room: str) -> CamState:
            ...

        def _urgent(self, rooms: Any) -> Any:
            ...

        async def _snap(self, room: str, kind: str, path: str, low: bool=False, max_age: Optional[float]=None, prove: bool=False) -> bool:
            ...

        def _leave_alone(self, room: str, kind: str) -> bool:
            ...

        def _latest(self, room: str, max_age: float=60) -> Optional[tuple[str, float, str]]:
            ...

        def capture_anchor(self, next_in: float=0) -> None:
            ...

        async def _say(self, speaker_key: str, text: str, volume: Optional[float]=None) -> None:
            ...

        async def _say_to_visitor(self, cmds: list) -> None:
            ...

        async def _safe(self, fn: Callable, cmd: Command, timeout: Optional[float]=None) -> None:
            ...

        async def _execute(self, cmd: Command) -> None:
            ...

        def _spawn(self, coro: Any, what: str, on_error: Optional[Callable[[], Any]]=None) -> asyncio.Task:
            ...


        def _run(self, cmds: list[Command]) -> None:
            ...

        async def _upload_one(self, path: str, folder: str, sem: Optional[asyncio.Semaphore]=None,
                              name: Optional[str]=None) -> bool:
            ...

        async def _try_upload(self, path: str, folder: str, sem: Optional[asyncio.Semaphore]=None,
                              name: Optional[str]=None) -> str:
            ...

        async def _send_archive(self, name: str, paths: list[str], folder: str) -> tuple[str, int, int]:
            ...

        def _hold(self, paths: Iterable[str], folder: str) -> None:
            ...

        def _hold_report(self, folder: str) -> None:
            ...

        def _link_failed(self, name: str, err: ApiError) -> None:
            ...

        def _link_answered(self) -> None:
            ...

        async def incident_report(self, folder: str, running: bool=False) -> bool:
            ...

        async def _report_loop(self, inc: dict) -> None:
            ...

        async def _footage_live(self, inc: dict) -> None:
            ...

        async def recent_segments(self, folder: str, seconds: float) -> list[tuple[float, str]]:
            ...

        async def _incident_folder(self, folder: str) -> str:
            ...

        def frigate_ref(self, room: str) -> Optional[FrigateRef]:
            ...

        def frigate_asked(self, ref: FrigateRef) -> Optional[Frigate]:
            ...

        async def frigate_get(self, ref: FrigateRef, path: str, timeout: float=10) -> Optional[bytes]:
            ...

        async def _ensure_in_folder(self, paths: list[str], folder: str) -> int:
            ...

        async def _chain(self, models: tuple, prompt: str, paths: list[str], schema: dict,
                         parse: Callable[[dict, str], Any], budget: float=90, per_call: float=40,
                         ctx: Optional[dict]=None) -> Any:
            ...


        async def handle(self, cmds: list[Command]) -> None:
            ...

        def refresh(self) -> None:
            ...

        def request_privacy(self, on: bool, rooms: Optional[list]=None) -> None:
            ...

        def apply_privacy(self, situation: Optional[str]=None, unknown: bool=True, switched: bool=False) -> None:
            ...
