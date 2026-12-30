# Versions, renders from After Effects, and the file to hand over

Part of the ppro-bridge manual. Start at `SKILL.md` in the repository root (preconditions, the command
table, failures and guards); this file holds the detail for `in_sequences`, `copy_grade`, `swap_item`,
`ae_place` and `deliver`.

| The editor says | Command |
|---|---|
| "do the same in the Chinese one", 中英两条都改, 两个版本一起动 | `in_sequences` |
| "grade the other cut like this one", 把调色抄过去, 那条也照这个调 | `copy_grade` |
| "v2 of the graphic is ready", 换成新版, 全片都换掉 | `swap_item` |
| "render the comp and put it in", AE 渲完直接放进 PR | `ae_place` |
| "export it for posting", "a copy for my phone", 出片, 交付, 出一份手机能发的 | `deliver` |

All of them check what they did, and all but `ae_place` (which checks Premiere's side before it renders) take `--dry-run`. The first
three, and `ae_place` with `--replace`, make a restore point of each sequence before they write to it (`ae_place` with `--at`
makes none): Undo works per step, the restore point is the way back for the whole job. `--no-restore-point` turns that off where a command has it.

## One edit in several sequences (`in_sequences`)

    python ppro.py in_sequences --seq "Reel EN" --seq "Reel CN" --run "set_volume --track A1 --at 5 --db -3" --dry-run
    python ppro.py in_sequences --seq "Reel EN" --seq "Reel CN" --run "set_volume --track A1 --at 5 --db -3"

- `--run` is a command line as you would type it, without `--expect-seq` (each run is pinned to its own sequence). It is
  tried dry in EVERY sequence first when the command has `--dry-run`: one refusal and nothing is written anywhere.
  `insert_clip`, `import_media`, `add_marker`, `add_transition`, `transcribe_clip`, `import_transcript` and `save_project`
  have none: they are run in one sequence after the other, so a refusal in the second leaves the first one changed.
  Commands that write a file (`export_...`, `deliver`, or with `--output`) are refused: every sequence would write the
  same one. Run them once per sequence.
- The time is the same number in each sequence. Two versions that were cut differently need two commands.
- It stops at the first sequence that fails and says which ones are done (`partial`). The sequence that was active at the
  start is active again at the end.
- Commands that do not act on one active sequence (`swap_item`, `open_project`, `ae`, ...) are refused.

## The grade of one sequence on another (`copy_grade`)

    python ppro.py copy_grade --from-seq "Reel EN" --to-seq "Reel CN" --dry-run

- Clips are matched by their camera file and the source range they share; `--dry-run` names every match and what found
  none. Lumetri's values are written as numbers and read back.
- NOT copied: an input LUT or a Look (UXP reads them as a list position that means nothing elsewhere), curves, HSL keys and masks.
  The reply names what a source clip had of these: set them by hand, or use `set_input_lut` for a LUT on the item.
- Look at `export_frames` of both sequences afterwards.

## A new version of a file, everywhere it is used (`swap_item`)

    python ppro.py swap_item --old "Graphics/card_v1.mov" --new-file "<job>/graphics/card_v2.mov" --all-sequences --dry-run
    python ppro.py swap_item --old "Graphics/card_v1.mov" --new "Graphics/card_v2.mov" --seq "Reel EN" --seq "Reel CN"

- Every video clip of the old item gets the new one by `replace_clip`: same place and source range, effects, keys and
  transitions kept. All pieces are planned dry first. Without `--seq` / `--all-sequences`: the active sequence only.
- A new file that is a frame longer or shorter moves the clip's end by that much (`endMoved`); more than 1.5 frames is
  refused as a mismatch.
- The sound of the old item stays (`audioLeft`).
- `--remove-old` takes the old item out of the project (never off the disk). A restore point still uses it, so it needs
  `--no-restore-point`; an item another sequence uses is kept, and `oldKept` says where.

## From After Effects onto the timeline (`ae_place`)

    python ppro.py ae_place --comp "Name tag" --output "<job>/graphics/tag_v1.mov" --at 12 --track V3
    python ppro.py ae_place --comp "Name tag" --output "<job>/graphics/tag_v2.mov" --replace "Graphics/tag_v1.mov" --all-sequences

- Renders the comp in After Effects, waits, checks the file (size, rate, length), imports it, then places it at
  `--at` / `--track` (what is under it on that track is overwritten) or swaps it in for `--replace` as `swap_item` does.
  Premiere's side is checked before the render starts.
- The output must be a new file: the next version gets the next name. Give the comp the sequence's frame size and rate: the reply shows the
  file's (`file`), nothing refuses a different one.
- Default template: After Effects' QuickTime with alpha (ProRes 4444, PREMULTIPLIED). Premiere reads it correctly; for a
  soft glow over a bright picture prefer Straight, see "Straight alpha" in `manual/after-effects.md`, then `--template`.
- Items waiting in the user's render queue are set aside and put back (`setAside`). After Effects is busy meanwhile.
- The After Effects project is not saved by this command.

## The file to hand over (`deliver`)

    python ppro.py deliver --output "<job>/out/reel_EN.mp4" --phone --expect-seq "Reel EN"
    python ppro.py deliver --file "<job>/out/render.mp4" --output "<job>/out/reel_EN.mp4"

- Renders the active sequence (default preset "00 - Match Source - High bitrate"; `--bitrate 30` or `source`), then brings the
  sound to -14 LUFS / -1 dBTP in two passes (`--lufs`, `--true-peak`, `--no-loudness`), and takes Premiere's metadata out:
  it holds the project path and file names. The picture is copied, not encoded again.
- `--file` finishes a render that exists already. `--phone` adds `<name>_phone.mp4` under `--phone-mb` (default 30).
- It checks the result: picture size, frames and length (`VERIFY_FAILED` = do not send it), and the loudness of the
  finished file (a miss is in `warnings`). `metadataStripped` says the metadata was taken out; the file is not read again
  to check that.
- Loudness is one gain for the whole mix: uneven voices are fixed on the clips first (`set_volume`).
- It needs ffmpeg. An existing output is refused without `--overwrite`.
