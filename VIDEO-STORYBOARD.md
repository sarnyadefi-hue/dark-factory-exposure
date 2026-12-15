# Video plan (max 5 minutes, must show the BAND room)

Not recorded yet: BAND Desktop GUI eats about 700 MB and available
memory was about 358 MB when packaging was prepared, so starting
Desktop risked killing the stack. Record when memory is healthy,
then close Desktop immediately after.

Guide requirement: the video shows the factory working, the room,
a handoff between seats, and the result. Record in Band Desktop or
the Band console; a slideshow does not count.

## Storyboard (target about 3 minutes)

1. 0:00-0:20 Open the submitted run room (075b6b0f) in BAND Desktop.
   Show the three seats and the stage dispatch message.
2. 0:20-1:10 Scroll the handoffs: Arsitek delegating to Pembangun,
   Pembangun posting the committed revision, Peninjau verifying.
   Pause on the stage 1 and stage 2 completion reports with commits.
3. 1:10-1:50 Show stage-2 service running from its RUN.md and the
   operations dashboard in a browser.
4. 1:50-2:40 Narrate the factory: generic mandates, pacing proxy
   under the free-tier token limit, independent review gate.
5. 2:40-3:10 Honest close: stages 1 and 2 complete, stage 3 died
   with VM reboots and memory pressure, spend 0 USD.

## Recording steps

1. Check free memory first; only start Desktop with healthy headroom.
2. Start stack via start-band-stack.sh, then run-desktop.sh.
3. Open room 075b6b0f, record screen (1280x720 or better).
4. Follow the storyboard; keep under 5 minutes.
5. Close Desktop right after recording to protect the stack.
6. Save as factory-video.mp4 beside this file; do not edit the room.
