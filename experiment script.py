# Claim the COM apartment as single-threaded BEFORE anything else. PsychoPy's
# visual backend (pyglet) initialises COM as multi-threaded on import, after
# which Qt's OleInitialize() fails with RPC_E_CHANGED_MODE and the session
# dialog prints a COM warning. Must stay above the psychopy imports.
try:
    import pythoncom
    pythoncom.CoInitialize()
except Exception:
    pass

import argparse
import random
import os


def _parse_args():
    """`control_io` decides whether the EEG hardware is required.

    On the rig it must stay True: the serial trigger port and the LSL audio
    stream are what tie the recording to the EEG, and silently running without
    them would produce a session that looks fine and cannot be analysed. On a
    desk machine there is no rig, so `-cio` turns them off and everything the
    participant sees and hears still runs unchanged.

    Unknown arguments are ignored, so launching through a PsychoPy runner or an
    IDE that appends its own flags does not break the script.
    """
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("-cio", "--control-io", dest="control_io", nargs="?",
                   const="false", default="true")
    p.add_argument("-h", "--help", action="store_true", dest="want_help")
    args, _ = p.parse_known_args()
    if args.want_help:
        raise SystemExit(
            "\nusage: python 'experiment script.py' [-cio]\n\n"
            "  -cio, --control-io [true|false]\n"
            "      true  (default) require the trigger port and the LSL mic\n"
            "      -cio            run without them, for testing off the rig\n")
    return str(args.control_io).strip().lower() not in ("false", "0", "no", "off")


CONTROL_IO = _parse_args()
print(f"[io] control_io={CONTROL_IO}"
      + ("" if CONTROL_IO else "  -- NO triggers, NO LSL audio: TESTING ONLY"))

# Ask for the PTB audio engine BEFORE psychopy.sound is imported -- the pref is
# read at import time, so setting it afterwards has no effect. Installing
# psychtoolbox alone does nothing while 'sounddevice' is still first in the
# preference order. PTB has far lower and steadier output latency, which is what
# decides how early the alerting tone has to be started.
from psychopy import prefs
prefs.hardware['audioLib'] = ['PTB', 'sounddevice', 'pyo', 'pygame']

# Choose the speaker before psychopy.sound is imported -- the backend reads this
# pref at import time. On the rig this stops the session if neither preferred
# output is present; with -cio it falls back to any real speakers, because there
# the tone timing is not feeding an EEG recording.
import audio_output
audio_output.select(prefs, required=CONTROL_IO)

# psychopy.sound logs a WARNING on import that Google speech-to-text is not
# installed. We never use PsychoPy's transcription, so hide just that notice:
# raise the console level, flush the import-time messages, then restore it.
from psychopy import logging as _pplog
_pplog.console.setLevel(_pplog.ERROR)
from psychopy import visual, core, sound, event
_pplog.flush()
_pplog.console.setLevel(_pplog.WARNING)
print(f"[audio] backend: {sound.Sound.__module__}")
import speech_recognition as sr
import serial
import sounddevice as sd
from pylsl import StreamInfo, StreamOutlet, local_clock

import enrollment as enroll
import speech_features as sf
import feedback as fb
import trial_screen as ts
import triggers as trg
from enrollment import AbortExperiment, check_abort, wait_secs

# --- 1. Experimental Setup ---
# Two tiers by three onsets (/p/, /k/, /t/). All long items are 9 letters, to
# match the 9-character mask; keep it that way if the nonword changes.
# 'teelomick' is PROVISIONAL: validate it with Wuggy and check pronunciation in
# the online screening before locking.
CLASSES = ['pa', 'ka', 'tea', 'passenger', 'catalogue', 'teelomick']
words = CLASSES

# How each item should sound, shown once before training. CAPITALS = stressed.
# Check these against the intended pronunciation -- especially the nonword.
PRONUNCIATION = {
    'pa':        'PAH  (as in "father")',
    'ka':        'KAH  (as in "car")',
    'tea':       'TEE  (the drink)',
    'passenger': 'PASS-in-jer',
    'catalogue': 'CAT-uh-log',
    'teelomick': 'TEE-loh-mick',
}
assert set(PRONUNCIATION) == set(CLASSES), "a class has no pronunciation"
MASK_TEXT = '#########'           # same mask for every item, short or long

# 12 x 6 = 72 task trials -> 360 covert epochs, 60 per class per session.
# Also keeps the rest floor reachable (see REST_TARGET_MIN).
TRIALS_PER_CLASS = 12
# Passive-viewing block: 6 x 6 = 36 trials, ~7.5 min.
PASSIVE_TRIALS_PER_CLASS = 6
# Passive block before or after the task block, never in the middle of it.
# 'auto' counterbalances on the subject number: odd -> first, even -> last.
PASSIVE_POSITION = 'auto'          # 'auto' | 'first' | 'last' | 'none'

# --- Trial timeline (seconds from the alerting tone) ---
# One presentation, five covert productions, one overt production.
#   0.0  tone            fixation cross
#   1.0  word            1000 ms; the tone response is over before anything
#   2.0  mask            400 ms
#   2.4  fixation
#   3.6  cue 1           baseline 3.1-3.6 is clear of the mask offset response
#   +1.8 +- 0.15         cues 2-5; each held 800 ms, so the revert falls >= 850
#                        ms before the next cue even at minimum jitter
#   cue 5 + 2.0          ALOUD, static, 1.0 s
#   prompt + 2.0         overt cue; its visual response is a full second clear
#                        of the prompt
TONE_TIME = 0.0                    # the trial clock is zeroed when it is heard
WORD_ONSET = 1.0
WORD_DURATION = 1.0                # was 0.4: too short to read comfortably
MASK_DURATION = 0.4                # same duration for ALL items
FIRST_CUE = 3.6                    # moved with WORD_DURATION, keeps the 1.2 s gap
N_COVERT_REPS = 5
CUE_INTERVAL = 1.8
CUE_JITTER = 0.15                  # uniform +-, drawn per interval and logged
CUE_HOLD = 0.8
PROMPT_DELAY = 2.0                 # last cue -> ALOUD
PROMPT_DURATION = 1.0
OVERT_DELAY = 2.0                  # ALOUD onset -> overt cue
TONE_DURATION = 0.10
ITI_FIXATION_S = 0.5               # fixation before the tone is started
# Rest and passive trials end this long after the last cue reverts, so the next
# trial's tone falls a full cue interval after cue 5 (0.8 + 1.0 = 1.8 s).
TRIAL_TAIL_S = 1.0
assert TONE_TIME == 0.0, "the trial clock is zeroed on the tone"

