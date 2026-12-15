"""End-to-end smoke test: run the enrollment stage, then play the game bit.

Exercises the whole chain the real experiment depends on -- session dialog,
folder tree, beep-train capture with the guard read, quality gating, derived
calibration, template persistence, and the prompt-mismatch detector -- without
needing the EEG rig. There is NO serial port and NO LSL stream: the
triggers just print, and any microphone will do.

Deliberately unlike `experiment script.py`:
  * no hardware validation -- the first matching (or simply the first) mic is
    taken as-is, and nothing aborts if it is not the C920
  * writes under DATA_ROOT below, not `data/`, so a test run cannot land in
    the real dataset
  * the game bit is trimmed to cue -> beep -> speak -> feedback; the 15 s
    imagery phase is not what is being tested here
  * the recording screen says "speak now" instead of going blank, because a
    tester needs to know when the window is open

Run it, say each word when prompted, and check that the feedback matches what
you actually said.

    conda run -n pshyco python test_enrollment.py
"""
# Claim the COM apartment as single-threaded BEFORE anything else. PsychoPy's
# visual backend (pyglet) initialises COM as multi-threaded on import, after
# which Qt's OleInitialize() fails with RPC_E_CHANGED_MODE and every gui dialog
# prints a COM warning. Must stay above the psychopy imports to have any effect.
try:
    import pythoncom
    pythoncom.CoInitialize()
except Exception:
    pass

import os
import random

import speech_recognition as sr

# Must precede the psychopy.sound import; both prefs are read at import time.
from psychopy import prefs
prefs.hardware['audioLib'] = ['PTB', 'sounddevice', 'pyo', 'pygame']

import audio_output
# This script is a bench test, so it never insists on a particular speaker.
audio_output.select(prefs, required=False)

from psychopy import visual, core, sound, event

import enrollment as enroll
import speech_features as sf
import trial_screen as ts
from enrollment import AbortExperiment, check_abort, wait_secs

# --------------------------------------------------------------------------
# Test configuration
# --------------------------------------------------------------------------
MIC_NAME = "C920"              # substring; falls back to the first input device
DATA_ROOT = "data_test"         # kept apart from the real `data/` tree
N_TEST_TRIALS = 6               # game-bit trials after enrollment
OVERT_RECORD_S = 5.0            # same window the real trial loop records
OVERT_GUARD_S = 0.15            # ... and the same guard
CUE_S = 2.5                     # how long the word is shown before the go-beep
FEEDBACK_S = 3.5
FULLSCREEN = False

WORDS = ['pa', 'ka', 'tea', 'passenger', 'catalogue', 'teelomick']

# Enrollment records one rep per cue, so this is what sets reps-per-word. The
# rest of the timeline is the real experiment's (see `experiment script.py`).
ENROLL_REPS = 3
TIMING = ts.Timing(word_onset=1.0, word_duration=0.4, mask_duration=0.4,
                   first_cue=3.0, n_reps=ENROLL_REPS, cue_interval=1.8,
                   cue_jitter=0.15, cue_hold=0.8, prompt_delay=2.0,
                   prompt_duration=1.0, overt_delay=2.0, iti_fixation=0.5,
                   trial_tail=1.0)
# With only 3 reps, requiring 3 passes leaves no headroom: one cough would
# re-run the whole word. 2 keeps the test moving; the real script still uses 3.
MIN_PASSING_REPS = 2
CAPTURE_RATE = sf.FEATURE_RATE
MIC_CHUNK = 256

VERDICT_COLOURS = {'MATCH': 'lime', 'MISMATCH': 'orange',
                   'LOW_CONFIDENCE': 'yellow', 'NO_SPEECH': 'orange',
                   'UNDECIDABLE': 'orange', 'ERROR': 'red'}

enroll.MIN_PASSING_REPS = MIN_PASSING_REPS
rng = random.Random()


# --------------------------------------------------------------------------
# Microphone: take what we are given, check nothing
# --------------------------------------------------------------------------
def pick_mic_index(name):
    """First input device whose name contains `name`, else the first input."""
    pa = sr.Microphone.get_pyaudio().PyAudio()
    try:
        inputs = [(i, pa.get_device_info_by_index(i)["name"])
                  for i in range(pa.get_device_count())
                  if pa.get_device_info_by_index(i).get("maxInputChannels", 0) >= 1]
    finally:
        pa.terminate()

    if not inputs:
        raise SystemExit("No input devices at all.")

    print("Input devices:")
    for idx, dev_name in inputs:
        print(f"  [{idx}] {dev_name}")

    needle = name.strip().lower()
    for idx, dev_name in inputs:
        if needle in dev_name.lower():
            print(f"-> matched '{name}': device [{idx}] {dev_name}")
            return idx
    idx, dev_name = inputs[0]
    print(f"-> '{name}' not found; falling back to first input [{idx}] {dev_name}")
    return idx


