"""Signal-processing primitives for enrollment and the prompt-mismatch detector.

Pure numpy/scipy on purpose. The PsychoPy environment (`pshyco`) pins
numpy 1.24 / scipy 1.10 and has no librosa; pulling numba/llvmlite into a
working stimulus-presentation environment is not worth the handful of lines it
would save. Nothing here touches hardware, so all of it can be exercised
without opening a mic, a serial port or a window.

Everything assumes 16 kHz mono float32 in [-1, 1] unless stated otherwise.
"""
import numpy as np
from scipy.fft import dct
from scipy.signal import butter, filtfilt, iirnotch, sosfiltfilt

FEATURE_RATE = 16000          # one rate end to end: capture, templates, tests
INT16_FULL_SCALE = 32768.0

# Bumped whenever a change to `mfcc` (or the filtering ahead of it) makes stored
# feature arrays incomparable with freshly computed ones. Cached templates
# carrying a different signature are rebuilt from their WAVs rather than used,
# because mixing the two silently compares different feature spaces -- and when
# the widths differ it does not even fail cleanly, it fails inside DTW with a
# numpy broadcast error a long way from the cause.
FEATURE_SIGNATURE = "hp80-notch1760-mfcc16x32-nodelta-cmn"

FRAME_S = 0.025               # 25 ms analysis window
HOP_S = 0.010                 # 10 ms hop


# --------------------------------------------------------------------------
# I/O
# --------------------------------------------------------------------------
# A noise-gated capture stream can carry an infrasonic transient -- measured at
# ~25 Hz, around -5 dBFS, present in EVERY recorded window even with nothing
# playing (a gate opening or closing is a DC step).
# It is 20-25 dB above conversational speech, so an unfiltered window makes the
# VAD lock onto the thump instead of the voice (reporting ~0.1 s "words") and
# makes the LPC fit formants to it (F2 for 'e' and 'u' both landing near
# 1750 Hz, i.e. indistinguishable). Speech has essentially no energy below
# ~80 Hz, so removing that band costs nothing and is standard practice anyway.
HIGHPASS_HZ = 80.0
HIGHPASS_ORDER = 4
_HPF_CACHE = {}


def _highpass_sos(rate):
    sos = _HPF_CACHE.get(rate)
    if sos is None:
        sos = butter(HIGHPASS_ORDER, HIGHPASS_HZ / (rate / 2.0),
                     btype="highpass", output="sos")
        _HPF_CACHE[rate] = sos
    return sos


def highpass(x, rate):
    """Remove sub-speech rumble. Zero-phase, so onsets do not shift."""
    if x.size < 3 * (HIGHPASS_ORDER + 1):
        return x
    return sosfiltfilt(_highpass_sos(rate), x.astype(np.float64)).astype(np.float32)


# The go-beep is a pure tone (sound.Sound('A', octave=6) = 1760 Hz). The guard
# drain is supposed to keep it out of the kept window, but measured on real
# recordings the beep rings on for a median 100 ms and up to 480 ms past where
# the guard expects it to end -- the speakers keep sounding after the 80 ms tone
# stops. A leaked beep is ~25-200x the surrounding level at 1760 Hz, so the VAD
# latches onto it, reports it as the start of the utterance, and inflates the
# duration (a 'goodbye' measured 0.88 s instead of 0.52 s).
#
# A narrow notch removes it whatever the timing does, which a fixed guard cannot.
# It costs a ~50 Hz sliver of spectrum, applied identically to templates and test
# bursts so it cannot shift one relative to the other.
BEEP_HZ = 1760.0
NOTCH_Q = 35.0
NOTCH_HARMONICS = 2
_NOTCH_CACHE = {}


def _notch_sos(rate):
    sos = _NOTCH_CACHE.get(rate)
    if sos is None:
        sections = []
        for k in range(1, NOTCH_HARMONICS + 1):
            f = BEEP_HZ * k
            if f >= rate / 2.0 - 100.0:
                break
            b, a = iirnotch(f / (rate / 2.0), NOTCH_Q)
            sections.append(np.concatenate([b, a]))
        sos = np.array(sections) if sections else None
        _NOTCH_CACHE[rate] = sos
    return sos