# --- Cue colours ---
# PLACEHOLDERS. The cue must be a saturated colour at the SAME LUMINANCE as the
# neutral grey, or the cue is a luminance flash. Measure both on the lab monitor
# with a photometer (or heterochromatic flicker photometry if there is none),
# set the values here, then set CUE_COLOURS_MEASURED = True. A colour picked by
# eye will not be isoluminant. PsychoPy rgb, -1..1.
NEUTRAL_COLOUR = (0.0, 0.0, 0.0)
CUE_COLOUR = (-0.2, 0.45, -0.2)
CUE_COLOURS_MEASURED = False

# Training: one practice trial on a non-stimulus word, not enrolled, so the
# first exposure to the cue is not a recorded class.
PRACTICE_WORD = 'bat'

# The overt burst gets a long window on purpose -- the participant has just come
# out of imagery and is reading a prompt, so they need room to start speaking.
# The classifier VAD-trims before doing anything, so extra window costs trial
# time and nothing else. The window starts on the overt cue's flip.
OVERT_GUARD_S = enroll.REP_GUARD_S
OVERT_WINDOW_S = 5.0

TIMING = ts.Timing(
    word_onset=WORD_ONSET, word_duration=WORD_DURATION,
    mask_duration=MASK_DURATION, first_cue=FIRST_CUE, n_reps=N_COVERT_REPS,
    cue_interval=CUE_INTERVAL, cue_jitter=CUE_JITTER, cue_hold=CUE_HOLD,
    prompt_delay=PROMPT_DELAY, prompt_duration=PROMPT_DURATION,
    overt_delay=OVERT_DELAY, iti_fixation=ITI_FIXATION_S,
    trial_tail=TRIAL_TAIL_S)
TIMING.check(enroll.REP_WINDOW_S)
if not CUE_COLOURS_MEASURED:
    print("\n" + "!" * 62 +
          "\n  CUE COLOURS ARE PLACEHOLDERS -- NOT MEASURED ISOLUMINANT."
          "\n  Fine for testing; set them from a photometer before data."
          "\n" + "!" * 62 + "\n")

# --- 0. Session bootstrap (runs BEFORE any hardware is touched) ---
# A typo in the subject ID here costs nothing; the same typo after the serial
# port and both mics are open costs a session's data under the wrong folder.
try:
    session_info, paths = enroll.session_dialog(enroll.DATA_ROOT)
except AbortExperiment as exc:
    raise SystemExit(f"Session setup cancelled: {exc}")

SUBJECT_ID = session_info['subject_id']
SESSION = session_info['session']
EXPERIMENTER = session_info['experimenter']
RUN_ENROLLMENT = session_info['run_enrollment']
print(f"Subject {SUBJECT_ID} | {paths.ses} | "
      f"experimenter {EXPERIMENTER or '(unnamed)'} | "
      f"enrollment {'ON' if RUN_ENROLLMENT else 'SKIPPED'}")

rng = random.Random()

# --- Hardware configuration ---
# A close-talking headset does the recognition; the C920 goes to the continuous
# LSL recording. The C270 is out of the loop entirely -- it was aggressively
# noise-gated by its driver (a -96 dBFS "floor" in a quiet room is digital
# silence, not a quiet mic), which produced the nonsense ambient measurement
# (energy_threshold 0.26 where 100-4000 is normal), an infrasonic thump at every
# window start, and erratic durations. A boom mic a few cm from the mouth also
# gives far better isolation from the beep than any webcam mic at arm's length.
REQUIRED_MIC_NAME = "Logitech USB Headset"    # enrollment + in-task overt capture
LSL_MIC_NAME = "C920"                         # mic streamed to LSL alongside the EEG
SERIAL_PORT_NAME = "COM3"
SERIAL_BAUDRATE = 115200

# --- Rest condition ---
# A baseline condition in its own right, not a courtesy pause. Same timeline as
# a task trial, with the mask in place of the word (that is how the participant
# knows it is a rest) and five cues they only notice: no overt, no feedback.
# Unconditional on trial index so the epochs are spread across the session.
REST_PROBABILITY = 0.80

# A hard floor on the number of rest epochs, because they are a baseline
# CONDITION and an analysis with too few of them is worth nothing. A per-trial
# coin flip cannot promise a count, and an unlucky session cannot be re-run. So
# once the remaining trials are only just enough to reach the target, the rest
# stops being random and fires every trial.
#
# Simulated over 500 shuffled 72-trial sessions:
#     p      floor   median rests   sessions where the floor binds
#     0.99     40         60                  0 %      (was here)
#     0.80     40         48                  9 %
#     0.80     35         48                  2 %      <- this
#     0.75     40         45                 22 %
# The floor is set below the typical count on purpose: it is an emergency brake,
# and a floor that binds often would bunch the rests at the end of the session
# instead of spreading them through it.
REST_TARGET_MIN = 35

# Rests are held back until EVERY class has been presented this many times.
# Gating on the per-class count rather than a raw trial index means the unlock
# point adapts to the trial list instead of being a number that happens to suit
# one session length -- and it guarantees the early, un-rested trials are spread
# evenly over all six words rather than favouring whichever came up first.
REST_MIN_TRIALS_PER_CLASS = 1

