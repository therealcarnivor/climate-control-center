# Climate control center — prototype

This is an **experimental prototype** of a Home Assistant Lovelace card and
companion controller. It starts in simulation mode, and its control and handover
have only been tested with simulated equipment, not on a live installation.
Keep the original automations enabled while evaluating the simulation.

The original automation files are unchanged. Once integration setup is saved,
its configuration drives the dashboard as well as the controller. Otherwise
the card uses its Lovelace configuration and defaults.

For safety, a configured target-helper change or an explicitly targeted climate
temperature or supported on/off/mode request made outside the card holds its
affected equipment until a matching state is reported. The report is accepted
automatically and recorded in controller history. A matching report can arrive
before the outside service finishes or fails; it is not proof of completion.
If no matching report arrives, affected equipment remains held for review.
Other rooms continue; a shared multisplit and its dependent radiators are held
together. The requested value and time are recorded in controller history. The
hold survives integration reloads and restarts. A matching state report alone
does not prove the outside service finished. Window and multisplit-conflict
shutdowns can still proceed. After an observed direct climate temperature
request, the controller verifies the device target and copies it to its helper
before releasing the hold. Accepted direct radiator heat/off and AC heat/cool/off
requests last until the next start or stop of that device's schedule. Boiler
demand, window protection and multisplit conflict protection still apply.
Integration reloads retain manual modes; after a Home Assistant restart they
require review because schedule boundaries may have been missed. If both mode
and target changes are pending, review them separately. An unavailable schedule
also puts its manual modes back on hold for review. Combined mode-and-temperature
and multi-device commands are tracked per device when targets are explicit and
temperature helpers are distinct. Other potentially relevant outside calls
still pause the whole controller for review. Unsupported temperature
commands can be overwritten by the helper after review; stop control and
reconcile the helper before resuming. Requests pending across an integration
reload require review rather than relying on an old report. Physical changes
without a service call are not reliably detected. The card sends target and boost commands through
the integration when available, preserving the user's Home Assistant entity
permissions; without this API it uses the usual Home Assistant services.
An administrator can review an outside command before resuming. Setup displays
when control is paused and the service, time and available targets of flagged
calls. Explicit entity targets unrelated to the configured entities or confirmed
legacy automations do not pause control. Known groups are expanded before checking;
unresolvable groups or area, device, floor and label targets still require review
because they may include configured equipment. The originating automation is not
identified; inspect Home Assistant traces if needed. Status refreshes when setup
opens or the preview refreshes.

The internal controller records a handover before acting. After a Home Assistant
restart with an active record, experimental recovery waits for startup and checks
the saved configuration, current equipment states and any confirmed legacy
automations before resuming; it retries when inputs change. A potentially relevant
external command observed during startup requires review instead. Commands made
while Home Assistant was offline cannot be detected. An integration reload while
Home Assistant is already running remains inactive and requires review. Handover
and recovery have only been tested with simulated equipment, not on a live
installation. Interrupted radiator recovery is recorded before the device is
turned off; if interrupted, stop and review the equipment before a new handover.

## Install

This repository is currently private and the card is a prototype. HACS requires
a public repository; the included `hacs.json` prepares the dashboard card for
future HACS distribution but does not mean the project is ready for listing.
The experimental companion integration is not yet ready for unattended use.

1. Copy `climate-control-center.js` to `/config/www/climate-control-center.js`
   on Home Assistant.
2. Add `/local/climate-control-center.js` as a JavaScript module under
   **Settings → Dashboards → Resources**. Refresh the browser.
3. Add a custom card:

   ```yaml
   type: custom:climate-control-center
   ```

The default entity IDs are taken from the supplied automation files. Before
integration setup is saved, override top-level IDs or the complete `rooms` list
in the card configuration if needed. Saving integration setup replaces those
dashboard entity settings. Other open card instances refresh within five minutes;
only entities the current user can read are returned.


## Setup entities

Select existing Home Assistant entities in **Setup**. Requirements depend on
whether you configure radiators, AC units, or both.

### Shared tab

