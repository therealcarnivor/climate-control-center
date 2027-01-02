# Climate Control Center

Climate Control Center is a Home Assistant dashboard and companion integration
for coordinating radiators, air-conditioning units, and an optional boiler. Its
goal is to give one card a common view of schedules, temperatures, occupancy,
boosts, equipment status, safety controls, and manual overrides.

The project separates **simulation** from **live control**:

- Setup and preview work without changing devices or editing existing
  automations.
- Preview plans actions from the currently configured entities and reports
  captured inputs, warnings, schedule outlook, and action history.
- Live control is opt-in and administrator-controlled. Taking control requires
  an explicit review and only the competing automations you confirm are
  disabled.
- Stopping control waits for in-flight actions and restores the confirmed
  automations to their recorded previous states where possible.

## What it achieves

Climate Control Center reduces independent automations into one coordinated
controller. It applies shared occupancy and schedule rules, prevents conflicting
multisplit modes, stops equipment for open windows, tracks manual changes, and
preserves a reviewable handover between existing automations and live control.

The card is also the control surface: users can view room and equipment status,
adjust target helpers, start boosts, inspect schedules and history, and change
AC settings where permissions allow. The integration supplies preview and live
execution, while existing Home Assistant helpers and services remain the source
of truth.

## Features

- **Home and area views:** View temperature averages, equipment activity, area
  shortcuts, and configured radiator/AC status. Tile colours and LEDs summarize
  activity and control state, including manual modes, boosts, and schedule pauses.
  The house scene follows Home Assistant's time zone from dawn through night and
  reflects conditions from the configured weather fallback entity. AC
  preheating and defrosting are displayed as heating activity.
- **Area cards:** Open a room to see temperature, radiator and AC state, targets,
  boosts, and entity more-info views. Area pictures come from matching
  Home Assistant areas or an optional `area_id`.
- **Room timeline:** Review 12 hours of temperature and equipment activity
  alongside 12 hours of schedule windows. The timeline shows recorded
  information and comfort range; it does not predict whether equipment will run.
- **Targets and boosts:** Adjust configured target helpers and start or cancel
  existing boost timers using each timer's configured default duration.
- **Schedules:** View both schedules in weekly and 12-hour layouts, and edit
  UI-created schedules with permission. Weekly days are separated and Agile
  fallback periods are labelled **Non Agile**. YAML schedules must be edited in
  YAML.
