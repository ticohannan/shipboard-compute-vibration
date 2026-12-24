# Cameras: lens calibration, fixed exposure, and tag positions in millimetres

Goal: turn what a camera sees of an AprilTag into a movement in millimetres that can be trusted anywhere in the picture, with the camera's own shaking taken out. Three things are set up once per camera: the lens is calibrated from a printed board, the exposure is held fixed, and tags on something that counts as fixed are named as references.

Nothing here has run on a camera. The code is tested on pictures made with a lens whose numbers are known (`host/tests/test_lens.py`, `host/tests/test_swingarm.py`). Numbers below are marked *assumed*, *calculated* or *simulated*; none is *measured*. Results do not go in this file: record them in the project's private records, with the date, who measured and the commit used.

## 1. Why the lens matters

A wide lens bends straight lines, more towards the edges. The earlier method scales pixels by (printed tag size / the tag's size in the picture). That is right for small movements close to the tag and across the view only. Towards the edge of a wide picture a pixel covers a different distance than in the middle, and movement towards or away from the camera is not in it at all.

With the lens calibrated, each tag's four corners give its place in front of the camera in three directions. In the made-up swing of the tests a lens of about 120° made an arm's swing read 8 % too large from raw pixels and within 1 % with its calibration (*simulated*).

## 2. The board

```python
from rigkit import lenscal
board = lenscal.make_board()                                # 6 x 4 tags of 32 mm, 8 mm apart, numbered from 100
lenscal.board_pdf(board, "lens_board.pdf")                  # US Letter, 0.75 in margins
lenscal.board_pdf(board, "lens_board_a4.pdf", paper="a4", margin_in=0.75)
```

The page is the paper's own size, so that printing at 100 % gives the stated sizes. `paper` is `letter` (the default), `legal`, `tabloid`, `a5`, `a4`, `a3` or a (width, height) in millimetres; the page is turned to whichever way round the board fits. Nothing is drawn closer to the paper's edge than `margin_in`, which is 0.75 in unless more is asked for; less is refused, because printers do not print to the edge. A board that does not fit the paper inside those margins is refused with the room there is. `board_svg` gives the same sheet as a drawing.

1. Print `lens_board.pdf` at 100 % ("actual size", not "fit to page" or "shrink oversized pages").
2. Under the tags are two bars, 100 mm and 4 in long. Measure one with a ruler: if it is off, the printer scaled the page and the print is of no use. Then measure one tag and one gap with calipers and use those sizes: `board = lenscal.make_board(tag_mm=31.8, gap_mm=7.95)`. The calibration's scale is only as good as these two numbers.
3. Glue the sheet flat on something stiff (glass, an aluminium plate, foam board). A sheet that curls gives a wrong lens.
4. Matte paper, even light, no glare on the tags.

The board's tags are numbered from 100 so that they are not taken for tags in the case; give the tags in the case numbers below 100.

**Loose tags** for the case, a part or an arm come from the same generator, with the same margins, paper sizes and scale bars:

```python
lenscal.tags_pdf("tags.pdf", ids=range(12), tag_mm=20, labels={3: "gpu_end", 7: "case_floor"})
```

Each tag has white around it (6 mm between tags, or a quarter of a tag if that is more), its number and size printed under it, and a thin grey frame to cut along; more tags than fit one page go on further pages. Keep the white border when cutting: the detector needs it. The size to enter in the configuration is the black square's side as measured on the print.

## 3. Calibrating a camera

Set the camera up as it will run: the same picture size, the focus ring where it will stay, the settings of section 4. A calibration belongs to one picture size and one focus position; it is not used for recordings of another size, and it has to be repeated when the focus ring is touched.

```python
views, size = lenscal.capture_views(index, board, seconds=40, settings=cfg["devices"]["cam_0"]["settings"])
lens = lenscal.calibrate(views, size)
print(lens["model"], lens["rms_px"], lens["fov_deg"], lens["coverage"], lenscal.judge(lens))
cfg = lenscal.to_config(cfg, "cam_0", lens, date="2027-01-05")
```

During the 40 s move the board slowly through the whole picture: near and far, tilted about 30° each way, and into every corner, where the lens bends most. A view counts when four or more of the board's tags are found, so the board may hang partly out of the picture. From a recording instead: `lenscal.views_from_video("board.avi", board)`. The notebook's section 9.2 does all of this per camera.

What comes out:

| Value | Meaning | What to expect |
| --- | --- | --- |
| `model` | `fisheye`, `pinhole` or `rational`: the simplest of the three whose error is within 15 % (*assumed* margin) of the best | For a lens of about 120°, `fisheye` or `rational` (*assumed*) |
| `fx`, `fy`, `cx`, `cy` | Focal lengths and picture centre in pixels | For 1280 pixels across 120°: between 370 px (*calculated* for a lens without distortion, 640 / tan 60°) and 610 px (*calculated* for an equidistant lens, 640 / 1.047 rad). The centre within a few tens of pixels of the middle (*assumed*) |
| `rms_px` | How far the board's corners lie from where the model puts them | Under 1 px (*assumed* limit); the made-up views give 0.45 px (*simulated*) |
| `views`, `coverage` | Views used; share of the picture in which corners were seen | 10 views or more, 60 % or more (both *assumed* limits) |
| `fov_deg` | Angle of view, horizontal and vertical | Compare with the lens's stated angle |

`lenscal.judge(lens)` says in words what is weak. The result is stored under the camera's `calibration` in the configuration, and `caltrack.history` follows it from session to session: a focal length that changes between sessions means the focus ring moved.

## 4. Exposure and gain held fixed

With automatic exposure a camera changes its exposure time when the light changes, which changes the blur of a moving tag and, in low light, the frame rate. In the camera's `settings`:

```
"settings": {"width": 1280, "height": 720, "fps": 30, "fourcc": "MJPG",
             "auto_exposure": false, "exposure": -7, "gain": 0, "auto_wb": false}
```

The settings are applied whenever the camera is opened (`camera.apply_settings`): for a check frame, for the live display and for a recording. Automatic exposure is switched off before the exposure is set. What the numbers mean depends on the camera's driver (*assumed* from the video library's behaviour, to be confirmed on the camera): under Windows' DirectShow the exposure is a power of two in seconds (−7 is 1/128 s), under Linux's V4L2 a count of 0.1 ms steps. So set a value and look at what the camera reports:

