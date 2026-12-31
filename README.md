# Vimar By-alarm (SAIG) for Home Assistant

Custom integration to control a **Vimar By-Alarm** intrusion system (**SAIG**
model gateway) directly from Home Assistant, without needing the VIEW
app. This is not an official Vimar integration.

## Two improvements over VIEW for Android on By-alarm Plus

We observed both differences on one SAIG2 installation. Behavior may vary
with the VIEW version, panel firmware and installation settings.

- **Exit countdown.** VIEW for Android showed no countdown during the exit
  delay. The custom card shows an [estimated countdown](#estimated-exit-countdown-on-by-alarm-plus)
  based on the configured exit delay and follows the panel's actual state.
  In our tests, closing a door configured to end the exit delay armed the
  system before the configured timeout expired. With live push, the card
  stopped counting as soon as the panel reported the end of the exit phase.
  This works even with the **Immediate** switch off.
- **Warnings tailored to the selected partial.** VIEW for Android listed
  an active PIR even though PAR A did not monitor it. Once Home Assistant
  learned which zones PAR A monitors, the extended dialog skipped that
  warning. We repeatedly armed PAR A with the PIR active without requesting
  an exclusion. An open window monitored by PAR A still appears in the
  prompt. The compact card keeps all open zones visible.

**After changing the panel configuration**, arm each partial you use at
least once with no exclusions. Let any exit delay finish and wait for a
complete refresh before disarming. Check that the partial appears in
`zone_aperte_per_parziale` (an empty list is valid). Changes to membership
alone may leave the old profile in use until that partial is armed again.

## What you need before starting

To configure the integration you'll need the following data from your
system:

| Data | Where to find it |
|---|---|
| SAIG gateway IP address | Home router / VIEW app ("Connection parameters") |
| Vimar account email | Your Vimar account |
| User UID | `sub` claim of the account's JWT token (requires a one-time analysis of the app's traffic) |
| Device DUID | The identifier of the **SAIG** model gateway (a 14-character code such as `A00000000000000`) among the devices associated with your system (VIEW app -> Settings -> System Info) |
| Device password | From the View app's traffic (user account) or VIEW Pro's `associations.json` (installer account) - see below |
| PIN | The user code you use on the alarm's physical keypad |

Retrieving the `User UID` and `Device password` requires technical analysis
of the official app's traffic/storage (they're not normally visible to the
user) - see the step-by-step guide below. If you're not sure how to
proceed, check the repository issues.

### Getting the User UID

This is the `sub` claim of your Vimar account's JWT access token, issued
whenever you log into a Vimar app. Either **View Pro** (Windows) or the
**View** mobile app work for this, since both authenticate against the
same cloud account:

