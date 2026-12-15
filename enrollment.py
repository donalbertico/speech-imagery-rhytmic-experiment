"""Pre-session enrollment stage and the prompt-mismatch detector.

Enrollment collects five prompted overt productions per word per session. Those
reps are the reference templates for the in-task detector, and running them on
the same visual cues as a real trial is the participant's first exposure to the
cue they will later imagine to.

PsychoPy drives everything the participant sees or hears: `gui.Dlg` for the
session bootstrap, the caller's `trial_screen.TrialScreen` for the trial itself
and `core.Clock` for timing. The only non-PsychoPy pieces are the mic capture
(`speech_recognition`, the same headset path the main loop uses) and the feature
maths in `speech_features`.
"""
import csv
import datetime as _dt
import json
import os
import re
import threading
import wave

import numpy as np
import speech_recognition as sr
from psychopy import core, event, gui

import speech_features as sf
import triggers as trg

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
DATA_ROOT = "data"
SUBJECT_PATTERN = re.compile(r"^sub-\d{2}$")
# Near-misses we can confidently repair: "1", "01", "sub1", "sub_7", "SUB-3".
# Repaired values are offered back for confirmation, never applied silently --
# the whole point of the strict pattern is that sub-1 and sub-01 must not both
# become folders.
_SUBJECT_LOOSE = re.compile(r"^(?:sub[-_ ]?)?(\d{1,2})$", re.IGNORECASE)

# One kept recording per cue, so reps per word = the trial's N_COVERT_REPS.
MIN_PASSING_REPS = 3          # below this the word is re-run
MAX_WORD_ATTEMPTS = 2         # the original run plus one retry

# A training trial is a task trial (tone, word, mask, 5 cues, ALOUD, overt cue)
# with the five productions said aloud. The timeline itself lives in the
# script's constants and reaches this module through `ctx.screen`.
#
# Each rep is cut from a continuous recording, starting at the cue's own flip
# time. There is no sound during the cues any more, so no guard is needed to
# keep a beep out of the window: the window starts on the cue.
REP_GUARD_S = 0.0
REP_WINDOW_S = 1.50           # must fit inside the shortest cue interval

# PsychoPy's `play()` returns long before the sound leaves the speakers
# (~500 ms on this rig). Only the alerting tone at t = 0 is affected now; it is
# started this much early so it is heard at t = 0. Measured at session start.
BEEP_HZ = 1760.0              # sound.Sound('A', octave=6): tone and notch filter
AUDIO_LATENCY_S = 0.50        # replaced at startup by measure_audio_latency()
AUDIO_LATENCY_FALLBACK_S = 0.50
MIC_OPEN_ALLOWANCE_S = 0.35   # opening the stream costs ~0.2 s; leave room

TRAINING_INSTRUCTION = ("Each time the cross changes colour,\n"
                        "say the word OUT LOUD once, right away.\n\n"
                        "When ALOUD appears, the next change means\n"
                        "say it out loud once more.")
PROBE_FEEDBACK_S = 4.0
MAX_PROBE_ATTEMPTS = 2        # the original probe plus one retry at the end

# The probe is scored against the word's OWN five reps, not against competing
# classes: right after a word is recorded the others may not exist yet, so there
# is nothing to discriminate against. "Close enough" is measured in units of that
# word's own within-class DTW spread, which makes the bar per-participant and
# per-word instead of an absolute number that would suit one voice and not
# another. A ratio of 1.0 means the probe is as close to the five reps as they
# are to each other.
#
# Measured on the clean recordings, the real probe ratios were 0.51, 0.75, 0.93,
# 0.99, 1.05 and 1.26 (median 0.96). 1.35 accepts all six with headroom; 1.2
# would have failed the 'goodbye' probe and sent a perfectly good production
# back for a retry.
PROBE_ACCEPT_FACTOR = 1.35

# Quality gating
GATE_SNR_DB = 6.0             # voiced RMS must beat the ambient floor by this
GATE_CLIP_FRACTION = 0.001    # 0.1 % of samples at full scale
GATE_MIN_DURATION_S = 0.06
GATE_MAX_DURATION_S = 1.30
# 1760 Hz at the window start this many times above the window's own median
# means a tone reached the recording window. Warned about, never failed: the audio
# is still usable (the notch removes the tone) but a run full of these means the
# guard is mis-sized for this hardware and should be looked at.
BEEP_LEAK_WARN_RATIO = 20.0

# Classifier
USE_TEMPLATES_FROM = "current"   # "current" | "all"
FALLBACK_TIER_BOUNDARIES = [0.45]   # one cut-point per gap between tiers

# Every class is scored; there is no duration gate and, on this hardware, no
# duration prior either.
#
# The original design bucketed the burst by duration and compared it only against
# the two words in that tier. That has a catastrophic failure mode: if the
# duration lands in the wrong tier the correct word is not even a candidate. It
# happened for real -- one subject's 'hello' ran longer than their
# 'photography', so every 'hello' was gated into the long tier and could only
# come back as watermelon or photography.
#
# Duration then survived as a soft prior, but on clean close-talking recordings
# it earns nothing and costs accuracy. Measured leave-one-out over 37 real reps:
#
#     duration weight   accuracy
#              0.00      94.6 %   <- this
#              0.10      91.9 %
#              0.20      91.9 %
#
# The reason is in the durations themselves: across the six words the medians
# span only 1.86x (u 0.47 s, goodbye 0.56, e 0.58, hello 0.59, photography 0.85,
# watermelon 0.86), and 'e' and 'hello' land 10 ms apart. A cue that cannot
# separate the classes can only add noise to a distance that already can.
# DTW is length-sensitive anyway, so length is not being ignored -- it is just
# not being double-counted.
DURATION_PRIOR_WEIGHT = 0.0

# A last-resort sanity check rather than a real discriminator: a burst whose
# length is wildly wrong for the word it otherwise matched is downgraded to
# LOW_CONFIDENCE. Expressed in standard deviations of that class's own
# log-duration spread, so a consistently-produced word is held to a tighter band.
# 3.0 was measured to cost nothing (91.9 % high-confidence, same as disabling
# it), while 2.5 started rejecting good productions (89.2 %).
DURATION_AGREE_Z = 3.0

# Pairs the participant is never told they confused. FEEDBACK ONLY: the true
# verdict and predicted word are logged unchanged, the row is flagged
# `interchangeable`, and the burst is not adopted as a template.
#
# Empty by default. pa and ka are short CV syllables that MFCC + DTW may not
# separate; if the pilot confusion matrix (printed at session end) shows that
# they are frequently confused, set this to (("pa", "ka"),).
FEEDBACK_INTERCHANGEABLE = ()

# Winner must beat the runner-up by this ratio to be called a MATCH; below it
# the trial is LOW_CONFIDENCE rather than a guess. Measured on clean recordings
# (37 reps, leave-one-out, vowel-merged), the accuracy is flat at 94.6 % across
# this whole range and only the confident FRACTION moves:
#
#     margin >=   high-confidence & correct
#         1.02          91.9 %
#         1.05          89.2 %
#         1.10          89.2 %
#         1.12          (was here -- with the old duration prior this rejected
#                        nearly everything, which is why every trial came back
#                        LOW_CONFIDENCE)
#
# 1.05 keeps a real gap over the runner-up without costing coverage; the median
# margin on correct trials is 1.53, so a correct answer clears it comfortably.
MATCH_MARGIN_RATIO = 1.05

# Calling a trial a MISTAKE is held to a stricter bar than calling it a match,
# because a mistake both penalises the participant and, in the training stage,
# sends the word back for a retry. A trial that clears MATCH_MARGIN_RATIO but
# not this one is reported LOW_CONFIDENCE: not right, but not confidently wrong.
#
# Measured on clean recordings by scoring every rep against every possible
# prompt (222 pairs: 50 correctly prompted, 172 genuine mismatches):
#
#     margin >=   false accusations   mismatches caught
#         1.05          4.0 %              92.4 %
#         1.10          4.0 %              92.4 %
#         1.15          0.0 %              88.4 %   <- this
#         1.18          0.0 %              85.5 %
#         1.25          0.0 %              77.9 %
#
# 1.15 is the first point with no false accusations, and every stricter value
# only loses genuine catches.
MISMATCH_MARGIN_RATIO = 1.15

