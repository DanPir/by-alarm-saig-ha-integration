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

The optional countdown in #9 uses a configured duration. Closing a door
configured to terminate the exit delay ended the countdown early when
the panel reported the transition over live push. The panel remains the
source of truth even if the local estimate reaches zero first.

## Immediate activation (2026-12-16)

VIEW captures confirmed that `special` tracks Immediate activation for
`Tot` and `ParA`. The user confirmed that full arming from Home Assistant
skipped the configured 120-second exit delay. Live push confirmed four
state changes with no exit buzzer events. Partial A normally has no exit
delay on this installation. ParB, ParC and ParD have only offline coverage.

Immediate activation requires `specialAllowed` for each mode. It never
sets `forced`. Only a separate, confirmed exclusion request can enable
`inhibitZones`. The VIEW tests below used Immediate activation off.

## M6 - Exclusions and command permissions

Draft [#13](https://github.com/DanPir/by-alarm-saig-ha-integration/pull/13)
builds on #12. At `dfdbe0a`, the compact card and extended dialog both
use learned partial membership for confirmation. A missing profile keeps
all open candidates. A known profile can legitimately match none.
Only a complete armed snapshot without exclusions updates membership.

Two error 23 cases were observed. One opening arrived after the rejection.
In another attempt, two zones were open before dispatch and only one
belonged to the partial. The compact card now intercepts selection before
native dispatch and can request a new decision after late activity.
No rejection triggers automatic rearming.

Push and polling both reported SFE_State_Excluded. Temporary exclusions
cleared on disarm in the observed cycles. Confirm other exclusion types
before assuming this behavior applies universally.

Treat zone exclusion, forced arming and immediate activation as separate
features. Discovery of SFE_Cmd_Inclusion alone does not establish write
permission. Never silently retry a rejected command.

In the PAR A test with one monitored contact open, VIEW for Android
advertised `inhibitZonesAllowed` for the personal account. After confirmation,
VIEW sent one insertion request with `inhibitZones` true and both `forced`
and `special` false. The panel accepted it and reported the contact excluded.
Ten zones armed instead of the usual eleven. Disarming cleared the exclusion.
The capture ended before the contact reported closed.

With only an active PIR outside PAR A, VIEW sent the same flags and the
panel explicitly excluded that PIR. The same eleven zones armed as in
the clean PAR A baseline. The PIR returned to idle but remained excluded
until disarm. The final snapshot of observed states had no open, excluded
or armed zones. In repeated HA tests, PAR A armed with that PIR active
without requesting an exclusion. This finding is specific to this setup.

The request contained no list of zones and no separate inclusion command.
The list displayed before confirmation cannot guarantee which zones the
panel will exclude if conditions change. After enabling **Exclude zones** on the HA user and reloading,
`inhibitZonesAllowed` changed from false to true for Tot and ParA.
`forcedAllowed` stayed true and all 19 inclusion descriptors remained enabled. Do not substitute one permission for the other. The meaning of
`forced` and the separate manual inclusion command remain unverified.

The read-only `arming_options` diagnostic reports the three advertised
flags per known mode in `area_modes`. A null flag is missing or unknown.
`zone_inclusion_enable` counts zones by `SFE_Cmd_Inclusion` status.
`no_command` means no descriptor, `absent` means no `enable` field,
and `unrecognized` includes duplicate descriptors. The remaining counts
are explicit true and false values. No names or IDs are included.
Start with a successful refresh while disarmed and permissions unchanged.

Compare fresh snapshots for the same zone and operating state with
only the **Exclude zones** permission changed. Separately check whether
the flag varies with zone state while permissions stay fixed. Keep
`SFE_State_Excluded` separate from command availability. Keep individual zone commands read-only until their scope and
semantics are verified. A future control
should require an explicit true flag for the selected zone and user
confirmation. Verify the resulting state through push or polling.

## Battery and fault reporting

The SFE_State_DeviceBatteryLevel value on SS_SaiPlant_MobileCommunicator
matched the percentage displayed by Vimar. The diagnostic sensor uses
the existing full status poll. Accept integer percentages from 0 to 100,
preserve zero and report missing or invalid values as unknown. Push
delivery for this field remains unverified.

Keep communicator readings, panel battery faults and the aggregate
SomeDeviceBatteryLow indication distinct. A general fault indication
does not identify a specific device or provide a battery percentage.

## M5 - Alarm memory

Verified on a single-area SAIG2 installation with VIEW and Home Assistant.
Discovery advertises `SFE_Cmd_MemResetAll` on `SS_SaiPlant_All_Saig2`.
The target is the plant function ID. The value is a JSON string containing
an array of one integer from `SFE_State_AreaId`. Never derive it from the
area function ID or a zone number. Multi-area scope remains unverified.

The observed `enable` flag followed the System recovery permission and
remained true after clearing memory. HA checks the flag and refreshes the
target before sending one request. Acknowledgement alone does not confirm
success. In the hardware test, area and zone memory and the last alarm list
all cleared. Live updates can arrive in any order. ZoneAlarm alone is
historical and does not indicate current memory.

Diagnostics expose aggregate counts, command enablement and the last
request outcome. Raw frames, credentials and identifiers stay private.

## M7 - Event log discovery

The same manual describes **View entire log** for keypad access. Whether
the gateway provides historical events to an authorized client remains
unknown. Check for a documented read interface before changing permissions.
Keep live status, alarm memory and historical events separate. Do not infer
who changed the alarm state from timing alone.

## Follow-up work

- Keep #13 in draft during daily testing. Check mode icons, profile
  persistence across reloads, live changes during confirmation and actual
  exclusions reported by the panel before and after disarm.
- Verify device-specific fault reporting on additional hardware.
- Consider deduplicated notifications and recovery handling in Home
  Assistant automations, keeping installation-specific rules local.