def notch_beep(x, rate):
    """Remove the go-beep tone (and one harmonic). Zero-phase."""
    sos = _notch_sos(rate)
    if sos is None or x.size < 30:
        return x
    y = x.astype(np.float64)
    for row in sos:
        y = filtfilt(row[:3], row[3:], y)
    return y.astype(np.float32)


def audiodata_to_float(audio_data, rate=FEATURE_RATE, filter_rumble=True):
    """`speech_recognition.AudioData` -> (float32 mono in [-1, 1], rate).

    `get_raw_data` resamples only when the mic did not already open at `rate`,
    so this is a memcpy in the normal case. The high-pass is applied here, at the
    single point every capture path goes through, so enrollment templates and
    in-task bursts are always filtered identically -- filtering one and not the
    other would move the feature space out from under the templates.
    """
    pcm = audio_data.get_raw_data(convert_rate=rate, convert_width=2)
    x = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / INT16_FULL_SCALE
    if filter_rumble:
        x = notch_beep(highpass(x, rate), rate)
    return x, rate


def beep_leak_ratio(x, rate, win_s=0.02, n_start=8):
    """How much louder 1760 Hz is at the window start than across the window.

    Used as a runtime check that the guard is still doing its job on whatever
    hardware is plugged in, rather than trusting a margin tuned on one rig.
    """
    n = int(win_s * rate)
    if x.size < n * (n_start + 4):
        return 0.0
    k = np.exp(-2j * np.pi * BEEP_HZ * np.arange(n) / rate) * np.hanning(n)
    mags = np.array([abs(np.dot(x[i:i + n], k)) / n
                     for i in range(0, x.size - n, n)])
    return float(mags[:n_start].max() / max(float(np.median(mags)), 1e-9))


# --------------------------------------------------------------------------
# Level metrics (quality gating)
# --------------------------------------------------------------------------
def rms(x):
    """Root-mean-square level of `x` (0..1 for full-scale float audio)."""
    if x.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))


def clipped_fraction(x, threshold=0.995):
    """Fraction of samples at (or beyond) digital full scale."""
    if x.size == 0:
        return 0.0
    return float(np.mean(np.abs(x) >= threshold))


def frame_signal(x, rate, frame_s=FRAME_S, hop_s=HOP_S):
    """Split into overlapping frames. Returns (frames[n, frame_len], hop_len)."""
    frame_len = max(1, int(round(frame_s * rate)))
    hop_len = max(1, int(round(hop_s * rate)))
    if x.size < frame_len:
        padded = np.zeros(frame_len, dtype=np.float32)
        padded[: x.size] = x
        return padded[None, :], hop_len
    n = 1 + (x.size - frame_len) // hop_len
    idx = np.arange(frame_len)[None, :] + hop_len * np.arange(n)[:, None]
    return x[idx], hop_len


def frame_rms_db(frames):
    """Per-frame RMS in dBFS."""
    r = np.sqrt(np.mean(np.square(frames.astype(np.float64)), axis=1))
    return 20.0 * np.log10(r + 1e-10)


