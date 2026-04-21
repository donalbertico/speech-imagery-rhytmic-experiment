import threading
import random
import os
from psychopy import visual, core, sound
import speech_recognition as sr
import json
from vosk import Model, KaldiRecognizer
import wave

if not os.path.exists("model"):
    print("Please download the Vosk model and name the folder 'model'")
else:
    vosk_model = Model("model")
# --- 1. Experimental Setup ---
TRIALS_PER_CLASS = 2  # Set this to your desired number
# words = ['e', 'u', 'e']
words = ['e', 'u', 'hello', 'goodbye', 'photography', 'watermelon']

# Create randomized trial list
trial_list = words * TRIALS_PER_CLASS
random.shuffle(trial_list)

PHONEME_MAP = {
    'e': ['e', 'ee', 'he', 'she', 'eat', 'it', 'eh'],
    'u': ['u', 'you', 'oo', 'new', 'view', 'blue', 'who'],
    'hello': ['hello', 'hallo', 'yellow', 'hellow'],
    'goodbye': ['goodbye', 'good bye', 'bye', 'goodbuy'],
    'photography': ['photography', 'photograph', 'photo', 'fotografía'],
    'watermelon': ['watermelon', 'water melon', 'water', 'melon']
}

# --- 2. Global Tracking ---
score = 0
mistakes = 0
trials_to_repeat = [] # Storage for failed overt matches
recognizer = sr.Recognizer()
recognizer.pause_threshold = 0.2      # Very small so it doesn't wait
recognizer.phrase_threshold = 0.05     # Minimum sound duration (0.1s is very sensitive)
recognizer.non_speaking_duration = 0.1
mic = sr.Microphone()

# --- 3. Window & Stimuli ---
win = visual.Window(size=(1024, 768), color=[-0.5, -0.5, -0.5], units='height', fullscr=False)

welcome_stim = visual.TextStim(win, text="Welcome to the Experiment", pos=(0, 0), height=0.07, color='white')
count_stim   = visual.TextStim(win, text='', pos=(0, 0), height=0.2, color='white', bold=True)
header_stim  = visual.TextStim(win, text='', pos=(0, 0.2), height=0.05, color='cyan')
class_stim   = visual.TextStim(win, text='', pos=(0, 0), height=0.15, color='white', bold=True)

fig_path = "figures"
mic_icon = visual.ImageStim(win, image=os.path.join(fig_path, "microphone.png"), pos=(.1, 0.2), size=(0.05, 0.05))
brain_icon = visual.ImageStim(win, image=os.path.join(fig_path, "brain.png"), pos=(0, 0.3), size=(0.4, 0.4))

beep = sound.Sound('A', octave=6, secs=0.08)
trial_clock = core.Clock()

# --- 4. Logic Functions ---

def background_recognition(audio_data, target, trial_label):
    """Local-only recognition using Vosk."""
    global score, mistakes, trials_to_repeat

    # 1. Save the file for verification
    filename = f"trial_{trial_label}_{target}.wav"
    with open(filename, "wb") as f:
        f.write(audio_data.get_wav_data())

    try:
        wf = wave.open(filename, "rb")

        # 2. Define the Grammar
        # We tell Vosk: "Only choose from these words."
        # Adding "[unk]" helps it handle coughs or background noise without guessing a word.
        vocabulary = '["e", "u", "hello", "goodbye", "photography", "watermelon", "[unk]"]'
        rec = KaldiRecognizer(vosk_model, wf.getframerate(), vocabulary)

        # 3. Process the audio
        while True:
            data = wf.readframes(4000)
            if len(data) == 0:
                break
            rec.AcceptWaveform(data)

        # 4. Parse the result
        res = json.loads(rec.FinalResult())
        detected_text = res.get('text', '').lower()

        # 5. Check against your PHONEME_MAP
        variants = PHONEME_MAP.get(target, [target])

        if any(v in detected_text for v in variants):
            score += 1
            print(f"✅ [{target}] Match: '{detected_text}'")
        else:
            mistakes += 1
            trials_to_repeat.append(target)
            print(f"❌ [{target}] Mistake: Heard '{detected_text}'")

    except Exception as e:
        mistakes += 1
        trials_to_repeat.append(target)
        print(f"☁️ Vosk Error on Trial {trial_label}: {e}")

def run_flicker_phase(target_time, header, h_color, class_txt, class_h, mode):
    while trial_clock.getTime() < target_time:
        show_icon = (int(trial_clock.getTime() * 1.2) % 2) == 0
        header_stim.text = header
        header_stim.color = h_color
        class_stim.text = class_txt
        class_stim.height = class_h
        class_stim.draw()
        if show_icon:
            header_stim.draw()
            if mode == 'overtly':
                mic_icon.draw()
        win.flip()

# --- 5. Welcome & Calibration (Reverted) ---
welcome_stim.draw()
brain_icon.draw()
win.flip()

with mic as source:
    recognizer.adjust_for_ambient_noise(source, duration=4)

while trial_clock.getTime() < 3.0:
    win.flip()

for i in ['3', '2', '1']:
    count_stim.text = i
    count_stim.draw()
    win.flip()
    core.wait(1.0)

# --- 6. Main Experiment Loop ---
for idx, current_word in enumerate(trial_list):
    trial_label = idx + 1
    trial_clock.reset()

    run_flicker_phase(5.0, 'innerly', 'cyan', current_word, 0.15, 'innerly')

    # Step 2: Imagery Beeps (1.8s Intervals)
    # Beeps at: 5.0, 6.8, 8.6, 10.4, 12.2
    beep_times = [5.0, 6.8, 8.6, 10.4, 12.2]
    for t_val in beep_times:
        core.wait(max(0, t_val - trial_clock.getTime()))
        win.flip()
        beep.stop(); beep.play()

    # Step 3: Buffer (1.8s silence after last beep -> starts at 14.0)
    win.flip()
    core.wait(max(0, 15 - trial_clock.getTime()))

    # Step 4: Overt Instruction (17.5)
    run_flicker_phase(17.7, 'overtly', 'orange', 'please say last imagined unit', 0.06, 'overtly')

    # Step 5: Overt Listening (5.0s Fixed Epoch)
    with mic as source:
        win.flip() # Blank screen
        beep.stop(); beep.play()
        audio = recognizer.record(source, duration=5.0)

    # Threading for Google STT + Logic to save failed trials
    threading.Thread(target=background_recognition, args=(audio, current_word, trial_label)).start()

    print(f"Trial {trial_label}/{len(trial_list)} finished. Queue for repeat: {len(trials_to_repeat)}")

    # Step 6 & 7: Rest
    trial_clock.reset()
    class_stim.text = 'rest'
    class_stim.draw()
    win.flip()
    core.wait(3)

    win.flip() # Blank rest period
    core.wait(3.0)
    beep.stop(); beep.play()

# End of Session
print("\n" + "="*30)
print(f"SESSION COMPLETE")
print(f"Correct: {score} | Mistakes: {mistakes}")
print(f"List of words to repeat: {trials_to_repeat}")
print("="*30)

win.close()
core.quit()