# --- Reference playback ---
# When a production does not match, play the participant their own most
# representative training recording of that word, so they can hear how they said
# it. Stress and vowel length drift over a long session and there is otherwise no
# way for them to notice.
#
# It runs AFTER the feedback guard, so the overt and feedback epochs keep their
# fixed timing and stay comparable across trials. It is still verdict-dependent
# time, which is why it gets its own trigger: everything it touches is
# identifiable and excludable.
REFERENCE_PLAYBACK = True
REFERENCE_LEAD_S = 0.8      # "this is how you said it" before the audio
REFERENCE_TAIL_S = 0.4      # settle before the next trial

# --- Trigger codes ---
# The full table is in triggers.py, shared with training and feedback.
REFERENCE_CODE = trg.REFERENCE_CODE
assert set(trg.CLASS_BASE) == set(CLASSES), "triggers.py does not match CLASSES"

# Create randomized trial lists
trial_list = words * TRIALS_PER_CLASS
random.shuffle(trial_list)
passive_list = words * PASSIVE_TRIALS_PER_CLASS
random.shuffle(passive_list)


def _passive_position():
    if PASSIVE_TRIALS_PER_CLASS <= 0:
        return 'none'
    if PASSIVE_POSITION != 'auto':
        return PASSIVE_POSITION
    return 'first' if int(SUBJECT_ID.split('-')[1]) % 2 else 'last'

# --- 2. Global Tracking ---
# No score/mistake counters and no repeat queue: points and streaks live in the
# feedback stage, and the trial list is fixed in advance.
matcher = None        # enrollment.PromptMatcher, built once templates exist
trial_logger = None   # enrollment.TrialLogger
feedback = None       # feedback.FeedbackStage
reference_wavs = {}   # word -> the clearest training recording, for playback
recognizer = sr.Recognizer()
recognizer.pause_threshold = 0.2      # Very small so it doesn't wait
recognizer.phrase_threshold = 0.05     # Minimum sound duration (0.1s is very sensitive)
recognizer.non_speaking_duration = 0.1

# --- Require a specific microphone ---
# Capture runs on the headset boom mic (the C920 is reserved for the LSL audio
# recording). speech_recognition opens ONE device as mono
# (Microphone.__enter__ hardcodes channels=1), so this is a single-mic,
# single-channel capture. Abort if the headset isn't connected.
#
# The enrollment templates and the in-task test bursts MUST come from this same
# device and this same code path: enrolling on one mic and testing on the other,
# or capturing via sounddevice instead of PyAudio, would shift gain and
# processing and move the feature space out from under the templates. Templates
# recorded before the mic swap are therefore unusable -- see the mic-mismatch
# check after the calibration is loaded.
CAPTURE_RATE = sf.FEATURE_RATE   # 16 kHz mono end to end, no resampling anywhere

# `Recognizer.record` reads whole CHUNKs and stops on the first one that takes
# it past the requested duration, so a request is always rounded UP to a chunk
# boundary. At the default 1024 frames (64 ms) the enrollment guard+window would
# consume 0.192 + 1.536 = 1.728 s of the 1.8 s inter-beep interval, leaving only
# 72 ms of slack. At 256 frames (16 ms) it is 0.160 + 1.504 = 1.664 s, which
# restores the intended ~0.14 s.
MIC_CHUNK = 256


def mic_opens(device_index, sample_rate=None):
    """True if this device really opens at `sample_rate` (None = device default).

    speech_recognition swallows the PyAudio error inside __enter__ and just
    leaves `stream` as None, so check that instead of trusting the context.
    """
    m = sr.Microphone(device_index=device_index, sample_rate=sample_rate)
    try:
        with m:
            return m.stream is not None
    except Exception as e:
        print(f"  [skip] device [{device_index}] @ {sample_rate or 'default'} Hz: {e}")
        return False


def device_matches(device_name, wanted):
    """Substring match that survives Windows' 31-character name truncation.

    MME cuts every device name at 31 characters, so 'Microphone (Logitech USB
    Headset)' is listed as 'Microphone (Logitech USB Headse' -- without the
    final 't'. A plain substring test then fails on exactly that entry while
    matching the WASAPI and WDM-KS duplicates, so the mic appears to be missing
    whenever the untruncated duplicates happen to be unavailable. Falling back
    to progressively shorter prefixes of the wanted name fixes it without
    loosening the match enough to catch a different device.
    """
    haystack = device_name.lower()
    needle = wanted.strip().lower()
    if needle in haystack:
        return True
    if len(device_name) < 31:
        return False        # not truncated, so a miss is a real miss
    for cut in range(len(needle) - 1, max(len(needle) - 8, 5), -1):
        if needle[:cut] in haystack:
            return True
    return False


def find_mic_index(name):
    """Return a device index whose name contains `name` AND that actually opens.

    Windows lists the same webcam mic under several host APIs (MME, DirectSound,
    WASAPI, WDM-KS); some of those duplicates can't be opened. So we only keep
    real input devices and return the first one we can successfully open.
    """
    pa = sr.Microphone.get_pyaudio().PyAudio()
    try:
        candidates = []
        for idx in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(idx)
            if info.get("maxInputChannels", 0) < 1:
                continue  # skip output-only / loopback entries
            if device_matches(info["name"], name):
                candidates.append(idx)
    finally:
        pa.terminate()

    for idx in candidates:
        if mic_opens(idx):  # test-open the stream
            return idx
        print(f"  [skip] device [{idx}] matched but won't open.")
    if candidates:
        print("  A matching mic was found but none of them could be opened.")
    return None


def find_any_mic_index():
    """First input device that opens, trying the system default first.

    Only for -cio desk testing: the features will not match templates enrolled
    on the headset, which is fine when nothing is being recorded for analysis.
    """
    pa = sr.Microphone.get_pyaudio().PyAudio()
    try:
        order = []
        try:
            order.append(pa.get_default_input_device_info()["index"])
        except (IOError, OSError):
            pass
        order += [i for i in range(pa.get_device_count())
                  if pa.get_device_info_by_index(i).get("maxInputChannels", 0) > 0]
        names = {i: pa.get_device_info_by_index(i)["name"] for i in order}
    finally:
        pa.terminate()
    for idx in dict.fromkeys(order):
        if mic_opens(idx):
            return idx, names[idx]
    return None, None


