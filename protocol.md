# Session Protocol

What actually happens, in the order it happens, from plugging in the hardware to
the participant leaving. Written for whoever is running the session.

Six items are used throughout, two lengths by three onsets:

| Tier | /p/ | /k/ | /t/ |
|---|---|---|---|
| Short | **pa** | **ka** | **tea** |
| Long | **passenger** | **catalogue** | **teelomick** |

- **teelomick** is provisional. Validate it with Wuggy and check its
  pronunciation in the online screening before locking it.
- All long items are 9 letters, to match the 9-character mask `#########`. Keep
  it that way if the nonword changes.

---

## Before the participant arrives

Three pieces of hardware must be connected, or the script stops before anything
starts:

| Device | Used for |
|---|---|
| **Logitech USB Headset** | the speech the computer listens to and scores |
| Logitech **C920** microphone | continuous audio recorded alongside the EEG |
| Trigger port on **COM3** | event markers into the EEG |

Fit the EEG cap, then the headset. **The headset boom is the microphone every
scoring decision depends on** — set it a couple of finger-widths from the corner
of the mouth and keep it there. Moving it between sessions changes what the
computer hears, and templates from one position do not transfer to another.

**Monitors:** if a second monitor is connected the task runs fullscreen on it and
you keep the console on the primary screen. With one monitor it runs in a window
on that screen. This is detected automatically — nothing to configure.

**Speakers:** the alerting tone must play through **Realtek(R) Audio** or,
failing that, a **Plugable USB Audio Device**. If neither is connected the script
stops with a list of what it did find. The tone's latency is measured at the
start of every session and the tone is started that much early, so an unknown
output device would silently shift it. The order is `PREFERRED_OUTPUTS` in
`audio_output.py`.

**Cue colours — before the first real session:** the cue is a colour change of
the fixation cross from neutral grey to a saturated colour **of the same
luminance**. The values in the script (`NEUTRAL_COLOUR`, `CUE_COLOUR`) are
placeholders, and the console says so at every launch until
`CUE_COLOURS_MEASURED = True`. Measure both on the lab monitor with a photometer,
or by heterochromatic flicker photometry if there is no photometer. A colour
picked by eye will not be isoluminant.

**Photodiode — once:** triggers are sent on the screen flip. Put a photodiode on
the cue location and check that the trigger-to-flip lag is constant to within a
frame.

**Testing off the rig:** `python "experiment script.py" -cio` runs without the
trigger port and without the LSL microphone, so you can try the task on any
machine. It also relaxes the speaker requirement — if neither preferred output is
present it falls back to any real speakers (Speakers / USB / Headset) rather than
stopping. Everything the participant sees and hears is unchanged and triggers are
printed instead of sent. **Such a session has no EEG markers and no continuous
audio, so it is not analysable** — never use it to collect data.

---

## 1. Session setup (experimenter, ~30 seconds)

Launch the script. A small dialog appears **before** anything else is switched
on, so a mistake here costs nothing:

- **subject_id** — `sub-01` … `sub-99`. Typing just `1` is fine; it is offered
  back to you as `sub-01` to confirm.
- **session** — proposed automatically from how many sessions this subject
  already has. Editable: if a session crashed and you are restarting it, put the
  original number back rather than accepting the next one.
- **experimenter** — your initials.
- **run_enrollment** — ticked for session 1, unticked afterwards. Session 2 and
  later reuse the first session's voice recordings and go straight to the task.

Read the console banner before continuing. For a returning subject it names the
subject, how many prior sessions exist, and warns you if you are about to
overwrite one.

> Recordings made with the old word set (e, u, hello, …) cannot be used as
> templates for the new items. A subject enrolled on the old set needs
> `run_enrollment` ticked again; otherwise the session runs in timing-only mode.

---

## 2. Getting ready (~1 minute, participant seated)

1. **Welcome screen** — the participant presses any key when comfortable.
2. **Room-noise measurement** — 4 seconds. *Everyone stays quiet.* This sets how
   loud something has to be before the computer treats it as speech.