| Field | Entity type | Requirement |
|---|---|---|
| Occupancy | `input_boolean` | Required when any area is configured. |
| Heating schedule | `schedule` | Required when any area has a radiator. |
| AC schedule | `schedule` | Required when any area has AC. |
| Boiler | `climate` | Optional. Configure it if the controller should manage the boiler. |
| Outdoor temperature | `sensor` | Optional to save; provides outdoor temperature for AC decisions. |
| Weather fallback | `weather` | Optional fallback when the outdoor sensor is unavailable. |

For active AC control, at least one outdoor temperature source must provide a
usable numeric temperature. Otherwise, preview warns and takeover is blocked.

### Multisplits tab

A multisplit represents indoor AC units sharing an outdoor unit. No multisplit
is needed for radiator-only setups.

| Field | Requirement |
|---|---|
| System name | Required for each configured system. |
| Mode helper | An `input_select` with `heat`, `cool`, and `idle` options. Required for active AC control. |

Assign each AC area to its system on the **Areas** tab. A setup can be saved
and previewed without this assignment or helper, but AC takeover requires both.
The first active unit's heat or cool mode owns the multisplit until all units
stop, unless that sole active unit changes its mode. A later unit in the opposite
mode is turned off, and the attempt is identified in controller history. If the
first mode cannot be established or a unit is unavailable, the group is held for
review rather than guessing.
A paused conflicting unit remains paused, and its group is held.

### Areas tab

Each area needs a name and at least one radiator or AC unit.

#### Minimum for a radiator

| Field | Entity type |
|---|---|
| Radiator | `climate` |
| Radiator target | `input_number` or `number` |

#### Minimum for AC

| Field | Entity type |
|---|---|
| Air conditioner | `climate` |
| AC target | `input_number` or `number` |
| Room temperature | `sensor` |
| Multisplit system | Required for active control; select a system from the Multisplits tab. |

An area with both devices needs both sets of fields.

#### Optional enhancements

| Field | Entity type | Purpose |
|---|---|---|
| Radiator boost | `timer` | Adds temporary radiator boost control. |
| Radiator running state | `sensor` | Uses the reported running state for radiator activity, boiler demand and stuck-TRV recovery. Without it, activity falls back to the radiator's `hvac_action`. |
| AC boost | `timer` | Adds temporary AC boost control. |
| Room temperature | `sensor` | Optional for radiator-only areas; otherwise the radiator's `current_temperature` attribute is used. |
| AC manual override | `input_boolean` | Tracks an AC manual override. |
| Window sensor | `binary_sensor` | After five minutes open, stops the room's configured radiator and AC, including during boosts. |
| Home Assistant area | Area selection | Associates the area with its Home Assistant area and picture. |

A configured radiator running-state sensor that is unavailable or unknown is
warned about and assumed idle for boiler demand. Stuck-TRV recovery is
unavailable for that reading.


### Experimental setup preview

The **Setup** button configures the companion integration and its simulation.
To try it, copy `custom_components/climate_control_center` into Home
Assistant's `config/custom_components`, restart Home Assistant, and add
**Climate Control Center** under Devices & Services. Sign in as an
administrator before opening Setup. Copy the dashboard setup if desired, then
assign AC units to the correct multisplit systems, save and run a preview.
**Copy dashboard setup** copies the card's current entity configuration; it
does not import automation definitions. Entity, area and multisplit selectors
can be searched by name or ID. Select a result to change it, or select
**Not configured** to clear it.

On **Preview**, use **Enable live preview** to refresh proposed actions when
configured inputs change and at least every 30 seconds. It starts off and stops
when setup closes or the card disconnects. Unsaved setup edits pause refreshes;
save to resume. The captured input states and warnings help investigate an
empty plan; zero proposed actions does not establish that everything is correct.
The schedule outlook shows Home Assistant's next reported boundary for each
configured heating or AC schedule. When schedule details are available and
consistent, it estimates whether scheduled control will start or end and which
equipment may be affected. This is not a future command plan: boosts,
occupancy, pauses, overrides, demand, safety checks and later schedule edits
can change the outcome. Missing or inconsistent schedule data is reported
instead of guessing.
Hover over an input to see its entity ID. Equipment rows show reported HVAC
activity: dark grey for off, light grey for idle, pale red for heating and
pale blue for cooling. Configured radiator running-state sensors take priority
over the climate entity's reported action; a missing or unsupported sensor
shows an unknown background rather than an inferred status. For other equipment,
if activity is not reported, the HVAC mode is used.
Errors and stale snapshots are shown explicitly. Preview does not start a
takeover or disable automations. If control is already active, the controller
can still operate equipment independently of the preview.