- **Octopus Agile mode:** Optionally run AC from a schedule generated from
  Agile electricity rates, a price cap, and must-have / must-not-have times.
  Compare the generated schedule with the normal AC schedule before enabling
  it. See [Agile tab](#agile-tab-octopus-agile-mode).
- **Review alerts:** Find outstanding outside commands from the dashboard
  header and optionally receive Home Assistant mobile notifications.
- **Recorder history:** Review 12 hours of room temperatures, target helpers,
  radiator/AC/boiler activity, and comfort comparison. Missing Recorder data is
  shown rather than inferred.
- **Automatic refresh:** Schedule and history views refresh every five minutes;
  failures are shown with refresh controls.

The following previews use sample data:

| Home | Areas |
|---|---|
| ![Home tab showing a climate overview](docs/images/tab-home.png) | ![Areas tab showing room controls](docs/images/tab-areas.png) |
| **Schedules** | **History** |
| ![Schedules tab showing weekly heating and AC windows](docs/images/tab-schedules.png) | ![History tab showing a room temperature chart](docs/images/tab-history.png) |

## Detailed dashboard features

- **Radiators and AC:** Independent room control with shared schedules,
  occupancy rules, target helpers, boosts, window protection, and action
  history.
- **Multisplit coordination:** Assign indoor AC units to an outdoor system,
  maintain one heat/cool mode per system, and hold conflicts for review.
- **Optional boiler demand:** Derive boiler operation from radiator demand,
  when possible, rather than relying on a single disconnected automation.
- **Safety and exclusions:** Away shutdown, open-window shutdown, unavailable
  equipment handling, schedule exclusions, and paused-device rules.
- **Manual change protection:** Detect relevant outside service calls and
  target-helper changes, record them, and hold affected equipment until the
  reported state is confirmed or reviewed.
- **Controlled handover:** Record handover state, disable only confirmed
  competing automations, stop live control safely, and restore the previous
  automation states on rollback.
- **Startup and reload recovery:** Check saved configuration and active
  handovers after restart or reload, with manual review when recovery is
  uncertain or interrupted. Review and release an individual interrupted
  radiator recovery without stopping active control.
- **AC settings:** Apply supported fan, swing, and horizontal-swing choices
  automatically when an AC starts, and ingest explicitly targeted outside
  setting changes.
- **Dashboard views:** Home and area views, room and equipment status,
  temperature/activity charts, schedule outlook and editing, Recorder history,
  and 12-hour room timelines.
- **Action history:** Persist recent controller decisions, observations,
  live attempts, simulated proposals, and outside-command reviews.
- **Permission-aware controls:** Use protected integration commands when
  available and fall back to standard Home Assistant services.

## Current status and safety

The implementation is beyond an initial mock-up, but not every control and
recovery path has completed broad live-equipment validation. Simulation and
preview are available for reviewing behavior before handover. Back up your
configuration, keep existing automations enabled during simulation, and monitor
the equipment closely after enabling live control.

Existing automation definitions are not rewritten. Once the integration setup is
saved, it drives both the dashboard configuration and the controller; before
setup is saved, the card may fall back to its Lovelace configuration and
defaults.

## Install

This public repository is not yet available in the HACS default store. To
install it manually, copy
`custom_components/climate_control_center` into
`/config/custom_components/climate_control_center` on Home Assistant and
restart. Then go to **Settings → Devices & services → Add integration** and add
**Climate Control Center**.

The integration serves and registers the bundled dashboard card automatically;
you do not need to copy a JavaScript file or add a dashboard resource. Add the
card to a dashboard:

   ```yaml
   type: custom:climate-control-center
   ```

The default entity IDs are taken from the supplied automation files. Before
integration setup is saved, override top-level IDs or the complete `rooms` list
in the card configuration if needed. Saving integration setup replaces those
dashboard entity settings. Other open card instances refresh within five minutes;
only entities the current user can read are returned.


## Creating helpers

You do not need existing climate automations or a dashboard to configure the
controller. It uses existing Home Assistant entities and does **not** create
helpers for you. Create only the helpers needed for your equipment in
**Settings → Devices & services → Helpers → Create helper**. The names and
entity IDs below are examples; choose your own.

1. **Occupancy — Toggle** ([Home Assistant guide](https://www.home-assistant.io/integrations/input_boolean/)).
   Create one toggle, for example `input_boolean.home_occupied`. Set it **on**
   when someone is home and **off** when everyone is away. This toggle does not
   detect presence by itself: change it manually, or connect it to your own
   presence automation. After it stays off for five minutes, the controller
   requests all configured equipment off; an on state resumes normal rules.
   For example, if `group.people_all` and `group.people_guests` track your
   household and guests, an automation can keep the helper in sync and update
   it again when Home Assistant starts:

   ```yaml
   alias: Home - People Home Mode (Helper)
   description: ""
   mode: single
   triggers:
     - entity_id: group.people_all
       trigger: state
     - entity_id: group.people_guests
       trigger: state
     - event: start
       trigger: homeassistant
   conditions: []
   actions:
     - choose:
         - conditions:
             - condition: or
               conditions:
                 - condition: state
                   entity_id: group.people_all
                   state: home
                 - condition: state
                   entity_id: group.people_guests
                   state: home
           sequence:
             - target:
                 entity_id: input_boolean.occupancy
               action: input_boolean.turn_on
       default:
         - target:
             entity_id: input_boolean.occupancy
           action: input_boolean.turn_off
   ```

   Replace the group and helper entity IDs with yours. You can instead use
   another presence source or control the toggle manually; this automation is
   an example, not a requirement.

2. **Schedules — Schedule** ([guide](https://www.home-assistant.io/integrations/schedule/)).
   Create a weekly heating schedule if using radiators and an AC schedule if
   using AC. Add the desired active time blocks. A schedule is on inside its
   blocks and off outside them; occupancy, boosts, pauses and safety rules also
   affect operation. UI-created schedules can be edited in the card.
3. **Targets — Number** ([guide](https://www.home-assistant.io/integrations/input_number/)).
   Create a separate number helper for each radiator target and each AC target,
   for example `input_number.living_room_heat_target`. Set its minimum, maximum
   and step to values supported by the corresponding device, then set the
   desired target value after creating it. Existing compatible `number` entities
   may also be selected. The controller's temperature thresholds assume **Celsius**; verify
   all temperature sources and targets use °C before enabling control.
4. **AC system modes — Dropdown** ([guide](https://www.home-assistant.io/integrations/input_select/)).
   For each outdoor AC system, create a dropdown with the exact lowercase
   options `idle`, `heat` and `cool`, and set it to `idle` initially. Select it
   as the system's mode helper and assign each indoor AC unit to that system.
   Radiator-only installations do not need these helpers.
5. **Optional boosts — Timer** ([guide](https://www.home-assistant.io/integrations/timer/)).
   Create a timer for each radiator or AC boost you want, and choose a nonzero
   default duration. The card starts the timer using that duration. Restoring
   timers after restart is a Home Assistant timer setting; expiry while Home
   Assistant is offline may require review.

Climate devices, temperature sensors, window sensors and radiator running-state
sensors come from their respective Home Assistant integrations; the control
center does not create them. A room temperature sensor and an outdoor
temperature sensor or weather entity are needed for active AC control.
An optional AC manual-override toggle can also be created as a **Toggle** helper.

In the card, open **Setup** and select these entities on **Shared**, **Multisplits**
and **Areas**, then save. **Copy dashboard setup** is optional: it copies the
card's current entities, not automations. The current card defaults contain the
original installation's entity IDs, so on a new installation configure your own
entities rather than copying the defaults. See the requirements below, then run
a preview before enabling control.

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
The selected area's details are grouped into **General Area details**, **Radiator**
and **AC**. Room temperature and window sensors are shared area settings.
On the Areas tab, both equipment cards show the shared window as **Open** or
**Closed**; unknown or unavailable readings remain explicit.

The AC section also offers optional **Fan mode**, **Swing mode** and
**Horizontal swing mode** settings. Available choices are collected automatically
from the selected unit's Home Assistant attributes (`fan_modes`, `swing_modes`
and `swing_horizontal_modes`); no action data needs to be entered. Leave a setting
unchanged to let the device or another automation manage it until an outside
setting is saved. Missing options are shown explicitly rather than guessed.

Saved choices are applied only when the controller starts the AC from **off**,
before its heat/cool command. They are not reapplied during normal running or
heat/cool changes. An unsupported saved choice is reported in preview and prevents
that unit from starting until corrected. Outside calls to `climate.set_fan_mode`,
`climate.set_swing_mode` and `climate.set_swing_horizontal_mode` do not pause control.
While control is active, an explicitly targeted outside call updates the matching
setup dropdown, even if a value was already selected. The new choice is saved and
applied at the next AC start, including after stopping and re-enabling control, an
integration reload or a Home Assistant restart. Reopen setup to see changes made
while it was open; unsaved edits may need to be reapplied.
Controller AC commands have at least a **one-second gap per unit**, including mode,
temperature, fan and swing changes; different units can receive commands in
parallel. This pacing cannot constrain commands sent by outside automations.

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
unavailable for that reading. When an allowed radiator has been in heat mode
and reported idle for at least ten minutes, with its temperature at least 2 °C
below target, recovery briefly switches it off and rechecks the control plan
before restoring heat after three seconds.

Some radiators report a 7 °C frost-protection target when switched off. Reports
while off are not saved as the room target; an unattributed 7 °C report as the
radiator switches on is also ignored. During stuck-TRV recovery, an unattributed
target-only change to 7 °C while the radiator remains off does not interrupt
recovery. Explicit user actions, other state changes and changed control
conditions still require the usual checks.


### Agile tab (Octopus Agile mode)

Agile mode runs AC units only when electricity is cheap enough, using the rate
`event` entities from the
[Octopus Energy integration](https://github.com/BottlecapDave/HomeAssistant-OctopusEnergy).

| Field | Entity type | Notes |
|---|---|---|
| Agile AC schedule helper | `schedule` | A separate helper created in the UI. Its times are **overwritten**. |
| Current day rates | `event` | `event.octopus_energy_electricity_..._current_day_rates` |
| Next day rates | `event` | `event.octopus_energy_electricity_..._next_day_rates` |
| Maximum cost | number | Pence per kWh, including VAT. |
| Must have | weekly from/to times | AC is enabled whatever the price. |
| Must not have | weekly from/to times | Scheduled AC is disabled. Boosts and manual control still work. |

An AC schedule is also required, as the fallback. Add as many must-have and
must-not-have times as needed, each with its own days. Times are picked with
on-screen buttons, so no keyboard is needed. An end before the start runs
overnight into the next day (a Monday 21:00–06:00 time ends on Tuesday
morning), `24:00` means midnight, and the two lists cannot overlap. Agile
schedule bars show must-have times in striped green and must-not-have times in
striped red. Save the setup once, then use **Generate schedule** and
**Enable Agile schedule**. After that, changes to the maximum cost, must-have or
must-not-have times are saved and the schedule regenerated automatically,
including on equipment under active control.

To compare before enabling it, tick **Show on the Schedules tab for comparison**.
While Agile is off, the main Schedules tab then shows a greyed-out Agile row next
to the normal AC schedule. It is for display only and does not control the AC.

- AC is on when the rate is at or below the maximum, or in a must-have time,
  except during must-not-have times.
- The schedule covers today and, once published, tomorrow. It regenerates when
  the rates change and at midnight.
- Where rates are missing or invalid, or belong to a different tariff, the normal
  AC schedule applies; these periods are labelled **Non Agile**. Must-have and
  must-not-have times still apply.
- While Agile mode is on, the normal AC schedule is greyed out on the
  **Schedules** tab and cannot be edited on the card. The Agile schedule is
  read-only.
- Occupancy, window, pause, boost and override rules continue to apply.
- The controller uses exact times. The helper mirrors them for visibility, so
  it can be approximate when the clocks change.

### Setup and preview

Open **Setup** to configure entities, or use **Copy dashboard setup** to copy
the card's existing entity configuration. Copying setup does not import
automation definitions. Assign AC units to multisplit systems, save, and run a
preview.

**Enable live preview** refreshes proposed actions while setup is open and at
least every 30 seconds. Unsaved setup edits pause refreshes. The preview reports
captured inputs, warnings, schedule boundaries, and proposed equipment actions;
it does not control devices or disable automations. History is available without
live preview and can be filtered by type and outcome.

Simulation pauses and proposed actions do not operate equipment or modify
existing automations. Target, boost, and schedule controls on the card remain
live and can affect devices through Home Assistant helpers or existing
automations. Use **Clear simulations** before handover.

When occupancy remains off for five minutes, the controller requests all
configured radiators, AC units, and the boiler off. Returning home clears the
away shutdown and restores normal rules.

For radiator demand, a configured running-state sensor takes priority over
`hvac_action`. Missing or uncertain readings are warned and assumed idle for
boiler decisions.

### Enabling and stopping control

Only an administrator can use **Setup → Control**. Review the preview, identify
competing automations, and confirm the takeover list. The integration disables
only those confirmed automations, stops their running actions, verifies that
they are off, and begins control. Never run competing controllers at once.

Discovery may miss indirect, template-based, or newly added controllers. A
new installation may have no competing automation. Saved selections persist;
missing saved automations must be restored or deselected.

When an outside command is waiting for review, administrators see a **Review**
alert beside **Home** in the card header. Press it to go straight to the review
section. The alert is hidden when there is nothing to review and can take up to
30 seconds to appear.

The review shows outside commands and requested versus reported modes and
targets. Check that commands have finished, then confirm the review. For a
target that has not been confirmed, choose **Retry requested target** or
**Use reported target** and confirm the choice. Retrying sends a command;
using the reported target may update the helper. Refresh the review if values
change. Outside commands and modes must be reviewed before resolving targets;
unconfirmed targets remain held.

For an interrupted radiator recovery while control is active, open
**Setup → Control**, check the radiator and any outside commands, then choose
**Review and release radiator**. The confirmation shows a freshly fetched
reported mode and target; confirm only after checking the equipment. This
releases only that radiator's hold; control remains active and may operate it
immediately. If the state has
changed or is unavailable, refresh and review it again. A stopped handover can
use the same review after a reload; then choose **Resume after review** to
resume the handover.

To be alerted on a phone or tablet, open **Setup → Control → Notifications**,
choose a Home Assistant notification device and press **Add device**. **Remove**
takes it off the list; changes save straight away. Tick the categories to notify
for: outside-command reviews, interrupted radiator recovery, and AC unavailability.
Outside-command reviews remain enabled by default; radiator and AC notifications
must be enabled explicitly. Each selected review is alerted after it has
persisted for about a minute, and not again until it clears and recurs. After a
restart, checks wait 60 seconds while entities load; review alerts require a
second check about 30 seconds later. Interrupted recovery alerts also cover a
recorded hold awaiting review after a restart.
Configured AC units are monitored even when control is stopped. An AC
availability alert is sent once per unavailable period after more than five
minutes; `unknown` and missing entities are not treated as unavailable. This
alert does not restart or otherwise operate the AC.

Choose **Stop control and restore automations** to stop live control and restore
the confirmed pre-handover states. Stopping waits for in-flight actions.
Restoration can operate equipment, so check it and other controllers first.
Interrupted handovers or configuration changes remain in review until resolved.

Administrators can change entities while control is active. Changes apply after
in-flight actions finish, and at least one area must remain configured. Removing
a device leaves it in its current state.

An open window stops the room's radiator and AC after five minutes. A closed
window does not restart them outside schedule. Unavailable window sensors leave
equipment unchanged and raise an issue.

**Preview → Schedule pauses** pauses scheduled control for an individual device
until the next verified schedule period or manual resume. Pausing does not turn
off a device; boosts and safety rules can still act.

AC target-temperature changes do not automatically create a manual override.
Confirmed direct targets are copied to the target helper and normal scheduled
control continues. AC mode changes can establish a manual override. A timed
override can have a one-time stop time, shown in the area card. An outside
request to turn a radiator or AC off remains in effect through later schedule
periods that day and resumes at the first scheduled on transition on the
following local day.

### Home Assistant sections

In a Sections dashboard, the card fills the section width by default. Change the
section width in **Section configuration → Appearance**, and use the card's
**Layout** tab to adjust its size. Home Assistant may use a narrower layout on
smaller screens. Existing card layout settings override the default; select
**Full width card** in the card's Layout tab if it does not fill the section.
The card's entity settings remain in **Setup**.
Outside YAD, the card uses Home Assistant's active theme colors and follows its
light, dark, or automatic mode.

### YAD embedding

![Climate Control Center card embedded in a YAD dashboard](docs/images/climate-control-center-yad.png)

Add a `card` widget to a YAD page and allocate the desired grid area. For
example, using the column counts and row spans appropriate for your YAD setup:

```yaml
  type: custom:climate-control-center
```

YAD's widget grid and menu use some screen space. The card scrolls if its
assigned area is too small; increase the widget's spans for a near-full-screen
layout. YAD's display-only mode must be off to use the controls. **Setup →
Shared → YAD embedding** shows whether this card instance detects YAD's card
widget. Detection depends on YAD's widget structure and may change with future
YAD versions; it does not change control behavior.


## Important limitations

- Review the default room names and entity IDs before deploying them; replace
  them with your own configuration.
- Preview never executes proposed actions. Observed transitions may be
  incomplete while the integration is unloaded.
- Live takeover disables only confirmed competing automations. Restoration
  depends on the recorded handover state.
- The schedule editor replaces the stored schedule after a change check; a brief
  intervening change could still race with the save.
- Live testing is limited; monitor equipment closely and validate recovery
  before relying on it broadly.
- Temperature thresholds assume Celsius; Fahrenheit installations are not
  converted.

## HACS publication status

The integration is the HACS package; its dashboard card is bundled inside the
integration and registered with Home Assistant's frontend. HACS only installs
public repositories. Default-store submission also requires repository
description/topics, enabled issues, passing HACS validation and Hassfest checks,
and a published GitHub release. The default-store pull request belongs in the
HACS integration list.

## License

Climate Control Center is licensed under the [MIT License](LICENSE).

## Local checks

```powershell
node --test '.\test\climate-control-center.test.cjs'
node --check '.\custom_components\climate_control_center\frontend\climate-control-center.js'
python -m unittest discover -s test -p 'test_climate_*.py'
```

Install Home Assistant Core with `python -m pip install homeassistant` before
running the Python tests.