3. **Audio timing check** — a few tones play. Still quiet. This measures how long
   the computer's tone takes to actually become audible, so it can be started
   early enough to be heard exactly at the start of each trial.

---

## 3. Training stage (~3 minutes)

Only in session 1 (or whenever `run_enrollment` is ticked). This is where the
computer learns what this participant's six items sound like, and it is the
participant's **first exposure to the cue**.

A screen explains: *"Each time the cross changes colour, say the word OUT LOUD
once, right away. When ALOUD appears, the next change means say it out loud once
more."*

**A training trial is a task trial** (section 4) with the five productions said
**aloud** instead of imagined. Same tone, same word and mask, same cues and
jitter, same *ALOUD* prompt and overt cue. No beeps anywhere.

1. **Practice trial** on the word *bat*. Not enrolled, not scored — it is only
   there so the first time the participant meets the cue is not a recorded
   class.
2. Then each of the six items in turn. The order is shuffled every session, with
   the same-length items kept next to each other. Each trial ends with the
   overt production being checked against that item's five recordings:
   *"that's a good match"* or *"that one wasn't very close — we'll come back to
   it"*.

Two things can happen automatically:

- If fewer than **three** of the five repetitions were usable (too quiet,
  clipped, or the wrong length), the trial is run again for that item —
  *"let's do that one again."* Only one re-run is allowed. If an item ends with
  **no** usable repetitions at all, the session stops with an error: fix the
  microphone and start again.
- Any item whose final spoken check did not match is collected and re-done at the
  end of the training stage — *"let's go over a few of those again."* The retry
  shows the tone, word and mask again, then *ALOUD* and the overt cue; the five
  paced repetitions are not repeated.

Normally each item ends up with **six usable examples**: the five paced
repetitions plus the checked one. Repetitions that failed the quality check, and
a final check that did not match, are still saved as audio but are not used as
examples, so an item can end up with fewer.

Then: **"training complete — press any key to start the experiment."** The
session pauses here so you can check the participant is comfortable before the
real thing begins. (This screen also appears when training was skipped.)

When the session uses another session's recordings (training skipped), an
orange *"USING TEMPLATES FROM ses-XX"* warning is shown for 4 seconds first. If
no usable recordings can be found, or they were made on a different microphone,
the console says so and the task runs in **timing-only mode**: every item is
accepted and only response timing is scored. The saved audio is unaffected.

---

## 4. The experiment

The session has two blocks after training:

- **Task block** — 72 trials, with rest trials mixed in (~37 min).
- **Passive-viewing block** — 36 trials (~7.5 min), either **before** or
  **after** the task block, never in the middle of it. With
  `PASSIVE_POSITION = 'auto'` (default) odd-numbered subjects get it first and
  even-numbered subjects last. The console prints which.

**How many trials — the settings that control it.** Near the top of
`experiment script.py`:

```python
TRIALS_PER_CLASS = 12           # 6 items x 12 = 72 task trials, 360 covert epochs
PASSIVE_TRIALS_PER_CLASS = 6    # 6 items x 6 = 36 passive trials
```

| `TRIALS_PER_CLASS` | task trials | covert epochs | task block (with rests) |
|---|---|---|---|
| 10 | 60 | 300 | ~31 min |
| **12** (current) | **72** | **360** | **~37 min** |
| 18 | 108 | 540 | ~56 min |

Add ~7.5 min for the passive block and ~3 min for training. Session length is
driven as much by `REST_PROBABILITY` as by the trial count. (Times assume the
current rest settings and no reference playback or long breaks.)

### The participant's briefing

Say this before the task block, in these words or close to them. It is also on
screen.

> *"Each time the cross changes colour, say the word once in your head, right
> away. Really say it, as if speaking but without moving: don't just hear it.
> When ALOUD appears, the next change means say it out loud once."*

> *"The score is for saying the word clearly and on time — right after the cross
> changes. It has nothing to do with how well you imagine it. Nobody can see your
> imagination, and it isn't being scored."*