The Preview tab shows action history without requiring live preview. It refreshes
when the tab opens, after a preview, every five minutes while open, and on request.
History contains up to 2,000 entries from the last 24 hours and persists across
Home Assistant restarts. It records observed changes to configured occupancy,
schedules, radiator and AC modes and activity, boiler mode and activity, and
radiator running sensors, including changes made by other automations. These
are reported state changes, not proof of their cause or of service completion.
Controller decisions record when away shutdown becomes active or clears, not
confirmation that equipment responded.
Changes before observation starts or while the integration is unloaded are not
backfilled. Simulated entries are
proposed actions recorded only when Preview runs; unchanged proposals are
recorded at most once per hour. Live entries record controller service attempts
and failures, including manual actions through the controller. An attempt is
not confirmation that equipment responded. Earlier actions are not backfilled.
Outside-command review entries record service and target metadata. Supported
requests and matching reports include their mode or target value. History storage
errors appear in Preview and Home Assistant logs.

When the configured occupancy entity remains off for five minutes, the controller
requests all configured radiators, AC units and the boiler off, even during boosts,
manual modes or schedule pauses. Returning home cancels the delay or clears away
shutdown and restores normal schedule, boost, manual-mode and safety rules.
Unknown occupancy does not trigger an away shutdown. Global outside-command
review, interrupted recovery, unavailable devices or stopped control can still
prevent shutdown. The five minutes start when the occupancy entity changes to
off; any delay before that change is additional.

For a radiator with a configured running-state sensor, the controller uses that
sensor rather than the climate entity's `hvac_action` for boiler demand.
`heat` and `heating` indicate demand; `idle` and `off` do not. If a configured
sensor is missing, unavailable or reports another value, the preview and
controller warn and assume that radiator is idle for boiler demand. When no
radiator has known demand the boiler is requested off, even if a radiator's
reading is uncertain. If a radiator has no configured running-state sensor,
its climate entity's `hvac_action` remains the activity source; unavailable or
unknown activity is also warned and assumed idle. Existing schedule, boost and
pause rules still apply when there is known demand. This differs from the
original boiler automation and can turn the boiler off when a sensor fails.

The saved setup updates the dashboard, but simulated pause controls and proposed
automatic actions do not operate devices or modify existing automations. Keep
the existing automations enabled. This experimental integration has not been tested on a live Home
Assistant installation.

Simulation applies only to the integration's proposed automatic actions and
simulated pauses. The dashboard's target, boost and schedule controls remain
live: they change Home Assistant helpers or schedules and can affect equipment
through the existing automations.
Use **Clear simulations** in the preview to remove all simulated pauses before
a handover; this does not change devices or the existing automations.

### Experimental handover and rollback

Only an administrator can use **Setup → Control**. Review the configuration
and preview first. The integration suggests automations matching the supplied
original names or referencing configured climate devices. These are only
possible matches and are unchecked by default. Select each competing automation,
including any listed under **Other automations**, then save your choices. Saved
choices persist across dashboard devices and Home Assistant restarts; newly
discovered automations remain unchecked. Missing saved automations must be
restored or deselected before handover. Discovery can
miss automations, especially those using templates, indirect actions, or different
names. Check Home Assistant for other controllers even when no candidates are
found; a new installation may legitimately have none.