# --- In-task template adoption -------------------------------------------
# A burst the classifier matched with room to spare is a free extra example of
# that word, recorded under real task conditions rather than the calm of
# enrollment. Adopting it widens the class without costing the participant
# anything, and the average spectrum of a class gets more representative as more
# genuine productions go in.
#
# Two limits, both measured rather than guessed:
#
#   ADOPT_MIN_MARGIN -- only take bursts well clear of the MATCH bar. The median
#       margin on correct trials is 1.53, so 1.50 keeps roughly the better half
#       and stays far above MISMATCH_MARGIN_RATIO (1.15). A wrongly adopted
#       template is worse than no template: it pollutes the class permanently
#       and there is no retry, unlike enrollment.
#
#   ADOPT_MAX_PER_CLASS -- 6, doubling the enrollment set to 12. This is a
#       compute limit, not a quality one. Timed on real recordings, classifying
#       against N templates per class costs (p90):
#           6/class  = 36 comparisons  0.12 s
#          12/class  = 72 comparisons  0.21 s   <- still inside the budget
#          18/class  = 108 comparisons 0.32 s   <- over
#       The recognition budget is 0.25 s, and an overrun eats into the feedback
#       display rather than stretching the trial, so 12 is where it stops.
#       Accuracy was still improving at the largest template count the
#       enrollment data could measure (2->4 per class: 91.1 % -> 95.8 %), so
#       this cap is set by time, not by a measured ceiling.
ADOPT_MIN_MARGIN = 1.50
ADOPT_MAX_PER_CLASS = 6

# Which words share a duration tier. Reported in the log for analysis and used
# to keep tier-mates adjacent in the training order; it gates nothing.
TIERS = {
    "short": ["pa", "ka", "tea"],
    "long": ["passenger", "catalogue", "teelomick"],
}
TIER_ORDER = ["short", "long"]
# Words whose F2 is measured and logged. Empty: no class is a bare vowel now.
VOWELS = ()

# Codes come from the shared table, so training epochs can never share a code
# with task or feedback events.
ENROLL_CODES = dict(trg.TRAINING_REP_CODES)       # paced spoken repetitions
PROBE_CODES = dict(trg.TRAINING_CHECK_CODES)      # final spoken check
ENROLL_WARMUP_CODE = trg.PRACTICE_CODE            # practice word; not enrolled


class AbortExperiment(Exception):
    """Raised on escape so the caller can shut hardware down cleanly."""


# --------------------------------------------------------------------------
# Escape-aware waiting
# --------------------------------------------------------------------------
def check_abort():
    """Raise AbortExperiment if escape has been pressed."""
    if event.getKeys(keyList=["escape"]):
        raise AbortExperiment("escape pressed")


def wait_until(clock, target_s, draw=None, win=None):
    """Block until `clock` reaches `target_s`, polling for escape throughout.

    Sleeps while there is time to spare and spins over the last 50 ms, so beep
    onsets keep their timing without burning CPU for the whole interval.
    """
    while True:
        remaining = target_s - clock.getTime()
        if remaining <= 0:
            return
        check_abort()
        if draw is not None:
            draw()
            win.flip()
        elif remaining > 0.05:
            core.wait(min(0.02, remaining - 0.04), 0)


def wait_secs(secs, draw=None, win=None):
    """`core.wait` with escape polling."""
    wait_until(core.Clock(), secs, draw=draw, win=win)


def realised_record_s(duration_s, chunk, rate):
    """Seconds `Recognizer.record` will actually consume for `duration_s`.

    `record` reads whole CHUNKs and stops on the first one that takes it past
    the request, so the realised length is quantised upward. The manifest stores
    these values rather than the requested ones.
    """
    per_chunk = float(chunk) / float(rate)
    n_chunks = int(duration_s / per_chunk) + 1
    return n_chunks * per_chunk


# --------------------------------------------------------------------------
# Session bootstrap
# --------------------------------------------------------------------------
class SessionPaths:
    """The BIDS-ish folder tree for one subject/session."""

    def __init__(self, data_root, subject_id, session):
        self.data_root = data_root
        self.subject_id = subject_id
        self.session = int(session)
        self.ses = "ses-%02d" % self.session
        self.subject_dir = os.path.join(data_root, subject_id)
        self.enrollment_dir = os.path.join(self.subject_dir, "enrollment", self.ses)
        self.adopted_dir = os.path.join(self.subject_dir, "adopted", self.ses)
        self.logs_dir = os.path.join(self.subject_dir, "logs")

    @property
    def stem(self):
        return "%s_%s" % (self.subject_id, self.ses)

    @property
    def manifest_path(self):
        return os.path.join(self.enrollment_dir,
                            "%s_enrollment-manifest.json" % self.stem)

    @property
    def features_path(self):
        return os.path.join(self.enrollment_dir,
                            "%s_enrollment-features.npz" % self.stem)

    @property
    def trials_csv(self):
        return os.path.join(self.logs_dir, "%s_trials.csv" % self.stem)

    def rep_wav(self, word, rep):
        return os.path.join(self.enrollment_dir,
                            "%s_word-%s_rep-%02d.wav" % (self.stem, word, rep))

    def adopted_wav(self, trial, word):
        """An in-task burst kept as an extra template.

        A sibling of `enrollment/`, never mixed with it: only the prompted
        enrollment reps are ground-truth-labelled, and keeping the two apart is
        structural rather than a naming convention someone forgets.
        """
        return os.path.join(self.adopted_dir,
                            "%s_trial-%03d_word-%s.wav" % (self.stem, trial, word))

    def make_dirs(self):
        # `adopted/` is created empty on purpose: in-task adaptive adoption will
        # write here, and keeping it a sibling of `enrollment/` makes the
        # separation between prompted (ground-truth) and harvested audio
        # structural rather than a naming convention someone forgets.
        for d in (self.enrollment_dir, self.adopted_dir, self.logs_dir):
            os.makedirs(d, exist_ok=True)


def _session_dirs(subject_dir):
    """Existing ses-XX folder names under <subject>/enrollment, sorted."""
    enroll_root = os.path.join(subject_dir, "enrollment")
    if not os.path.isdir(enroll_root):
        return []
    return sorted(d for d in os.listdir(enroll_root)
                  if re.match(r"^ses-\d{2}$", d)
                  and os.path.isdir(os.path.join(enroll_root, d)))


def _propose_session(data_root, subject_id):
    return len(_session_dirs(os.path.join(data_root, subject_id))) + 1


def _normalise_subject(raw):
    """Canonical 'sub-NN' for a repairable near-miss, else None."""
    match = _SUBJECT_LOOSE.match(str(raw).strip())
    if not match:
        return None
    return "sub-%02d" % int(match.group(1))


def _default_subject(data_root):
    """Highest existing sub-XX, so a repeat visit does not start from sub-01."""
    if not os.path.isdir(data_root):
        return "sub-01"
    subs = sorted(d for d in os.listdir(data_root) if SUBJECT_PATTERN.match(d))
    return subs[-1] if subs else "sub-01"


