# AGENTS.md: working on Vigie

Paths are from the repository root. The integration is `custom_components/vigie_alarm/`: the `core/`, `www/`, `docs/` and module names below are inside it.

Vigie is a Home Assistant custom integration: an alarm (`alarm_control_panel.vigie`) with its deterrence and camera evidence. Its configuration is kept by Vigie (`.storage/vigie_alarm.config`) and edited in Vigie tools › Settings ([docs/configuration.md](custom_components/vigie_alarm/docs/configuration.md#editing-the-configuration)).

## Read first

| For | Read |
|---|---|
| What Vigie does, in short | the root `README.md` |
| The code layout, the checks, the conventions | [docs/development.md](custom_components/vigie_alarm/docs/development.md) |
| What Vigie does for each event, in each alarm state | [docs/how-it-works.md](custom_components/vigie_alarm/docs/how-it-works.md) |
| Test mode, test alarm, simulated events, visits, presence simulation | [docs/modes.md](custom_components/vigie_alarm/docs/modes.md) |
| Every setting of the configuration | [docs/configuration.md](custom_components/vigie_alarm/docs/configuration.md) |
| Vigie with Frigate: setup and possibilities | [docs/frigate.md](custom_components/vigie_alarm/docs/frigate.md) |
| WhatsApp, the panel, cards, entities, services | [docs/whatsapp.md](custom_components/vigie_alarm/docs/whatsapp.md), [docs/panel.md](custom_components/vigie_alarm/docs/panel.md) |
| The events and entities users' automations rely on (an API: add, never rename) | [docs/automations.md](custom_components/vigie_alarm/docs/automations.md), `core/events.py` |
| External services (vision model, Drive, WAHA, Google) | [docs/setup.md](custom_components/vigie_alarm/docs/setup.md) |
| How one part works inside | **the docstring of its module**: `capture.py` and `core/camqueue.py` (camera images), `sirens.py`, `cloud.py` and `core/clients.py` (vision model, Drive), `core/hazards.py` and `hazards.py` (fire, leaks, beside the alarm), `incident.py`, `journal.py`, `purge.py` and `core/retention.py`, `health.py` and `core/cam_metrics.py` (the cameras' health), `vigie.py` (the filters, command execution)… |

## Rules

- **Decisions go in `core/`**, pure Python with no `homeassistant` import, with a unit test (`tests/vigie/`). The HA layer only turns events into engine calls and runs the engine's commands.
- **Nothing about a particular house in the code or the docs.** Zones, entities, wording and habits belong in the configuration. Use generic examples (living room, front door, a cleaner).
- **Every text in both languages:** `core/lang/`, `FR` and `EN` with the same keys (`test_i18n*.py` checks them); the panel's through `$t` / `$n`, their French in `www/js/fr.js`; so are the settings' words ([development.md](custom_components/vigie_alarm/docs/development.md#conventions)).
- **Before calling a change done:** `./tools/vigie_check.sh` (from the repository root). The tests, ruff and pyright must all report nothing; pyright's 0 errors is the rule.
- **Code changes need an HA restart; configuration changes only a reload of Vigie** (**Save and apply** in Settings, `vigie_alarm/config_apply`), which can happen while armed. What must survive it is saved in the Store. A new background task that sends an incident's files goes in `SENDING_TASKS` (`vigie.py`), one that checks a detection in `CHECKING_TASKS`. A configuration Vigie refuses at startup means no alarm at all: a stricter check in the code can refuse a configuration saved before it.
- **Don't weaken a safety behaviour without saying so:** what sets the alarm off, what silences it (visits, test mode, WhatsApp "stop", the visitor card), what silences a fire or a leak ("I've seen it", a code, and nothing else), what could show a silent call for help in the house (`duress.py`), the admin-only services and panel.

## Keep the docs in step

When a change alters behaviour, update the page that describes it in the same change:

| Change | Update |
|---|---|
| A new or changed setting | `core/config.py` (`core/schema.py` for a key a parser reads by hand), its name, hint and choices in `core/setting_names.py`, their French in `www/js/fr.js`, `_ADVANCED` in `core/schema.py` if it is rarely used, then [docs/configuration.md](custom_components/vigie_alarm/docs/configuration.md) |
| A setting renamed, merged or removed | `core/convert.py`, [docs/upgrading.md](custom_components/vigie_alarm/docs/upgrading.md), a case in `tests/vigie/test_releases.py` |
| What an event does, a delay, a notification | [docs/how-it-works.md](custom_components/vigie_alarm/docs/how-it-works.md); the README's "How it works" block if it shows it |
| What Vigie does with Frigate (`camera.frigate`) | [docs/frigate.md](custom_components/vigie_alarm/docs/frigate.md) |
| A mode, visits, the test alarm | [docs/modes.md](custom_components/vigie_alarm/docs/modes.md) |
| A service, an entity, a card, the panel | [docs/panel.md](custom_components/vigie_alarm/docs/panel.md); [docs/automations.md](custom_components/vigie_alarm/docs/automations.md) if automations use it |
| A public event or a field of one | `core/events.py` (`EVENT_TYPES`), [docs/automations.md](custom_components/vigie_alarm/docs/automations.md) |
| A new effect or issue code in `core/setup.py` (the Overview tab) | its words in `www/js/setup.js` (`EFFECT`, `ISSUE`); `test_setup` fails otherwise |
| A new secret or private setting (a person, a phone, an address) | `PRIVATE` in `core/diagnostics.py`, so the diagnostics leave it out |
| How a module works inside | its docstring |
| A headline feature | the root `README.md` |

- Don't write values the panel edits as numbers in a diagram: name the setting.
- Images in `docs/images/`: screenshots are PNG; those of the panel and the cards are taken from the demo by `tools/vigie_ui/screenshots.py` (run it again after a change they show); drawings are SVG with an explicit width and height. Mark a mockup as such in its alt text.