And for rest trials (also on screen): *"If you see only ######### and no word:
when the cross changes, just notice it. Don't say or imagine anything."*

### Task trial

**One presentation, five covert productions, one overt production.** The fixation
cross is on screen the whole time except while the word and mask are shown.
There is **one sound per trial**, the alerting tone at the start; nothing else
makes a sound until the overt recording is over.

| Time (s) | Screen | Sound | Participant | Trigger |
|---|---|---|---|---|
| 0.0 | fixation cross, grey | alerting tone, 100 ms | — | 250 |
| 1.0 | **the word** | — | reads it | word onset (41–53) |
| 1.4 | mask `#########` | — | — | 251 |
| 1.8 | fixation cross, grey | — | holds the word | — |
| 3.0 | **cue 1**: the cross changes colour | — | imagines the word once | covert (1–13) |
| 3.8 | cross back to grey | — | — | 252 |
| cue 1 + 1.8 ± 0.15 | **cue 2** | — | imagines | covert |
| … | cues 3–5, same rule | — | imagines | covert |
| cue 5 + 2.0 | *ALOUD* above the cross, static, 1 s | — | gets ready to speak | 253 |
| ALOUD + 2.0 | **overt cue**: the same colour change | — | says the word **out loud, once** | overt (101–113) |
| then | recording ~5 s, scoring, feedback 2.45 s | — | — | 240–242 |
| then | optional playback, then maybe a rest trial | — | — | 243 / 254–255 |

Each interval between cues is jittered by a fresh ±150 ms (uniform), drawn and
logged per trial. A trial is about **21.7 s** up to the end of the feedback.

**Why these numbers.** The word appears 1 s after the tone, so the tone's
auditory response is over before anything is analysed. The first cue comes 1.2 s
after the mask goes off, so the 500 ms baseline before it (2.5–3.0 s) is clear of
the mask offset response. Each cue stays on for 800 ms, so it reverts at least
850 ms before the next cue even at minimum jitter. *ALOUD* sits a full second
before the overt cue, so its visual response does not fall inside the overt
epoch. There is no *INNERLY SAY* header: the participant needs no mode indicator,
since every trial is five covert then one overt, and a flashing header would be
periodic visual stimulation during reading.

**Trial order is fixed before the session starts and never changes.** Nothing
the computer decides about a trial affects which trials come next, so the design
stays balanced however well the recogniser happens to do on the day.

### Trial sequence at a glance

1. **Tone + word + mask** (0–1.8 s).
2. **5 covert cues** (from 3.0 s, 1.8 ± 0.15 s apart): the participant imagines
   the word once at each, one trigger per cue on the screen flip.
3. **ALOUD prompt** (cue 5 + 2 s, 1 s long).
4. **Overt cue** (ALOUD + 2 s), then about 5 s of recording on the headset mic,
   starting at the cue.
5. **DTW classification**: the speech is trimmed, converted to MFCC features and
   compared by DTW against every item's templates. This must fit in 0.25 s.
6. **Feedback**: 1.2 s of message, then 1 s of blank screen.
7. **Optional extras:**
   - A confidently matched response is kept as an extra template.
   - A response that didn't match, or matched weakly, is followed by the
     participant's own training recording of that item (trigger 243).
   - After trials 24 and 48 (at 72 trials) there is a break that waits for a
     key press.
8. **Rest trial** (not every trial, see below).

There is no end-of-trial beep any more.

### Feedback — every trial, always the same length

Immediately after speaking, **every** trial gets a feedback slot: up to 0.25 s
for the computer to score the recording, 1.2 seconds of message, then 1 second
of blank screen (2.45 s in total, measured from the end of the recording). Same
duration on trial 1 and trial 100, whatever happened — including if the
recogniser fails. Nothing about it is random or skipped. The message onset is
marked with a trigger (240 positive / 241 neutral / 242 corrective).