1. Set up a traffic-capture proxy (e.g. [mitmproxy](https://mitmproxy.org/)
   or similar) as the system/Wi-Fi proxy for the device running the app,
   with its certificate trusted so HTTPS traffic can be inspected.
2. Log into the app while capturing; find the authentication response
   containing a JWT (a long string made of three base64url segments
   separated by `.`).
3. Decode the JWT payload (e.g. at [jwt.io](https://jwt.io), or any
   offline base64url decoder if you'd rather not paste a real token into
   a website) and read the `sub` claim - that's your User UID.

### Getting the Device password (user account, no View Pro)

A plain **user** account - the common case, where you log in with the
**View** mobile app and have no View Pro access - can read the device
password straight from the app's own traffic. View Pro is not needed, and
neither is Windows. In fact, for a user account View Pro caches nothing
(`associations.json` stays empty), so this is the method that applies.

1. Capture the **View** mobile app's HTTPS traffic exactly as in "Getting
   the User UID" above (mitmproxy with its CA trusted on the phone).
2. While capturing, log in and open your alarm system in the app.
3. Read the device password from either of these in the decrypted capture:
   - the cloud association response, `GET /ngvcloud/inst/associations` on
     the Vimar cloud host: the `password` next to your SAIG gateway's DUID;
     or
   - the `attach` request the app sends to the gateway
     (`.../wssmqtt/deviceproxy`): the `password` inside `credential`,
     alongside the matching `username` and `useruid`.
4. That value is the `device_password` the integration needs. The same
   capture also yields the User UID (JWT `sub`), so one session gives you
   everything.

Analyze only your own authorized account and installation, and do not
retain or publish captures containing passwords, PINs or JWTs.

### Getting the Device password (installer account, via View Pro)

For an **installer/configurator** account, **View Pro** (Windows) saves it,
AES-encrypted, in a local `associations.json` file. (A plain user account
can't use this path - its `associations.json` is empty - use the method
above instead.)

1. Install View Pro on Windows and log in with your Vimar account; it
   downloads and locally caches the password for every device associated
   with your account.
2. Locate `associations.json` in View Pro's local app data folder (the
   exact path varies by version - search your Windows user profile for a
   file with that name after logging in).
3. Run the included decryption tool with your email and the User UID from
   the previous step:
   ```bash
   pip install cryptography
   python tools/decrypt_view_pro_password.py associations.json \
     --email your@account.com --useruid <uid-from-previous-step>
   ```
   It prints the decrypted password for every associated device (by
   DUID) - the one matching your SAIG gateway's DUID is the
   `device_password` this integration needs.

This whole process is inherently fragile: it depends on the exact local
storage format and encryption scheme View Pro happens to use today (see
`tools/decrypt_view_pro_password.py` for the full reverse-engineered
recipe), and Vimar could change it at any time without notice.

Alternative method: VIEW Pro (Windows) cloud response
Tested with VIEW Pro 1.17.2 and mitmproxy 12.3.1 on a By-alarm Plus
(SAIG2) installation. Both the User UID and the Device password were
obtained during the same authorized diagnostic session, without decrypting
associations.json or running the decryption tool above.
- The test used mitmweb's Local Applications mode, limited to
  VIEWPro.Windows10.exe, with the regular HTTP/S proxy disabled and
  the mitmproxy CA temporarily trusted by Windows.
- The account's User UID was obtained from the sub claim of its JWT
  using an offline decoder. Do not confuse it with puid in the cloud
  association data: in this installation, puid identified the project,
  and using it as the User UID caused authentication to fail.
- The cloud association response contained the device password directly,
  in the response from GET /ngvcloud/inst/associations on
  api.vimar.cloud, together with the associated DUIDs. The password matching
  the SAIG/SAIG2 gateway's DUID worked without local file decryption.
  The order of the associated devices is not significant.
TLS troubleshooting: local gateway connections may fail during HTTPS
inspection because the gateways use self-signed certificates. Cloud
requests and local gateway connections are separate. Prefer excluding
local gateway traffic from inspection or using a trusted gateway CA;
leave upstream certificate verification enabled. Disabling server
certificate verification was observed to restore connectivity during the
original test, but weakens TLS security and is not recommended.

Only perform diagnostics on your own authorized account and installation.
When finished, stop the capture, restore TLS verification and proxy
settings, remove any temporary CA trust, and verify that VIEW Pro connects
normally. Do not publish or retain captures containing JWTs, passwords or
PINs. This alternative depends on undocumented cloud behavior and may
change in future versions.

## Installation

### Via HACS

1. HACS -> Integrations -> menu (⋮) -> Custom repositories
2. Add this repository's URL, category "Integration"
3. Search for "Vimar By-alarm (SAIG)" and install
4. Restart Home Assistant

### Manual

Copy the `custom_components/byalarm_saig` folder into the
`custom_components` folder of your Home Assistant installation, then
restart.

## Configuration

Settings -> Devices & services -> Add integration -> search for
"Vimar By-alarm" and follow the wizard.

The **Account type** field selects the client profile used for the gateway
`attach`:

| Option | Sent as | Use it for |
|---|---|---|
| Automatic (default) | `instapp` / `2.2`, then `userapp` / `2.4` if the attach is rejected | Not sure, or upgrading an existing entry |
| Installer (View Pro) | `instapp` / `2.2` only | Installer/configurator accounts |
| User (View app) | `userapp` / `2.4` only | Plain user accounts (View mobile app) |

The profile is never guessed from the username (both kinds of account log in
with an email). With "Automatic", the profile that worked is saved in the
entry, so later connections go straight to it. The attach is opened on the
port the gateway returns in its `session` reply (recent firmware hands out a
dedicated port), falling back to the configured port if the reply has none.

## Features

- `alarm_control_panel` per area, with optional local WebSocket updates on compatible
  By-alarm Plus gateways and a full status poll every 30 seconds
- Commands: Disarm, Full Arm (Away), Home Arm (Home), Partial Arm (Night)
  (on By-alarm Plus: Disarm, Full Arm and permitted partials A-D)
- Extra attributes: open zones, tampered zones, bypassed zones, maintenance
  status

## Custom card

The integration automatically registers a custom Lovelace card
(`byalarm-card`) that adds tooltips and accessible labels to the native tile.
On SAIG2, the card reads the panel's `partial_mode_mapping` attribute.
For example, assigning Partial B to Night changes its tooltip to
"Night (Partial B)". The native tile controls which buttons are available
for the area. The card keeps the native SAIG2 icons.

| Disarmed | Armed Night |
| --- | --- |
| ![Compact card with Disarm selected](docs/images/card-disarmed.png) | ![Compact card with Night selected and a green shield](docs/images/card-night.png) |

To use it, manually add a card to your dashboard (card YAML mode, or "Add
card" -> search for "Vimar By-alarm Card" if it shows up in the list):

```yaml
type: custom:byalarm-card
entity: alarm_control_panel.example  # Replace with your panel's entity ID
show_zones: true
```

Optional YAML overrides such as `labels: {armed_home: "Perimeter"}`
or `icons: {armed_home: "mdi:dots-square"}` take precedence. They follow
the Home Assistant mode, so remove old overrides to use automatic labels.
Original SAIG panels keep their existing labels and Home icon.
If any zone is open or tampered, all arm buttons (except
Disarm) turn to the theme's warning color and their tooltip gets the list
of affected zones appended — buttons are never disabled, since the
protocol doesn't expose which arm mode(s) a given zone would actually
block.

On a disarmed SAIG2 panel, **Immediate activation** appears in the card and
extended dialog when the gateway permits it for Total or any partial mode. Turn it
on, then select an eligible mode to arm immediately. Each control resets
after one attempt, including a rejected request. Standard HA actions remain
unchanged. The separate `byalarm_saig.arm_immediate` action takes a panel
target and `mode` (`Tot`, `ParA`, `ParB`, `ParC` or `ParD`). It never requests forced arming or zone
inhibition. Each partial follows its configured HA mode label.

With the extended dialog enabled on SAIG2, the compact card shows non-empty counts on the right for alarm
or memory zones (red), open zones (blue) and excluded zones (purple).
Hover over a badge to see the zone names. An area alarm or memory
without a zone count shows `!`. The optional
exit countdown always comes last. Set `show_zones: false` to hide the
zone badges and button warnings while keeping the countdown.

![Disarmed By-alarm card with one zone in alarm memory (red) and two open zones (blue)](docs/images/card-badges.png)

## Optional: bridging to Alarmo

If you use [Alarmo](https://github.com/nielsfaber/alarmo) (a popular
HACS alarm panel integration, e.g. for its multi-user codes or its own
automation/notification system), you can mirror this integration's real
alarm state onto an Alarmo panel with two small automations, keeping the
Vimar entity as the single source of truth: Alarmo becomes a live copy
you interact with, but every command still goes through this integration
to the real gateway. Replace the entity IDs with your own.

```yaml
# Vimar -> Alarmo: mirror the real state, no delay/sensor checks (it's
# just a reflection of a panel that's already armed/disarmed for real).
- alias: "Vimar By-Alarm -> Alarmo (sync state)"
  trigger:
    - platform: state
      entity_id: alarm_control_panel.vimar_by_alarm
      to: ["disarmed", "armed_away", "armed_home", "armed_night"]
  condition:
    - condition: template
      value_template: "{{ states('alarm_control_panel.alarmo') != trigger.to_state.state }}"
  action:
    - choose:
        - conditions: "{{ trigger.to_state.state == 'disarmed' }}"
          sequence:
            - action: alarmo.disarm
              target: { entity_id: alarm_control_panel.alarmo }
        - conditions: "{{ trigger.to_state.state == 'armed_away' }}"
          sequence:
            - action: alarmo.arm
              target: { entity_id: alarm_control_panel.alarmo }
              data: { mode: away, skip_delay: true, force: true }
        - conditions: "{{ trigger.to_state.state == 'armed_home' }}"
          sequence:
            - action: alarmo.arm
              target: { entity_id: alarm_control_panel.alarmo }
              data: { mode: home, skip_delay: true, force: true }
        - conditions: "{{ trigger.to_state.state == 'armed_night' }}"
          sequence:
            - action: alarmo.arm
              target: { entity_id: alarm_control_panel.alarmo }
              data: { mode: night, skip_delay: true, force: true }

# Alarmo -> Vimar: forward whatever Alarmo was told (e.g. from its own
# card or a user code) to the real gateway.
- alias: "Alarmo -> Vimar By-Alarm (forward command)"
  trigger:
    - platform: state
      entity_id: alarm_control_panel.alarmo
      to: ["disarmed", "armed_away", "armed_home", "armed_night"]
  condition:
    - condition: template
      value_template: "{{ states('alarm_control_panel.vimar_by_alarm') != trigger.to_state.state }}"
  action:
    - choose:
        - conditions: "{{ trigger.to_state.state == 'disarmed' }}"
          sequence:
            - action: alarm_control_panel.alarm_disarm
              target: { entity_id: alarm_control_panel.vimar_by_alarm }
        - conditions: "{{ trigger.to_state.state == 'armed_away' }}"
          sequence:
            - action: alarm_control_panel.alarm_arm_away
              target: { entity_id: alarm_control_panel.vimar_by_alarm }
        - conditions: "{{ trigger.to_state.state == 'armed_home' }}"
          sequence:
            - action: alarm_control_panel.alarm_arm_home
              target: { entity_id: alarm_control_panel.vimar_by_alarm }
        - conditions: "{{ trigger.to_state.state == 'armed_night' }}"
          sequence:
            - action: alarm_control_panel.alarm_arm_night
              target: { entity_id: alarm_control_panel.vimar_by_alarm }
```

The condition on each automation ("only act if the target doesn't already
match") is what prevents a feedback loop between the two - each direction
settles after one hop instead of bouncing back and forth. Note the real
gateway round-trip (session + PIN encryption + command) can take several
seconds, longer than Alarmo's own instant state changes.

Alarmo has no direct way to *become* `triggered` from the outside (that
only happens from its own sensors), so a genuine alarm on the Vimar side
won't automatically flip Alarmo to `triggered`. If you want Vimar's real
trigger to run Alarmo-side reactions (sirens, notifications, etc.), add a
third automation that fires on `alarm_control_panel.vimar_by_alarm`
turning `triggered` and calls those same actions/scripts directly.

## Available entities

- `alarm_control_panel.*` — state and commands for the alarm area (on
  multi-area systems, one entity per area)
- `binary_sensor.*` — one pair (open/tamper) for each detected zone, plus
  7 general status sensors (alarm, memory, device tamper, maintenance)

### By-alarm Plus (03800-03802 with gateway 03812)

The By-alarm Plus gateway uses different block types (`Saig2`), detected
automatically:

- one `alarm_control_panel` per area (state and triggered alarm per area).
  While the exit time runs (`SFE_State_ExitTimeBuzzer`) the panel shows
  `arming`, and the attributes `stato_area` (`SFE_State_AreaStatus`:
  `Burglar`, `Technical`, `Memory`) and `tempo_di_uscita` expose the raw area
  status
- Disarm, Full Arm (Away) and Partials A-D per area, sent as
  `SFE_Cmd_Insert` with the JSON value used by the Vimar VIEW app
  (`{"mode":"Tot","special":false,"forced":false,"inhibitZones":false}`).
  The panel only offers the modes the gateway lists in
  `SFE_AvailableInsertMode` for the configured user code: with a code that
  has no arm/disarm rights the list is empty and the panel is read-only,
  and nothing is sent to the gateway
- per-zone open, tamper and masking sensors (masking disabled by default:
  enable it only for detectors with anti-masking)
- the existing zone opening sensor exposes the boolean attribute `inserita`
  when the gateway reports a valid `SFE_State_Armed` value. It indicates
  whether the zone is armed independently of the sensor's open/closed state.
  A missing attribute means unknown. Zones can report `true` during the
  exit delay, so use the alarm panel state to check when arming completes.
  Polling updates this attribute even when real-time updates are off.
- one diagnostic sensor per activation line (`SS_ByalarmCommand_Saig2`, on
  when the line is active), named as in the control unit and disabled by
  default: activation lines group outputs driven by keypads with
  transponder, key readers, remotes, scenarios or By-me Plus, so they are
  useful only where they are used. Single outputs (relay, OC, AUX) are not
  reported by the gateway
- a **GSM communicator battery** sensor (%) when a mobile
  communicator is detected at setup. It uses the existing 30-second poll
  and works with real-time updates turned off. Missing or invalid readings
  appear as unknown. The percentage is listed under **Sensors** on the
  panel device. Panel battery faults are reported separately.
- control unit anomaly sensors (mains, battery, GSM/PSTN, tamper, ...) and
  tamper sensors for keypads and expansions; any value other than `Idle`
  turns the sensor on, and the raw value is available as an attribute
- of the 7 general SAIG status sensors only "alarm" (computed from the
  areas) and "alarm memory" are kept. On the Plus the alarm memory is per
  zone: `SFE_State_AlarmInfo` is `Idle`, `Alarm` or `Memory`, so "alarm
  memory" is on when a zone is in `Memory` (or an area status contains
  `Memory`), and each area panel lists its zones in memory. The system
  **Alarm memory** sensor lists areas and zones reporting memory independently
  in `aree_in_memoria` and `zone_in_memoria`. The last alarm alone does not count.
  `memory_reset_all_enabled` shows the global command flag from the last full
  read (null if unknown or ambiguous). It does not confirm reset permission.
  The Plus does not report the other fields
  (maintenance, zone/device tamper, ...), so they are not created and the
  matching panel attributes are not shown

## Arming mode mapping

For **By-alarm Plus (SAIG2)**, Full Arm always maps to Away. Defaults:

| Partial | Home Assistant mode |
|---|---|
| A | Night |
| B | Home |
| C | Vacation |
| D | Custom bypass |

Use **Settings > Devices & services > Vimar By-alarm (SAIG) > Configure**
to assign a different native mode to each available partial. The form lists
partials allowed in at least one area. Assignments apply to the whole gateway.
Choosing a mode held by a hidden partial swaps the two assignments.
Each area offers only its permitted commands, even when it reports a different
active partial. Changing the mapping reloads the integration and affects
both reported states and actions. Review existing automations before switching.
Custom bypass is a Home Assistant mode here and does not request zone exclusion.

For **original SAIG** gateways, the mapping remains fixed:

| By-alarm mode | Home Assistant state |
|---|---|
| Totale | Armed Away |
| Interno | Armed Home |
| Parziale | Armed Night |

## Estimated exit countdown on By-alarm Plus

In the integration's **Configure** dialog, set **Estimated exit delay in
seconds** to the duration configured on your panel. The setting applies to
all areas. The default of **0** disables the countdown. It does not change
the panel's timing.

The custom `byalarm-card` shows an estimated time such as **≈ 1:15** during
the exit phase. Each area tracks its own start. Live updates can capture
starts from other devices. With polling alone, an arming command from Home
Assistant supplies the start time if the panel confirms the exit phase
while the command is pending. A session change or a missed start leaves
the panel state visible without an estimate.

The card uses `estimated_exit_end` (Unix seconds) and the browser clock.
It stops counting when the panel reports an early end or disarm. At zero
the estimate disappears, even if the panel still reports `arming`. Always
use the panel state to confirm arming. Instant partials show no countdown.
No extra polling or per-second Home Assistant state updates are required.

## Extended By-alarm dialog (SAIG2)

In **Configure**, enable **Use the extended By-alarm dialog, shield colors and badges**
to replace More info for that gateway. With this option off (default), the compact
card keeps its native shield colors and shows no badges. Original SAIG cards
always retain this appearance. The countdown setting remains independent. No extra integration
or dashboard YAML is required. Reload the dashboard after updating the card.

The dialog shows the estimated exit countdown when available, area-specific alarm
controls, alarm memory, open zones and excluded zones. The lists are read-only.

On SAIG2, the panel exposes active system anomalies in `anomalie_impianto`
and latched events in `anomalie_in_memoria`. These lists apply to the entire
system and are independent of area and zone memory. The extended dialog
separates them and the compact card shows a combined count with zone badges enabled.

**Reset alarm memory (SAIG2)**. A native **Reset alarm memory** button appears
under **Device → Controls** for a single visible area, even with the extended
dialog disabled. It is unavailable when there is no memory to clear or the
gateway blocks the operation. Both the native button and the dialog call
`byalarm_saig.reset_alarm_memory` without a confirmation prompt. The gateway
must report a single visible, disarmed area and enable the global command.
Only area or zone alarm memory enables reset. Active device tamper blocks it.
The dialog directs users to the keypad for stored tamper events. These can
remain visible after a successful area reset.
The request uses the logical area ID. The integration checks area and zone memory
afterwards and never retries the write. Tested on a single-area installation.
The scope on multi-area systems remains unverified.

An excluded zone may also be open. Choose **Open native panel** for the
standard Home Assistant dialog, including history and settings.

| Arming with exit countdown | Disarmed with alarm memory |
| --- | --- |
| <img src="docs/images/extended-arming.png" alt="Arming with an estimated 1 minute and 57 seconds remaining" width="360"> | <img src="docs/images/extended-alarm-memory.png" alt="Disarmed panel with a red shield and one zone listed under Alarm memory" width="360"> |

The orange ring on the left shows the estimated exit countdown. On the
right, the panel is **disarmed** and the red shield highlights a stored
alarm. The **Alarm memory** row identifies the affected zone.
Open zones appear in blue and excluded zones in purple. When both are
present, the shield is split between blue and purple. An active alarm
or stored alarm takes priority and turns the whole shield red.

When enabled, the integration also registers the module outside Lovelace.
Reload the frontend before testing a direct link to the device page.
The module handles `hass-more-info` and `show-dialog` for the standard
entity info view. Settings, history and views that bypass these events
continue to use the native panel. Frontend changes may affect interception.

## Real-time updates

Real-time updates are off by default, including after an upgrade. To opt in,
go to **Settings > Devices & services > Vimar By-alarm (SAIG) > Configure**
and select **Enable real-time updates**. The option is available on both
By-alarm Plus (SAIG2) and original SAIG gateways, even without partial modes.
Saving reloads the integration. Previously saved choices are preserved.

On **original SAIG** gateways, the integration subscribes to the arming
state of each area (`SS_Area`), the zone flags (open, tamper, mask,
excluded, timed) and the general system state (`SS_Service_Saig`: alarm,
alarm memory, tamper, maintenance). Support on the original SAIG is
**experimental**: if the gateway rejects the subscription, the integration
keeps polling every 30 seconds exactly as before. Check
`subscription.registration` and `live_push.applied` in the downloaded
diagnostics to see whether events arrive.

The integration requests only supported fields found during discovery.
These include area arming and exit time, zone activity and alarm memory,
tamper, masking and control unit faults. Delivery depends on the gateway
and firmware. If the gateway explicitly rejects the extended request, the
integration tries the basic area and zone fields once. A failed subscription
does not disable polling. Push events never trigger a full discovery.

A matching area event can confirm a command immediately. Otherwise the
existing confirmation loop requests status every two seconds for up to
ten attempts. A notification received during a full read takes precedence
for the affected fields. Unrelated fields still come from the full read.

## Connection recovery

Connection recovery applies to both original SAIG and SAIG2 gateways and
is independent of the real-time updates option.

The full status poll stays at 30 seconds with or without push. The existing
keepalive waits 25 seconds between checks and allows 10 seconds for a reply.
A quiet sensor is not evidence that the connection has failed.

After a socket failure, the integration schedules one refresh after two
seconds unless another refresh has already restored the session. Normal
polling continues if recovery fails. The next complete discovery on a new
session rebuilds the configured subscriptions. A changed arming state is
checked again before publication. Interrupted commands are never replayed.

In downloaded diagnostics, `data.websocket.stability` counts successful
attachments, reconnections, registration attempts and acceptances, keepalives,
timeouts and recovered snapshots since setup. A recovered snapshot means
state was read again after a failure or session change. Check
`subscription.registration` and `subscription.current_session` separately to
verify push registration. For delivery, compare `live_push.applied` and
`live_push.validated_fields` before and after a state change. A successful
registration alone does not establish that every field sends updates.
Reloading the integration resets these counters.

## Observed zones per arming mode

SAIG2 stores observed zone IDs locally per area and insertion mode. Each
complete armed snapshot after the exit phase with no exclusions replaces
that mode's previous membership. Temporary exclusions, intermediate push
events and exit delays preserve the last clean profile. A different zone
layout invalidates it. Live push requests a fresh snapshot after arming or exit completion.
Polling alone can miss short arm/disarm cycles. A change to partial membership
may remain invisible until the next successful activation.

The compact card and extended dialog check open zones for the selected
partial, including during immediate activation. With no learned profile,
they check all open zones. If none are open, arming skips the prompt.

Once open, the dialog follows Home Assistant updates without sending any
commands. **Arm normally** becomes available when the last relevant zone
closes. If a relevant zone opens again, only **Arm with exclusions** can
be enabled, subject to permission. Both buttons stay visible alongside
**Cancel**. A PIR outside the learned partial does not affect the choice.

The panel attribute `zone_aperte_per_parziale` lists
open candidates by learned partial. General badges still show every open
zone. Standard HA arming actions outside the card remain unchanged.

## Temporary exclusions when arming (SAIG2, experimental)

The compact card and extended dialog show the selected mode name and
enable **Arm with exclusions** for Full or a partial when
a relevant zone is open and the panel advertises
`inhibitZonesAllowed` for that mode. On our test system, enabling **Exclude
zones** (*Escludi zone*) for the integration user and reloading the integration
changed this permission from false to true for Full and PAR A. Immediate
activation is independent and requires its own permission.

**The same limitation applies in VIEW for Android.** The gateway accepts
one area-wide flag, not a list of individually approved sensors. The prompt
shows relevant activity based on the last known profile. The panel may
also exclude other open zones, including a PIR outside the selected partial
or a zone that opens after the last check. In a VIEW test, the panel
excluded such a PIR even though PAR A armed successfully without that
exclusion in Home Assistant.

Home Assistant rechecks the preview, permissions and panel state against
a fresh snapshot before sending the exclusion request. New relevant openings or changes
to permissions or zone configuration invalidate the request. This narrows the timing window but cannot eliminate
it. **After arming, check the purple Excluded zones badge and the zone
names in the extended dialog.** They reflect exclusions reported by the
panel, which may arrive after the arming response. If the badge is hidden
or updates are delayed, verify the state on the keypad. Temporary exclusions
cleared on disarm in both VIEW tests. No forced arming or automatic retry
is sent.

## By-alarm Plus arming refused (error 23)

For full and partial arming, Home Assistant can show a message such as
"The panel rejected arming (error 23). Zones active during the attempt: PIR."

In a SAIG2 test the gateway returned error 23 with an empty result list.
The code indicates a system block and does not identify its cause. The
message therefore describes **observed activity**, not confirmed blockers.
A zone may be active even when the requested partial mode allows it.

The integration checks the latest local state when sending the command and
again when it is rejected. This includes a PIR that cleared before the reply
or became active while the request was pending. Only named, non-excluded
zones assigned to the requested area are shown, once per name. Without
usable area membership or activity, the message stays generic. Polling alone
can miss short events. With live push, the integration also retains activity
that starts and ends while the command is in flight.

If neither observation shows relevant activity and live zone push is available,
the panel clears its pending state immediately and waits up to one second
for the first relevant opening before displaying the error. A field test
showed a push arriving 352 ms after the rejection. Late activity is labelled
separately because it may have started after the attempt.

If no relevant opening arrives, the integration requests a fresh snapshot,
including when live push is unavailable. It never retries a refused command
automatically. Review the current zones before making another attempt.

Diagnostics include the last ten SAIG2 arming attempts in memory. They
distinguish total open counts from relevant counts before sending and at
reply time. They record modes, timing and outcomes without zone names, identifiers
or raw replies. A gateway acknowledgement alone does not confirm arming.

## Known limitations

- On By-alarm Plus, Full Arm, Partial A and Disarm have been tested on
  hardware, including immediate activation for Full and Partial A.
  Partials B-D have only been tested offline. Temporary exclusion requests
  from Home Assistant await hardware verification. Forced arming and
  manual inclusion or exclusion of individual zones are not supported.
- The device password saved by VIEW Pro was stable in testing, but the
  gateway could theoretically regenerate it: if that happens, it would need
  to be updated in the integration's configuration

## Security

### Sharing a VIEW capture

Keep raw exports outside the repository or in the ignored `captures/` folder.
From the repository root, run the offline helper with Python 3.10+:

```powershell
python tools/sanitize_capture.py "captures/view.txt"
```

Review and share only `captures/view.sanitized.json`. Use `-o` for another
output path. Existing files are never overwritten. The helper accepts JSON
objects, arrays of frames and text with one complete JSON frame per line
(including Markdown fences around those lines). Export binary flows as
text first. Check the skipped count for unsupported lines.

The report preserves frame order, known protocol names, error codes,
command availability and value shapes. It omits credentials, identifiers,
names, timestamps and raw values. The sequence can still reveal actions
and capabilities. Never share raw captures or the proxy CA private key.

For exclusion research, optionally add `--zone-events` to correlate opening,
arming and exclusion states with inclusion requests using labels local to
one export. Add `--insert-flags` to include known modes and insertion flags.
These options reveal activity patterns. Review the report before sharing.
The SAIG2 zone attribute `comando_inclusione_abilitato` reports the explicit
discovery flag when known. It does not establish permission to change a zone.

### Credential storage

Credentials (including PIN and device password) are stored in the Home
Assistant configuration like any other integration. No data is sent to
external services: communication happens directly over the LAN between
Home Assistant and the gateway.
