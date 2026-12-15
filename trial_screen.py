"""What the participant sees and hears during a trial.

Shared by the task, passive-viewing, rest and training trials, so all four
use the same fixation cross, word rendering, mask, cue and tone. The timeline
values come from the script's constants (see `Timing`); nothing here is
re-typed.

Two timing rules apply everywhere:

* **Triggers go out on the screen flip** (`win.callOnFlip`), not after it, and
  the flip time of every cue is logged. Verify the trigger-to-flip lag once with
  a photodiode on the cue location.
* **The only sound is the alerting tone at t = 0.** `play()` returns long before
  the tone is audible, so the tone is started `AUDIO_LATENCY_S` early and the
  trial clock is zeroed when it is heard.
"""
import random
from dataclasses import dataclass

from psychopy import visual

import enrollment as enroll
import triggers as trg
from enrollment import check_abort, wait_until


@dataclass
class Timing:
    """The trial timeline, in seconds from the tone (t = 0)."""
    word_onset: float
    word_duration: float
    mask_duration: float
    first_cue: float
    n_reps: int
    cue_interval: float
    cue_jitter: float
    cue_hold: float
    prompt_delay: float
    prompt_duration: float
    overt_delay: float
    iti_fixation: float        # fixation before the tone is started
    trial_tail: float          # rest/passive: hold after the last cue reverts

    @property
    def mask_onset(self):
        return self.word_onset + self.word_duration

    @property
    def fixation_onset(self):
        return self.mask_onset + self.mask_duration

    def check(self, rep_window_s):
        """Refuse a timeline that breaks the rules the design depends on."""
        shortest = self.cue_interval - self.cue_jitter
        problems = []
        if self.first_cue <= self.fixation_onset:
            problems.append("first cue comes before the mask is off")
        if self.cue_hold >= shortest:
            problems.append("a cue would still be on when the next one starts")
        if rep_window_s > shortest:
            problems.append(f"training window {rep_window_s}s is longer than the "
                            f"shortest cue interval {shortest:.2f}s")
        if problems:
            raise ValueError("bad trial timing: " + "; ".join(problems))


def _cross_vertices(size, thickness):
    """A filled plus sign, as one polygon, so its pixel area is fixed."""
    a, b = size / 2.0, thickness / 2.0
    return [(-b, a), (b, a), (b, b), (a, b), (a, -b), (b, -b),
            (b, -a), (-b, -a), (-b, -b), (-a, -b), (-a, b), (-b, b)]