**The first block (14 trials) coaches; after that it keeps score.** Block 1 shows
one short line — *"good — right on the cue"*, *"wait for the cross to change,
then speak"*, *"try to answer a little sooner"*, *"a bit louder / closer to the
mic"*. No points. This is when people are most likely to have the response
timing wrong and least likely to notice unaided.

From block 2 the slot shows points and a streak: **+2** for speaking within the
target window (200–900 ms after the overt cue), **+1** if a little early or late
(150–1500 ms), nothing outside that. Visual reaction times are ~40 ms slower than
auditory ones; the windows were kept from the beep design and should be checked
in the pilot. Points are only given when the item itself matched. The streak
counts consecutive on-target matches; at 5, 10, 15, 20, 25, 30, 40 and 50 in a
row it is shown as *"N IN A ROW"*. Points only ever go up — there is no penalty
and no mistake counter.

The message says how **close** the production was to that participant's own
training recordings:

| What the computer concluded | What the participant sees |
|---|---|
| clearly this item | points and streak |
| audible, but not close to anything | *"not quite that one"* — say it as in training |
| confidently a different item | *"that sounded like a different word"* |
| nothing heard | *"we didn't catch that one"* |

Only the last two mean something went wrong, and the third only appears when the
classifier is confident. If the recogniser itself fails, the participant is shown
the positive message — they are never blamed for audio the computer could not
read.

### The classifier learns as it goes

When a production matches its item with a clear margin, that recording is kept as
an extra template for the class, so the comparison gets more representative as
the session runs. Only confident matches are taken (they must also pass the same
level and duration checks as an enrollment rep), and each class is capped at six
adoptions on top of its six enrollment recordings — twelve total, which is as
many as fit inside the per-trial recognition budget. Adopted audio is written to
`adopted/`, never mixed with the prompted `enrollment/` recordings.

### Rest trials — a condition, not a pause

A rest trial has **the same timeline as a task trial**, with the mask in place of
the word, and stops after cue 5:

| Time (s) | Screen | Trigger |
|---|---|---|
| 0.0 | fixation, alerting tone | 250 |
| 1.0 | mask `#########` for 800 ms (word slot + mask slot) | 255 |
| 1.8 | fixation | — |
| 3.0 onward | 5 cues, same timing and jitter as a task trial | 254 per cue, 252 per revert |
| after cue 5 | 1 s more fixation, then the next trial — no overt, no feedback | — |

The mask without a word is how the participant knows it is a rest trial; there is
no *rest* text. Instruction: *"When the cross changes, just notice it. Don't say
or imagine anything."*

> **Do not tell participants to think *rest* on each cue.** That turns rest into
> a covert-speech condition. Noticing the cue matches its relevance without any
> verbal content.

A rest trial lasts about 12.5 s. The 1 s after the last cue reverts puts the
next trial's tone a full cue interval (1.8 s) after cue 5, so it never lands in
that cue's epoch.

Three settings control how many there are:

```python
REST_PROBABILITY = 0.80          # chance of a rest trial after a task trial
REST_MIN_TRIALS_PER_CLASS = 1    # no rests until every item has had 1 trial
REST_TARGET_MIN = 35             # minimum number of rest trials per session
```

Rests are held back until **every one of the six items has been presented once**,
which usually happens somewhere around trial 10–20 (the trial order is random).
After that a rest follows most trials, and if the count ever falls behind
`REST_TARGET_MIN` with few trials left, the rest stops being random and fires
every trial until the target is met. Measured over 500 shuffled 72-trial
sessions: **median 48 rests, never below 35**.

> **If you are piloting a short run you will see no rests until all six items
> have appeared** — that is the unlock, not a bug. Set
> `REST_MIN_TRIALS_PER_CLASS = 0` to see one immediately when testing the flow.

### Passive-viewing block

A control condition, run as its own block, as in the MEG studies. Each trial is
**identical to a task trial up to cue 5** — tone, word, mask, five cues — with no
*ALOUD* prompt, no overt response and no feedback. Block instruction: *"Read the
word, then watch the cross. Don't say or imagine the word."*