mic_index = find_mic_index(REQUIRED_MIC_NAME)
mic_name = REQUIRED_MIC_NAME
if mic_index is None and not CONTROL_IO:
    mic_index, mic_name = find_any_mic_index()
    if mic_index is not None:
        print(f"[io] '{REQUIRED_MIC_NAME}' not found -- TESTING on "
              f"[{mic_index}] {mic_name} instead")
if mic_index is None:
    raise SystemExit(
        f"\nRequired microphone '{REQUIRED_MIC_NAME}' not available. Aborting."
        + ("" if not CONTROL_IO else
           "\n(pass -cio to test with any available mic)")
    )
print(f"Using microphone [{mic_index}]: {mic_name}")

# Capture mono straight at 16 kHz when the device allows it: this skips the
# resample in get_raw_data() and keeps the ambient-noise calibration, the
# enrollment templates and the in-task bursts on one identical signal path.
if mic_opens(mic_index, CAPTURE_RATE):
    mic = sr.Microphone(device_index=mic_index, sample_rate=CAPTURE_RATE,
                        chunk_size=MIC_CHUNK)
    print(f"  capturing mono @ {CAPTURE_RATE} Hz, {MIC_CHUNK}-frame chunks")
else:
    mic = sr.Microphone(device_index=mic_index, chunk_size=MIC_CHUNK)
    print(f"  device refused {CAPTURE_RATE} Hz; capturing mono @ "
          f"{mic.SAMPLE_RATE} Hz (resampled to {CAPTURE_RATE} Hz downstream)")


# --- 2b. LSL audio stream + triggers (from test_mic_lsl.py) ---
def list_input_devices():
    """Print all input-capable devices and return them as a list of dicts."""
    devices = sd.query_devices()
    mics = []
    print("\nAvailable input devices (microphones):")
    print("-" * 70)
    for idx, dev in enumerate(devices):
        if dev["max_input_channels"] < 1:
            continue  # skip output-only devices
        mics.append({"index": idx, "info": dev})
        print(
            f"  [{idx:>2}] {dev['name']}"
            f"  ({dev['max_input_channels']} ch, "
            f"{int(dev['default_samplerate'])} Hz)"
        )
    print("-" * 70)
    return mics


def find_sd_mic_by_name(name, mics=None):
    """Index of the first sounddevice input whose name contains `name`.

    Uses the same truncation-tolerant match as the recognition mic: sounddevice
    reads the same Windows device table and inherits the same 31-character cut.
    """
    if mics is None:
        mics = list_input_devices()
    for m in mics:
        if device_matches(m["info"]["name"], name):
            return m["index"]
    return None


class TriggerOutlet:
    """Event codes pushed to an LSL 'Markers' stream AND to the serial port."""

    def __init__(self, port=None, name="Triggers", source_id="mic_lsl_triggers"):
        info = StreamInfo(
            name=name,
            type="Markers",
            channel_count=1,
            nominal_srate=0,          # irregular / event-based
            channel_format="int32",
            source_id=source_id,
        )
        self.outlet = StreamOutlet(info)
        self.port = port
        print(f"[LSL] Trigger stream '{name}' online (type=Markers).")

    def send(self, code):
        """Fire an integer event code on both the parallel/serial port and LSL."""
        code = int(code)
        stamp = local_clock()
        if self.port is not None:
            try:
                # One byte per code (0-255); bytes([code]) writes the value,
                # bytes(code) would write `code` zero-bytes instead.
                self.port.write(bytes([code]))
            except Exception as e:
                print(f"[TRIGGER] serial write failed for code {code}: {e}")
        self.outlet.push_sample([code], stamp)
        print(f"[TRIGGER] sent code {code}")


class MicLSLStreamer:
    """Capture a microphone and push its samples into an LSL StreamOutlet."""

    def __init__(self, device, blocksize=None, stream_name="MicAudio"):
        info = sd.query_devices(device)
        self.device = device
        self.samplerate = int(info["default_samplerate"])
        # Capture every input channel the device exposes; the C920 has two.
        self.channels = info["max_input_channels"]
        print(f"[LSL] '{info['name']}' exposes {self.channels} input channel(s).")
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


# --- 2c. Hardware readiness: LSL mic + serial port must both be up ---
# Nothing below runs unless the recognition mic, the LSL mic and the trigger
# port are all ready -- unless control_io is off, in which case the last two are
# skipped and their calls become prints.
port = None
streamer = None
triggers = None

if CONTROL_IO:
    lsl_mic_index = find_sd_mic_by_name(LSL_MIC_NAME)
    if lsl_mic_index is None:
        list_input_devices()
        raise SystemExit(
            f"\nRequired LSL microphone '{LSL_MIC_NAME}' not found. Aborting."
            "\n(pass -cio to run without it, for testing off the rig)"
        )
    print(f"Using LSL microphone [{lsl_mic_index}]: {LSL_MIC_NAME}")

    try:
        port = serial.Serial(SERIAL_PORT_NAME, baudrate=SERIAL_BAUDRATE,
                             timeout=1)
    except Exception as e:
        raise SystemExit(
            f"\nTrigger port {SERIAL_PORT_NAME} could not be opened: {e}. "
            "Aborting.\n(pass -cio to run without it, for testing off the rig)"
        )
    print(f"Trigger port {SERIAL_PORT_NAME} open at {SERIAL_BAUDRATE} baud.")

    try:
        streamer = MicLSLStreamer(lsl_mic_index)
        triggers = TriggerOutlet(port=port)
    except Exception as e:
        port.close()
        raise SystemExit(f"\nCould not create the LSL streams: {e}. Aborting.")
else:
    print("[io] skipping the trigger port and the LSL audio stream.\n"
          "     Triggers are printed only -- this session has NO EEG markers "
          "and NO continuous audio, so it is not analysable.")


