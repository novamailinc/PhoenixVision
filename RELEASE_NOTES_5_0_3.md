Phoenix Vision 5.0.3 voice permission alignment

Zenas already allowed microphone permission in the console browser. Version 5.0.1 ignored that permission and captured through native sounddevice, which delivered digital silence from the wrong device while relay chunks advanced. The console now starts browser getUserMedia automatically, enumerates audio input devices, lets Zenas select the exact device, shows the exact device name, live level meter and live waveform bars, downsamples real browser audio to 16 kHz mono PCM, and streams bounded chunks into the same engine audio buffer that the relay drains. Permission state, device list, RMS, peak, speech chunks and silence chunks are reported in state. Browser capture is primary. Sounddevice is fallback only when browser chunks go stale, and browser ingest stops native capture so silence from another device cannot mix with real voice.

Waveform bars move from real RMS and peak energy. Silence stays flat. Speech rises green with amber peaks. Listening state names source, exact device and speech or silence.

Windows virtual cursor overlay no longer reads HCURSOR from ctypes.wintypes. Handle types fall back to pointer width values and every Windows call carries pointer safe signatures, so 64 bit handles cannot truncate.

Frame latency work aligns consumers through a 50 millisecond frame cache, lowers console preview to 960 width quality 62 at up to 30 frames a second, and lowers relay frames to 1024 width quality 64 at about 12 frames a second. Capture and encode still bound real frame age on the PC.

Proof and release details are recorded after Actions, installed Linux DEB browser fake microphone test, signed out asset verification and screenshot proof.

Listening connected state updates immediately on browser capture and every real chunk. Waveform screenshot proof waits for at least 24 raised bars and listening state.

Automated installed DEB proof uses a labeled test audio source through the real browser getUserMedia path only. No fake microphone, mock backend or mock frontend ships in Phoenix Vision. Final voice proof is Zenas physical PC microphone speech through relay.