# --------------------------------------------------------------------------
# Voice activity detection
# --------------------------------------------------------------------------
def vad_bounds(x, rate, floor_rms=None, over_floor_db=12.0, rel_drop_db=35.0,
               min_speech_s=0.04, merge_gap_s=0.15):
    """Locate the single spoken utterance inside `x`.

    Energy-frame VAD with a two-part threshold: a frame counts as speech when it
    is both `over_floor_db` above the noise floor AND within `rel_drop_db` of the
    loudest frame. The absolute part rejects a window containing only breath;
    the relative part stops a loud recording from swallowing the room tone.

    Defaults chosen by sweeping sub-03's 36 real recordings against plausible
    durations for each word: the original (8 dB / 25 dB / 0.08 s) measured only
    12/36 plausibly, because a 25 dB drop excludes the quiet fricatives in
    'photography' and an 80 ms merge gap is shorter than the stop closures inside
    a multi-syllable word -- so the word split and only the longest fragment
    survived. 12 dB / 35 dB / 0.15 s gives 28/36.

    `floor_rms` is the ambient level measured by `adjust_for_ambient_noise`; when
    it is None the 10th percentile of frame energies stands in for it.

    Returns (start_sample, end_sample) or None when no utterance is found.
    """
    frames, hop_len = frame_signal(x, rate)
    frame_len = frames.shape[1]
    db = frame_rms_db(frames)

    # The noise reference is bounded by the recording's OWN quiet frames, and the
    # externally measured ambient floor can only move it inside that band. It is
    # never allowed to override it in either direction:
    #
    #   too HIGH  (stale calibration, mic moved, gain changed) -> would swallow
    #             quiet speech, so it is capped at the 20th percentile;
    #   too LOW   -> would drop the threshold below the real noise and call the
    #             whole window speech. This is not hypothetical: measured
    #             `energy_threshold` values of 0.26 and 2.23 (normal is
    #             100-4000) put the external floor at -102 dBFS, which made the
    #             VAD mark 60-99 % of every window as speech and reported bare
    #             vowels as 0.7-1.2 s. Hence the 10th-percentile lower bound.
    p10 = float(np.percentile(db, 10))
    p20 = float(np.percentile(db, 20))
    if floor_rms is not None and floor_rms > 0:
        external_db = 20.0 * np.log10(floor_rms + 1e-10)
        noise_db = max(p10, min(external_db, p20))
    else:
        noise_db = p10

    peak_db = float(db.max())
    if peak_db < noise_db + over_floor_db:
        return None

    threshold = max(noise_db + over_floor_db, peak_db - rel_drop_db)
    mask = db > threshold
    if not mask.any():
        return None

    # Close short gaps so an unvoiced stop inside a word (the /t/ in
    # "watermelon") does not split the utterance in two.
    merge_gap = int(round(merge_gap_s / HOP_S))
    runs = _contiguous_runs(mask)
    merged = []
    for start, end in runs:
        if merged and start - merged[-1][1] <= merge_gap:
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))

    start, end = max(merged, key=lambda r: r[1] - r[0])
    if (end - start) * HOP_S < min_speech_s:
        return None

    s = start * hop_len
    e = min(x.size, (end - 1) * hop_len + frame_len)
    return int(s), int(e)


def _contiguous_runs(mask):
    """[(start, end_exclusive), ...] for each run of True in a 1-D bool array."""
    runs = []
    in_run = False
    for i, v in enumerate(mask):
        if v and not in_run:
            start, in_run = i, True
        elif not v and in_run:
            runs.append((start, i))
            in_run = False
    if in_run:
        runs.append((start, len(mask)))
    return runs


def vad_trim(x, rate, floor_rms=None, **kwargs):
    """Trim to the detected utterance. Returns (segment, duration_s, bounds).

    On no detection returns (empty array, 0.0, None) — callers treat a zero
    duration as "nothing was said", never as a very short word.
    """
    bounds = vad_bounds(x, rate, floor_rms=floor_rms, **kwargs)
    if bounds is None:
        return x[:0], 0.0, None
    s, e = bounds
    return x[s:e], (e - s) / float(rate), bounds


# --------------------------------------------------------------------------
# MFCC
# --------------------------------------------------------------------------
def _hz_to_mel(f):
    return 2595.0 * np.log10(1.0 + f / 700.0)


def _mel_to_hz(m):
    return 700.0 * (10.0 ** (m / 2595.0) - 1.0)


