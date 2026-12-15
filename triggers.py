"""Every EEG trigger code, in one table.

The script, the training stage and the feedback stage all import from here, so
no two events can end up sharing a code. (The previous layout kept the codes in
three files, which is how the training final check for hello/goodbye and the
neutral/corrective feedback both ended up on 241/242.)

Class codes are built as OFFSET + class base, so each event type keeps the same
units digit for the same word:

    base        pa 1   ka 2   tea 3   passenger 11   catalogue 12   teelomick 13
    +0          covert cue, task
    +40         word onset, task
    +60         cue, passive viewing
    +80         word onset, passive viewing
    +100        overt cue, task
    +200        training: paced spoken repetitions
    +220        training: final spoken check

Cue codes do not carry the repetition index. That goes in the trial CSV.
"""

CLASS_BASE = {
    'pa': 1, 'ka': 2, 'tea': 3,
    'passenger': 11, 'catalogue': 12, 'teelomick': 13,
}

COVERT_CUE_OFFSET = 0
WORD_ONSET_OFFSET = 40
PASSIVE_CUE_OFFSET = 60
PASSIVE_WORD_OFFSET = 80
OVERT_CUE_OFFSET = 100
TRAINING_REP_OFFSET = 200
TRAINING_CHECK_OFFSET = 220


def _table(offset):
    return {w: offset + b for w, b in CLASS_BASE.items()}


COVERT_CUE_CODES = _table(COVERT_CUE_OFFSET)
WORD_ONSET_CODES = _table(WORD_ONSET_OFFSET)
PASSIVE_CUE_CODES = _table(PASSIVE_CUE_OFFSET)
PASSIVE_WORD_CODES = _table(PASSIVE_WORD_OFFSET)
OVERT_CUE_CODES = _table(OVERT_CUE_OFFSET)
TRAINING_REP_CODES = _table(TRAINING_REP_OFFSET)
TRAINING_CHECK_CODES = _table(TRAINING_CHECK_OFFSET)

# The practice trial at the start of training (non-stimulus word, not
# enrolled). One code for every event in it that would otherwise carry a class.
PRACTICE_CODE = 200

FEEDBACK_CODES = {'positive': 240, 'neutral': 241, 'corrective': 242}
REFERENCE_CODE = 243        # reference playback starts
TONE_CODE = 250             # alerting tone, trial start
MASK_CODE = 251             # mask onset (task, passive, training)
CUE_REVERT_CODE = 252       # cross back to neutral
PROMPT_CODE = 253           # ALOUD prompt onset
REST_CUE_CODE = 254         # cue in a rest trial
REST_START_CODE = 255       # rest trial start (mask onset)


def _check_unique():
    tables = [COVERT_CUE_CODES, WORD_ONSET_CODES, PASSIVE_CUE_CODES,
              PASSIVE_WORD_CODES, OVERT_CUE_CODES, TRAINING_REP_CODES,
              TRAINING_CHECK_CODES]
    codes = [c for t in tables for c in t.values()]
    codes += [PRACTICE_CODE, *FEEDBACK_CODES.values(), REFERENCE_CODE,
              TONE_CODE, MASK_CODE, CUE_REVERT_CODE, PROMPT_CODE,
              REST_CUE_CODE, REST_START_CODE]
    dupes = sorted({c for c in codes if codes.count(c) > 1})
    if dupes:
        raise RuntimeError(f"trigger codes used twice: {dupes}")
    bad = [c for c in codes if not 0 < c <= 255]
    if bad:
        raise RuntimeError(f"trigger codes outside 1-255: {bad}")


_check_unique()
