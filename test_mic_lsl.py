"""
test_mic_lsl.py
---------------
Stream a microphone line to Lab Streaming Layer (LSL) and push event triggers.

What it does
============
1. Lists every available input device (microphone) so you can pick one.
2. Opens the chosen mic and pushes the raw audio samples into an LSL
   StreamOutlet  ("MicAudio", float32) -> record it with any LSL recorder
   (e.g. LabRecorder) time-synced with your EEG.
3. Opens a second LSL StreamOutlet ("Triggers", Markers) and lets you send
   event codes:
     - press ENTER (or type a number + ENTER) in the console to fire a trigger,
     - or call push_trigger() from your own code.

The audio stream and the trigger stream share the same LSL clock, so the mic
recording and the markers line up automatically during analysis.

Requirements
============
    pip install sounddevice pylsl numpy

Run
===
    python test_mic_lsl.py                 # auto-picks the C920 mic if present
    python test_mic_lsl.py --device 1      # force a specific device index
    python test_mic_lsl.py --name "C920"   # pick by (partial) device name
    python test_mic_lsl.py --list          # just print the mic list and exit
"""
import argparse
import sys

import sounddevice as sd
from pylsl import StreamInfo, StreamOutlet, local_clock


# Default microphone to look for (partial, case-insensitive match on the name).
# We stream the C920, capturing BOTH of its input channels into LSL.
DEFAULT_MIC_NAME = "HD Pro Webcam C920"


# ---------------------------------------------------------------------------
# 1. Microphone discovery
# ---------------------------------------------------------------------------

def list_microphones():
    """Print all input-capable devices and return them as a list of dicts."""
    devices = sd.query_devices()
    default_in = sd.default.device[0]  # (input, output) default indices

    mics = []
    print("\nAvailable input devices (microphones):")
    print("-" * 70)
    for idx, dev in enumerate(devices):
        if dev["max_input_channels"] < 1:
            continue  # skip output-only devices
        mics.append({"index": idx, "info": dev})
        default_tag = "  <-- default" if idx == default_in else ""
        print(
            f"  [{idx:>2}] {dev['name']}"
            f"  ({dev['max_input_channels']} ch, "
            f"{int(dev['default_samplerate'])} Hz){default_tag}"
        )
    print("-" * 70)
    if not mics:
        print("No input devices found!")
    return mics


def find_microphone_by_name(name, mics=None):
    """Return the index of the first input device whose name contains `name`
    (case-insensitive), or None if there's no match."""
    if mics is None:
        mics = list_microphones()
    needle = name.strip().lower()
    for m in mics:
        if needle in m["info"]["name"].lower():
            return m["index"]
    return None


def choose_microphone(preselected=None, name=None):
    """Return a device index.

    Priority: explicit --device index  ->  name match (arg or DEFAULT_MIC_NAME)
    ->  interactive prompt.
    """
    mics = list_microphones()
    if not mics:
        sys.exit(1)

    valid = {m["index"] for m in mics}

    # 1. Explicit index wins.
    if preselected is not None:
        if preselected not in valid:
            sys.exit(f"Device index {preselected} is not a valid microphone.")
        return preselected

    # 2. Match by name (given --name, otherwise the required default).
    #    If the required mic isn't present, abort — no fallback.
    target_name = name if name is not None else DEFAULT_MIC_NAME
    idx = find_microphone_by_name(target_name, mics)
    if idx is None:
        sys.exit(
            f"\nRequired microphone '{target_name}' not found. "
            "Shutting down."
        )
    print(f"\nMatched '{target_name}' -> device [{idx}].")
    return idx

# ---------------------------------------------------------------------------
# 2. Trigger / marker outlet
# ---------------------------------------------------------------------------
class TriggerOutlet:
    """A tiny LSL 'Markers' stream for sending event codes."""

    def __init__(self, name="Triggers", source_id="mic_lsl_triggers"):
        info = StreamInfo(
            name=name,
            type="Markers",
            channel_count=1,
            nominal_srate=0,          # irregular / event-based
            channel_format="int32",
            source_id=source_id,
        )
        self.outlet = StreamOutlet(info)
        print(f"[LSL] Trigger stream '{name}' online (type=Markers).")

    def send(self, code):
        """Push an integer event code with an LSL timestamp."""
        code = int(code)
        self.outlet.push_sample([code], local_clock())
        print(f"[TRIGGER] sent code {code}")