def send_trigger(code):
    """Fire a trigger on the serial port and the LSL marker stream."""
    if triggers is None:
        print(f"[TRIGGER] {int(code)}  (not sent: control_io off)")
        return
    triggers.send(code)


def shutdown_hardware():
    """Stop the audio stream and release the trigger port. Safe if never opened."""
    if streamer is not None:
        try:
            streamer.stop()
        except Exception as e:
            print(f"[WARN] error stopping the audio stream: {e}")
    if port is not None:
        try:
            port.close()
        except Exception as e:
            print(f"[WARN] error closing {SERIAL_PORT_NAME}: {e}")


# --- 3. Window & Stimuli ---
def pick_display():
    """Fullscreen on the second monitor when there is one, else windowed here.

    Lets the experimenter keep the console on the primary screen while the
    participant sees only the task, without needing a config change per rig.
    """
    try:
        import pyglet
        screens = pyglet.canvas.get_display().get_screens()
    except Exception as e:
        print(f"[display] could not enumerate screens ({e}); using primary")
        screens = []
    if len(screens) > 1:
        s = screens[1]
        print(f"[display] {len(screens)} monitors -> fullscreen on #2 "
              f"({s.width}x{s.height})")
        return {"screen": 1, "fullscr": True, "size": (s.width, s.height)}
    print("[display] single monitor -> windowed on primary")
    return {"screen": 0, "fullscr": False, "size": (1024, 768)}


_display = pick_display()
win = visual.Window(color=[-0.5, -0.5, -0.5], units='height',
                    allowGUI=not _display["fullscr"], **_display)

welcome_stim = visual.TextStim(win, text="Welcome to the Experiment", pos=(0, 0), height=0.07, color='white')
press_key_stim = visual.TextStim(win, text="press any key to start", pos=(0, -0.1), height=0.045, color='yellow')
count_stim   = visual.TextStim(win, text='', pos=(0, 0), height=0.2, color='white', bold=True)
class_stim   = visual.TextStim(win, text='', pos=(0, 0), height=0.15, color='white', bold=True)
pron_stim    = visual.TextStim(win, text='', pos=(0, -0.12), height=0.06, color='white')

fig_path = "figures"
brain_icon = visual.ImageStim(win, image=os.path.join(fig_path, "brain.png"), pos=(0, 0.25), size=(0.3, 0.3))

# The only sound in a trial: one alerting tone at t = 0. Same pitch as the old
# beep, so the 1760 Hz notch in the feature pipeline and the latency measurement
# still apply to it.
tone = sound.Sound('A', octave=6, secs=TONE_DURATION)
trial_clock = core.Clock()
screen = ts.TrialScreen(win, TIMING, send_trigger, tone,
                        neutral_colour=NEUTRAL_COLOUR, cue_colour=CUE_COLOUR,
                        mask_text=MASK_TEXT)

# Shown before the block. The first is the briefing text from the protocol.
TASK_INSTRUCTION = (
    "Each time the cross changes colour, say the word once in your head, "
    "right away.\nReally say it, as if speaking but without moving: "
    "don't just hear it.\n\n"
    "When ALOUD appears, the next change means say it out loud once.\n\n"
    "If you see only ######### and no word:\n"
    "when the cross changes, just notice it. "
    "Don't say or imagine anything.")
PASSIVE_INSTRUCTION = ("Read the word, then watch the cross.\n\n"
                       "Don't say or imagine the word.")

presentation_count = 0
confusions = []          # (prompted, predicted) for the end-of-session matrix

# --- 4. Logic Functions ---
def play_reference(word):
    """Play the participant their own clearest training recording of `word`.

    Silently does nothing when there is no reference for that word (timing-only
    mode, or the WAV has gone missing), because a missing sample must never cost
    a trial.
    """
    path = reference_wavs.get(word)
    if not path or not os.path.isfile(path):
        return False
    try:
        ref = sound.Sound(path)
    except Exception as e:
        print(f"  [reference] could not load {os.path.basename(path)}: {e}")
        return False

    class_stim.text = "this is how you said it in training"
    class_stim.height = 0.05
    class_stim.color = 'cyan'
    class_stim.draw()
    win.flip()
    wait_secs(REFERENCE_LEAD_S)

    send_trigger(REFERENCE_CODE)
    ref.play()
    # `secs` is the file's own duration; wait it out plus the output latency so
    # the clip is not cut off by the next screen.
    wait_secs(float(getattr(ref, 'secs', 1.5) or 1.5)
              + enroll.AUDIO_LATENCY_S + REFERENCE_TAIL_S)
    class_stim.color = 'white'
    win.flip()
    return True


def classify_overt(audio_data, target):
    """Compliance verdict for the overt burst. Never raises.

    Returns the honest classifier result; the feedback stage decides what the
    participant is shown, which is deliberately more generous. Nothing here
    touches the trial order -- the list is fixed in advance and the recogniser
    does not get to change it.

    A crashed recogniser must not cost a trial, so any exception degrades to a
    logged ERROR that displays as positive rather than a missing feedback slot.
    """
    if matcher is None:
        # Timing-only mode: identity is accepted, timing still scores.
        return {'prompted': target, 'pred': None, 'tier': None,
                'duration_s': None, 'onset_s': None, 'margin': None,
                'rms': None, 'clipped_frac': None, 'snr_db': None,
                'verdict': 'TIMING_ONLY'}
    try:
        return matcher.classify(audio_data, target)
    except Exception as e:
        print(f"[classifier] error, degrading to ERROR verdict: {e}")
        return {'prompted': target, 'pred': None, 'tier': None,
                'duration_s': None, 'onset_s': None, 'margin': None,
                'rms': None, 'clipped_frac': None, 'snr_db': None,
                'verdict': 'ERROR'}

def next_presentation_id():
    """Unique per trial; shared by all five cue epochs of that presentation."""
    global presentation_count
    presentation_count += 1
    return f"{paths.ses}-{presentation_count:03d}"