def session_dialog(data_root=DATA_ROOT):
    """PsychoPy dialog for subject / session / experimenter / run_enrollment.

    Session is auto-proposed from the number of existing session folders but
    stays editable: if session 1 crashes and is restarted, auto-incrementing
    would label the re-run as session 2 and silently split one session's data
    across two folders.

    Built on `gui.Dlg`, not `gui.DlgFromDict`. On the Qt backend (which is what
    loads whenever PyQt5 is importable) `DlgFromDict` overrides `show()` and
    never sets `.OK`, so there is no way to tell OK from Cancel -- reading
    `dlg.OK` raises AttributeError. `Dlg.show()` sets `.OK` and returns the
    field values in the order they were added.
    """
    subject = _default_subject(data_root)
    proposed = _propose_session(data_root, subject)
    values = {
        "subject_id": subject,
        "session": proposed,
        "experimenter": "",
        # Only the first session enrolls; later sessions reuse those templates
        # unless the experimenter deliberately ticks this back on.
        "run_enrollment": proposed == 1,
    }
    note = ""
    proposed_for = values["subject_id"]

    while True:
        dlg = gui.Dlg(title="Session setup")
        # In the BODY, not just the title bar: a rejected form re-opens looking
        # identical, and a title-bar-only explanation reads as "OK is broken".
        if note:
            dlg.addText(note, color="red")
        dlg.addText("subject_id: sub-01 ... sub-99   "
                    "(typing just '1' is fine, it becomes sub-01)")
        dlg.addField("subject_id", values["subject_id"])
        # As a string, NOT an int. psychopy types each field from its initial
        # value and re-coerces on every keystroke, so an int field runs int("")
        # the moment the box is empty mid-edit -- which it always is while you
        # retype the number -- and logs a scary (harmless) error each time.
        # Parsing happens below anyway.
        dlg.addField("session", str(values["session"]))
        dlg.addField("experimenter", values["experimenter"])
        dlg.addField("run_enrollment", values["run_enrollment"])
        data = dlg.show()
        if not getattr(dlg, "OK", False) or data is None:
            raise AbortExperiment("session dialog cancelled")

        # Untouched fields come back as their original type, edited ones as
        # strings, so normalise everything through str().
        subject_id = str(data[0]).strip()
        raw_session = str(data[1]).strip()
        values["subject_id"] = subject_id
        values["session"] = raw_session
        values["experimenter"] = str(data[2]).strip()
        values["run_enrollment"] = bool(data[3])

        problems = []
        if not SUBJECT_PATTERN.match(subject_id):
            suggestion = _normalise_subject(subject_id)
            if suggestion:
                values["subject_id"] = suggestion
                problems.append("'%s' corrected to '%s' -- press OK to accept"
                                % (subject_id, suggestion))
            else:
                problems.append("'%s' is not a valid subject_id: use 'sub-' "
                                "plus two digits, e.g. sub-01" % subject_id)
        try:
            session = int(float(raw_session))
            if session < 1:
                raise ValueError
        except (TypeError, ValueError):
            session = None
            problems.append("session must be a positive whole number")

        if problems:
            note = "; ".join(problems)
            continue

        values["session"] = session

        # The subject was changed after the dialog opened, so the proposal on
        # screen belonged to a different subject. Re-show ONCE with the right
        # one -- but only if it actually disagrees with what was typed, so
        # confirming an already-correct form does not bounce the dialog back.
        proposal = _propose_session(data_root, subject_id)
        if subject_id != proposed_for and session != proposal:
            proposed_for = subject_id
            values["session"] = proposal
            values["run_enrollment"] = proposal == 1
            note = ("session %d proposed for %s (edit if this is a re-run)"
                    % (proposal, subject_id))
            continue
        break

    info = dict(values)

    paths = SessionPaths(data_root, info["subject_id"], info["session"])
    existing = _session_dirs(paths.subject_dir)
    subject_existed = os.path.isdir(paths.subject_dir)
    paths.make_dirs()

    if subject_existed:
        print("\n" + "=" * 62)
        print("  EXISTING SUBJECT: %s" % info["subject_id"])
        print("  prior session folders found: %d  (%s)"
              % (len(existing), ", ".join(existing) if existing else "none"))
        print("  this run will be recorded as: %s" % paths.ses)
        if paths.ses in existing:
            print("  !! %s ALREADY EXISTS -- its enrollment files will be"
                  " overwritten" % paths.ses)
        print("  confirm this is correct before continuing.")
        print("=" * 62 + "\n")
    else:
        print("\nNew subject %s -> %s\n" % (info["subject_id"], paths.subject_dir))

    return info, paths


# --------------------------------------------------------------------------
# Enrollment block
# --------------------------------------------------------------------------
class EnrollmentContext:
    """Everything the enrollment block borrows from the main script.

    Passing the caller's own `TrialScreen` is deliberate: the participant must
    see the same cross, word rendering, mask and cue, and hear the same tone,
    as they will during the real trials.
    """

    def __init__(self, win, class_stim, screen, mic, recognizer, send_trigger,
                 clock=None, rng=None):
        self.win = win
        self.class_stim = class_stim
        self.screen = screen
        self.mic = mic
        self.recognizer = recognizer
        self.send_trigger = send_trigger
        self.clock = clock or core.Clock()
        self.rng = rng


def _message(ctx, text, secs, colour="white", height=0.06):
    ctx.class_stim.text = text
    ctx.class_stim.height = height
    ctx.class_stim.color = colour
    clock = core.Clock()
    while clock.getTime() < secs:
        check_abort()
        ctx.class_stim.draw()
        ctx.win.flip()
    ctx.class_stim.color = "white"


def wait_for_enter(win, stim, text, height=0.045,
                   footer="press ENTER or SPACE to continue"):
    """Show `text` until Enter or Space is pressed (Escape aborts)."""
    stim.text = text + ("\n\n" + footer if footer else "")
    stim.height = height
    stim.color = "white"
    stim.draw()
    win.flip()
    event.clearEvents()
    keys = event.waitKeys(keyList=["return", "num_enter", "space", "escape"]) or []
    if "escape" in keys:
        raise AbortExperiment("escape at an instruction screen")


def drain_until(source, clock, deadline_s):
    """Discard buffered audio until `deadline_s`, leaving the read position live.

    Driven by the clock rather than by `record(duration=...)`, because a
    fixed-length read consumes *buffered* audio and can return well before
    `deadline_s` of wall clock has passed. Overshoot is bounded by one chunk.
    """
    while clock.getTime() < deadline_s:
        source.stream.read(source.CHUNK)


class ClockedRecorder:
    """Read an open microphone on a background thread, stamping every chunk.

    The cue has to revert 800 ms after onset while the participant is speaking,
    so the screen must keep flipping during the recording -- which a blocking
    `recognizer.record()` cannot allow. Instead this thread reads the stream
    continuously and stamps each chunk with `clock` as it arrives; afterwards
    `window()` cuts out exactly the span that started at a cue's flip time.

    Each chunk is taken to end when its read returned. The stream is opened
    fresh just before, so there is no backlog and that holds to within a chunk
    (16 ms at 256 frames).
    """

    def __init__(self, source, clock):
        self.source = source
        self.clock = clock
        self.rate = source.SAMPLE_RATE
        self.width = source.SAMPLE_WIDTH
        self.chunks = []          # (end time on `clock`, raw bytes)
        self._stop = threading.Event()
        self._thread = None
        self.error = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()
        return False

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        try:
            while not self._stop.is_set():
                data = self.source.stream.read(self.source.CHUNK)
                self.chunks.append((self.clock.getTime(), data))
        except Exception as e:      # reported by window(), never raised here
            self.error = e

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def window(self, start_s, duration_s):
        """`sr.AudioData` for [start_s, start_s + duration_s) on the clock."""
        if self.error is not None:
            print("[recorder] capture error: %s" % self.error)
        end_s = start_s + duration_s
        out = bytearray()
        for t_end, data in self.chunks:
            n = len(data) // self.width
            t_start = t_end - n / float(self.rate)
            if t_end <= start_s or t_start >= end_s:
                continue
            i0 = max(0, int(round((start_s - t_start) * self.rate)))
            i1 = min(n, int(round((end_s - t_start) * self.rate)))
            out += data[i0 * self.width:i1 * self.width]
        return sr.AudioData(bytes(out), self.rate, self.width)


def tone_onset(x, rate, hz=BEEP_HZ, frame_s=0.01, factor=6.0):
    """Time of the first frame dominated by `hz`, or None. Used to find the tone."""
    n = max(8, int(frame_s * rate))
    kernel = np.exp(-2j * np.pi * hz * np.arange(n) / rate) * np.hanning(n)
    mags = np.array([abs(np.dot(x[i:i + n], kernel)) / n
                     for i in range(0, len(x) - n, n)])
    if mags.size < 4:
        return None
    floor = float(np.median(mags))
    threshold = max(factor * floor, 1e-4)
    hits = np.flatnonzero(mags > threshold)
    return float(hits[0] * n / rate) if hits.size else None


