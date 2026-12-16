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

## M6 - Exclusions and command permissions

Push and polling both reported SFE_State_Excluded. Temporary exclusions
cleared on disarm in the observed cycles. Confirm other exclusion types
before assuming this behavior applies universally.

Treat zone exclusion, forced arming and immediate activation as separate
features. Discovery of SFE_Cmd_Inclusion alone does not establish write
permission. The mapping between View options and the protocol flags
remains unverified. Never silently retry a rejected command.

Check whether each zone's `SFE_Cmd_Inclusion` descriptor exposes the
`enable` flag observed in M5. This is still unverified. For read-only
diagnostics, count descriptors by flag state (absent, unrecognized,
false, true) without exporting zone names, identifiers or raw values.

Compare fresh snapshots for the same zone and operating state with
only the **Exclude zones** permission changed. Separately check whether
the flag varies with zone state while permissions stay fixed. Keep
`SFE_State_Excluded` separate from command availability. Until scope and
semantics are verified, keep exclusions read-only. A future control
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

## M5 — Alarm memory

A successful VIEW doaction used the global plant target and a string
containing a serialized array of one integer matching SFE_State_AreaId.
The gateway returned error 0. HA now uses the discovered logical ID and
checks it again before sending. The owner confirmed a successful reset from HA on a
single-area installation. Multi-area scope remains unverified.
No original frames or credentials are stored here.

The observed SAIG2 discovery advertised `SFE_Cmd_MemResetAll` on
`SS_SaiPlant_All_Saig2`. Its discovery value was empty before and after
a manual reset. The earlier diagnostics omitted `enable`. Neither the
empty value nor the absence of a reported flag establishes the request
payload, affected areas or authorization.

The first HA request with an empty string returned error 11
(`IP_CONNECTOR_ERR_ELEMENT_VALUE`). The subsequent diagnostics still
showed area and zone memory, with `enable` true in four full reads.
The second experiment used the string `"True"`. The next snapshot still
showed memory, but it did not record the request or its response.

The third experiment uses `"Execute"` on the same global target.
SystemFunction 1.9.1 specifies this value for the distinct scene command
`SFE_Cmd_AreaAlarmMemoryReset_ActiveScene`. Its use for MemResetAll is
unverified. Working SAIG2 Insert requests target an area using `idsf`;
their value contains mode and options, with no embedded area ID.
No fallback write is sent.

The test reported after the Execute change again showed error 11 in the
dialog. The diagnostics from that build did not identify the attempted
value. The global discovery value is unrelated to the outgoing value.
New diagnostics include the last request variant and transport outcome
since integration setup. An acknowledgement does not prove memory cleared.
The count of areas reporting a numeric AreaId does not establish that
MemResetAll accepts an area identifier.

The fourth experiment sends the string `"MemResetAll"` once on confirmation,
following the command suffix convention of older SAIG commands. The SAIG2
format remains unverified. Discovery alone never triggers a reset.

Export diagnostics after the attempt and before reloading. Compare
`data.alarm_memory.last_reset_request` with `command_metadata` and the
current memory counts. Metadata summarizes up to eight distinct shapes
per command for MemResetAll, MuteAll, Insert and Inclusion. Only known
protocol literals are retained. Other fields are counted by type.
Missing tokens do not rule out other accepted values.

The fourth hardware test confirmed the outgoing variant `MemResetAll`
and gateway rejection with error 11. Memory remained present. All four
command descriptors exposed only a boolean `enable` and a string `value`
besides `sfetype`, with no additional fields or enumeration. This describes
discovery only. A string could also contain serialized JSON, as Insert does.
The presence of a logical AreaId does not distinguish these formats.

The SystemFunction 1.9.1 changelog (entry 1.4.9) mentions an `enable`
tag for this command. Earlier diagnostics checked only `enabled` among
these two spellings. Check `enable_present` alongside `flags.enable` to
distinguish a missing field from an unrecognized value.

Two successful reads showed `enable_present: true` in both cases.
Before enabling **System recovery**, `flags.enable` was false with alarm
memory present. After enabling it, the flag was true and the memory was
clear. Both variables changed, so the comparison cannot isolate the
effect of the permission.

With **System recovery** enabled, a follow-up session recorded three
full reads without memory and one with memory. All four reported
`enable: true`, with no reconnects. With memory present, the earlier
read without the permission reported false. This supports a link to
the permission on the tested installation. No reset from HA has been
verified.

By-alarm Plus Manager manual (English, p. 35) associates **System recovery**
with clearing alarm memories. In VIEW, a profile with this permission
succeeded and one without it failed. Other permissions also differed.
The test does not establish that this permission alone is sufficient.

After a manual reset in VIEW, the area memory, zone memory and last alarm
counts all returned to zero. Push counters increased for AreaStatus,
AlarmInfo and ZoneAlarm without another Insert event. These counters do
not reveal the order of delivery or the command sent by VIEW.

The downloaded `data.alarm_memory` summary separates current area and
zone memory from areas listing a previous alarm. Compare fresh snapshots
before and after a normal reset in VIEW. No names, identifiers or raw
command values are included. An empty `reset_all_descriptors` list means
that discovery did not advertise the command in the global block.
Missing flags give no information about authorization.

For comparison within one session, `data.alarm_memory.reset_enable_samples`
counts successful full reads by memory state and observed `enable` value.
Reads merged with concurrent push updates are skipped. Missing or ambiguous
descriptors and unrecognized flags count as `unknown`. Compare
`memory_present` and `no_memory_reported` with unchanged permissions.
Reconnecting or reloading starts a new sample set. A positive flag alone
does not validate the reset request or establish its scope.

### Reset request verification

SystemFunction 1.9.1 mentions MemResetAll only in the changelog.
AreaAlarmMemoryReset_ActiveScene belongs to a scene activator and cannot
establish the request format for the plant command.

Verify the target, value encoding, required parameters, affected areas and
treatment of tamper memories using a documented example or a sanitized
successful request. Keep credentials, identifiers and raw traces private.

An accepted request alone cannot confirm a reset. Compare a fresh full
read with the pre-command areas and zones. Missing targets or missing
state fields leave the outcome unknown. Check AreaStatus and AlarmInfo
independently. ZoneAlarm describes the last alarm. Avoid automatic retries
after a timeout because another alarm could have occurred in the meantime.

## M7 - Event log discovery

The same manual describes **View entire log** for keypad access. Whether
the gateway provides historical events to an authorized client remains
unknown. Check for a documented read interface before changing permissions.
Keep live status, alarm memory and historical events separate. Do not infer
who changed the alarm state from timing alone.

## Follow-up work

- Validate early exit termination and the Home Assistant arming display
  before adding an optional countdown.
- Verify device-specific fault reporting on additional hardware.
- Consider deduplicated notifications and recovery handling in Home
  Assistant automations, keeping installation-specific rules local.
