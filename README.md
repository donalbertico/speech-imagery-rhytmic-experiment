# Speech Imagery Rhythmic Experiment

## Description
This experiment investigates the neural correlates of rhythmic speech imagery.
Participants see one of six speech units (**e, u, hello, goodbye, photography,
watermelon**), imagine saying it once after each of five paced beeps while EEG is
recorded, and then say it aloud once. The spoken response is recorded and scored
live against the participant's own training recordings to give feedback.

A session has a short training stage (session 1 only) followed by 72 trials
(12 per unit, random order), interleaved 10 s rest epochs and two self-paced
breaks — about 45 minutes in total.

**The full step-by-step session protocol is in [protocol.md](protocol.md).**

One trial (~26 s):

```
0 s        5 s ── 5 beeps, 1.8 s apart ── 12.2 s     15 s           17.7 s         ~23 s        ~26 s
| word cue |  imagine the word after each beep | pause | "say it" cue | beep → say it | feedback |  (rest 13 s, most trials)
```

## Running it

```
conda env create -f environment.yml      # creates the "pshyco" env (Python 3.8, PsychoPy 2022.2.5)
conda activate pshyco
python "experiment script.py"            # on the rig
python "experiment script.py" -cio       # off the rig: no trigger port / LSL (not analysable)
```

Required hardware on the rig: Logitech USB Headset (live speech scoring),
Logitech C920 (continuous audio to LSL), trigger port on COM3, and Realtek(R) Audio
or Plugable USB Audio speakers for the beeps. Record the `MicAudio` and
`Triggers` LSL streams (e.g. with LabRecorder) alongside the EEG.

## Files

| File | Purpose |
|---|---|
| `experiment script.py` | the experiment: setup, training, trials, rests, breaks |
| `enrollment.py` | session dialog, training stage, data folders, speech classifier, trial log |
| `feedback.py` | participant feedback: points, streaks, breaks, progress bar |
| `speech_features.py` | audio processing (voice detection, MFCC, DTW) |
| `audio_output.py` | picks the speaker used for the beeps |
| `read_audio_xdf.py` | plot and play back a recorded XDF file |
| `test_enrollment.py`, `test_mic_lsl.py`, `trigger_test.py`, `mic test.py` | hardware and stage tests |
| `data/` | recordings and logs, one folder per subject (see protocol.md) |
