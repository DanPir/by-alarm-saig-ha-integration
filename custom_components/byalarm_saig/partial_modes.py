"""One-to-one SAIG2 partial mode assignments shared by all areas."""

DEFAULT_MODES = {
    "ParA": "armed_night",
    "ParB": "armed_home",
    "ParC": "armed_vacation",
    "ParD": "armed_custom_bypass",
}
INSERT_MODES = ("Tot", *DEFAULT_MODES)
CONF_PARTIAL_MODES = "partial_modes"


def available_partials(status):
    """Offer the union of permitted partials in stable gateway order."""
    if not status or not status.saig2:
        return []
    return [key for key in DEFAULT_MODES if any(key in a.insert_modes for a in status.areas)]


def assign_modes(current, changes):
    """Swap displaced modes, including those of currently hidden partials."""
    if len(set(changes.values())) != len(changes):
        raise ValueError("Duplicate partial mode")
    result = dict(current)
    for partial, mode in changes.items():
        if partial not in DEFAULT_MODES or mode not in DEFAULT_MODES.values():
            raise ValueError("Invalid partial assignment")
        other = next(key for key, value in result.items() if value == mode)
        result[other], result[partial] = result[partial], mode
    return result