Purpose: any decoding that also appears here comes from reading or from the
cues, not from imagery.

It has its own triggers (word onset 81–93, cue 61–73) and its own rows in the
trial log (`condition = passive`). No rest trials and no breaks inside it.

### Hearing it back

When a production does not match, or matches only weakly, the participant is
shown *"this is how you said it in training"* and hears **their own clearest
recording of that item**. Stress and vowel length drift over a long session and
there is otherwise no way to notice — this was added after a pilot run where the
same word kept failing because it was being said with different stress.

The clip is a real recording, not an average: it is the one rep closest to all
the others in that class. Averaging the recordings would not work — they differ
in length and glottal phase, so a sample-wise mean cancels about **45 %** of the
signal energy and sounds like a quiet smear rather than a clearer word.

Playback happens **after** the feedback slot, so the analysed epochs keep their
fixed timing, and it carries its own trigger (243) so the time it occupies is
identifiable and excludable.

### Breaks

**Two breaks, a third and two thirds of the way through the task block** (at 72
trials: after trial 24 and trial 48). They are **not timed** — the screen waits
for a key press, so the participant can take as long as they want and the
session never moves on while they are still stretching.

The break screen shows points so far, best streak of the session, the
participant's best previous session from session 2 onward, and a progress bar of
**how much of the task block is done** (not accuracy, so it always advances). No
trial count is displayed. The progress bar also appears in the per-trial feedback
slot every 8th trial, drawn inside the same fixed 1.2 s so it never adds time.

Press any key to continue; escape aborts cleanly.

---

## 5. End of session

The console prints *SESSION COMPLETE* (or *SESSION ABORTED*), the subject and
session, the points and best streak, the participant's best score across all
sessions, where the trial log was written, and a **confusion matrix** of prompted
versus recognised items with a pa/ka confusion count (see the notes below).
The personal best is saved even if the session was aborted.

Press **escape at any point** to abort. The recording stream and trigger port are
closed properly and everything captured so far is kept.

---

## What is saved

```
data/sub-01/
  enrollment/ses-01/    every training recording (..._word-pa_rep-01.wav ...;
                        the final spoken check is the last rep number), the
                        saved item templates (..._enrollment-features.npz), and
                        a manifest of the session's settings and measurements,
                        including the measured tone latency, the trial timeline
                        and every training trial's cue times
                        (..._enrollment-manifest.json)
  adopted/ses-01/       task recordings the classifier kept as extra templates
                        (..._trial-023_word-pa.wav)
  logs/                 sub-01_ses-01_trials.csv: one row per trial (task,
                        passive and rest) — see below
                        best.json: the participant's best score across sessions
```

Trial log columns added for this design:

| Column | Meaning |
|---|---|
| `condition` | `task`, `passive` or `rest` |
| `presentation_id` | unique per trial; all five cue epochs of one presentation share it, so keep them in the same cross-validation fold |
| `cue_times` | the five scheduled cue onsets, s from the tone |
| `cue_jitters` | the jitter drawn for each of the four inter-cue intervals |
| `cue_flip_times` | the measured flip time of each cue |
| `overt_cue_time` | measured flip time of the overt cue (task only) |
| `overt_onset_latency_ms` | empty; filled in from offline annotation of the audio. `onset_ms` is the online estimate |
| `interchangeable` | the recogniser heard a configured partner item (see notes); feedback treated it as a match, `true_verdict` did not |

If a session is re-run and its log file was written with the old column layout,
the new rows go to `..._trials-2.csv` rather than being appended under the wrong
header.

The C920 audio (stream `MicAudio`) and the triggers (stream `Triggers`, also
sent to the EEG over COM3) go out through LSL and must be recorded separately,
e.g. with LabRecorder. They run continuously from the welcome screen onwards —
so the training speech is captured too, and is usable as a clean set of
spoken-aloud trials in its own right.

---

## Trigger codes