def measure_audio_latency(mic, recognizer, tone, repeats=3, record_s=1.2,
                          guard_s=0.15):
    """Seconds from `tone.play()` until the tone reaches the mic stream.

    Measured rather than assumed, because it depends on the audio backend, the
    device and the buffer size. The trial tone is started this much early so it
    is heard at t = 0, and the same tone is the LSL audio fiducial, so this
    number is also what aligns the C920 recording with the triggers. The mic is
    drained to live first so sample 0 of the recording corresponds to the
    moment play() was called.

    Requires the microphone to hear the speakers. With headphones on, or the
    volume down, it will fail and the caller should fall back to the constant.
    """
    lags = []
    try:
        with mic as source:
            clock = core.Clock()
            for k in range(repeats):
                t_target = 0.6 + k * 2.0
                wait_until(clock, t_target)
                tone.stop()
                tone.play()
                t_play = clock.getTime()
                drain_until(source, clock, t_target + guard_s)
                t_open = clock.getTime()
                audio = recognizer.record(source, duration=record_s)

                x, rate = sf.audiodata_to_float(audio, rate=sf.FEATURE_RATE)
                onset = tone_onset(x, rate)
                if onset is not None:
                    lags.append((t_open - t_play) + onset)
    except Exception as e:
        print("[latency] capture failed: %s" % e)
        return None

    if not lags:
        return None
    lag = float(np.median(lags))
    print("[latency] tone heard %.0f ms after play() %s"
          % (lag * 1000, ["%.0f" % (v * 1000) for v in lags]))
    return lag


def _capture_word(ctx, word, rep_code, cue_log=None):
    """The covert half of a task trial, said aloud. Returns [AudioData, ...].

    Tone, word, mask, then the five jittered cues, exactly as in a task trial;
    the participant says the word aloud at each cue. The mic is opened in the
    fixation gap before cue 1 and read continuously, and each rep is cut from
    the cue's own flip time.
    """
    screen, clock = ctx.screen, ctx.clock
    screen.begin(clock)
    screen.show_word(clock, word, None)
    onsets, jitters = screen.cue_schedule(ctx.rng)

    with ctx.mic as source:
        with ClockedRecorder(source, clock) as rec:
            flips = screen.run_cues(clock, onsets, rep_code,
                                    until=onsets[-1] + REP_WINDOW_S + 0.05)
    if cue_log is not None:
        cue_log.update({"cue_times": [round(t, 4) for t in onsets],
                        "cue_jitters": [round(j, 4) for j in jitters],
                        "cue_flip_times": [round(t, 4) for t in flips]})
    return [rec.window(t + REP_GUARD_S, REP_WINDOW_S) for t in flips], onsets


def _run_probe(ctx, word, code, window_s, last_cue_s=None):
    """One overt production, staged exactly like the task's overt phase.

    Inline (after `_capture_word`), the ALOUD prompt follows the last cue by
    PROMPT_DELAY, as in a task trial. Standalone (a retry), the trial starts
    afresh with the tone, word and mask, and the prompt takes the slot of the
    first cue, so the participant always sees the word before saying it.
    """
    screen, clock, t = ctx.screen, ctx.clock, ctx.screen.t
    if last_cue_s is None:
        screen.begin(clock)
        screen.show_word(clock, word, None)
        prompt_at = t.first_cue
    else:
        prompt_at = last_cue_s + t.prompt_delay
    screen.show_prompt(clock, prompt_at)
    overt_at = prompt_at + t.overt_delay

    with ctx.mic as source:
        with ClockedRecorder(source, clock) as rec:
            flip = screen.run_overt_cue(clock, overt_at, code,
                                        until=overt_at + window_s + 0.05)
    return rec.window(flip + REP_GUARD_S, window_s)


def _practice_trial(ctx, word, window_s):
    """One full training trial on a non-stimulus word. Nothing is enrolled.

    Training is the participant's first exposure to the cue, so they get one
    go before any of the six classes is recorded.
    """
    _, onsets = _capture_word(ctx, word, ENROLL_WARMUP_CODE)
    _run_probe(ctx, word, ENROLL_WARMUP_CODE, window_s, last_cue_s=onsets[-1])
    _message(ctx, "that was a practice\nnow the real ones", 4.0, height=0.055)


def self_match_score(templates, features):
    """How well `features` matches a class's own templates.

    Returns (nearest_distance, within_class_spread, ratio). The ratio is the
    scored quantity: 1.0 means the probe is as close to the templates as they
    are to each other, so it needs no absolute threshold. Any element is None
    when there is not enough material to compute it.
    """
    if not templates or features is None or features.shape[0] < 2:
        return None, None, None

    nearest = min(sf.dtw_distance(features, t) for t in templates)
    if len(templates) < 2:
        return nearest, None, None

    within = [sf.dtw_distance(templates[i], templates[j])
              for i in range(len(templates))
              for j in range(i + 1, len(templates))]
    spread = float(np.median(within))
    if spread <= 0:
        return nearest, spread, None
    return nearest, spread, nearest / spread


def _score_probe(audio, word, templates, floor_rms):
    """Gate the probe, then check it against the word's own templates."""
    samples, _ = sf.audiodata_to_float(audio, rate=sf.FEATURE_RATE)
    metrics = _gate_rep(samples, sf.FEATURE_RATE, floor_rms)
    segment = metrics.pop("_segment")

    entry = {"word": word, "source": "probe"}
    entry.update(metrics)
    features = None

    if entry["gate"] != "pass":
        entry["verdict"] = "LOW_MATCH"
        return entry, segment, None

    features = sf.mfcc(segment, sf.FEATURE_RATE)
    nearest, spread, ratio = self_match_score(templates, features)
    entry["dtw_nearest"] = round(nearest, 4) if nearest is not None else None
    entry["dtw_within_class"] = round(spread, 4) if spread is not None else None
    entry["match_ratio"] = round(ratio, 3) if ratio is not None else None

    if ratio is None:
        # Not enough templates to judge; accepting is the lesser error, since
        # rejecting would queue a production we have no evidence against.
        entry["verdict"] = "MATCH"
    else:
        entry["verdict"] = "MATCH" if ratio <= PROBE_ACCEPT_FACTOR else "LOW_MATCH"

    if word in VOWELS and segment.size:
        f2 = sf.estimate_f2(segment, sf.FEATURE_RATE)
        entry["f2_hz"] = round(f2, 1) if f2 else None
    return entry, segment, features


def _gate_rep(samples, rate, floor_rms):
    """Quality-gate one rep at capture time. Returns a metrics dict."""
    segment, duration, bounds = sf.vad_trim(samples, rate, floor_rms=floor_rms)
    full_rms = sf.rms(samples)
    voiced_rms = sf.rms(segment) if segment.size else 0.0
    clipped = sf.clipped_fraction(samples)

    # SNR is referenced to THIS recording's own quiet frames, not to the ambient
    # level measured at startup. Two reasons, both learned the hard way:
    #   * the startup floor is measured on unfiltered audio while the rep is
    #     high-passed, so comparing them under-reports SNR across the board;
    #   * averaging RMS over the whole VAD segment dilutes a short word sitting
    #     in a longer window -- which sank every single 'e' rep (all 10 failed
    #     at 4.4 dB down to -4.2 dB) while the longer words passed at 9-17 dB,
    #     leaving the class with zero usable reps and aborting the session.
    # Comparing loud frames against quiet frames of the same filtered recording
    # is immune to both, and still catches a genuinely silent window (which the
    # VAD has already rejected by then anyway).
    reasons = []
    frames, _ = sf.frame_signal(samples, rate)
    frame_db = sf.frame_rms_db(frames)
    noise_db = float(np.percentile(frame_db, 10))
    if segment.size:
        seg_frames, _ = sf.frame_signal(segment, rate)
        speech_db = float(np.percentile(sf.frame_rms_db(seg_frames), 90))
    else:
        speech_db = noise_db
    snr_db = speech_db - noise_db
    if duration <= 0.0:
        reasons.append("no-speech")
    elif snr_db < GATE_SNR_DB:
        reasons.append("too-quiet")
    if clipped > GATE_CLIP_FRACTION:
        reasons.append("clipped")
    if duration > 0.0 and not (GATE_MIN_DURATION_S <= duration <= GATE_MAX_DURATION_S):
        reasons.append("duration-implausible")

    # Speech apparently starting at the very first frame usually means the beep
    # leaked into the window and the VAD latched onto it, NOT that the
    # participant spoke early -- verified on real recordings, where every such
    # rep had 25-200x the surrounding 1760 Hz energy at the window start and an
    # inflated duration (a full 'goodbye' measured 0.88 s instead of 0.52 s). So
    # the two are reported separately: `beep_leak` is a hardware/timing problem
    # for the experimenter, `onset_s` is behaviour. Neither fails the rep.
    onset_s = bounds[0] / float(rate) if bounds else None
    leak = sf.beep_leak_ratio(samples, rate)

    return {
        "onset_s": round(onset_s, 3) if onset_s is not None else None,
        "beep_leak": round(leak, 1),
        "beep_leaked": bool(leak > BEEP_LEAK_WARN_RATIO),
        "rms": round(full_rms, 5),
        "voiced_rms": round(voiced_rms, 5),
        "snr_db": round(snr_db, 2),
        "clipped_frac": round(clipped, 6),
        "vad_duration_s": round(duration, 3),
        "gate": "pass" if not reasons else "fail",
        "gate_reasons": reasons,
        "_segment": segment,
    }