def introduce_words():
    """One screen per item: the word, then how to say it. Enter/Space advances."""
    enroll.wait_for_enter(
        win, class_stim,
        "First, the words you will see.\n\n"
        "Some are not real words.\nEach one is shown with how to say it.",
        height=0.05)
    for i, word in enumerate(words, 1):
        class_stim.text = word
        class_stim.height = 0.10
        class_stim.color = 'white'
        class_stim.pos = (0, 0.12)
        class_stim.draw()
        enroll.wait_for_enter(
            win, pron_stim,
            f"say it:  {PRONUNCIATION[word]}",
            height=0.06,
            footer=f"({i} of {len(words)})   press ENTER or SPACE")
        class_stim.pos = (0, 0)
    screen.show_fixation()


def instruction_screen(text, footer="press ENTER or SPACE to start"):
    enroll.wait_for_enter(win, class_stim, text, height=0.04, footer=footer)
    screen.show_fixation()


def run_cue_only_trial(word, condition, trial_label, block):
    """A rest or passive-viewing trial: the task timeline up to cue 5.

    Rest: mask alone in the word slot (255), cues marked 254.
    Passive: the word as in a task trial, passive word and cue codes.
    No ALOUD prompt, no overt response, no feedback.
    """
    pid = next_presentation_id()
    screen.begin(trial_clock)
    if condition == 'rest':
        screen.show_word(trial_clock, None, None, rest=True)
        cue_code = trg.REST_CUE_CODE
    else:
        screen.show_word(trial_clock, word, trg.PASSIVE_WORD_CODES[word])
        cue_code = trg.PASSIVE_CUE_CODES[word]
    onsets, jitters = screen.cue_schedule(rng)
    flips = screen.run_cues(trial_clock, onsets, cue_code,
                            until=onsets[-1] + CUE_HOLD + TRIAL_TAIL_S)
    if trial_logger is not None:
        trial_logger.log(trial_label, block=block, condition=condition,
                         presentation_id=pid, word=word, cue_times=onsets,
                         cue_jitters=jitters, cue_flip_times=flips)
    return flips


def run_task_trial(current_word, trial_label, block):
    """Tone, word, mask, 5 covert cues, ALOUD, overt cue, feedback."""
    pid = next_presentation_id()
    screen.begin(trial_clock)
    screen.show_word(trial_clock, current_word,
                     trg.WORD_ONSET_CODES[current_word])

    # Five covert productions, one per cue. One trigger per cue, on its flip.
    onsets, jitters = screen.cue_schedule(rng)
    cue_flips = screen.run_cues(trial_clock, onsets,
                                trg.COVERT_CUE_CODES[current_word])

    # ALOUD, then the overt cue: the same colour change as the covert ones.
    prompt_at = onsets[-1] + PROMPT_DELAY
    screen.show_prompt(trial_clock, prompt_at)
    overt_at = prompt_at + OVERT_DELAY

    # The mic is opened in the fixation gap after the prompt, and read on a
    # background thread so the cue can still revert on time. The kept window
    # starts on the overt cue's flip, which is what onset_ms is measured from.
    with mic as source:
        with enroll.ClockedRecorder(source, trial_clock) as rec:
            overt_flip = screen.run_overt_cue(
                trial_clock, overt_at, trg.OVERT_CUE_CODES[current_word],
                until=overt_at + OVERT_GUARD_S + OVERT_WINDOW_S + 0.05)
    audio = rec.window(overt_flip + OVERT_GUARD_S, OVERT_WINDOW_S)

    # --- Feedback slot: unconditional, fixed duration, every trial ---
    # The clock starts the instant the recording ended, so recognition and
    # display share one fixed budget and the post-overt tail is identical on
    # every trial regardless of verdict, phase or message length.
    slot_clock = core.Clock()
    result = classify_overt(audio, current_word)
    if result.get('pred'):
        confusions.append((current_word, result['pred']))
    # pa/ka-style leniency is for the display only; the log keeps the truth.
    shown_verdict = ('MATCH' if result.get('interchangeable')
                     else result['verdict'])
    shown = feedback.run(slot_clock, trial_label, shown_verdict,
                         {'onset_ms': ((result.get('onset_s') or 0.0)
                                       + OVERT_GUARD_S) * 1000.0
                                      if result.get('onset_s') is not None
                                      else None,
                          'clipped_frac': result.get('clipped_frac') or 0.0,
                          'snr_db': result.get('snr_db')})

    # A confidently-matched burst becomes an extra template for that word,
    # so the class keeps getting more representative as the session runs.
    # The audio goes to `adopted/`, a sibling of `enrollment/`, so harvested
    # samples are never mixed with the prompted ground-truth ones.
    if matcher is not None and matcher.adopt_last(current_word, result):
        try:
            with open(paths.adopted_wav(trial_label, current_word), 'wb') as fh:
                fh.write(audio.get_wav_data(convert_rate=sf.FEATURE_RATE,
                                            convert_width=2))
        except Exception as e:
            print(f"  [adopt] could not save the wav: {e}")
        n_now = len(matcher.cal.templates[current_word])
        print(f"  [adopt] {current_word}: margin {result['margin']:.2f} "
              f"-> {n_now} templates "
              f"({matcher.adopted[current_word]}/{enroll.ADOPT_MAX_PER_CLASS})")

    if trial_logger is not None:
        trial_logger.log(trial_label, result, shown=shown, block=block,
                         onset_offset_s=OVERT_GUARD_S, condition='task',
                         presentation_id=pid, cue_times=onsets,
                         cue_jitters=jitters, cue_flip_times=cue_flips,
                         overt_cue_time=overt_flip)
    print(f"Trial {trial_label}  {current_word}  {result['verdict']}"
          f"{' (interchangeable)' if result.get('interchangeable') else ''}"
          f" -> shown {shown['displayed_verdict']}"
          f"  timing={shown['timing_outcome']}"
          f"  +{shown['points_awarded']}  streak {shown['streak_at_trial']}")

    # Didn't match? Let them hear how they said it in training. After the
    # feedback guard, so the analysed epochs are untouched.
    if REFERENCE_PLAYBACK and shown_verdict in ('MISMATCH', 'LOW_CONFIDENCE'):
        play_reference(current_word)
    return result


