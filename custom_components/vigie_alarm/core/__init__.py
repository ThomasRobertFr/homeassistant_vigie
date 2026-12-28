"""Vigie's core: everything that doesn't need Home Assistant (unit-tested in tests/vigie).

- const: states, timer names, tags; commands: what the engine asks the HA layer to do;
- config: the configuration -> Config; prompts: the vision model's prompts and answer parsing;
- engine: the state machine; sensor_health: batteries, tamper switches, last signs of life; repairs: what goes in Home Assistant's Repairs; offline: which detections to believe without internet; outage: what is told once it is back; events: the public events (types, context, lockdown); codes: the alarm codes and the lockout; clients: the vision model's (Gemini or
  OpenAI-compatible) and Drive's HTTP clients.
"""

from .card import *  # noqa: F401,F403
from .visit import *  # noqa: F401,F403
from .codes import *  # noqa: F401,F403
from .commands import *  # noqa: F401,F403
from .config import *  # noqa: F401,F403
from .doors import *  # noqa: F401,F403
from .capture_plan import *  # noqa: F401,F403
from .camcommand import *  # noqa: F401,F403
from .privacy import *  # noqa: F401,F403
from .capstore import *  # noqa: F401,F403
from .retention import *  # noqa: F401,F403
from .cam_metrics import *  # noqa: F401,F403
from .cam_ping import *  # noqa: F401,F403
from .camqueue import *  # noqa: F401,F403
from .live import *  # noqa: F401,F403
from .area import *  # noqa: F401,F403
from .const import *  # noqa: F401,F403
from .outage import *  # noqa: F401,F403
from .offline import *  # noqa: F401,F403
from .engine import *  # noqa: F401,F403
from .events import *  # noqa: F401,F403
from .presence import *  # noqa: F401,F403
from .prompts import *  # noqa: F401,F403
from .recordings import *  # noqa: F401,F403
from .sensor_health import *  # noqa: F401,F403
from .setup import *  # noqa: F401,F403
from .repairs import *  # noqa: F401,F403
from .sessions import *  # noqa: F401,F403
from .test_mode import *  # noqa: F401,F403
from .summary import *  # noqa: F401,F403
from .notify import *  # noqa: F401,F403
from .uplink import *  # noqa: F401,F403