def _probe_word(ctx, word, paths, manifest, templates, floor_rms, rep_number,
                window_s, attempt, last_cue_s=None):
    """Run one scored probe. True if it matched and became an extra template.

    `last_cue_s` is the last paced cue of the trial this probe ends; None means
    a standalone retry, which restages the tone, word and mask first.

    The WAV is written either way -- a failed probe is exactly the diagnostic
    you want when a class turns out to score badly later.
    """
    audio = _run_probe(ctx, word, PROBE_CODES[word], window_s,
                       last_cue_s=last_cue_s)
    entry, segment, features = _score_probe(audio, word,
                                            templates.get(word, []), floor_rms)
    matched = entry["verdict"] == "MATCH"

    wav_path = paths.rep_wav(word, rep_number)
    with open(wav_path, "wb") as fh:
        fh.write(audio.get_wav_data(convert_rate=sf.FEATURE_RATE,
                                    convert_width=2))
    entry.update({"rep": rep_number, "attempt": attempt,
                  "file": os.path.basename(wav_path)})
    manifest["probes"].append(dict(entry))

    if matched and features is not None:
        # Kept as a genuine template: it is a prompted production of a known
        # word, and it is the only one captured under real trial timing.
        templates.setdefault(word, []).append(features)
        manifest["reps"].append(entry)

    print("  %-12s probe (attempt %d) %s  ratio=%s dur=%.2fs %s"
          % (word, attempt, entry["verdict"], entry.get("match_ratio"),
             entry["vad_duration_s"], ",".join(entry["gate_reasons"])))

    if matched:
        _message(ctx, "that's a good match", PROBE_FEEDBACK_S, colour="lime",
                 height=0.075)
    else:
        _message(ctx, "that one wasn't very close\nwe'll come back to it",
                 PROBE_FEEDBACK_S, colour="orange", height=0.055)
    return matched


def run_enrollment(ctx, words, paths, meta, floor_rms, rng,
                   probe_window_s=REP_WINDOW_S, practice_word=None):
    """Run the training stage. Returns the manifest dict.

    Optionally one practice trial on `practice_word` (not enrolled). Then per
    word: a task-shaped trial with the five cued productions said aloud, ending
    in one scored probe on the overt cue. A probe that matches is kept as a
    sixth template; one that does not is queued and re-probed at the end, by
    which point every class has templates and the classifier is at full
    strength.

    `probe_window_s` comes from the main loop so the probe is captured on the
    same timing the real trials will use.

    Wrapped so that a crash part-way through still writes what was captured:
    the WAVs are already on disk and a partial manifest is more useful than none.
    """
    # Randomised per session so the first word is not always recorded on a cold
    # voice, but with tier-mates adjacent so probes have a competitor early.
    word_order = tier_grouped_order(words, rng)

    chunk = getattr(ctx.mic, "CHUNK", 1024)
    rate = ctx.mic.SAMPLE_RATE
    manifest = {
        "subject_id": paths.subject_id,
        "session": paths.session,
        "datetime": _dt.datetime.now().isoformat(timespec="seconds"),
        "experimenter": meta.get("experimenter", ""),
        "mic": {"name": meta.get("mic_name", ""),
                "device_index": meta.get("mic_index"),
                "sample_rate": rate,
                "chunk": chunk},
        "timing": dict(vars(ctx.screen.t)),
        # Each rep is cut from a continuous recording starting at its cue's
        # flip time, to within one chunk.
        "record_guard_s": REP_GUARD_S,
        "record_window_s": REP_WINDOW_S,
        "guard_method": "cue-flip-window",
        "practice_word": practice_word,
        "ambient_floor_rms": round(floor_rms, 6),
        "audio_latency_s": round(AUDIO_LATENCY_S, 4),
        # What the cached feature arrays were built with, so a later run can
        # tell whether they are still comparable.
        "feature_signature": sf.FEATURE_SIGNATURE,
        "probe_window_s": probe_window_s,
        "word_order": word_order,
        "reps": [],
        "probes": [],
        "training_trials": [],
        "derived": {},
    }

    templates = {}          # word -> [MFCC array, ...] for passing reps only
    retry_queue = []        # (word, rep_number) probes to re-run at the end
    rep_counts = {}
    try:
        wait_for_enter(ctx.win, ctx.class_stim, TRAINING_INSTRUCTION)
        if practice_word:
            _practice_trial(ctx, practice_word, probe_window_s)

        for word in word_order:
            rep_number = 0
            passing = 0
            for attempt in range(1, MAX_WORD_ATTEMPTS + 1):
                if attempt > 1:
                    _message(ctx, "let's do that one again", 3.5, height=0.05,
                             colour="orange")

                cue_log = {"word": word, "attempt": attempt}
                captured, onsets = _capture_word(ctx, word, ENROLL_CODES[word],
                                                 cue_log=cue_log)
                manifest["training_trials"].append(cue_log)

                for audio in captured:
                    rep_number += 1
                    samples, _ = sf.audiodata_to_float(audio, rate=sf.FEATURE_RATE)

                    # The WAV is the primary artefact: the untrimmed window is
                    # stored whether the rep passes or not. A failed rep is
                    # diagnostic, and re-gating offline with better thresholds is
                    # free while re-collecting is not.
                    wav_path = paths.rep_wav(word, rep_number)
                    with open(wav_path, "wb") as fh:
                        fh.write(audio.get_wav_data(convert_rate=sf.FEATURE_RATE,
                                                    convert_width=2))

                    metrics = _gate_rep(samples, sf.FEATURE_RATE, floor_rms)
                    segment = metrics.pop("_segment")
                    entry = {"word": word, "rep": rep_number, "attempt": attempt,
                             "file": os.path.basename(wav_path)}
                    entry.update(metrics)

                    if word in VOWELS and segment.size:
                        f2 = sf.estimate_f2(segment, sf.FEATURE_RATE)
                        entry["f2_hz"] = round(f2, 1) if f2 else None

                    manifest["reps"].append(entry)

                    if entry["gate"] == "pass":
                        passing += 1
                        templates.setdefault(word, []).append(
                            sf.mfcc(segment, sf.FEATURE_RATE))

                    print("  %-12s rep %02d  %s  dur=%.2fs onset=%.2fs "
                          "snr=%.1fdB %s%s"
                          % (word, rep_number, entry["gate"],
                             entry["vad_duration_s"],
                             entry.get("onset_s") or 0.0, entry["snr_db"],
                             ",".join(entry["gate_reasons"]),
                             "  [1760 Hz at the window start - check for "
                             "sound during the cues]"
                             if entry.get("beep_leaked") else ""))

                if passing >= MIN_PASSING_REPS:
                    break

            if passing == 0:
                # Do not start the experiment with an unusable class.
                raise RuntimeError(
                    "enrollment produced zero usable reps for '%s' -- check the "
                    "microphone and re-run" % word)
            if passing < MIN_PASSING_REPS:
                print("[WARN] only %d passing rep(s) for '%s' after %d attempts"
                      % (passing, word, MAX_WORD_ATTEMPTS))

            # --- scored probe: the overt cue that ends the same trial ---
            rep_number += 1
            if _probe_word(ctx, word, paths, manifest, templates, floor_rms,
                           rep_number, probe_window_s, attempt=1,
                           last_cue_s=onsets[-1]):
                rep_counts[word] = rep_number
            else:
                retry_queue.append((word, rep_number))

        # Anything the participant did not match first time comes back here,
        # once every class has been recorded and their voice is warm.
        if retry_queue:
            _message(ctx, "let's go over a few of those again", 4.0, height=0.05,
                     colour="orange")
        for word, rep_number in retry_queue:
            if _probe_word(ctx, word, paths, manifest, templates, floor_rms,
                           rep_number + 1, probe_window_s, attempt=2):
                rep_counts[word] = rep_number + 1

        manifest["derived"] = derive_calibration(manifest["reps"])
        _save_templates(paths.features_path, templates)
        manifest["derived"]["features_file"] = os.path.basename(paths.features_path)
        manifest["derived"]["n_templates"] = {w: len(v) for w, v in templates.items()}
    finally:
        _write_manifest(paths, manifest)

    return manifest