def run_trials(trials, block='main'):
    class_seen = {}          # word -> how many times presented so far
    rests_done = 0           # rest trials delivered, for the REST_TARGET_MIN floor

    for idx, current_word in enumerate(trials):
        trial_label = idx + 1
        class_seen[current_word] = class_seen.get(current_word, 0) + 1
        run_task_trial(current_word, trial_label, block)

        # Two keypress breaks, at a third and two thirds through. Untimed on
        # purpose -- the session waits for the participant, not the clock.
        if feedback.is_break_point(trial_label) and trial_label < len(trials):
            print(f"  [break] after trial {trial_label} - waiting for a key")
            feedback.run_break(trial_label)

        screen.show_fixation()
        # --- Rest: an experimental CONDITION, not a pause ---
        # Held back until every class has been presented
        # REST_MIN_TRIALS_PER_CLASS times, so the participant has met every word
        # before rests start breaking the task up.
        rest_unlocked = all(class_seen.get(w, 0) >= REST_MIN_TRIALS_PER_CLASS
                            for w in words)
        # Behind schedule for REST_TARGET_MIN? Stop rolling dice and take it.
        trials_left = len(trials) - trial_label
        still_needed = REST_TARGET_MIN - rests_done
        must_rest = rest_unlocked and still_needed >= trials_left
        if rest_unlocked and (must_rest or random.random() < REST_PROBABILITY):
            rests_done += 1
            run_cue_only_trial(None, 'rest', trial_label, block)
            print(f"  [rest {rests_done}]"
                  + ("  (forced: behind the target)" if must_rest else ""))


def run_passive_block():
    """Passive viewing: task trials up to cue 5, told not to imagine."""
    print(f"[passive] {len(passive_list)} trials")
    instruction_screen(PASSIVE_INSTRUCTION)
    for i, word in enumerate(passive_list, start=1):
        run_cue_only_trial(word, 'passive', i, 'passive')
        print(f"Passive {i}/{len(passive_list)}  {word}")


def print_confusion_matrix():
    """Prompted (rows) vs predicted (columns), for the pilot pa/ka check."""
    if not confusions:
        return
    cols = list(words)
    print("\nConfusion matrix (rows = prompted, columns = predicted):")
    print(" " * 11 + "".join(f"{c[:9]:>10}" for c in cols))
    for r in words:
        counts = [sum(1 for p, q in confusions if p == r and q == c)
                  for c in cols]
        print(f"{r[:10]:<11}" + "".join(f"{n:>10}" for n in counts))
    pk = sum(1 for p, q in confusions if {p, q} == {'pa', 'ka'})
    n = sum(1 for p, _ in confusions if p in ('pa', 'ka'))
    if n:
        print(f"pa<->ka confusions: {pk}/{n} of pa/ka trials. If frequent, set "
              "enroll.FEEDBACK_INTERCHANGEABLE = (('pa', 'ka'),)")


