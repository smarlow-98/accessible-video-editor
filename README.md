# Accessible Video Editor

A simple, keyboard-driven video editor for Windows that works with screen readers (NVDA, JAWS, Narrator). Think of it as a basic iMovie: put clips in order, trim them, add titles, captions, music and narration, then export an MP4.

Everything is done from two lists and plain dialogs. The program speaks what changes through your screen reader.

## Running it

From source (Python 3.10 or newer):

```
pip install -r requirements.txt
python ave.py
```

Or push this repo to GitHub. The workflow in `.github/workflows/build.yml` builds `AccessibleVideoEditor-Setup.exe` on every push (you'll find it under the Actions tab, in Artifacts). Push a tag such as `v1.0.0` to publish it as a release.

## Keyboard commands

The window has two lists. Tab moves between them.
  Video timeline: your clips, pictures and titles, played one after another.
  Audio track: music and narration that play on top of the video.

Adding things
  Ctrl+I        Import videos or pictures (sound-only files go to the audio track)
  Ctrl+Shift+I  Add music or a sound file to the audio track
  Ctrl+T        Add a title card (text on a coloured background)
  Ctrl+R        Record narration from your microphone

Listening and trimming (in either list)
  Space         Play or pause the selected item
  Escape        Stop
  Left / Right  Back or forward 1 second
  Shift+Left / Shift+Right   5 seconds
  Ctrl+Left / Ctrl+Right     a tenth of a second (fine adjust)
  [             Jump to the start of the item
  ]             Jump to 3 seconds before the end
  P             Say the play position
  I             Set the start (in point) to the current position
  O             Set the end (out point) to the current position
  S             Split the clip in two at the current position
  D             Describe the selected item in full
  L             Say the total length of the project

Arranging
  Enter or Alt+Enter   Properties: exact times, volume, fades, caption text
  Delete        Remove
  Ctrl+Up / Ctrl+Down  Move the item earlier or later
  Ctrl+D        Duplicate
  Ctrl+X, Ctrl+C, Ctrl+V   Cut, copy, paste (pastes after the selected item)
  Ctrl+Z / Ctrl+Y      Undo / redo

Previewing and exporting
  F5            Preview the whole project from the selected clip
                (while previewing, Space pauses, arrows move, Escape ends the preview)
  Ctrl+F5       Preview from the very beginning
  G             While previewing: select the clip that is playing
  Ctrl+E        Export the finished video as MP4

Files
  Ctrl+N new project, Ctrl+O open, Ctrl+S save, Ctrl+Shift+S save as.

Times can be typed as seconds (75 or 75.5) or minutes and seconds (1:15.5).

## Notes

- Preview playback uses the Windows Media Player engine, so it plays what Windows can play (MP4, MOV, WMV, MP3 and so on). Export uses FFmpeg and handles almost anything.
- A narration recording is saved in Documents\Accessible Video Editor\Narration.
- Projects (.avep) store the file locations of your clips. If you move the clips, the project can't find them.
