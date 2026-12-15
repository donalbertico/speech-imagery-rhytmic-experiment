"""
eeg_triggers.py
---------------
Send event triggers to a BioSemi system through the BioSemi USB Trigger
Interface cable, from a PsychoPy experiment.

The cable enumerates as a virtual serial (COM) port. Writing a byte sets the
8 trigger lines on the USB receiver; ActiView records that byte value as the
event code. The lines LATCH (stay high) until you change them, so every pulse
must be followed by a reset to 0 before the next trigger can be seen.

Valid trigger codes are 1-255 (0 is the "no event" / reset state).
"""

import serial
from psychopy import core


class BioSemiTrigger:
    def __init__(self, port="COM3", baudrate=115200, pulse_width=0.004):
        """
        port        : COM port the cable shows up as (check Device Manager).
                      On Linux/Mac it'll be something like '/dev/ttyUSB0'.
        baudrate    : 115200 is the value used in the BioSemi/PsychoPy examples.
        pulse_width : how long (seconds) the trigger line stays high before
                      auto-reset. ~2-4 ms is plenty for the receiver to latch it.
        """
        self.pulse_width = pulse_width
        self.port = serial.Serial(port, baudrate=baudrate, timeout=1)
        # Make sure we start from a clean (zero) state.
        self._write(0)

    def _write(self, code):
        """Write a single byte (0-255) to the trigger port."""
        if not 0 <= code <= 255:
            raise ValueError(f"Trigger code must be 0-255, got {code}")
        self.port.write(bytes([code]))   # <-- bytes(), NOT a bare int

    def send(self, code):
        """
        Send a trigger and automatically reset the line to 0.

        NOTE: this blocks for `pulse_width` seconds because of the wait. That's
        usually fine right after a win.flip(), but for tightest timing see the
        non-blocking pattern in the comments at the bottom of this file.
        """
        self._write(code)
        core.wait(self.pulse_width)
        self._write(0)

    def set(self, code):
        """Set the trigger lines and DON'T reset (you reset manually later)."""
        self._write(code)

    def reset(self):
        """Bring all trigger lines back to 0."""
        self._write(0)

    def close(self):
        self.reset()
        self.port.close()


# ---------------------------------------------------------------------------
# Example usage in a PsychoPy script
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    from psychopy import visual, event

    # 1. Open the trigger port (change COM3 to your actual port).
    trig = BioSemiTrigger(port="COM3")
    trig.send(1)          # code 1 = "stimulus onset" (your own coding scheme)

    core.wait(1.0)
    event.waitKeys()

    # 4. Always clean up.
    trig.close()
    win.close()
    core.quit()


# ---------------------------------------------------------------------------
# Tighter-timing alternative (non-blocking reset)
# ---------------------------------------------------------------------------
# core.wait() inside send() blocks your loop for a few ms. If you can't afford
# that, set the code right after one flip and reset it on the NEXT flip instead:
#
#     stim.draw()
#     win.flip()
#     trig.set(1)        # latch the code, no wait
#     ...                # next frame
#     win.flip()
#     trig.reset()       # clear it one frame later (~16 ms at 60 Hz)
#
# Pick whichever your analysis needs: send() is simpler, set()/reset() avoids
# the blocking wait but holds the trigger high for a full frame.