def mel_filterbank(rate, n_fft, n_mels=26, fmin=50.0, fmax=None):
    """Triangular mel filterbank, unit-area rows -> [n_mels, n_fft//2 + 1]."""
    fmax = fmax or rate / 2.0
    mel_points = np.linspace(_hz_to_mel(fmin), _hz_to_mel(fmax), n_mels + 2)
    hz_points = _mel_to_hz(mel_points)
    fft_freqs = np.linspace(0.0, rate / 2.0, n_fft // 2 + 1)

    fb = np.zeros((n_mels, fft_freqs.size), dtype=np.float64)
    for i in range(n_mels):
        lo, ctr, hi = hz_points[i], hz_points[i + 1], hz_points[i + 2]
        rising = (fft_freqs - lo) / max(ctr - lo, 1e-9)
        falling = (hi - fft_freqs) / max(hi - ctr, 1e-9)
        fb[i] = np.clip(np.minimum(rising, falling), 0.0, None)
    # Unit area, so a wide high-frequency filter does not simply out-weigh a
    # narrow low-frequency one.
    fb /= np.maximum(fb.sum(axis=1, keepdims=True), 1e-9)
    return fb


def mfcc(x, rate, n_mfcc=16, n_mels=32, n_fft=512, fmin=50.0, fmax=None,
         preemph=0.97, cmn=True, deltas=False):
    """MFCC matrix [n_frames, n_mfcc (+ n_mfcc deltas)].

    c0 is dropped and the per-utterance MEAN cepstrum subtracted, so the features
    carry spectral shape rather than loudness — the participant leaning closer to
    the mic must not move a template.

    Mean only, deliberately: dividing each coefficient by its own standard
    deviation (full CMVN) is fine for a word whose spectrum moves over time, but
    a steady vowel has almost no variance, so that division amplifies noise in
    exactly the dimensions that distinguish 'e' from 'u'. Measured leave-one-out
    on 36 real reps, dropping the variance step took vowel recall from 83 % to
    100 % and overall accuracy from 91.7 % to 97.2 %.

    16 coefficients over 32 mel bands, and NO deltas. Swept on clean
    close-talking recordings (37 reps, leave-one-out):

        n_mfcc  mels  deltas   accuracy   median margin
            12    26    yes       91.9 %          1.48   <- the old default
            16    32    yes       94.6 %          1.46
            16    32     no       94.6 %          1.53   <- this

    Deltas cost margin without buying accuracy here: the words are short and
    DTW already aligns the trajectory, so the derivative mostly adds dimensions
    that dilute the distance. Dropping them also halves the feature width, which
    makes every DTW comparison about twice as fast.
    """
    if x.size == 0:
        width = n_mfcc * (2 if deltas else 1)
        return np.zeros((0, width), dtype=np.float64)

    emph = np.append(x[0], x[1:] - preemph * x[:-1]).astype(np.float64)
    frames, _ = frame_signal(emph, rate)
    window = np.hamming(frames.shape[1])
    spectrum = np.abs(np.fft.rfft(frames * window, n=n_fft)) ** 2

    fb = mel_filterbank(rate, n_fft, n_mels=n_mels, fmin=fmin, fmax=fmax)
    mel_energy = np.log(np.maximum(spectrum @ fb.T, 1e-10))
    coeffs = dct(mel_energy, type=2, axis=1, norm="ortho")[:, 1 : n_mfcc + 1]

    if cmn:
        coeffs = coeffs - coeffs.mean(axis=0, keepdims=True)

    if not deltas:
        return coeffs
    if coeffs.shape[0] < 2:
        return np.hstack([coeffs, np.zeros_like(coeffs)])
    return np.hstack([coeffs, np.gradient(coeffs, axis=0)])


# --------------------------------------------------------------------------
# DTW
# --------------------------------------------------------------------------
def dtw_distance(a, b, band_frac=0.25):
    """Length-normalised DTW distance between two feature matrices.

    Symmetric step pattern (diagonal weighted 2) normalised by `len(a) + len(b)`,
    which makes the cost comparable across utterances of different length — the
    whole point, since we compare a test burst against templates of varying
    length. A Sakoe-Chiba band keeps a 0.2 s burst from stretching onto a 1 s one.
    """
    n, m = a.shape[0], b.shape[0]
    if n == 0 or m == 0:
        return float("inf")
    if a.shape[1] != b.shape[1]:
        # Comparing feature spaces of different widths is meaningless, and left
        # to numpy it surfaces as an opaque broadcast error inside the cost
        # matrix. Say what actually happened instead.
        raise ValueError(
            f"feature width mismatch: {a.shape[1]} vs {b.shape[1]} -- these "
            "were produced by different mfcc settings, so one side is a stale "
            f"cached template (current signature: {FEATURE_SIGNATURE})")

    cost = np.sqrt(np.maximum(
        ((a[:, None, :] - b[None, :, :]) ** 2).sum(axis=-1), 0.0))

    band = max(int(round(band_frac * max(n, m))), abs(n - m) + 1)
    inf = float("inf")
    prev = np.full(m + 1, inf)
    prev[0] = 0.0
    for i in range(1, n + 1):
        cur = np.full(m + 1, inf)
        centre = int(round(i * m / float(n)))
        j_lo = max(1, centre - band)
        j_hi = min(m, centre + band)
        row = cost[i - 1]
        for j in range(j_lo, j_hi + 1):
            c = row[j - 1]
            best = prev[j - 1] + 2.0 * c
            v = prev[j] + c
            if v < best:
                best = v
            v = cur[j - 1] + c
            if v < best:
                best = v
            cur[j] = best
        prev = cur

    total = prev[m]
    if not np.isfinite(total):
        return float("inf")
    return float(total / (n + m))


# --------------------------------------------------------------------------
# LPC formants (F2 for the 'e' vs 'u' decision)
# --------------------------------------------------------------------------
def lpc_coefficients(x, order):
    """Levinson-Durbin LPC. Returns [1, a1, ..., a_order] or None if degenerate."""
    if x.size <= order:
        return None
    x = x.astype(np.float64)
    r = np.correlate(x, x, mode="full")[x.size - 1 : x.size + order]
    if r.size < order + 1 or r[0] <= 0:
        return None

    a = np.zeros(order + 1)
    a[0] = 1.0
    err = r[0]
    for i in range(1, order + 1):
        acc = r[i] + (np.dot(a[1:i], r[i - 1 : 0 : -1]) if i > 1 else 0.0)
        k = -acc / err
        if i > 1:
            prev = a[1:i].copy()
            a[1:i] = prev + k * prev[::-1]
        a[i] = k
        err *= 1.0 - k * k
        if err <= 0:
            return None
    return a


def frame_formants(frame, rate, order=None, max_bandwidth=500.0,
                   fmin=90.0, fmax=4500.0):
    """Formant frequencies (Hz, ascending) for one windowed frame."""
    order = order or int(2 + rate / 1000)
    a = lpc_coefficients(frame * np.hamming(frame.size), order)
    if a is None:
        return []
    roots = np.roots(a)
    roots = roots[np.imag(roots) > 0]
    if roots.size == 0:
        return []
    freqs = np.angle(roots) * (rate / (2.0 * np.pi))
    # Narrow-band resonances only: a wide "formant" is usually an LPC artefact.
    bandwidths = -0.5 * (rate / np.pi) * np.log(np.maximum(np.abs(roots), 1e-12))
    keep = (freqs > fmin) & (freqs < fmax) & (bandwidths < max_bandwidth)
    return sorted(freqs[keep].tolist())


def estimate_f2(x, rate, order=None):
    """Median F2 over the steady middle of a vowel. None if not estimable.

    The middle 60 % is used because the onset and offset of a short vowel are
    transitional; F2 there is moving toward the neutral position and would blur
    the very contrast we are calibrating.
    """
    if x.size < int(0.03 * rate):
        return None
    lo = int(0.2 * x.size)
    hi = int(0.8 * x.size)
    core_seg = x[lo:hi]
    if core_seg.size < int(0.03 * rate):
        core_seg = x

    emph = np.append(core_seg[0], core_seg[1:] - 0.97 * core_seg[:-1])
    frames, _ = frame_signal(emph, rate)
    values = []
    for f in frames:
        formants = frame_formants(f, rate, order=order)
        if len(formants) >= 2:
            values.append(formants[1])
    if not values:
        return None
    return float(np.median(values))


# --------------------------------------------------------------------------
# Small helpers shared by the calibration code
# --------------------------------------------------------------------------
def log_midpoint(a, b):
    """Midpoint of a and b in log space (the geometric mean)."""
    return float(np.sqrt(float(a) * float(b)))


def bucket_duration(duration_s, boundaries, names=("short", "mid", "long")):
    """Map a duration onto a tier name given ascending cut-points.

    `names` has one more entry than `boundaries`.
    """
    for cut, name in zip(boundaries, names):
        if duration_s < cut:
            return name
    return names[len(boundaries)] if len(names) > len(boundaries) else names[-1]
