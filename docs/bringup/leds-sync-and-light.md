# LEDs on the loggers: a sync flash for the cameras, and lights for the tags

Two uses of an output pin, both in the firmware `rig_node` and the Python node:

- **Sync flash.** A logger switches an LED on for a moment and writes the instant into its run file. A camera that sees the LED gives its own time for the same flash. The difference is the camera's delay on the logger's clock, and through one camera two loggers' clocks can be compared.
- **Light.** One or two pins switch LED lighting inside the case, so the cameras read the AprilTags reliably.

Nothing here has run on hardware. Sources: **[PJRC]** `docs/hardware/teensy41.md` (PJRC Teensy 4.1 page, retrieved 2026-12-18). Numbers not from it are marked *assumed* or *calculated*.

## 1. The sync LED

**Parts.** One LED and one resistor per logger; any colour the camera sees well.

| From | To | Notes |
| --- | --- | --- |
| Teensy output pin (example: A pin 2, B pin 4) | Resistor | A Teensy pin gives 3.3 V and at most 4 mA (recommended) [PJRC] |
| Other end of the resistor | LED anode (long lead) | |
| LED cathode | GND | |

Resistor = (3.3 V − LED forward voltage) / current. For a red LED of 2.0 V forward voltage (*assumed* typical; measure the lab's LEDs with a meter's diode range) and 4 mA: 325 Ω, so 330 Ω, which gives 3.9 mA (*calculated*). A white or blue LED of about 3.0 V (*assumed* typical) leaves 0.3 V across the resistor and stays dim on 3.3 V: use red, yellow or green on a pin, or drive it as in section 2.

On Teensy B the on-board LED on pin 13 needs no wiring, if a camera can see the board. On Teensy A pin 13 is the SPI clock of the vibration sensors and cannot be used.

**Placing it.** In view of every camera whose clock is to be checked, pointing at the lens, not next to a tag (its glare would disturb the tag's detection), and not where something moves in front of it. It only has to cover a few pixels: the picture is searched in cells of about 1/48 of its width.

**Configuration.** A device of part `led`:

```
"sync_led_a": {"part": "led", "node": "teensy_a", "pins": {"out": "2"},
               "settings": {"role": "sync", "flash_ms": 100, "flash_period_s": 10}}
```

During a run the logger flashes it by itself every `flash_period_s` (0: never), with up to 0.1 s added to every period so that the flashes do not keep step with a camera's frames, and the two loggers' first flashes fall at different times. `flash_ms` should cover at least three frames of the slowest camera: 100 ms at 30 frames a second (*calculated*). `Rig.output("sync_led_a", flash_ms=100)` flashes it on command, in any state; during a run that flash is written down too.

**What it gives.** `synccheck.led_alignment(ds)` finds each LED in each camera's recording and lists, per camera and LED: flashes seen, the mean time from the logger's instant to the first frame that shows the LED lit, and that mean less half a frame (`delay_ms`: a flash falls anywhere within a frame, so the first lit frame comes half a frame late on average). One flash resolves one frame, 33 ms at 30 frames a second; the mean of n flashes about a frame divided by √(12 n), 1 ms after 90 flashes or a quarter of an hour at the default period (*calculated*, for flashes spread evenly over the frame). `between_loggers` is the difference of two loggers' delays through one camera: the camera's own delay drops out.

**Checks on the bench.**

1. `Rig.output("sync_led_a", flash_ms=500)`: the LED lights for half a second.
2. A two-minute run with video recorded: `Dataset.flashes()` lists about twelve flashes per logger; `led_alignment` has seen all of them and places each LED where it is in the picture (`x_px`, `y_px`).
3. Cover the LED for part of a run: those flashes are listed as not seen, and the others are unaffected.
4. Note `delay_ms` per camera. Expect tens of milliseconds (*assumed*: exposure, transfer and the computer's reading of the frame); the number matters less than that it stays the same from run to run.
5. Compare `between_loggers` with `synccheck.tap_alignment` on the same run: two independent measurements of the same clock difference.

## 2. Lights for the tags

A pin cannot power a light: 4 mA [PJRC] against the tens to hundreds of milliamps of an LED strip or module. The pin switches a transistor, and the light has its own supply.

| From | To | Notes |
| --- | --- | --- |
| Teensy output pin (example: B pins 2 and 3) | 1 kΩ resistor | 2.6 mA into the base (*calculated*: (3.3 V − 0.7 V) / 1 kΩ), inside the pin's 4 mA [PJRC] |
| Other end of the resistor | Base of an NPN transistor | Good for a few hundred milliamps of light with a small-signal transistor of gain 100 or more (*assumed*); for more, a logic-level N-channel MOSFET that switches fully at 3.3 V on its gate |
| Emitter | GND, shared by the Teensy and the light's supply | |
| Collector | Light's negative lead | |
| Light's positive lead | Its own supply (5 V or 12 V by the light), with the light's own series resistor | Not the Teensy's 3.3 V pin, which gives 250 mA at most to everything on it [PJRC] |

Keep the light's supply wiring away from the sensor wiring, and switch the light on before a run rather than during it: every change during a run is written into the run file, because it changes what the cameras see.

**Configuration.**

```
"case_light_1": {"part": "led", "node": "teensy_b", "pins": {"out": "2"}, "settings": {"role": "light"}}
```

`Rig.output("case_light_1", on=True)` switches it; `level=0..255` dims it on pins with PWM. Dimming switches the light on and off quickly, which a camera with a short exposure can show as bands: prefer full on, and set the brightness with the light's resistor or its distance. A light that sinks current when the pin is low takes `"active_low": true`.

On the Pi a `led` device works the same way through the `pinctrl` tool (on or off only). Switching there takes some milliseconds after the time was read, so the Pi is for lights, and sync flashes belong on the Teensys.

**Is the light good enough?** The notebook's camera section (9) reports brightness, sharpness and the tags found per camera. With the light on:

1. Every tag is found in every frame of a ten-second recording (`Dataset.tags()` has no missing frames for it).
2. Mean brightness is in the middle of the range and no tag's white squares are at full white (glare).
3. Shake the camera's mount by hand: the tags are still found. If not, the exposure is too long for the motion: more light, shorter exposure.
4. Repeat with the case closed, as it will be in the trial.

Prepared with assistance from AI.