def _write_manifest(paths, manifest):
    with open(paths.manifest_path, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2)
    print("[enrollment] manifest -> %s" % paths.manifest_path)


def _save_templates(path, templates):
    arrays = {}
    for word, mats in templates.items():
        for i, mat in enumerate(mats):
            arrays["%s__%02d" % (word, i)] = mat
    np.savez_compressed(path, **arrays)
    print("[enrollment] templates -> %s" % path)


def _load_templates(path):
    templates = {}
    with np.load(path) as data:
        for key in data.files:
            word = key.rsplit("__", 1)[0]
            templates.setdefault(word, []).append(data[key])
    return templates


# --------------------------------------------------------------------------
# Derived calibration
# --------------------------------------------------------------------------
def tier_grouped_order(words, rng):
    """Shuffle words but keep tier-mates adjacent.

    A probe scores by DTW against the other word in its tier, so whichever of a
    pair is recorded first has no competitor yet. Keeping pairs together means
    only the first of each pair is affected instead of most of the list, and the
    second scores against a full tier immediately.
    """
    remaining = list(words)
    groups = []
    for tier_words in TIERS.values():
        group = [w for w in tier_words if w in remaining]
        if group:
            rng.shuffle(group)
            groups.append(group)
            remaining = [w for w in remaining if w not in group]
    rng.shuffle(groups)
    order = [w for group in groups for w in group]
    rng.shuffle(remaining)          # anything not in a known tier
    return order + remaining


def derive_calibration(rep_entries, verbose=True):
    """Per-participant duration tiers and F2 threshold from passing reps.

    Fixed global thresholds cannot serve a fast talker and a slow talker at the
    same time, and absolute F2 is strongly speaker-dependent — this calibration
    is what makes the tiering and the vowel split work per person.
    """
    passing = [r for r in rep_entries if r.get("gate") == "pass"]

    duration_median = {}
    for word in {r["word"] for r in passing}:
        values = [r["vad_duration_s"] for r in passing if r["word"] == word]
        if values:
            duration_median[word] = round(float(np.median(values)), 3)

    tier_median = {}
    for tier, tier_words in TIERS.items():
        values = [r["vad_duration_s"] for r in passing if r["word"] in tier_words]
        if values:
            tier_median[tier] = float(np.median(values))

    boundaries = list(FALLBACK_TIER_BOUNDARIES)
    if all(t in tier_median for t in TIER_ORDER):
        medians = [tier_median[t] for t in TIER_ORDER]
        candidate = [(lo + hi) / 2.0 for lo, hi in zip(medians, medians[1:])]
        if all(lo < hi for lo, hi in zip(medians, medians[1:])):
            boundaries = [round(c, 3) for c in candidate]
        elif verbose:
            print("[WARN] tier medians are not increasing (%s); falling back to "
                  "global boundaries %s" % (
                      ", ".join("%s=%.2f" % (t, tier_median[t]) for t in TIER_ORDER),
                      FALLBACK_TIER_BOUNDARIES))
    elif verbose:
        print("[WARN] not every tier has passing reps; using global boundaries")

    vowel_f2 = {}
    for vowel in VOWELS:
        values = [r["f2_hz"] for r in passing
                  if r["word"] == vowel and r.get("f2_hz")]
        if values:
            vowel_f2[vowel] = round(float(np.median(values)), 1)

    # Kept for sessions recorded with the old e/u classes; None otherwise.
    f2_threshold = None
    if len(vowel_f2) == 2:
        v1, v2 = list(vowel_f2.values())
        if v1 != v2:
            f2_threshold = round(sf.log_midpoint(v1, v2), 1)

    return {
        "duration_median_s": duration_median,
        "tier_median_s": {k: round(v, 3) for k, v in tier_median.items()},
        "tier_boundaries_s": boundaries,
        "vowel_f2_hz": vowel_f2,
        "vowel_f2_threshold_hz": f2_threshold,
    }


# --------------------------------------------------------------------------
# Loading calibration for the main loop
# --------------------------------------------------------------------------
class Calibration:
    """Templates plus decision thresholds, whatever session they came from."""

    def __init__(self, templates, derived, sources, reps=None):
        self.templates = templates
        self.sources = sources
        # The rep entries these thresholds were derived from, kept so a session
        # can be inspected at runtime without re-reading the manifest.
        self.reps = list(reps or [])
        self.mics = {}          # ses -> microphone the templates were made on
        self.derived = derived
        self.tier_boundaries = derived.get("tier_boundaries_s",
                                           FALLBACK_TIER_BOUNDARIES)
        self.f2_threshold = derived.get("vowel_f2_threshold_hz")
        self.vowel_f2 = derived.get("vowel_f2_hz", {})

    def describe(self):
        counts = ", ".join("%s=%d" % (w, len(v))
                           for w, v in sorted(self.templates.items()))
        return ("templates from %s | %s | tiers %s | F2 threshold %s Hz"
                % (", ".join(self.sources), counts, self.tier_boundaries,
                   self.f2_threshold))