# ---------------------------------------------------------------------------
# 3. Microphone -> LSL audio stream
# ---------------------------------------------------------------------------
class MicLSLStreamer:
    """Capture a microphone and push its samples into an LSL StreamOutlet."""

    def __init__(self, device, blocksize=None, stream_name="MicAudio"):
        info = sd.query_devices(device)
        self.device = device
        self.samplerate = int(info["default_samplerate"])
        # Capture every input channel the device exposes (both C920 channels).
        self.channels = info["max_input_channels"]
        if self.channels < 2:
            print(
                f"[WARN] '{info['name']}' reports only {self.channels} input "
                "channel(s); expected 2 for the C920."
            )
        self.blocksize = blocksize or int(self.samplerate * 0.05)  # ~50 ms chunks
        self.stream_name = stream_name

        lsl_info = StreamInfo(
            name=stream_name,
            type="Audio",
            channel_count=self.channels,
            nominal_srate=self.samplerate,
            channel_format="float32",
            source_id=f"mic_lsl_{device}",
        )
        # A little metadata so recordings are self-describing.
        chns = lsl_info.desc().append_child("channels")
        for c in range(self.channels):
            chns.append_child("channel").append_child_value("label", f"mic_{c}")
        lsl_info.desc().append_child_value("device", str(info["name"]))

        self.outlet = StreamOutlet(lsl_info, chunk_size=self.blocksize)
        self._sd_stream = None
        self._dropped = 0

    def _callback(self, indata, frames, time_info, status):
        if status:
            # Overflows etc. — keep going but note it.
            self._dropped += 1
        # indata is float32 in [-1, 1]; push the whole chunk to LSL.
        self.outlet.push_chunk(indata.copy().tolist(), local_clock())

    def start(self):
        self._sd_stream = sd.InputStream(
            device=self.device,
            channels=self.channels,
            samplerate=self.samplerate,
            blocksize=self.blocksize,
            dtype="float32",
            callback=self._callback,
        )
        self._sd_stream.start()
        print(
            f"[LSL] Audio stream '{self.stream_name}' online "
            f"({self.channels} ch @ {self.samplerate} Hz, "
            f"{self.blocksize}-sample chunks)."
        )

    def stop(self):
        if self._sd_stream is not None:
            self._sd_stream.stop()
            self._sd_stream.close()
            self._sd_stream = None
        if self._dropped:
            print(f"[WARN] {self._dropped} audio buffer overrun(s) occurred.")


# ---------------------------------------------------------------------------
# 4. Main
# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="Stream a mic to LSL + send triggers.")
    parser.add_argument("--list", action="store_true", help="list mics and exit")
    parser.add_argument("--device", type=int, default=None, help="input device index")
    parser.add_argument(
        "--name", type=str, default=None,
        help="pick the first mic whose name contains this text "
             f"(default: '{DEFAULT_MIC_NAME}')",
    )
    args = parser.parse_args()

    if args.list:
        list_microphones()
        return

    device = choose_microphone(args.device, args.name)

    streamer = MicLSLStreamer(device)
    triggers = TriggerOutlet()

    streamer.start()
    print("\nStreaming. Type a number + ENTER to send that trigger code,")
    print("just ENTER to send code 1, or 'q' + ENTER / Ctrl-C to quit.\n")

    try:
        while True:
            line = input("trigger> ").strip().lower()
            if line in ("q", "quit", "exit"):
                break
            if line == "":
                triggers.send(1)
            elif line.lstrip("-").isdigit():
                triggers.send(int(line))
            else:
                print("  Enter an integer code, blank for 1, or 'q' to quit.")
    except (KeyboardInterrupt, EOFError):
        print("\nInterrupted.")
    finally:
        streamer.stop()
        print("Stopped. Bye.")


if __name__ == "__main__":
    main()