class TrialScreen:
    """Fixation cross, word, mask, ALOUD prompt and cue, plus the tone."""

    def __init__(self, win, timing, send_trigger, tone, neutral_colour,
                 cue_colour, mask_text, word_height=0.10, font='Courier New',
                 cross_size=0.12, cross_thickness=0.025, prompt_text='ALOUD'):
        self.win = win
        self.t = timing
        self.send_trigger = send_trigger
        self.tone = tone
        self.neutral_colour = neutral_colour
        self.cue_colour = cue_colour
        self.frame_s = getattr(win, 'monitorFramePeriod', 0) or 1.0 / 60

        self.fixation = visual.ShapeStim(
            win, vertices=_cross_vertices(cross_size, cross_thickness),
            fillColor=neutral_colour, lineColor=None, lineWidth=0,
            colorSpace='rgb', pos=(0, 0), closeShape=True)
        # Monospaced so every 9-letter item and the 9-character mask cover the
        # same area. Same font, size and position for every item.
        self.word = visual.TextStim(win, text='', font=font, height=word_height,
                                    color='white', pos=(0, 0))
        self.mask = visual.TextStim(win, text=mask_text, font=font,
                                    height=word_height, color='white',
                                    pos=(0, 0))
        self.prompt = visual.TextStim(win, text=prompt_text, height=0.06,
                                      color='white', pos=(0, 0.12))

    # -- drawing ------------------------------------------------------------
    def _draw(self, screen):
        if screen == 'word':
            self.word.draw()
        elif screen == 'mask':
            self.mask.draw()
        elif screen == 'cue':
            self.fixation.fillColor = self.cue_colour
            self.fixation.draw()
        elif screen in ('fix', 'prompt'):
            self.fixation.fillColor = self.neutral_colour
            self.fixation.draw()
            if screen == 'prompt':
                self.prompt.draw()

    def _play(self, clock, events, end_t):
        """Show a sequence of screens, each from its onset to the next one.

        `events` is [(onset_s, screen, trigger_code_or_None, label_or_None)].
        A screen change is drawn on the flip nearest its onset; its trigger and
        its timestamp are both taken on that flip. The last screen is held
        until `end_t`. Returns {label: [flip time, ...]}.
        """
        stamps = {}
        pending = sorted(events, key=lambda e: e[0])
        current = None
        half = self.frame_s / 2.0
        # Each loop starts just after a vsync, so whatever is drawn now appears
        # one frame later. Committing 1.5 frames ahead lands the change on the
        # vsync nearest its onset instead of the one after it.
        lookahead = 1.5 * self.frame_s

        def stamp(label):
            stamps.setdefault(label, []).append(clock.getTime())

        while True:
            check_abort()
            now = clock.getTime()
            if pending and now >= pending[0][0] - lookahead:
                _, current, code, label = pending.pop(0)
                if code is not None:
                    self.win.callOnFlip(self.send_trigger, code)
                if label:
                    self.win.callOnFlip(stamp, label)
            elif not pending and now >= end_t - half:
                return stamps
            self._draw(current)
            self.win.flip()

    # -- trial phases -------------------------------------------------------
    def show_fixation(self):
        self._draw('fix')
        self.win.flip()

    def begin(self, clock):
        """Fixation, then the alerting tone. Returns with `clock` at 0 = tone.

        The tone is started AUDIO_LATENCY_S early so that it is *heard* at
        t = 0, which is when the trial clock is zeroed and trigger 250 is sent.
        """
        self.show_fixation()
        latency = max(0.0, float(enroll.AUDIO_LATENCY_S))
        lead = max(self.t.iti_fixation, latency + 0.05)
        clock.reset()
        wait_until(clock, lead - latency)
        self.tone.stop()
        self.tone.play()
        wait_until(clock, lead)
        clock.reset()
        self.send_trigger(trg.TONE_CODE)

    def show_word(self, clock, word, word_code, rest=False):
        """Word (or, on rest trials, the mask alone), mask, back to fixation.

        Rest: the mask fills the word slot AND the mask slot, marked 255.
        Returns when the fixation is back on screen.
        """
        t = self.t
        if rest:
            events = [(t.word_onset, 'mask', trg.REST_START_CODE, 'word'),
                      (t.fixation_onset, 'fix', None, None)]
        else:
            self.word.text = word
            events = [(t.word_onset, 'word', word_code, 'word'),
                      (t.mask_onset, 'mask', trg.MASK_CODE, None),
                      (t.fixation_onset, 'fix', None, None)]
        return self._play(clock, events, t.fixation_onset)

    def cue_schedule(self, rng=None):
        """Cue onsets with a fresh uniform jitter on each inter-cue interval.

        Returns (onsets, jitters): `jitters[i]` is what was added to the
        interval between cue i and cue i+1, so there is one fewer than cues.
        """
        rng = rng or random
        t = self.t
        jitters = [rng.uniform(-t.cue_jitter, t.cue_jitter)
                   for _ in range(t.n_reps - 1)]
        onsets = [t.first_cue]
        for j in jitters:
            onsets.append(onsets[-1] + t.cue_interval + j)
        return onsets, jitters

    def run_cues(self, clock, onsets, cue_code, until=None):
        """The production cues. Returns the flip time of every cue onset.

        Each cue holds CUE_HOLD then reverts (252). The fixation is then held
        until `until` (default: the last revert).
        """
        hold = self.t.cue_hold
        events = []
        for onset in onsets:
            events.append((onset, 'cue', cue_code, 'cue'))
            events.append((onset + hold, 'fix', trg.CUE_REVERT_CODE, None))
        end_t = max(onsets[-1] + hold, until or 0.0)
        return self._play(clock, events, end_t).get('cue', [])

    def show_prompt(self, clock, at):
        """The static ALOUD prompt for PROMPT_DURATION, then fixation."""
        events = [(at, 'prompt', trg.PROMPT_CODE, None),
                  (at + self.t.prompt_duration, 'fix', None, None)]
        self._play(clock, events, at + self.t.prompt_duration)

    def run_overt_cue(self, clock, at, code, until):
        """The overt cue -- the same colour change as a covert one.

        Returns its flip time. Fixation is held until `until`, which the
        caller sets to the end of the recording window.
        """
        events = [(at, 'cue', code, 'overt'),
                  (at + self.t.cue_hold, 'fix', trg.CUE_REVERT_CODE, None)]
        stamps = self._play(clock, events, until)
        return stamps.get('overt', [at])[0]
