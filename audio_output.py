"""Pick the speaker the beep plays through, and refuse to run without it.

Why this is a module and not three lines in the script: PsychoPy's PTB backend
reads `prefs.hardware['audioDevice']` at IMPORT time, so the choice has to be
made before `psychopy.sound` is imported anywhere. That rules out doing it from
`enrollment`, which is imported later. Both entry points need it, hence a
separate file with no psychopy.sound dependency of its own.

The output device is not cosmetic here. The beep's latency and ring-out decide
how much of it leaks into the recording, and Windows exposes the same speakers
under several host APIs with wildly different latency -- the same Realtek output
measures 90 ms under MME and 3 ms under WASAPI. PsychoPy's PTB backend only ever
looks at WASAPI devices (`backend_ptb.getDevices` filters to device_type 13), so
this matches against exactly that set and by exactly the same name key, or the
lookup would silently fall through to the system default.
"""

# Tried in order; the first one present wins.
PREFERRED_OUTPUTS = (
    "Realtek(R) Audio",
    "Plugable USB Audio Device",
)

# Only used when the caller says the choice is not required (i.e. off-rig
# testing). Anything that looks like real speakers rather than a virtual device,
# so a test run makes a noise instead of stopping.
FALLBACK_PATTERNS = ("Speakers", "USB", "Headset", "Headphones")


def _wasapi_outputs():
    """{name: device dict} for WASAPI outputs, keyed as PsychoPy keys them."""
    import sys

    import psychtoolbox.audio as audio

    device_type = 13 if sys.platform == "win32" else None   # WASAPI only
    devs = audio.get_devices(device_type=device_type)
    if isinstance(devs, dict):          # a single device comes back bare
        devs = [devs]
    out = {}
    for dev in devs:
        if dev.get("NrOutputChannels", 0) < 1:
            continue
        # Same key PsychoPy builds, newlines stripped, so our name resolves.
        out[dev["DeviceName"].replace("\r\n", "")] = dev
    return out


def _announce(prefs, name, dev, note=""):
    prefs.hardware["audioDevice"] = [name]
    latency = dev.get("LowOutputLatency", 0) * 1000.0
    print(f"[audio] output: {name} "
          f"({int(dev.get('NrOutputChannels', 0))} ch, "
          f"{latency:.0f} ms nominal latency){note}")
    return name


def select(prefs, preferred=PREFERRED_OUTPUTS, required=True):
    """Point `prefs.hardware['audioDevice']` at the first preferred speaker.

    Must be called BEFORE psychopy.sound is imported.

    `required=True` (the rig) raises SystemExit when none of the preferred
    devices is connected: running on whatever Windows happens to have made the
    default would silently change the beep timing the whole capture is built
    around, and the wrong speaker is not a small problem to discover halfway
    through a session.

    `required=False` (off-rig testing, i.e. `-cio`) falls back to any real
    -looking output instead, because there the point is to hear the task at all
    and the beep timing is not being used for anything.
    """
    try:
        available = _wasapi_outputs()
    except Exception as exc:
        if required:
            raise SystemExit(
                f"\nCould not enumerate audio output devices: {exc}\n"
                "The beep timing depends on a known output device, so this "
                "stops here rather than guessing."
            )
        print(f"[audio] could not enumerate outputs ({exc}); using the default")
        return None

    for wanted in preferred:
        needle = wanted.strip().lower()
        for name, dev in available.items():
            if needle in name.lower():
                return _announce(prefs, name, dev)

    if required:
        print("\nAvailable WASAPI output devices:")
        for name in sorted(available):
            print(f"  {name}")
        raise SystemExit(
            "\nNone of the required audio outputs is available: "
            + ", ".join(f"'{p}'" for p in preferred)
            + ".\nConnect one and re-run -- the beep must not play through an "
              "unknown device, because its latency is what keeps the tone out "
              "of the recordings.\n(pass -cio to test on any speakers)"
        )

    note = "   [fallback: preferred device not present, testing only]"
    for pattern in FALLBACK_PATTERNS:
        for name, dev in available.items():
            if pattern.lower() in name.lower():
                return _announce(prefs, name, dev, note)
    if available:
        name = sorted(available)[0]
        return _announce(prefs, name, available[name], note)

    print("[audio] no output devices found; using the system default")
    return None