# --- 5. Welcome, calibration, enrollment ---
# Order matters and is not arbitrary:
#   welcome/keypress -> streamer.start() -> adjust_for_ambient_noise()
#     -> tone latency -> word introduction -> ENROLLMENT -> [passive block] -> task block
#     -> [passive block]
# `adjust_for_ambient_noise` runs before enrollment so the energy gates have a
# meaningful floor to compare against, and `streamer.start()` runs before it so
# the enrollment speech also lands in the continuous C920 recording — with the
# ENROLL_CODES triggers that gives ~30 cleanly-marked overt productions per
# session as a bonus overt-speech dataset.
aborted = False
try:
    welcome_stim.draw()
    brain_icon.draw()
    press_key_stim.draw()
    win.flip()

    # Nothing happens until the experimenter/participant presses a key.
    keys = event.waitKeys()
    if 'escape' in keys:
        raise AbortExperiment('escape at the welcome screen')

    welcome_stim.draw()
    brain_icon.draw()
    win.flip()
    if streamer is not None:
        streamer.start()

    with mic as source:
        recognizer.adjust_for_ambient_noise(source, duration=4)
    # energy_threshold lives in the int16 RMS domain audioop.rms() returns;
    # the feature code works in floats, so convert once here.
    ambient_floor_rms = recognizer.energy_threshold / sf.INT16_FULL_SCALE
    print(f"Ambient floor: energy_threshold={recognizer.energy_threshold:.1f} "
          f"(rms {ambient_floor_rms:.5f})")

    # Tone output latency, measured not assumed: psychopy's play() returns well
    # before the sound is audible. The alerting tone is started this much early
    # so it is heard at t = 0, and the same tone is the fiducial that aligns the
    # LSL audio with the triggers. Cues are visual and need no correction.
    class_stim.text = "calibrating audio timing\nstay quiet"
    class_stim.height = 0.05
    class_stim.draw()
    win.flip()
    measured = enroll.measure_audio_latency(mic, recognizer, tone)
    if measured is None or not (0.0 <= measured <= 1.5):
        print(f"[latency] measurement failed or implausible ({measured}); "
              f"using {enroll.AUDIO_LATENCY_FALLBACK_S}s. If the participant is "
              "on headphones the mic cannot hear the tone -- set "
              "enroll.AUDIO_LATENCY_S by hand.")
        enroll.AUDIO_LATENCY_S = enroll.AUDIO_LATENCY_FALLBACK_S
    else:
        enroll.AUDIO_LATENCY_S = measured
    print(f"[latency] tone audible +{enroll.AUDIO_LATENCY_S * 1000:.0f} ms "
          "after play(); it is started that much early")

    wait_secs(1.0)

    # --- 5a. Introduce the items and how they sound ---
    # Before training, so the nonword and the short syllables are produced the
    # same way from the first recording on.
    introduce_words()

    # --- 5b. Enrollment ---
    enroll_ctx = enroll.EnrollmentContext(
        win=win, class_stim=class_stim, screen=screen, mic=mic,
        recognizer=recognizer, send_trigger=send_trigger, clock=trial_clock,
        rng=rng)

    if RUN_ENROLLMENT:
        enroll.run_enrollment(
            enroll_ctx, words, paths,
            meta={'experimenter': EXPERIMENTER,
                  'mic_name': mic_name,
                  'mic_index': mic_index},
            floor_rms=ambient_floor_rms, rng=rng,
            # The probe must be captured on the timing the real trials use.
            probe_window_s=OVERT_WINDOW_S, practice_word=PRACTICE_WORD)
    else:
        print("[enrollment] SKIPPED at the experimenter's request.")

    # If the templates cannot be loaded the session still runs, in timing-only
    # mode: identity is always accepted and the timing score still works. The
    # warning goes to the console, never to the participant's screen.
    try:
        calibration = enroll.load_calibration(
            enroll.DATA_ROOT, SUBJECT_ID, SESSION,
            mode=enroll.USE_TEMPLATES_FROM)
        print(f"[classifier] {calibration.describe()}")
    except Exception as exc:
        calibration = None
        print("\n" + "!" * 62)
        print(f"  NO USABLE TEMPLATES ({exc})")
        print("  RUNNING IN TIMING-ONLY MODE: identity always accepted,")
        print("  response timing still scored. The saved audio is unaffected.")
        print("!" * 62 + "\n")

    # Templates from a different microphone are not comparable to bursts from
    # this one. Refuse rather than run a whole session of meaningless verdicts.
    if calibration is not None:
        stale = {ses: mic for ses, mic in getattr(calibration, 'mics', {}).items()
                 if mic and mic_name.lower() not in mic.lower()}
        if stale:
            print("\n" + "!" * 62)
            print("  TEMPLATES WERE RECORDED ON A DIFFERENT MICROPHONE")
            for ses, mic in sorted(stale.items()):
                print(f"    {ses}: enrolled on '{mic}', now capturing on "
                      f"'{mic_name}'")
            print("  Re-run enrollment for this subject (tick run_enrollment).")
            print("  Continuing in TIMING-ONLY mode instead.")
            print("!" * 62 + "\n")
            calibration = None

    if calibration is not None and (not RUN_ENROLLMENT
                                    or calibration.sources != [paths.ses]):
        # Loudly on screen as well as in the console: running a session against
        # another day's templates is a decision, not an accident.
        warning = ("USING TEMPLATES FROM %s\n(this session: %s)"
                   % (", ".join(calibration.sources), paths.ses))
        print("\n" + "!" * 62 + f"\n  {warning}\n" + "!" * 62 + "\n")
        class_stim.text = warning
        class_stim.height = 0.05
        class_stim.color = 'orange'
        clock = core.Clock()
        while clock.getTime() < 4.0:
            check_abort()
            class_stim.draw()
            win.flip()
        class_stim.color = 'white'

    matcher = (enroll.PromptMatcher(calibration, ambient_floor_rms)
               if calibration is not None else None)
    if calibration is not None and REFERENCE_PLAYBACK:
        # One WAV per word, chosen as the medoid of that class -- see
        # pick_reference_wavs for why this is not an average.
        try:
            ref_paths = enroll.SessionPaths(enroll.DATA_ROOT, SUBJECT_ID,
                                            int(calibration.sources[-1].split('-')[1]))
            reference_wavs = enroll.pick_reference_wavs(
                ref_paths, enroll._read_manifest(ref_paths.manifest_path))
            print(f"[reference] playback clips: "
                  f"{ {w: os.path.basename(p) for w, p in reference_wavs.items()} }")
        except Exception as e:
            print(f"[reference] no playback clips ({e}); continuing without")
            reference_wavs = {}
    trial_logger = enroll.TrialLogger(paths)
    feedback = fb.FeedbackStage(win, send_trigger, paths,
                                trials_total=len(trial_list),
                                timing_only=calibration is None)

    # --- 5c. Hand back to the experimenter before the real thing starts ---
    class_stim.text = ("training complete\n\n"
                       "press any key to start the experiment")
    class_stim.height = 0.055
    class_stim.draw()
    win.flip()
    if 'escape' in (event.waitKeys() or []):
        raise AbortExperiment('escape before the main experiment')

    # Passive viewing goes before or after the whole task block, never inside
    # it, so the task instruction is never interrupted.
    passive_at = _passive_position()
    print(f"[passive] block position: {passive_at}")
    if passive_at == 'first':
        run_passive_block()

    # --- 5d. Task instruction and countdown ---
    instruction_screen(TASK_INSTRUCTION)
    for i in ['3', '2', '1']:
        count_stim.text = i
        count_stim.draw()
        win.flip()
        wait_secs(1.0)
    screen.show_fixation()
    wait_secs(1.0)

    # --- 6. Main Experiment Loop ---
    # One pass, fixed order. Trials are NOT re-queued on the verdict: the list
    # is decided in advance and the recogniser does not touch it, so the design
    # stays balanced regardless of how the classifier performs on the day.
    run_trials(trial_list, block='main')

    if passive_at == 'last':
        run_passive_block()

except AbortExperiment as exc:
    aborted = True
    print(f"\n[ABORT] {exc}")
finally:
    # Always release the audio stream and the trigger port, even on a crash.
    shutdown_hardware()
    if trial_logger is not None:
        trial_logger.close()
    if feedback is not None:
        # Personal best is written even on an abort -- a session that got most
        # of the way through still earned its score.
        totals = feedback.finish()
    else:
        totals = None

# End of Session
print("\n" + "="*30)
print("SESSION ABORTED" if aborted else "SESSION COMPLETE")
print(f"Subject {SUBJECT_ID} | {paths.ses}")
if totals:
    print(f"Points: {totals['points']} | best streak: {totals['best_streak']}")
    print(f"Personal best across sessions: {totals['personal_best']}")
print(f"Trial log: {trial_logger.path if trial_logger else paths.trials_csv}")
print("="*30)
print_confusion_matrix()

win.close()
core.quit()