```python
camera.settings_report(index, cfg["devices"]["cam_0"]["settings"])     # asked, reported, taken
```

A recording writes `<camera>_camera.json` beside the video: what was asked for, what the camera reported, and which settings it did not take.

Choosing the exposure: a point that moves at 100 mm/s smears over 1 mm in a 10 ms exposure (*calculated*). Short exposures need light, which is what the case lights are for ([leds-sync-and-light.md](leds-sync-and-light.md)). Raise the light before the gain.

## 5. Tag sizes and reference tags

```
"settings": {..., "tag_size_mm": 20,
             "tags": {"3": {"label": "gpu_end", "size_mm": 20}, "7": {"label": "case_floor", "size_mm": 30}},
             "reference_tags": [7, 8, 9]}
```

- **Size.** The printed side of the black square, measured. Every tag that is to be placed needs one.
- **Reference tags** are stuck to something that counts as fixed: the case's own structure, not a panel that drums. What they appear to do is the camera's own movement, and it is taken out of every other tag, frame by frame. One or two references remove a shift; three or more that are not in a line also remove the camera's rotation. In the tests a camera that shook by about 1.6 mm and half a degree left 0.1 to 0.4 mm of error on a moving tag with three references, and 0.7 to 1.6 mm with one (*simulated*, 20 mm tags at 250 mm).
- Put the references around the tags of interest and at about their distance, spread over the picture.
- With references, the result is the tag's movement relative to the case, which is what an accelerometer on the case cannot give.

`Dataset.tags()` then has, per tag and frame: `x_mm`, `y_mm`, `z_mm` (place in front of the camera: right, down, away), `dx_mm`, `dy_mm`, `dz_mm` (movement from the median place), the same along the case's axes where the camera's mount is in the configuration, `turn_deg`, `camera_moved_mm`, and `method` (`pose` with a lens, `picture scale` without). A recording on its own, outside any session: `camera.video_tags(video, fps=30, lens=lens, tag_size_mm=20)`.

## 6. How good it can be

For a 20 mm tag 250 mm from a lens of 600 px focal length the tag is 48 px across (*calculated*: 600 × 20 / 250). A corner placed to 0.1 px (*assumed*) then gives:

- across the view 0.04 mm (*calculated*: 0.1 px × 250 mm / 600 px);
- along the view 0.5 mm (*calculated*: 250 mm × 0.1 / 48). Distance is always the weakest direction, and it gets worse with the square of the distance. A bigger tag or a closer camera helps directly.

What the lens calibration does not fix:

- **Rolling shutter.** If the sensor reads its lines one after another, the top and the bottom of a frame are taken at different times: up to 33 ms apart at 30 frames/s if the readout fills the frame period (*assumed* upper bound), 46 µs per line of 720 (*calculated*). A moving tag is skewed, and a reference tag elsewhere in the picture is seen at a different instant than the tag it corrects. Slow motion is unaffected; for motion of more than a few hertz keep the references on the same lines of the picture as the tags of interest, and treat amplitudes with care. Check 6 below tells which kind of shutter a camera has.
- **Frame rate.** At 30 frames/s only motion below 15 Hz shows (*calculated*).
- **Compression.** Motion JPEG blurs edges a little; the corner noise assumed above has to be measured (check 4).

## 7. Bench checks

1. **Settings.** `settings_report` for each camera: exposure and gain taken. Wave a lamp at the scene: the picture's brightness changes, the frame rate and the blur do not.
2. **Lens.** Calibrate each camera twice with fresh views: focal lengths and centre agree within 1 % and a few pixels (*assumed* expectation). `judge` has no complaint.
3. **Scale.** A tag on a caliper's sliding jaw, moved by 10.00 mm across the view near the middle and again near a corner: `dx_mm` or `dy_mm` reads 10 mm in both places. Then 10 mm along the view: `dz_mm`. Repeat the corner test with the lens taken out of the configuration to see what it was worth.
4. **Noise.** Everything still for 30 s: the scatter of `dx_mm`, `dy_mm` and `dz_mm` of each tag is the floor for what can be seen.
5. **References.** Tap the camera's mount while nothing else moves: `camera_moved_mm` shows the taps, and the other tags' movement stays near the noise floor of check 4.
6. **Shutter.** Flash a sync LED for much less than a frame in a dark case. A whole frame lit: global shutter. A band of lines lit: rolling shutter; the band's height against the flash's length gives the time per line.
7. **Glass and glare.** With the case closed and its lights on, every tag is found in every frame for five minutes (`Dataset.tags()` row count per tag against the frame count).

Prepared with assistance from AI.
