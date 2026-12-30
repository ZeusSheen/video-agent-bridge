# A blur that follows, Auto Reframe, cameras in sync, steady from the gyro

Part of the ppro-bridge manual. Start at `SKILL.md` in the repository root (preconditions, the command
table, failures and guards); this file holds the detail for the commands it names.

What the editor says, and the command:

| They say | Command |
|---|---|
| "blur that person's face", "hide the number plate", "pixelate the screen", 打码, 路人脸糊掉, 遮车牌 | `track_blur` |
| "make the wide shot fill the vertical and keep them in it", 自动重构, 横拍放竖屏，人要一直在画面里 | `auto_reframe` |
| "sync the two cameras", "line up the recorder", 两个机位对齐, 录音笔跟画面对上 | `sync_clips` |
| "steady this shot", "it's too shaky", "stabilise it", 防抖, 稳定一下, 画面太晃了 | `gyro_stabilize` |

## A blur that follows one thing (`track_blur`)

    python ppro.py export_frame --dir f --at 12.4                    a clear frame: read the box off it
    python ppro.py track_blur --track V1 --at 12.4 --box 0.42,0.18,0.16,0.12 --from 10 --to 21 --dry-run
    python ppro.py track_blur --track V1 --at 12.4 --box 0.42,0.18,0.16,0.12 --from 10 --to 21 --label "hide passer-by"

- `--box` is left, top, width, height as fractions (0-1) of the SEQUENCE frame at `--at`. Choose a time when the thing
  is sharp and whole, not a blurred or half-hidden frame: it is recognised by that look.
- It makes a blurred copy of the clip on the first free track above (`--on V4` names one), cropped to a circle whose
  position and size are keys measured in the footage. Scale, position, push-ins, grade and flips on the clip are taken
  along. The editor can change it by hand: the blur amount, the circle's size, feather and keys are in Effect Controls.
- One blur per thing: for two faces run it twice, each on its own track.
- **Lost = nothing is placed.** The reply says from when to when it could follow (`followed`). Run that part, look at a
  frame of the rest, give a new `--at` and `--box` there, same `--on`. Going out over the edge of the picture is not a
  loss (`leftPictureAt`): the circle goes out with it and does not come back. The program cannot tell it for certain from
  someone turning away at the edge, so `verified` stays false then: look at the frames round that time.
- It checks itself: each of nine parts of the box must have lost its detail in Premiere's own picture at five times, else
  `VERIFY_FAILED`. Those are single frames. Before anything that hides a person goes out, look at `export_frames`
  over the whole range, above all at `weakAt`, and say to the editor that you looked at frames, not at every one.
- Grade or move the clip FIRST: the copy does not follow later changes to the clip below it.
- Refused: a clip with changed speed, a rotated one, one with a stabiliser, Transform or Auto Reframe on it, a nested
  sequence. No free track above: the editor adds one (the bridge cannot).
- Needs OpenCV, numpy and ffmpeg on this computer; the error says what to install.
- A real Premiere mask cannot be made or read over UXP, and a person cannot be cut out by outline this way: those are the
  editor's hands, or a matte from After Effects or a model.

## Wide footage in a vertical sequence (`auto_reframe`)

    python ppro.py auto_reframe --track V1 --at 12
    python ppro.py auto_reframe --track V1 --from 0 --to 60 --expect-seq "Cut 9x16"

Adds Premiere's own Auto Reframe effect; Premiere analyses by itself and writes the keys (8 s of footage: a few seconds),
and the command waits for them (`keys`, `settled`). One undo step per clip; a clip that has it is skipped.

- For another shape of a finished cut: `clone_sequence --as "... 9x16"`, `apply_ops` with `sequence.set_frame_size`, then
  `auto_reframe` over the whole range. Captions and name tags are made again for the new shape.
- It follows what moves or stands out, which is not always the one being talked to: look at `export_frames`, then shift
  it with `--offset x,y` (param 10) or `--scale` (11) through `set_params`, or take it off (`remove_effect`) and set
  Motion keys yourself.
- `track_blur` refuses a clip with Auto Reframe on it: blur first, then reframe both the clip and the copy, and look.

## Two cameras, or a camera and a recorder (`sync_clips`)

    python ppro.py sync_clips --item C1492.MP4 --item C1811.MP4 --item DJI_01.WAV --dry-run      only measure
    python ppro.py sync_clips --item C1492.MP4 --item C1811.MP4 --item DJI_01.WAV --at 0

- The first `--item` is the reference; `offset` is how many seconds later (negative: earlier) each other one starts.
- Without `--dry-run` they go into the ACTIVE sequence from `--at`, the earliest first: the first on V1 / A1, the next on
  V2 / A2 and so on (`--vtrack`, `--atrack` move the start). Nothing is overwritten: a taken or missing track is refused.
  Use an empty sequence (`apply_ops` with `sequence.create_from_media`).
- `clear` is how many times better the best place is than the next one; under 1.5 it is refused rather than guessed.
  `driftMs`: the two clocks run apart over the recording; past 40 ms sync take by take.
- `offByMs` is what the frame grid leaves (up to half a frame).
- Switching cameras: take the upper one away where the lower should show, `cut_range --track V2 --from s --to s
  --no-ripple`. The sound you do not use: `set_volume`.
- It is an ordinary sequence, not Premiere's multi-camera source: that flag cannot be set over UXP, so the Multi-Camera
  view does not open on it. If the editor wants to switch live in that view, they make it by hand (Project panel,
  right-click, Create Multi-Camera Source Sequence, Audio).
