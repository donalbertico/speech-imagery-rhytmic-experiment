"""Feedback stage: the participant-facing game.

Replaces the old ad-hoc score screen. It is **not a measurement** -- the real
scoring happens offline from the saved audio, and the trial log always records
what the classifier actually concluded alongside what was displayed.

The display tells the participant how CLOSE their production was to their own
training recordings: clearly matched, not close to anything in particular, or
clearly a different word. It is honest rather than uniformly encouraging,
because "not close" is information they can act on -- but it never claims
certainty the classifier does not have, and a recogniser error always shows as
positive rather than blaming the participant for audio we could not read.

Three things this file guarantees, because the analysis depends on them:

* **The slot is unconditional.** Every trial gets a feedback display of the same
  duration, trial 1 to the last, whatever happened. No random gating, no trial
  index thresholds, no skipping on exception.
* **The post-overt tail is constant.** Recognition is given a fixed budget and
  the display is truncated if it overruns, so the interval between the overt
  capture and the next cue never varies by verdict, phase or message.
* **Nothing about imagery is ever scored or mentioned.** Points come from
  response *timing*, which is class-fair, unfakeable by subvocalising, and is
  the behaviour worth shaping. If the participant believed the score reflected
  imagery quality they would have an incentive to subvocalise during the covert
  window -- the one artifact that would invalidate a positive decoding result.
"""
import json
import os

from psychopy import core, event, visual

import triggers as trg
from enrollment import AbortExperiment, check_abort, wait_until

# --------------------------------------------------------------------------
# Fixed timing -- do not make any of this conditional
# --------------------------------------------------------------------------
RECOGNITION_BUDGET_S = 0.25   # recognition must fit here; display absorbs overrun
FEEDBACK_DISPLAY_S = 1.20
GUARD_S = 1.00                # blank; lets the feedback-evoked response resolve
POST_OVERT_TAIL_S = RECOGNITION_BUDGET_S + FEEDBACK_DISPLAY_S + GUARD_S  # 2.45

# --- Response timing, the only graded axis -------------------------------
# Measured from the overt cue (a visual colour change). Visual reaction times
# run ~40 ms slower than auditory ones; the windows are kept as they were for
# the go-beep and should be checked in the pilot.
ONSET_TARGET_MS = (200, 900)      # full bonus
ONSET_ACCEPT_MS = (150, 1500)     # accepted, no bonus
POINTS_ON_TIME = 2
POINTS_ACCEPTED = 1

# --- Session structure ---------------------------------------------------
# Where the instructional phase ends and scoring begins.
TRIALS_PER_BLOCK = 14
INSTRUCTIONAL_BLOCKS = 1          # block 1 instructs; later blocks keep score

# Two breaks, at a third and two thirds of the way through, held open until the
# experimenter or participant presses a key. Unlike the rests these are NOT
# timed: the session should wait for a person rather than move on while they are
# still stretching. They are also the only place the score, the best streak and
# the cross-session personal best are ever shown -- the per-trial slot is too
# short for anything but the current streak.
BREAK_FRACTIONS = (1 / 3, 2 / 3)
STREAK_MILESTONES = (5, 10, 15, 20, 25, 30, 40, 50)

# Every Nth feedback slot also shows the session progress bar. Inside the same
# fixed 1.20 s -- it is drawn alongside the message, never added after it, so the
# post-overt tail stays identical on every trial. Occasional rather than always,
# so "how far through am I" stays a small reward rather than wallpaper.
PROGRESS_EVERY_N_TRIALS = 8

# Trigger at feedback onset, coded by DISPLAYED valence, so these samples are
# cleanly excludable from imagery analysis -- and analysable in their own right
# as a within-subject feedback-response dataset.
FEEDBACK_CODES = dict(trg.FEEDBACK_CODES)    # 240 / 241 / 242

# Level checks reuse the enrollment thresholds.
QUIET_SNR_DB = 6.0
CLIPPED_FRACTION = 0.001


def timing_outcome(onset_ms):
    """'none' | 'early' | 'accepted' | 'on_time' | 'late'."""
    if onset_ms is None:
        return "none"
    if onset_ms < ONSET_ACCEPT_MS[0]:
        return "early"
    if onset_ms > ONSET_ACCEPT_MS[1]:
        return "late"
    if ONSET_TARGET_MS[0] <= onset_ms <= ONSET_TARGET_MS[1]:
        return "on_time"
    return "accepted"


def display_valence(true_verdict):
    """What the participant is told, by how sure the classifier is.

    The verdicts describe how CLOSE the production was to that word's own
    templates, so the wording follows the same three levels:

        positive   -- clearly matched this word
        neutral    -- audible but not close to anything in particular
        corrective -- either clearly a different word, or nothing heard

    A recogniser error still shows positive: the participant must never be told
    they were wrong on the strength of audio the classifier could not read.
    """
    if true_verdict in ("NO_SPEECH", "NO_UTTERANCE", "MISMATCH"):
        return "corrective"
    if true_verdict in ("LOW_CONFIDENCE", "UNDECIDABLE"):
        return "neutral"
    return "positive"


