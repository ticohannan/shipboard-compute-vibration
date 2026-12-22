# InnoMaker U20CAM-720P USB camera: specifications used in this project

Role: the two cameras inside the case (`cam_0`, `cam_1`), watching the GPU, the CPU cooler and loose cables. They replace the Raspberry Pi Global Shutter cameras first planned, which were on back-order.

Sources:

- **[PAGE]**: product listing summarised at https://manuals.plus/asin/B0CLRJZG8D, retrieved 2026-12-21. No maker datasheet was found.

## Specifications

| Item | Value |
| --- | --- |
| Resolution and rate | 1280 × 720 at 30 frames/s [PAGE] |
| Formats | MJPEG compressed by the camera; uncompressed YUYV at lower rates [PAGE] |
| Interface | USB 2.0, UVC class: no driver needed on Linux or Windows [PAGE] |
| Lens | 120° field of view, manual focus [PAGE] |
| Shutter | Not stated [PAGE]. Cameras of this class are almost always rolling shutter (*assumed*), so vibration of the camera itself can skew the picture |

## Measured on a Raspberry Pi 5, 2026-12-21

Both cameras on the Pi's USB ports at the same time, 30 s, recorded with `ffmpeg` in copy mode (the camera's JPEG frames written as they arrive, no decoding or encoding on the Pi), timestamped with the Pi's clock as each frame arrived. *Measured*, per camera:

| Item | Camera 0 | Camera 1 |
| --- | --- | --- |
| Frames analysed | 900 | 900 |
| Frame rate | 30.14 frames/s | 30.14 frames/s |
| Spread of frame intervals | 4.6 ms | 4.58 ms |
| Longest interval | 41 ms | 41 ms |
| Dropped frames | 0 | 0 |
| Data rate | 3.18 MB/s | 3.18 MB/s |

Both cameras together: 6.36 MB/s, 22.9 GB per hour (*calculated*). One frame is about 106 kB (*calculated*: 3.18 MB/s / 30 frames/s), against the 60 kB assumed in the storage table of `docs/design/orchestration.md`; the real figure depends on the scene.

Notes for use:

- Identify each camera by the USB port it is in (`/dev/v4l/by-path` on Linux): two identical cameras can report the same ID.
- In low light, automatic exposure can lengthen the exposure and lower the frame rate. Turn off its frame-rate priority (`exposure_dynamic_framerate=0` or `exposure_auto_priority=0` with `v4l2-ctl`, whichever the camera offers) and light the case.
- Frame timestamps taken on arrival include the camera's own delay, which is not yet known. A flash of an LED seen by both cameras and recorded by a logger gives it.

Prepared with assistance from AI.
