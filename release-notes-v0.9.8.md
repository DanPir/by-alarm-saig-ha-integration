## Changes

**Partial arming modes A–D on By-alarm Plus**, contributed by @Mauxx91 in #4:

- ⚠️ **Change in meaning of Home and Night on By-alarm Plus (SAIG2):** Night now arms Partial A and Home arms Partial B by default (Partial C → Vacation, Partial D → Custom bypass); on the original SAIG, Home (Interno) and Night (Parziale) are unchanged. Review automations that use these modes on a Plus.
- The partials allowed for the configured user code (`ParA`–`ParD`) are recognized in the area state and can be armed from Home Assistant, per area. Partial A has been tested on real hardware; B–D only offline.
- The partial → Home Assistant mode mapping can be changed in **Settings → Devices & services → Vimar By-alarm (SAIG) → Configure** (one mode per partial, valid for the whole gateway).
- New diagnostic attributes on Plus panels: `raw_insert_state`, `available_insert_modes`, `raw_area_status`, `partial_mode_mapping`.
- The custom card shows labels that follow the configured mapping (e.g. "Night (Partial A)"), in English or Italian; YAML `labels`/`icons` overrides still take precedence.
- The card URL now also carries a content hash, so a changed card is never served stale from the browser cache.
- README: alternative way to get the User UID and Device password from VIEW Pro for Windows.
