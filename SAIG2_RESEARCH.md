# SAIG2 research notes and backlog

These findings come from a single By-alarm Plus SAIG2 installation. They
describe observed gateway behavior, which may vary by firmware and setup.
Keep raw diagnostics, installation details and event histories out of Git.

## Per-zone armed state

- Discovery reports SFE_State_Armed on SS_Zone as "True" or "False".
  Full and partial arming tests confirmed changes via push and polling.
  Match updates by idsf and field, independently of discovery order.
- The existing zone opening sensor exposes this flag as `inserita`.
  Missing or invalid discovery data means unknown. Keep the physical
  open/closed state, exclusion, tamper, masking and alarm memory separate.
- Area membership alone cannot identify the currently armed subset.
  An armed flag does not establish whether tamper monitoring is active.
- The observed zone metadata did not reliably distinguish motion detectors
  from door or window contacts. Home Assistant's "Show as" setting lets
  users select the appropriate binary sensor class.

## Exit timing

The panel can report an armed mode and per-zone armed flags before the
exit delay ends. Push notifications reported both transitions of
SFE_State_ExitTimeBuzzer. Polling confirmed the active and inactive states.
The sampled data did not include a numeric remaining time.

For a future countdown, treat the duration as installation-specific and
label any local estimate clearly. The panel can end the delay early.
Follow the panel's exit phase even when the estimate disagrees. Clear
estimates on disarm or session loss. If the start was missed, display
the phase without inventing a remaining time. Keep polling unchanged.

## Exclusions and command permissions

Push and polling both reported SFE_State_Excluded. Temporary exclusions
cleared on disarm in the observed cycles. Confirm other exclusion types
before assuming this behavior applies universally.

Treat zone exclusion, forced arming and immediate activation as separate
features. Discovery of SFE_Cmd_Inclusion alone does not establish write
permission. The mapping between View options and the protocol flags
remains unverified. Never silently retry a rejected command.

## Battery and fault reporting

The SFE_State_DeviceBatteryLevel value on SS_SaiPlant_MobileCommunicator
matched the percentage displayed by Vimar. The diagnostic sensor uses
the existing full status poll. Accept integer percentages from 0 to 100,
preserve zero and report missing or invalid values as unknown. Push
delivery for this field remains unverified.

Keep communicator readings, panel battery faults and the aggregate
SomeDeviceBatteryLow indication distinct. A general fault indication
does not identify a specific device or provide a battery percentage.

## Alarm memory

The observed SAIG2 discovery advertised `SFE_Cmd_MemResetAll` on
`SS_SaiPlant_All_Saig2`. Its scope, payload and required permissions are
unconfirmed. Keep the dialog read-only until these are verified.

The downloaded `data.alarm_memory` summary separates current area and
zone memory from areas listing a previous alarm. Compare fresh snapshots
before and after a normal reset in VIEW. No names, identifiers or raw
command values are included. An empty `reset_all_descriptors` list means
that discovery did not advertise the command in the global block.
Missing flags give no information about authorization.

## Follow-up work

- Validate early exit termination and the Home Assistant arming display
  before adding an optional countdown.
- Verify device-specific fault reporting on additional hardware.
- Consider deduplicated notifications and recovery handling in Home
  Assistant automations, keeping installation-specific rules local.