class BestRecord:
    """Cross-session personal best, the main lever against between-session dropout."""

    def __init__(self, paths):
        self.path = os.path.join(paths.logs_dir, "best.json")
        self.data = {"best_points": 0, "best_streak": 0, "sessions": 0}
        try:
            with open(self.path, encoding="utf-8") as fh:
                self.data.update(json.load(fh))
        except Exception:
            pass

    @property
    def points(self):
        return int(self.data.get("best_points", 0))

    def update_and_save(self, points, streak):
        self.data["best_points"] = max(self.points, int(points))
        self.data["best_streak"] = max(int(self.data.get("best_streak", 0)),
                                       int(streak))
        self.data["sessions"] = int(self.data.get("sessions", 0)) + 1
        try:
            with open(self.path, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh, indent=2)
        except Exception as e:
            print(f"[feedback] could not write {self.path}: {e}")


class FeedbackStage:
    """Owns the feedback slot and the running game state."""

    def __init__(self, win, send_trigger, paths, trials_total,
                 timing_only=False):
        self.win = win
        self.send_trigger = send_trigger
        self.paths = paths
        self.trials_total = max(1, int(trials_total))
        self.timing_only = timing_only

        self.points = 0
        self.streak = 0
        self.best_streak = 0
        self.trials_done = 0
        self.consecutive_off_window = 0
        self.best = BestRecord(paths)

        self.main = visual.TextStim(win, text="", pos=(0, 0.02), height=0.075,
                                    color="white", bold=True)
        self.sub = visual.TextStim(win, text="", pos=(0, -0.09), height=0.042,
                                   color="white")
        self.head = visual.TextStim(win, text="", pos=(0, 0.28), height=0.05,
                                    color="cyan")
        self.foot = visual.TextStim(win, text="", pos=(0, -0.30), height=0.04,
                                    color="yellow")
        bar_w, bar_y = 0.6, -0.19
        self.bar_w = bar_w
        self.bar_track = visual.Rect(win, width=bar_w, height=0.03,
                                     pos=(0, bar_y), lineColor="white",
                                     lineWidth=2)
        self.bar_fill = visual.Rect(win, width=0, height=0.03,
                                    pos=(-bar_w / 2, bar_y), fillColor="lime",
                                    anchor="left")

        # Trial numbers the breaks fall after, from the fractions above.
        self.break_trials = sorted({
            max(1, int(round(f * self.trials_total)))
            for f in BREAK_FRACTIONS
            if 0 < int(round(f * self.trials_total)) < self.trials_total})

    # -- phase ------------------------------------------------------------
    def block_index(self, trial_number):
        """1-based block number for a 1-based trial number."""
        return (max(1, int(trial_number)) - 1) // TRIALS_PER_BLOCK + 1

    def phase(self, trial_number):
        return ("instructional"
                if self.block_index(trial_number) <= INSTRUCTIONAL_BLOCKS
                else "motivational")

    def is_break_point(self, trial_number):
        return int(trial_number) in self.break_trials

    # -- the slot ---------------------------------------------------------
    def run(self, clock, trial_number, true_verdict, metrics):
        """Hold the feedback + guard slot. `clock` starts when the record ended.

        Returns a dict of what was shown and awarded, for the trial log.
        """
        self.trials_done += 1
        phase = self.phase(trial_number)
        valence = display_valence(true_verdict)
        outcome = timing_outcome(metrics.get("onset_ms"))
        if outcome in ("none", "early", "late") or valence != "positive":
            awarded = 0
        elif outcome == "on_time":
            awarded = POINTS_ON_TIME
        else:
            awarded = POINTS_ACCEPTED

        on_target = (outcome == "on_time" and valence == "positive")
        if phase != "instructional":
            self.points += awarded          # points never decrease
        if on_target:
            self.streak += 1
            self.best_streak = max(self.best_streak, self.streak)
            self.consecutive_off_window = 0
        else:
            self.streak = 0
            self.consecutive_off_window += 1

        if phase == "instructional":
            main, sub, colour = self._instructional(valence, outcome, metrics,
                                                    true_verdict)
        else:
            main, sub, colour = self._motivational(valence, outcome, awarded,
                                                   true_verdict)

        show_progress = (PROGRESS_EVERY_N_TRIALS > 0
                         and self.trials_done % PROGRESS_EVERY_N_TRIALS == 0)
        self._show(clock, main, sub, colour, valence,
                   show_progress=show_progress)
        return {"displayed_verdict": valence, "points_awarded": awarded,
                "streak_at_trial": self.streak, "phase": phase,
                "timing_outcome": outcome}

    def _instructional(self, valence, outcome, metrics, true_verdict):
        """Block 1: corrective information, no score.

        This is when participants are most likely to be miscalibrated on the
        response window and least likely to work it out unaided, so the slot
        spends its time on instruction rather than points.
        """
        # Closeness first: a timing hint is no use if the word itself did not
        # land, and the verdict already says how sure we are about that.
        if valence == "corrective":
            if true_verdict == "MISMATCH":
                return ("that sounded like a different word", "", "orange")
            return "we didn't catch that one", "", "orange"
        if valence == "neutral":
            return ("not quite that one - say it as you did in training",
                    "", "orange")
        if metrics.get("clipped_frac", 0) > CLIPPED_FRACTION:
            return "ease back from the mic a little", "", "orange"
        if metrics.get("snr_db") is not None and metrics["snr_db"] < QUIET_SNR_DB:
            return "a bit louder / closer to the mic", "", "orange"
        if outcome == "early":
            return "wait for the cross to change, then speak", "", "orange"
        if outcome == "late" or (metrics.get("onset_ms") or 0) > ONSET_TARGET_MS[1]:
            return "try to answer a little sooner", "", "orange"
        return "good - right on the cue", "", "lime"

    def _motivational(self, valence, outcome, awarded, true_verdict):
        """Blocks 2+: points and streaks.

        Non-punitive but no longer uniformly encouraging: the participant is
        told when the production was not close, because that is information they
        can act on, and because saying "excellent" to a mismatch teaches the
        wrong thing.
        """
        if valence == "corrective":
            if true_verdict == "MISMATCH":
                return ("that sounded like a different word", "no points", "orange")
            return "we didn't catch that one", "", "orange"
        if valence == "neutral":
            return ("not quite that one", "say it as you did in training",
                    "orange")

        if outcome == "on_time":
            main = f"+{awarded}   streak {self.streak}"
            colour = "lime"
            if self.streak in STREAK_MILESTONES:
                # Emphasis inside the same slot -- no extra time, no animation.
                return f"{self.streak} IN A ROW", main, "yellow"
            return main, "", colour

        # Accepted but off the target window.
        main = f"+{awarded}" if awarded else "keep going"
        hint = ""
        if self.consecutive_off_window >= 2:
            hint = ("wait for the cross to change, then speak"
                    if outcome == "early" else "try to answer a little sooner")
        return main, hint, "lime"

    def _show(self, clock, main, sub, colour, valence, show_progress=False):
        """Display for the fixed slot, then hold the guard interval.

        Both deadlines are measured from the moment the recording ended, so a
        slow recognition eats into the display rather than stretching the trial.
        The progress bar, when shown, is drawn INSIDE this window alongside the
        message -- it never adds time.
        """
        self.main.text, self.main.color = main, colour
        self.sub.text = sub
        if show_progress:
            self.bar_fill.width = (min(1.0, self.trials_done
                                       / max(1, self.trials_total))
                                   * self.bar_w)

        display_until = RECOGNITION_BUDGET_S + FEEDBACK_DISPLAY_S
        guard_until = display_until + GUARD_S

        self.send_trigger(FEEDBACK_CODES[valence])
        while clock.getTime() < display_until:
            check_abort()
            self.main.draw()
            if sub:
                self.sub.draw()
            if show_progress:
                self.bar_track.draw()
                self.bar_fill.draw()
            self.win.flip()

        # Blank guard, no trigger. `wait_until` sleeps through the slack and
        # polls escape; spinning here would burn a full CPU core for a second on
        # every trial and can disturb the timing it is meant to protect.
        self.win.flip()
        wait_until(clock, guard_until)

    # -- keypress break ----------------------------------------------------
    def run_break(self, trial_number):
        """Hold until a key is pressed. Outside every analysis epoch.

        Deliberately untimed -- the participant may want ten seconds or two
        minutes, and a session that moves on while they are still stretching
        costs more trials than the break saves.
        """
        done, total = self.trials_done, self.trials_total
        self.head.text = "break"
        self.main.text = f"{self.points} points"
        self.main.color = "white"

        tail = f"best streak this session: {self.best_streak}"
        personal = self.best.points
        if personal:
            tail += f"\nyour best session so far: {personal} points"
        self.sub.text = tail
        self.foot.text = "press any key when you're ready to continue"
        self.bar_fill.width = min(1.0, done / max(1, total)) * self.bar_w

        self.head.draw()
        self.main.draw()
        self.sub.draw()
        self.bar_track.draw()
        self.bar_fill.draw()
        self.foot.draw()
        self.win.flip()

        keys = event.waitKeys()
        if keys and "escape" in keys:
            raise AbortExperiment("escape during the break")
        self.win.flip()

    def finish(self):
        self.best.update_and_save(self.points, self.best_streak)
        return {"points": self.points, "best_streak": self.best_streak,
                "personal_best": self.best.points}
