# Dark Factory entry: Exposure (partial, stages 1 and 2)

Team: Sanbi (solo operator), seats Arsitek, Pembangun, Peninjau in BAND.
Track: Exposure. This is an honest partial entry: the factory completed
and independently verified stage 1 and stage 2 of four. Stage 3 was
dispatched but the run died with our infrastructure (see FACTORY.md).

## How to read this repository

- `FACTORY.md`: the factory design, seats, costs, what failed and why.
- `mandates/`: one generic mandate per seat, each naming harness and model.
- `stage-1/`: complete stage 1 service (Dockerfile, RUN.md, source).
  Commit e3e3090bad52954494713854bea482f33d3685a8, reported complete
  2026-12-15 15:34 WIB, reviewer verified 15:41-15:43 WIB.
- `stage-2/`: stage 1 carried forward and extended.
  Commit 143aadaf88590af5629096998289d426c986282d, reviewer verified,
  coordinator reported complete 2026-12-15 16:40 WIB.
- `usage.json`: manual usage report (Gemini CLI seats do not appear in
  harness usage; estimates marked as estimates).
- `room-messages-evidence.txt`: room activity export we could obtain
  locally. The official `room.json` full-session download from the Band
  console still has to be added before submitting; it is not fabricated.

Known defect, stated plainly: in the submitted run the stage 1
deliverable landed and was committed in the previous run's repository,
leaving stage-1 empty in the run's own repository. This packaging copies
stage-1 from that commit and stage-2 from the run repository, unchanged.
No seat code was edited by hand.

Stages 3 and 4 are absent because they were not completed. Nothing here
claims them.
