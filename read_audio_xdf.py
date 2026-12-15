"""Read an XDF recording, plot its audio signal + trigger markers, then play the audio.

Usage:
    python read_audio_xdf.py [path/to/file.xdf]

If no path is given it defaults to the sub-P001 recording in this repo.
"""

import sys
import glob

import numpy as np
import pyxdf
import matplotlib.pyplot as plt
import sounddevice as sd

DEFAULT_XDF = "sub-P001/ses-S001/eeg/sub-P001_ses-S001_task-Default_run-001_eeg.xdf"


def find_stream(streams, stype):
    """Return the first stream whose declared type matches `stype` (case-insensitive)."""
    for s in streams:
        if s["info"]["type"][0].lower() == stype.lower():
            return s
    return None


def main(path):
    print(f"Loading {path} ...")
    streams, _ = pyxdf.load_xdf(path)

    for s in streams:
        i = s["info"]
        print(f"  stream: name={i['name'][0]!r} type={i['type'][0]!r} "
              f"channels={i['channel_count'][0]} srate={i['nominal_srate'][0]} "
              f"samples={len(s['time_series'])}")

    audio = find_stream(streams, "Audio")
    markers = find_stream(streams, "Markers")
    if audio is None:
        raise SystemExit("No Audio stream found in this XDF.")

    fs = float(audio["info"]["nominal_srate"][0])
    data = np.asarray(audio["time_series"], dtype=np.float32)
    t = np.asarray(audio["time_stamps"], dtype=np.float64)
    # Use recording start as t=0 so audio and markers share one timeline.
    t0 = t[0]
    t_rel = t - t0

    print(f"\nAudio: {data.shape[0]} samples x {data.shape[1]} ch @ {fs:g} Hz "
          f"({t_rel[-1]:.2f} s), range [{data.min():.3f}, {data.max():.3f}]")

    # --- Plot ---
    fig, ax = plt.subplots(figsize=(14, 5))
    for ch in range(data.shape[1]):
        label = f"ch{ch}"
        try:
            label = audio["info"]["desc"][0]["channels"][0]["channel"][ch]["label"][0]
        except Exception:
            pass
        ax.plot(t_rel, data[:, ch], lw=0.4, alpha=0.7, label=label)

    if markers is not None and len(markers["time_stamps"]):
        m_t = np.asarray(markers["time_stamps"], dtype=np.float64) - t0
        m_vals = [row[0] for row in markers["time_series"]]
        for mt, mv in zip(m_t, m_vals):
            ax.axvline(mt, color="red", lw=1.2, ls="--", alpha=0.8)
            ax.text(mt, ax.get_ylim()[1], f" {mv}", color="red",
                    va="top", ha="left", fontsize=9)
        # single legend entry for the marker lines
        ax.axvline(m_t[0], color="red", lw=1.2, ls="--", alpha=0.8, label="trigger")
        print(f"Triggers: {len(m_vals)} markers -> values {m_vals}")
    else:
        print("No Markers stream found.")

    ax.set_xlabel("Time (s)")
    ax.set_ylabel("Amplitude")
    ax.set_title("XDF audio signal with trigger markers")
    ax.legend(loc="upper right", fontsize=8)
    ax.margins(x=0)
    fig.tight_layout()
    plt.show(block=False)
    plt.pause(0.1)

    # --- Playback ---
    # Mix to mono for playback if stereo channels are near-duplicate; otherwise
    # sounddevice plays the stereo array as-is.
    print("\nPlaying audio... (Ctrl+C to stop)")
    try:
        sd.play(data, samplerate=int(round(fs)))
        sd.wait()
    except KeyboardInterrupt:
        sd.stop()
        print("Playback stopped.")

    print("Done. Close the plot window to exit.")
    plt.show()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        xdf_path = sys.argv[1]
    else:
        xdf_path = DEFAULT_XDF
        if not glob.glob(xdf_path):
            hits = glob.glob("**/*.xdf", recursive=True)
            if hits:
                xdf_path = hits[0]
    main(xdf_path)
