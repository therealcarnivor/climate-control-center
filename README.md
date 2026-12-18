# Climate control center — prototype

This is an **incomplete first version** of a Home Assistant Lovelace card for the
three supplied automations. It does not include the companion integration or
automation changes. In particular, adding or removing a room in card
configuration changes **only the dashboard**: it does not change what the
automations control. There is deliberately no per-device schedule exclusion
switch until that behavior can be implemented in the automations.

The original automation files are unchanged. Do not rely on this prototype to
disable heating, cooling, or boiler demand.

## Install

This repository is currently private and the card is a prototype. HACS requires
a public repository; the included `hacs.json` prepares the dashboard card for
future HACS distribution but does not mean the project is ready for listing.
The eventual companion integration is not included in this repository yet.

1. Copy `climate-control-center.js` to `/config/www/climate-control-center.js`
   on Home Assistant.
2. Add `/local/climate-control-center.js` as a JavaScript module under
   **Settings → Dashboards → Resources**. Refresh the browser.
3. Add a custom card:

   ```yaml
   type: custom:climate-control-center
   ```

The default entity IDs are taken from the supplied automation files. Override
top-level IDs or the complete `rooms` list in the card configuration if needed.
Changing this list never modifies the automations.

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

- View each configured room, its reported temperature, radiator and AC state.
- Adjust existing target helpers, and start/cancel their existing boost timers.
  Boost duration comes from the Home Assistant timer's configured default.
- Inspect connected entities through Home Assistant's more-info dialog.
- Edit the two separate schedule helpers, provided they were created in the
  Home Assistant UI. The signed-in user must have permission to edit helpers.
  YAML-defined schedules must be edited in YAML. Use 24-hour times; `24:00`
  denotes the end of a day. Changes are saved only when **Save changes** is
  selected. A schedule changed elsewhere since loading must be reloaded.
- View the last 24 hours of Recorder history for a selected radiator, AC unit,
  or the boiler. This is a state timeline, not energy consumption or a measure
  of efficiency. It depends on Recorder retaining those entities and on the
  devices reporting `hvac_action`; missing data is not inferred.

Room temperatures use the external sensor where one is configured, otherwise
the radiator's `current_temperature` attribute. Missing or unavailable
entities are shown as such.

## Important limitations

- The default configuration and mock preview include the original room names
  and entity IDs. Review these before making the repository public.
- The requested companion integration, equipment management and per-device
  schedule exclusions are **not implemented**. They require a shared
  Home Assistant configuration and changes to all three automations, including
  boiler demand and AC multisplit mode decisions. Browser-local changes would
  not be sufficient.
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
```