def _read_manifest(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _read_wav_mono(path):
    """16-bit PCM WAV -> float32 mono at its own rate."""
    with wave.open(str(path), "rb") as wf:
        n, rate, ch = wf.getnframes(), wf.getframerate(), wf.getnchannels()
        raw = wf.readframes(n)
    x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / sf.INT16_FULL_SCALE
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return x, rate


def rebuild_templates(paths, manifest):
    """Recompute templates from the session's WAVs. Returns {word: [array,...]}.

    The WAVs are stored as the primary artefact exactly so this is possible: a
    change to the feature extraction invalidates the cached arrays but not the
    recordings, and re-deriving is free while re-collecting a session is not.
    """
    floor = manifest.get("ambient_floor_rms")
    templates = {}
    missing = 0
    for rep in manifest.get("reps", []):
        if rep.get("gate") != "pass" or not rep.get("file"):
            continue
        wav = os.path.join(paths.enrollment_dir, rep["file"])
        if not os.path.isfile(wav):
            missing += 1
            continue
        try:
            x, rate = _read_wav_mono(wav)
        except Exception as e:
            print(f"[templates] could not read {rep['file']}: {e}")
            missing += 1
            continue
        proc = sf.notch_beep(sf.highpass(x, rate), rate)
        seg, dur, _ = sf.vad_trim(proc, rate, floor_rms=floor)
        if seg.size:
            templates.setdefault(rep["word"], []).append(sf.mfcc(seg, rate))
    if missing:
        print(f"[templates] {missing} rep WAV(s) missing or unreadable")
    return templates


def pick_reference_wavs(paths, manifest):
    """The most representative recording of each word: {word: wav path}.

    Played back to the participant when a production did not match, so they can
    hear how they said it during training.

    This is the MEDOID -- the rep with the smallest total DTW distance to the
    others -- not an average. Averaging the waveforms would not work: the reps
    differ in length and in glottal phase, so a sample-wise mean cancels into
    noise rather than converging on a clearer word, and even a DTW-aligned
    average smears the formant transitions into something that no longer sounds
    like speech. The medoid is real, intelligible audio that happens to sit
    closest to the centre of the class.
    """
    floor = manifest.get("ambient_floor_rms")
    by_word = {}
    for rep in manifest.get("reps", []):
        if rep.get("gate") != "pass" or not rep.get("file"):
            continue
        wav = os.path.join(paths.enrollment_dir, rep["file"])
        if not os.path.isfile(wav):
            continue
        try:
            x, rate = _read_wav_mono(wav)
        except Exception:
            continue
        seg, _, _ = sf.vad_trim(sf.notch_beep(sf.highpass(x, rate), rate), rate,
                                floor_rms=floor)
        if seg.size:
            by_word.setdefault(rep["word"], []).append(
                (wav, sf.mfcc(seg, rate)))

    refs = {}
    for word, items in by_word.items():
        if len(items) == 1:
            refs[word] = items[0][0]
            continue
        best, best_cost = None, float("inf")
        for i, (wav, feat) in enumerate(items):
            cost = sum(sf.dtw_distance(feat, other)
                       for j, (_, other) in enumerate(items) if j != i)
            if cost < best_cost:
                best, best_cost = wav, cost
        refs[word] = best
    return refs


def template_mics(data_root, subject_id, sessions):
    """Which microphone each of `sessions` was enrolled on.

    Templates are only comparable to bursts captured on the same device: gain
    and any driver-side processing differ enough between microphones to move the
    feature space. Reusing templates across a mic change silently produces a
    session of meaningless verdicts, so the caller checks this and refuses.
    """
    mics = {}
    for ses, paths in sessions:
        try:
            mics[paths.ses] = _read_manifest(paths.manifest_path).get(
                "mic", {}).get("name", "")
        except Exception:
            mics[paths.ses] = ""
    return mics


def sessions_with_templates(data_root, subject_id):
    """[(session_int, SessionPaths)] for every session holding usable templates."""
    found = []
    subject_dir = os.path.join(data_root, subject_id)
    for ses in _session_dirs(subject_dir):
        n = int(ses.split("-")[1])
        paths = SessionPaths(data_root, subject_id, n)
        if os.path.isfile(paths.manifest_path) and os.path.isfile(paths.features_path):
            found.append((n, paths))
    return found


def load_calibration(data_root, subject_id, session, mode=USE_TEMPLATES_FROM):
    """Load templates for the main loop.

    mode "current" uses this session's enrollment only. mode "all" pools every
    session on disk and recomputes the thresholds from the pooled reps — kept as
    a flag rather than a hard-coded choice so it can be tested against real data
    instead of assumed.
    """
    available = sessions_with_templates(data_root, subject_id)
    if not available:
        raise RuntimeError("no enrollment templates found for %s under %s"
                           % (subject_id, data_root))

    if mode == "all":
        chosen = available
    else:
        chosen = [(n, p) for n, p in available if n == int(session)]
        if not chosen:
            # run_enrollment was off and this session has nothing: fall back to
            # the most recent session that does, and say so loudly.
            chosen = [max(available, key=lambda item: item[0])]
            print("\n" + "!" * 62)
            print("  NO ENROLLMENT FOR ses-%02d -- USING TEMPLATES FROM %s"
                  % (int(session), chosen[0][1].ses))
            print("!" * 62 + "\n")

    templates, reps, sources = {}, [], []
    for _, paths in sorted(chosen, key=lambda item: item[0]):
        manifest = _read_manifest(paths.manifest_path)
        stored_sig = manifest.get("feature_signature")
        if stored_sig == sf.FEATURE_SIGNATURE:
            session_templates = _load_templates(paths.features_path)
        else:
            # Cached arrays came from different feature settings, so they cannot
            # be compared with anything computed now. Re-derive from the WAVs
            # and rewrite the cache, rather than failing deep inside DTW.
            print(f"[templates] {paths.ses} was built with "
                  f"{stored_sig or 'an unrecorded feature version'}; "
                  f"rebuilding from its WAVs for {sf.FEATURE_SIGNATURE}")
            session_templates = rebuild_templates(paths, manifest)
            if not session_templates:
                raise RuntimeError(
                    f"{paths.ses} has templates from a different feature "
                    f"version ({stored_sig or 'unrecorded'}) and its WAVs could "
                    f"not be re-read from {paths.enrollment_dir}, so they "
                    "cannot be rebuilt. Re-run enrollment for this subject.")
            if session_templates:
                _save_templates(paths.features_path, session_templates)
                manifest["feature_signature"] = sf.FEATURE_SIGNATURE
                manifest.setdefault("derived", {})["n_templates"] = {
                    w: len(v) for w, v in session_templates.items()}
                _write_manifest(paths, manifest)
        for word, mats in session_templates.items():
            templates.setdefault(word, []).extend(mats)
        reps.extend(manifest.get("reps", []))
        sources.append(paths.ses)

    derived = derive_calibration(reps) if len(chosen) > 1 else \
        _read_manifest(chosen[0][1].manifest_path).get("derived", {})
    if not derived.get("tier_boundaries_s"):
        derived = derive_calibration(reps)

    missing = [w for w in ENROLL_CODES if not templates.get(w)]
    if missing:
        raise RuntimeError("no templates for %s -- cannot start the experiment"
                           % ", ".join(missing))
    cal = Calibration(templates, derived, sources, reps=reps)
    cal.mics = template_mics(data_root, subject_id, chosen)
    return cal


# --------------------------------------------------------------------------
# Prompt-mismatch detector
# --------------------------------------------------------------------------
class PromptMatcher:
    """Duration tier -> (F2 for vowels | DTW for words) -> margin -> verdict."""

    def __init__(self, calibration, floor_rms):
        self.cal = calibration
        self.floor_rms = floor_rms
        # How many templates each class started with, so adoption is capped
        # relative to the enrollment set rather than to whatever it has grown to.
        self.base_counts = {w: len(v) for w, v in calibration.templates.items()}
        self.adopted = {w: 0 for w in calibration.templates}
        self._last = None       # (word, features, gate metrics) of the last call

    def classify(self, audio_data, target):
        samples, rate = sf.audiodata_to_float(audio_data, rate=sf.FEATURE_RATE)
        segment, duration, bounds = sf.vad_trim(samples, rate,
                                                floor_rms=self.floor_rms)

        result = {"prompted": target, "pred": None, "tier": None,
                  "duration_s": round(duration, 3), "margin": None,
                  "f2_hz": None, "d_winner": None, "d_runner_up": None,
                  # Onset is measured from the start of the kept window; the
                  # caller adds the guard to express it relative to the cue.
                  "onset_s": round(bounds[0] / float(rate), 3) if bounds else None,
                  "duration_z": None,
                  "beep_leak": round(sf.beep_leak_ratio(samples, rate), 1),
                  "rms": round(sf.rms(samples), 5),
                  "clipped_frac": round(sf.clipped_fraction(samples), 6),
                  "snr_db": None,
                  "verdict": "NO_SPEECH"}

        frames, _ = sf.frame_signal(samples, rate)
        frame_db = sf.frame_rms_db(frames)
        noise_db = float(np.percentile(frame_db, 10))
        if segment.size:
            seg_frames, _ = sf.frame_signal(segment, rate)
            speech_db = float(np.percentile(sf.frame_rms_db(seg_frames), 90))
            result["snr_db"] = round(speech_db - noise_db, 2)

        if duration <= 0.0:
            return result

        # Reported for analysis only -- it no longer gates anything.
        result["tier"] = sf.bucket_duration(duration, self.cal.tier_boundaries,
                                            TIER_ORDER)
        if target in VOWELS:
            f2 = sf.estimate_f2(segment, rate)
            result["f2_hz"] = round(f2, 1) if f2 else None

        features = sf.mfcc(segment, rate)
        if features.shape[0] < 2:
            result["verdict"] = "UNDECIDABLE"
            return result
        # Kept so a caller that likes the verdict can adopt this burst as a
        # template without recomputing anything.
        self._last = (target, features, duration, samples, rate)

        scores = self._score_all(features, duration)
        if len(scores) < 2:
            result["verdict"] = "UNDECIDABLE"
            return result

        ranked = sorted(scores.items(), key=lambda kv: kv[1])
        (winner, s_win), (_, s_run) = ranked[0], ranked[1]
        result["pred"] = winner
        result["d_winner"] = round(s_win, 4)
        result["d_runner_up"] = round(s_run, 4)
        # Ratio, not difference: DTW cost scales with utterance length, so a
        # fixed difference would mean different things for 'e' and 'watermelon'.
        margin = s_run / max(s_win, 1e-9)
        result["margin"] = round(float(margin), 4)

        result["interchangeable"] = False

        # Spectral shape says which word; duration has to back it up.
        z = self._duration_z(duration, winner)
        result["duration_z"] = round(z, 2) if z is not None else None
        if z is not None and z > DURATION_AGREE_Z:
            result["verdict"] = "LOW_CONFIDENCE"
            return result

        if margin < MATCH_MARGIN_RATIO:
            # Too close to call. Reported as its own verdict rather than forced
            # into MATCH or MISMATCH, so ambiguous audio never becomes a
            # confident compliance claim.
            result["verdict"] = "LOW_CONFIDENCE"
        elif winner == target:
            result["verdict"] = "MATCH"
        elif margin >= MISMATCH_MARGIN_RATIO:
            result["verdict"] = "MISMATCH"
        else:
            # Confident enough to withhold a match, not confident enough to
            # accuse: no mistake counted, no re-queue.
            result["verdict"] = "LOW_CONFIDENCE"

        # Feedback-only leniency (see FEEDBACK_INTERCHANGEABLE): a clear win
        # for the configured partner word. The verdict above stays honest; the
        # caller shows a flagged trial as a match.
        pair = frozenset((winner, target))
        result["interchangeable"] = bool(
            winner != target and margin >= MATCH_MARGIN_RATIO
            and any(pair == frozenset(p) for p in FEEDBACK_INTERCHANGEABLE))
        return result

    def adopt_last(self, word, result):
        """Keep the burst just classified as an extra template for `word`.

        Only a confident MATCH is eligible, and only while the class is under
        its cap. Returns True if it was adopted.

        Deliberately strict: a wrongly adopted template stays in the class for
        the rest of the session and drags every later comparison toward the
        wrong shape, and unlike enrollment there is no probe to catch it.
        """
        if result.get("verdict") != "MATCH":
            return False
        margin = result.get("margin")
        if margin is None or margin < ADOPT_MIN_MARGIN:
            return False
        if self._last is None or self._last[0] != word:
            return False
        if self.adopted.get(word, 0) >= ADOPT_MAX_PER_CLASS:
            return False
        # A burst that fails the level/duration gate is not template material
        # however well it scored.
        metrics = _gate_rep(self._last[3], self._last[4], self.floor_rms)
        metrics.pop("_segment", None)
        if metrics["gate"] != "pass":
            return False

        _, features, duration, _, _ = self._last
        self.cal.templates.setdefault(word, []).append(features)
        self.cal.reps.append({"word": word, "gate": "pass",
                              "vad_duration_s": duration, "source": "adopted"})
        self.adopted[word] = self.adopted.get(word, 0) + 1
        return True

    def _duration_z(self, duration, word):
        """How many of the class's own log-duration SDs this burst sits away.

        None when the class has too few reps to have a spread worth trusting.
        The SD is floored so a participant who happened to say a word almost
        identically five times does not end up with an impossibly narrow band.
        """
        durs = [r.get("vad_duration_s") for r in self.cal.reps
                if r.get("word") == word and r.get("gate") == "pass"
                and r.get("vad_duration_s")]
        if len(durs) < 3 or duration <= 0:
            return None
        logs = np.log(np.maximum(durs, 1e-3))
        sd = max(float(np.std(logs)), 0.18)
        return abs(np.log(duration) - float(np.median(logs))) / sd

    def _score_all(self, features, duration):
        """Nearest-template DTW to EVERY class, with duration as a soft prior."""
        medians = self.cal.derived.get("duration_median_s", {})
        scores = {}
        for word, mats in self.cal.templates.items():
            if not mats:
                continue
            score = min(sf.dtw_distance(features, m) for m in mats)
            median = medians.get(word)
            if DURATION_PRIOR_WEIGHT and median and duration > 0:
                # A mismatch in length makes a class less likely, but can never
                # remove it from contention the way the old tier gate did.
                score *= 1.0 + DURATION_PRIOR_WEIGHT * abs(
                    np.log(duration / median))
            scores[word] = score
        return scores


# --------------------------------------------------------------------------
# Trial logging
# --------------------------------------------------------------------------
class TrialLogger:
    """Append one row per trial to <subject>/logs/<sub>_<ses>_trials.csv.

    Task, passive and rest trials all get a row; `condition` says which, and
    the classifier columns are empty for passive and rest.
    """

    # `true_verdict` is what the classifier concluded; `displayed_verdict` is
    # what the participant was shown. They differ by design -- the display is
    # generous, the log is honest -- and offline analysis uses the former only.
    #
    # `presentation_id` is shared by all five cue epochs of one presentation,
    # so they can be kept in the same cross-validation fold. `cue_times` are the
    # scheduled onsets, `cue_jitters` the jitter drawn for each interval, and
    # `cue_flip_times` the measured flips, all in seconds from the tone.
    # `overt_onset_latency_ms` is left empty here: it is filled in from offline
    # annotation of the audio (`onset_ms` is the online VAD estimate).
    FIELDS = ["timestamp", "subject_id", "session", "trial", "block",
              "condition", "presentation_id", "phase",
              "prompted_word", "predicted_word", "tier", "margin",
              "true_verdict", "displayed_verdict",
              "onset_ms", "duration_ms", "duration_z", "beep_leak",
              "rms", "clipped_frac", "snr_db",
              "interchangeable", "points_awarded", "streak_at_trial",
              "d_winner", "d_runner_up", "f2_hz",
              "cue_times", "cue_jitters", "cue_flip_times",
              "overt_cue_time", "overt_onset_latency_ms"]

    def __init__(self, paths):
        self.paths = paths
        self.path = self._pick_path(paths.trials_csv)
        is_new = not os.path.isfile(self.path)
        self._fh = open(self.path, "a", newline="", encoding="utf-8")
        self._writer = csv.DictWriter(self._fh, fieldnames=self.FIELDS)
        if is_new:
            self._writer.writeheader()
            self._fh.flush()

    def _pick_path(self, path):
        """`path`, unless it holds a different column layout.

        Appending rows to a file with another header would silently shift every
        column, so a re-run of a session recorded with an older layout writes
        to a numbered sibling instead.
        """
        stem, ext = os.path.splitext(path)
        candidate, n = path, 1
        while os.path.isfile(candidate):
            with open(candidate, encoding="utf-8") as fh:
                header = fh.readline().strip().split(",")
            if header == self.FIELDS:
                return candidate
            n += 1
            candidate = "%s-%d%s" % (stem, n, ext)
        if candidate != path:
            print("[log] %s has an older column layout; writing to %s"
                  % (os.path.basename(path), os.path.basename(candidate)))
        return candidate

    @staticmethod
    def _seq(values):
        if values is None:
            return None
        return json.dumps([round(float(v), 4) for v in values])

    def log(self, trial, result=None, shown=None, block="main",
            onset_offset_s=0.0, condition="task", presentation_id=None,
            word=None, cue_times=None, cue_jitters=None, cue_flip_times=None,
            overt_cue_time=None):
        """One row per trial. `shown` is what the feedback stage displayed.

        `onset_offset_s` is added to the VAD onset so `onset_ms` is expressed
        relative to the overt cue rather than to the start of the kept window.
        """
        result = result or {}
        shown = shown or {}
        onset_s = result.get("onset_s")
        duration_s = result.get("duration_s")
        row = {
            "timestamp": _dt.datetime.now().isoformat(timespec="milliseconds"),
            "subject_id": self.paths.subject_id,
            "session": self.paths.session,
            "trial": trial,
            "block": block,
            "condition": condition,
            "presentation_id": presentation_id,
            "phase": shown.get("phase"),
            "prompted_word": result.get("prompted", word),
            "predicted_word": result.get("pred"),
            "true_verdict": result.get("verdict"),
            "displayed_verdict": shown.get("displayed_verdict"),
            "onset_ms": (round((onset_s + onset_offset_s) * 1000.0, 1)
                         if onset_s is not None else None),
            "duration_ms": (round(duration_s * 1000.0, 1)
                            if duration_s is not None else None),
            "points_awarded": shown.get("points_awarded"),
            "streak_at_trial": shown.get("streak_at_trial"),
            "cue_times": self._seq(cue_times),
            "cue_jitters": self._seq(cue_jitters),
            "cue_flip_times": self._seq(cue_flip_times),
            "overt_cue_time": (round(overt_cue_time, 4)
                               if overt_cue_time is not None else None),
            "overt_onset_latency_ms": None,
        }
        for key in ("tier", "margin", "duration_z", "beep_leak", "rms",
                    "clipped_frac", "snr_db", "f2_hz", "d_winner",
                    "d_runner_up", "interchangeable"):
            row[key] = result.get(key)
        self._writer.writerow(row)
        self._fh.flush()   # a crash must not cost the trials already run

    def close(self):
        try:
            self._fh.close()
        except Exception:
            pass
