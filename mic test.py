import speech_recognition as sr
import sys

def test_mic():
    r = sr.Recognizer()

    print("--- STEP 1: Listing Microphones ---")
    try:
        mics = sr.Microphone.list_microphone_names()
        if not mics:
            print("ERROR: No microphones detected by the system!")
            return
        for i, name in enumerate(mics):
            print(f"Index {i}: {name}")
    except Exception as e:
        print(f"FAILED to list mics: {e}")
        return

    print("\n--- STEP 2: Initializing Default Mic ---")
    try:
        mic = sr.Microphone()
        print("Success: Mic initialized.")
    except Exception as e:
        print(f"FAILED to initialize mic: {e}")
        print("\nTIP: If you see 'AttributeError', you likely need to run: pip install pyaudio")
        return

    print("\n--- STEP 3: Calibrating (Please stay quiet) ---")
    with mic as source:
        # If it hangs here, your mic is 'Open' but sending no data
        r.adjust_for_ambient_noise(source, duration=2)
        print("Success: Calibration finished.")

        print("\n--- STEP 4: Listening (Say 'Testing 1 2 3') ---")
        try:
            audio = r.listen(source, timeout=5, phrase_time_limit=5)
            print("Success: Audio captured.")
        except sr.WaitTimeoutError:
            print("FAILED: Listening timed out. Did you say something?")
            return

    print("\n--- STEP 5: Recognizing with Google ---")
    try:
        # Requires internet connection
        text = r.recognize_google(audio)
        print(f"RESULT: I heard you say: '{text}'")
        print("\nTEST PASSED: Your mic and STT are working perfectly.")
    except sr.UnknownValueError:
        print("FAILED: Google couldn't understand the audio.")
    except sr.RequestError as e:
        print(f"FAILED: Could not request results from Google Speech; {e}")

if __name__ == "__main__":
    test_mic()