def open_mic(device_index):
    """16 kHz mono if the device allows it, otherwise its default rate."""
    try:
        mic = sr.Microphone(device_index=device_index, sample_rate=CAPTURE_RATE,
                            chunk_size=MIC_CHUNK)
        with mic as source:
            if source.stream is None:
                raise RuntimeError("stream did not open")
        print(f"  capturing mono @ {CAPTURE_RATE} Hz, {MIC_CHUNK}-frame chunks")
        return mic
    except Exception as e:
        print(f"  {CAPTURE_RATE} Hz refused ({e}); using the device default")
        return sr.Microphone(device_index=device_index, chunk_size=MIC_CHUNK)


def send_trigger(code):
    """Stub: the real script writes to COM3 and pushes an LSL marker."""
    print(f"[TRIGGER] {code}")


# --------------------------------------------------------------------------
# Setup
# --------------------------------------------------------------------------
print("=" * 62)
print("  ENROLLMENT + CLASSIFIER TEST -- no serial port, no LSL, any mic")
print(f"  {ENROLL_REPS} reps/word, one per visual cue "
      f"(need {MIN_PASSING_REPS} to pass)")
print(f"  {len(WORDS)} words, then {N_TEST_TRIALS} game trials")
print("=" * 62)

mic = open_mic(pick_mic_index(MIC_NAME))

try:
    session_info, paths = enroll.session_dialog(DATA_ROOT)
except AbortExperiment as exc:
    raise SystemExit(f"Session setup cancelled: {exc}")

SUBJECT_ID = session_info['subject_id']
SESSION = session_info['session']
RUN_ENROLLMENT = session_info['run_enrollment']

recognizer = sr.Recognizer()
recognizer.pause_threshold = 0.2
recognizer.phrase_threshold = 0.05
recognizer.non_speaking_duration = 0.1

win = visual.Window(size=(1024, 768), color=[-0.5, -0.5, -0.5], units='height',
                    fullscr=FULLSCREEN)

# Same stimulus objects the real script builds, so enrollment sees what it
# expects and the participant sees the rhythm they will actually be trained on.
header_stim = visual.TextStim(win, text='', pos=(0, 0.15), height=0.05, color='cyan')
class_stim = visual.TextStim(win, text='', pos=(0, 0), height=0.15,
                             color='white', bold=True)
detail_stim = visual.TextStim(win, text='', pos=(0, -0.25), height=0.032,
                              color='white')
hud_stim = visual.TextStim(win, text='', pos=(0, 0.35), height=0.035, color='white')
# Below the cued word -- see the note in `experiment script.py`; beside the
# header it overlapped the long enrollment instruction.
mic_icon = visual.ImageStim(win, image=os.path.join("figures", "microphone.png"),
                            pos=(0, -0.17), size=(0.05, 0.05))
beep = sound.Sound('A', octave=6, secs=0.08)
clock = core.Clock()


def show(text, secs, colour='white', height=0.09, detail='', hud=''):
    """Draw a centred message (plus optional detail lines) for `secs`."""
    class_stim.text, class_stim.color, class_stim.height = text, colour, height
    detail_stim.text = detail
    hud_stim.text = hud
    local = core.Clock()
    while local.getTime() < secs:
        check_abort()
        class_stim.draw()
        if detail:
            detail_stim.draw()
        if hud:
            hud_stim.draw()
        win.flip()
    class_stim.color = 'white'


# --------------------------------------------------------------------------
# Run
# --------------------------------------------------------------------------
score = 0
mistakes = 0
results = []
trial_logger = None
aborted = False