Each item has a base code — pa 1, ka 2, tea 3, passenger 11, catalogue 12,
teelomick 13 — and each event type adds a fixed offset. The table lives in
`triggers.py`, which refuses to load if two events share a code. (The previous
table used 241 and 242 twice, for the hello/goodbye final check and for
neutral/corrective feedback.)

| Code | Event |
|---|---|
| 1, 2, 3 / 11, 12, 13 | covert cue, task: pa, ka, tea / passenger, catalogue, teelomick |
| 41, 42, 43 / 51, 52, 53 | word onset, task |
| 61, 62, 63 / 71, 72, 73 | cue, passive viewing |
| 81, 82, 83 / 91, 92, 93 | word onset, passive viewing |
| 101, 102, 103 / 111, 112, 113 | overt cue, task |
| 200 | practice trial (*bat*): every cue and the overt cue |
| 201, 202, 203 / 211, 212, 213 | training: paced spoken repetitions |
| 221, 222, 223 / 231, 232, 233 | training: final spoken check |
| 240 / 241 / 242 | feedback positive / neutral / corrective |
| 243 | reference playback starts |
| 250 | alerting tone (sent when it becomes audible) |
| 251 | mask onset |
| 252 | cue revert |
| 253 | *ALOUD* prompt onset |
| 254 | cue, rest trial |
| 255 | rest trial start (mask onset) |

Cue codes do not carry the repetition index; it is the position in `cue_times`
in the trial log. Training trials send no word-onset code (their mask, 251, and
the training codes mark them). All visual events are sent on the screen flip.

---

## Notes for the person running it

- **Say the briefing** (section 4) in those words or close to them, including
  the sentence about the score. This is not a courtesy. If a participant
  believes the score reflects their imagery, they have a direct reason to
  quietly mouth or subvocalise the word during the covert cues — the one
  artifact that would invalidate the entire result. One sentence removes the
  incentive.
- **Speak when the cross changes, not before.** Worth saying out loud to the
  participant even though it is on screen.
- **The display is generous on purpose.** When the computer is unsure it shows
  the encouraging message. What it actually concluded is written to the trial
  log, and the two deliberately disagree — analyse the log, never the screen.
- **The headset must not move** between the training stage and the task, and
  ideally not between sessions. Everything is compared against how the
  participant sounded through that microphone in that position.
- **Watch the console during training.** Each item prints whether its recordings
  passed. An item that keeps failing usually means the participant is too quiet
  or too far from the microphone — fix it then, not afterwards.
- **pa and ka may be confused by the recogniser.** They are short CV syllables
  that differ only in the onset. A mismatch is only shown when the classifier is
  confident. If the confusion matrix at the end of a pilot shows frequent pa/ka
  confusions, set `FEEDBACK_INTERCHANGEABLE = (("pa", "ka"),)` in
  `enrollment.py`: they are then treated as a match **for feedback only**, the
  true verdict is kept in the log and the trial is flagged `interchangeable`.
- **The feedback is for the participant, not for the analysis.** It is accurate
  enough to keep the task engaging, but the real scoring of what was said should
  be done offline from the saved audio.
- **Cues are visual, so their markers need no latency correction.** Only the
  alerting tone is affected by audio output latency; it is started early by the
  amount measured at the start of the session (saved in the enrollment manifest),
  so trigger 250 marks when it is heard. The tone also serves as the fiducial for
  aligning the LSL audio.

---

## Pilot checks before locking the design

1. **Word duration.** Can every participant read *teelomick* in 400 ms? If not,
   lengthen `WORD_DURATION` for **all** items, not just that one.
2. **Cue detection.** Overt onset latencies after the cue should be tight, with
   no missed cues. If cues are missed, raise the colour contrast before changing
   anything else.
3. **Photodiode.** Trigger-to-flip lag constant within a frame.
4. **pa/ka confusion** in the recogniser (confusion matrix at session end).
5. **Session length** with the passive block added and the current rest
   settings.
6. **Feedback timing windows** (200–900 ms / 150–1500 ms) against the visual
   reaction times actually observed.