After you confirm the displayed list, the integration records whether each selected
automation was enabled or disabled, disables only those automations, and asks Home
Assistant to stop their running actions. It checks
that they are off before starting control. Make sure other commands have finished.
Confirmation clears simulated pauses, and equipment may operate immediately.
Never run competing controllers at once. If disabling is interrupted or fails,
control stays stopped and the recorded handover requires rollback and review.
The integration cannot detect every indirect or newly added competing automation.

To roll back, choose **Stop control and restore automations** and review the
confirmation. Stopping waits for in-flight controller actions before restoring
the confirmed automations to their recorded pre-handover states. Restoring an
enabled automation may operate equipment; check equipment and other controllers
first. Unselected automations are not changed. If restoration fails, control
remains stopped and the recorded handover requires review and retry. Handovers
created before state recording must be checked and restored manually; their
original states cannot be inferred. If the integration was reloaded or a
restart was interrupted, use the review options in **Control**. An interrupted
radiator recovery requires stopping and reviewing the equipment before a fresh
handover. Interrupted automation migrations and configuration changes also
require stopping and reviewing before another handover.

Administrators can add, remove, or change configured entities while control is
active; saving applies the change to control after any in-flight action finishes.
At least one area must remain configured while control is active. Removing a
device leaves it in its current state. Preview and check the equipment
after changes. If a change is interrupted or a relevant outside event occurs
during the update, control stops for review.

An open window stops the room's radiator and AC after five minutes, even outside
their schedules. Closing it does not automatically restart a device outside its
schedule, including through a boost; its hold remains until it has run during an
on-schedule period. A window that may have closed while tracking was interrupted
is treated conservatively. An unavailable window sensor leaves its devices
unchanged and raises an issue. A paused device is not controlled unless its boost
is active. Window actions are also suspended if the controller is globally
paused for an outside command.

While control is active, **Preview → Schedule pauses** pauses an individual
device's scheduled control until the next verified schedule period or manual
resume. Pausing does not turn the device off. Boosts remain available and their
normal end-of-boost actions can still change the device. Changes to a schedule,
an unavailable schedule, or an ambiguous period can leave a pause in place
until reviewed. Simulated pauses are cleared on takeover.

Simulated exclusions are checked on startup, approximately once a minute, and when
a schedule turns on. A verified schedule-on event may resolve an ambiguous
clock-change period; otherwise it requires review. An altered or unavailable
schedule or a time-zone change also keeps the exclusion for review. Changes
made and reversed between checks cannot be detected. These checks do not control
equipment.

The preview tracks user-originated AC state changes and boost timer transitions
while the integration is loaded. An observed or confidently reconstructed
boost end during a simulated pause can produce a proposed turn-off action.
Ambiguous missed transitions are flagged for review instead. A later manual
device report clears an older pending boost-end proposal. Existing multisplit
mode-helper states are recorded, but helperless modes are not retained across
previews. User changes while the integration is unloaded cannot be detected;
physical changes and commands without a user-attributed state event can also be
missed. The original automations still control the equipment.

### YAD embedding

Add a `card` widget to a YAD page and allocate the desired grid area. For
example, using the column counts and row spans appropriate for your YAD setup:

```yaml
type: card
col_span: 4
row_span: 4
card:
  type: custom:climate-control-center
```

YAD's widget grid and menu use some screen space. The card scrolls if its
assigned area is too small; increase the widget's spans for a near-full-screen
layout. YAD's display-only mode must be off to use the controls.

## What works in this prototype

- The Home page shows a climate snapshot, including the average of available
  configured area temperatures, equipment activity and shortcuts to each area.
  Unknown equipment activity is counted separately rather than assumed idle.
  House flows animate for reported active equipment (unless reduced motion is
  enabled); idle or unknown flows are grey. An active flow is grey if there are
  no paired area temperature and target readings. Radiator and AC colours use
  the respective paired averages; the boiler uses the radiator averages. Active
  radiator and AC flows show how many units report the heating action; an AC
  flow can be active for cooling or another action even when none are heating.