try:
    class_stim.text = "enrollment test\n\npress a key to begin"
    class_stim.height = 0.06
    class_stim.draw()
    win.flip()
    if 'escape' in (event.waitKeys() or []):
        raise AbortExperiment('escape at the start screen')

    show("calibrating ambient noise\nstay quiet", 0.5, height=0.055)
    with mic as source:
        recognizer.adjust_for_ambient_noise(source, duration=4)
    ambient_floor_rms = recognizer.energy_threshold / sf.INT16_FULL_SCALE
    print(f"Ambient floor: energy_threshold={recognizer.energy_threshold:.1f} "
          f"(rms {ambient_floor_rms:.5f})")

    # ---------------- Enrollment ----------------
    ctx = enroll.EnrollmentContext(
        win=win, class_stim=class_stim,
        mic=mic, recognizer=recognizer, send_trigger=send_trigger,
        clock=clock, rng=rng,
        screen=ts.TrialScreen(win, TIMING, send_trigger, beep,
                              neutral_colour=(0, 0, 0),
                              cue_colour=(-0.2, 0.45, -0.2),
                              mask_text='#########'))

    if RUN_ENROLLMENT:
        manifest = enroll.run_enrollment(
            ctx, WORDS, paths,
            meta={'experimenter': session_info['experimenter'],
                  'mic_name': MIC_NAME, 'mic_index': mic.device_index},
            floor_rms=ambient_floor_rms, rng=rng,
            probe_window_s=OVERT_RECORD_S, practice_word='bat')

        probes = manifest.get('probes', [])
        matched = sum(1 for p in probes if p['verdict'] == 'MATCH')
        print(f"\nProbes: {matched}/{len(probes)} matched")
        for p in probes:
            print(f"  {p['word']:<12} attempt {p['attempt']} "
                  f"ratio={p.get('match_ratio')} -> {p['verdict']}")

        gates = [r['gate'] for r in manifest['reps']]
        print("\n" + "-" * 62)
        print(f"Enrollment: {gates.count('pass')}/{len(gates)} reps passed")
        for word in WORDS:
            word_reps = [r for r in manifest['reps'] if r['word'] == word]
            passed = sum(1 for r in word_reps if r['gate'] == 'pass')
            durations = [r['vad_duration_s'] for r in word_reps if r['gate'] == 'pass']
            print(f"  {word:<12} {passed}/{len(word_reps)} pass  "
                  f"durations {['%.2f' % d for d in durations]}")
        print(f"Derived: {manifest['derived']}")
        print("-" * 62 + "\n")
    else:
        print("[enrollment] skipped; loading existing templates")

    calibration = enroll.load_calibration(DATA_ROOT, SUBJECT_ID, SESSION,
                                          mode=enroll.USE_TEMPLATES_FROM)
    print(f"[classifier] {calibration.describe()}")
    matcher = enroll.PromptMatcher(calibration, ambient_floor_rms)
    trial_logger = enroll.TrialLogger(paths)

    # ---------------- Game bit ----------------
    show("now the game\n\nsay the word you see, once, after the beep",
         4.0, height=0.055)

    test_words = (WORDS * ((N_TEST_TRIALS // len(WORDS)) + 1))[:N_TEST_TRIALS]
    rng.shuffle(test_words)

    for trial, word in enumerate(test_words, start=1):
        hud = f"trial {trial}/{N_TEST_TRIALS}   correct {score}   wrong {mistakes}"

        show(word, CUE_S, height=0.15, detail="say this word after the beep",
             hud=hud)

        # Same capture as the real trial loop: mic open FIRST, then beep, then
        # drain to a wall-clock deadline so the beep cannot reach the recording.
        class_stim.text, class_stim.height, class_stim.color = ("speak now", 0.09,
                                                                'cyan')
        class_stim.draw()
        mic_icon.draw()
        win.flip()
        with mic as source:
            overt_clock = core.Clock()
            beep.stop()
            beep.play()
            send_trigger(100 + WORDS.index(word))
            enroll.drain_until(source, overt_clock, OVERT_GUARD_S)
            audio = recognizer.record(source, duration=OVERT_RECORD_S)
        class_stim.color = 'white'

        result = matcher.classify(audio, word)
        verdict = result['verdict']
        if verdict == 'MATCH':
            score += 1
        elif verdict in ('MISMATCH', 'NO_SPEECH', 'UNDECIDABLE'):
            mistakes += 1

        results.append((trial, word, result))
        trial_logger.log(trial, result, block='test')
        print(f"Trial {trial}: prompted={word} pred={result['pred']} "
              f"tier={result['tier']} dur={result['duration_s']} "
              f"margin={result['margin']} -> {verdict}")

        headline = {'MATCH': "EXCELLENT!",
                    'LOW_CONFIDENCE': "hmm, once more",
                    'NO_SPEECH': "didn't hear that"}.get(
                        verdict, f"ups, heard: {str(result['pred'] or '???').upper()}")
        detail = (f"prompted {word}   heard {result['pred']}\n"
                  f"tier {result['tier']}   duration {result['duration_s']}s\n"
                  f"margin {result['margin']}   [{verdict}]")
        show(headline, FEEDBACK_S, colour=VERDICT_COLOURS.get(verdict, 'white'),
             height=0.085, detail=detail,
             hud=f"trial {trial}/{N_TEST_TRIALS}   correct {score}   wrong {mistakes}")

    show(f"done\n\n{score} correct / {mistakes} wrong", 4.0, height=0.06)

except AbortExperiment as exc:
    aborted = True
    print(f"\n[ABORT] {exc}")
finally:
    if trial_logger is not None:
        trial_logger.close()
    win.close()

# --------------------------------------------------------------------------
# Summary
# --------------------------------------------------------------------------
print("\n" + "=" * 78)
print("TEST ABORTED" if aborted else "TEST COMPLETE")
print(f"{'trial':<6}{'prompted':<14}{'heard':<14}{'tier':<7}{'dur':<7}"
      f"{'margin':<9}verdict")
print("-" * 78)
for trial, word, r in results:
    print(f"{trial:<6}{word:<14}{str(r['pred']):<14}{str(r['tier']):<7}"
          f"{str(r['duration_s']):<7}{str(r['margin']):<9}{r['verdict']}")
print("-" * 78)
print(f"correct {score} | wrong {mistakes} | "
      f"{len(results) - score - mistakes} low-confidence")
print(f"enrollment WAVs : {paths.enrollment_dir}")
print(f"manifest        : {paths.manifest_path}")
print(f"trial log       : {paths.trials_csv}")
print("=" * 78)

core.quit()