- Measured on made-up recordings only (0.8 s and 1.5 s found to the millisecond, unrelated sound refused); on the first
  real pair, look at a clap or a hard consonant before building on it.

## Steady a shaky clip from the camera's own gyro (`gyro_stabilize`)

    python ppro.py gyro_stabilize --track V1 --at 12 --dry-run          the motion data, the shake, the plan
    python ppro.py gyro_stabilize --track V1 --at 12 --gyroflow "<folder>\Gyroflow"   the first time: remembered
    python ppro.py gyro_stabilize --track V1 --from 0 --to 60 --smoothness 0.3 --max-zoom 115
    python ppro.py gyro_stabilize --track V1 --from 0 --to 60 --skip-under 3     only the clips that really shake

- Sony cameras write their gyro (2,000 samples a second), the lens and the sensor readout into the file (the `rtmd` track);
  `--dry-run` reads it and reports, per clip, the camera, the lens, the shutter, whether the in-body stabiliser was on, and
  the shake in the used range (`shakePx`: the 2-8 Hz part of the camera's turning, in pixels; an estimate). Other
  cameras' files are shown to Gyroflow itself: with motion data they are stabilised too (GoPro and others: not measured here;
  no `shakePx`). Without it: `NO_MOTION_DATA`, use Premiere's Warp Stabilizer. Measured 30 Dec 2026: files of a DJI Osmo Pocket 3
  and a DJI Mavic 4 are recognised and hold NO usable gyro.
- [Gyroflow](https://github.com/gyroflow/gyroflow) (free, GPL-3) does the stabilising; the bridge only calls it. It reads
  the gyro, the in-body stabiliser's movement and Sony's lens profile from the file. Install it yourself; the bridge finds
  it by `--gyroflow`, `PAB_GYROFLOW`, settings.json `gyroflowPath` (written by the first real run with `--gyroflow`, not by a `--dry-run`),
  PATH, or its installer's folder. Only a file named `Gyroflow.exe` is run. Over MCP and inside `in_sequences` the path
  cannot be given: run `gyro_stabilize --gyroflow` once from the command line, without
  `--dry-run`, or set `PAB_GYROFLOW`.
- It renders each camera file once, picture only, as ProRes 422 HQ 10-bit into `stabilised\` beside it
  (`--out-dir` for another folder), with its `.gyroflow` project next to it. Gyroflow always
  renders the whole file; the bridge then keeps the frames the clips use plus `--handles` seconds on each side (default 2; frame-exact, no
  second encode) as `C1601_gyro_f1200-1800.mov` and deletes the whole render it just made. The editor can trim within the
  handles; beyond them, swap the camera file back first
  (`replace_clip`), then run it again with more. `replace_clip` swaps the file in over the same frames, keeping effects, keyframes and transitions; the
  sound stays where it is. A clip cut into several pieces shares one render. The renders go into the bin `Stabilised`.
- **Baked.** What the editor can still change: Motion on top of it. Smoothness and zoom limit: run it again with
  `--smoothness` (0.01-1, default 0.5; lower = less crop, more of the camera's own movement) or `--max-zoom` (percent,
  default 130); that writes a NEW file (`C1601_gyro_s30_z115.mov`), never over one in use. Fine-tuning by hand: open the
  `.gyroflow` project in Gyroflow, render, `replace_clip`.
- Time and space: about 2.5 s and 58 MB per second of 1080p footage (measured: 141 s and 3.3 GB for a 57 s clip; the
  camera's 10-bit 4:2:2 H.264 is decoded on the CPU). The WHOLE camera file is rendered: a 7-minute interview take is
  about 18 minutes and 26 GB while it works (after that only the kept part). `--dry-run` gives `estimateSeconds` and
  `estimateGB`: say them before starting.
- Crop: Gyroflow zooms in to hide the edges, 1.16-1.34x at its defaults on a shaky 35 mm walk (measured), which costs
  resolution on 1080-wide vertical footage. Lower `--max-zoom` keeps more picture and lets more shake through.
- It checks itself: the render must have the camera file's frame count, size and rate, else nothing is swapped
  (`VERIFY_FAILED`, the render stays on disk). After each swap the program picture is laid over the one before: a darker,
  brighter or recoloured picture is a `warning`. The usual cause is a Log file: Premiere converts a camera's Log by itself
  but does not know the render is Log. The fix is Modify > Interpret Footage > Color Space Override on the render, in the
  editor's hands (UXP cannot set it). `unchecked`: no picture to compare (OpenCV missing, or no detail to match).
- Sony's S-Log3 is flagged full range, a ProRes has no such flag, and Premiere stretched the first render (black 34 became
  21). The bridge now brings such a file to video range (`_tv` in the name, `levels` in the reply; one ProRes encode more, a second
  or two per 100 frames). Measured on an ILCE-7CR clip: dark end 34 and 34, bright end 126 and 126 (8-bit).
- A render of this command is refused as input (it still carries the old motion data). Speed-changed clips are refused.
- Before every write it reads the active sequence again, and before every swap the clip under it: switched by another
  client of the bridge or a click in Premiere (seen 21 Dec 2026) = `SEQUENCE_MISMATCH`, outcome `partial`, what was
  done listed in `completed`. Pass `--expect-seq` as well, and do not switch sequences while it runs.
- The camera side: Sony says its own Catalyst wants SteadyShot Off, Active or Dynamic Active; Gyroflow's docs recommend
  Standard (it reads the in-body stabiliser's movement). Catalyst Browse/Prepare has no command line, so the bridge uses
  Gyroflow.
