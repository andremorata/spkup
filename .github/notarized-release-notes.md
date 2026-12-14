### macOS: allow spkup again after this update

spkup is now signed with an Apple Developer ID and notarized by Apple. If you are updating from a version that was not, macOS treats it as a new app once:

- Allow **Microphone** when macOS asks.
- In System Settings → Privacy & Security, turn spkup off and on again under **Input Monitoring** and **Accessibility**, then restart spkup.
- If AI Cleanup or Read Aloud reports a missing key, paste the key again in Settings.

spkup 0.7.1 and earlier cannot install this version directly. They update to the last version before it first.