- View each configured area, its reported temperature, radiator and AC state.
  Areas are defined by the card's `rooms` configuration; they are not yet
  synchronized with Home Assistant's area registry. Home-page tiles use the
  picture of the Home Assistant area with the same name, ignoring case. If the
  names differ or are ambiguous, set `area_id` on that room in `rooms`. Areas
  without pictures retain their plain background. Media-source images are
  resolved through Home Assistant and may require media permissions.
- See a 12-hour temperature and equipment-activity history for the selected room,
  alongside the next 12 hours of its applicable shared schedule windows. These
  windows do not predict whether a device will run: occupancy, boosts, overrides,
  window protection and automation logic also affect operation. Recent Comfort
  shades the recorded area-temperature range and labels its 12-hour low and
  high. Dotted guides show current available target helpers and are not a
  record of past target settings.
- Adjust existing target helpers, and start/cancel their existing boost timers.
  Boost duration comes from the Home Assistant timer's configured default.
- Inspect connected entities through Home Assistant's more-info dialog.
- View both schedules in the weekly outlook. A dashed line marks the current
  time across the week in Home Assistant's time zone and updates automatically.
  Reading schedules uses Home Assistant's
  `schedule.get_schedule` action; the user needs permission to call it.
  Edit either helper if it was created in the Home Assistant UI and the user
  has permission to edit helpers. YAML-defined schedules must be edited in
  YAML. Use 24-hour times; `24:00` denotes the end of a day. Changes are saved
  only when **Save changes** is selected. A schedule changed elsewhere since
  loading must be reloaded.
- View the last 12 hours of Recorder history for all configured rooms and the
  boiler. Room charts show recorded room temperatures and target helpers;
  radiator activity strips use the configured running-state sensor where present,
  otherwise the climate entity's reported `hvac_action`. AC and boiler strips
  use their climate entities' `hvac_action`. This is not energy consumption or
  a measure of efficiency. Recorder must retain the relevant entities and
  attributes; missing or unavailable data is not inferred. Charts
  interpolate between recorded temperature readings, retain gaps when readings
  are unavailable, and show clock times in Home Assistant's configured time
  zone. Target temperatures remain step-shaped. Line colour uses the target
  for whichever device's recorded HVAC mode is not off; when both are on it
  uses the higher target. An enabled device still counts when its HVAC action
  is idle. Both recorded targets are drawn when present.
  Pale means at least 3° away, deep means at target, and grey means comparison
  data is unavailable or neither device is on; values between are interpolated.
  Missing mode or required target history is not inferred. The colour reflects
  absolute distance, not whether the area is too hot or too cold.
- Schedule and history views load automatically and refresh every five minutes.
  Failed requests are shown in the card, with refresh controls available.

Room temperatures use the external sensor where one is configured, otherwise
the radiator's `current_temperature` attribute. Missing or unavailable
entities are shown as such.

## Important limitations

- The default configuration and mock preview include the original room names
  and entity IDs. Review these before making the repository public.
- The controller and live schedule pauses are experimental. The preview does
  not execute its proposed actions, and observed transitions can be incomplete,
  especially while the integration is unloaded. The integration never changes
  the original automations.
- The current AC automation can treat user-initiated changes to an AC climate
  entity as a manual override. Adjusting its target **helper** here avoids
  directly changing the AC entity; the automation remains authoritative.
- The schedule editor replaces the whole stored schedule after checking for
  intervening changes. It preserves block data. As with other clients, changes
  made in the brief interval between that check and save could still race.
- This prototype has not been tested against a live Home Assistant instance or
  on a physical touchscreen. A mock browser preview was checked at 1920×1080
  and 1080×1920. Back up your configuration and test before use.

## Future HACS listing

Before submitting for default HACS inclusion, make the repository public, add
an appropriate open-source license, run the HACS validation action successfully,
publish a GitHub release, and add an image to this README. Complete and validate
the equipment-management integration and automation migration before describing
those features as supported. A custom integration has separate HACS packaging
and validation requirements from this dashboard card.

## Local checks

```powershell
node --test '.\test\climate-control-center.test.cjs'
node --check '.\climate-control-center.js'
python -m unittest discover -s test -p 'test_climate_*.py'
```

The storage tests require the matching Home Assistant Core dependencies.
