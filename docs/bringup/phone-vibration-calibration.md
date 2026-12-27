# Accelerometers compared under a phone's vibration

Goal: check the IIS3DWB sensors at a vibration frequency, without a shaker, by letting a smartphone shake two of them together. Nothing here has run on hardware.

Sources: **[IIS]** ST IIS3DWB datasheet DS12569 Rev 8, table 3, copy in `datasheets/iis3dwb/`. **[AND]** Android developer guide, "Analyze vibration waveforms" (retrieved 2026-12-24). **[CIU]** caniuse.com, "Vibration API" (retrieved 2026-12-26). Other numbers are marked *assumed*, *calculated* or *simulated*.

## 1. What a phone can and cannot do

| | Gravity, six positions (notebook 8.1) | Phone (notebook 8.6) |
| --- | --- | --- |
| Offset | Yes | No |
| Scale of each axis | Yes, against 1 g | Only as a ratio to a sensor already calibrated with gravity |
| Response at 100 to 350 Hz | No, only at 0 Hz | Yes, as a ratio |
| Known size | Yes | No: the phone's level depends on the phone, its battery, the grip and the surface |

**Do the six positions first, on every sensor.** The offset is the larger error: ±60 mg typical and ±180 mg maximum, while the scale is within ±2 % as delivered [IIS]. The phone's result is itself uncertain by at least 1 to 2 % (*assumed*), so it finds a sensor that is loose, damaged or wrongly configured; it rarely improves a good one.

The absolute value rests on the reference sensor having the same scale at the phone's frequency as at rest. Its response is flat within ±3 dB up to 6.3 kHz typical, with its resonance at 6.9 kHz [IIS]; at 200 Hz a simple resonance at 6.9 kHz adds 0.08 % (*calculated*: 1 / (1 − (200/6900)²) − 1).

Inertial sensors (LSM6DSV16X) are left out: `rig_node` reads them 200 times a second, too slowly for a vibration near 200 Hz. Gravity and the [swing arm](servo-swing-arm.md) check them.

## 2. The phone

Vibration motors run at about 150 Hz on some phones and 200 to 300 Hz on others [AND]. `phonecal` looks between 100 and 350 Hz.

- **Android, Chrome**: copy `host/rigkit/web/phone.html` to the phone, open it, choose a time and press Start. Chrome for Android can vibrate the phone from a page; Firefox for Android and every browser on an iPhone cannot [CIU].
- **iPhone**: record a custom vibration in the ringtone's vibration settings by holding a finger on the pad until the recording ends, then play it.
- Turn off silent mode, Do Not Disturb and battery saver. Take the phone out of its case.

Pulses of half a second or longer can be used: pauses are left out. A ring pattern of short pulses cannot.

## 3. Set-up

1. A stiff plate, for example aluminium 6 mm thick and no larger than the phone (*assumed*). Lay it on soft foam, so that it moves with the phone and not with the bench.
2. The reference and the device side by side on the plate, close together, each fixed with thin double-sided tape or screws. Their edges in line with the plate's edges, within about 10°.
3. Strain relief: tape each cable to the plate near the sensor.
4. The phone held to the plate with tape or a strap, so that nothing rattles.
5. Machines and fans nearby off.

Three phone directions are needed, each shaking mostly another axis: phone flat along the plate, flat but turned a quarter, and standing on its edge against the plate. A fourth, oblique one lets the fit check itself. If the result says "too few directions", the phone's motor shakes along another line than expected: try other attitudes until the table of levels shows each axis in turn.

## 4. Measuring

**All sensors in one run (better).** Both sensors are recorded at the same moment, so a drifting phone does not matter. Start a run (section 12 of the notebook), leave ten seconds quiet with the phone in place, then for each direction ten seconds of vibration; change the two sensors' places and repeat. Note the start of each stretch in seconds from the start of the run. After getting the data off:

```
from rigkit import phonecal
def pair(start):
    ref = phonecal.from_dataset(ds, "acc_0", start, 8, reference=True, quiet_start=1)
    return ref, phonecal.from_dataset(ds, "acc_1", start, 8, near_hz=ref["frequency_hz"], quiet_start=1)

placements = [[pair(15), pair(95)], [pair(30), pair(110)], [pair(45), pair(125)]]     # [first places, places changed]
found = phonecal.fit(placements)
print("\n".join(phonecal.judge(found, cfg["devices"]["acc_1"]["calibration"])))
```

**One sensor at a time over the bus.** Notebook section 8.6 records the reference, the device and the reference again, and refuses the set if the phone's level changed by more than 5 % in between. The phone has to buzz all that time: three captures of 2 s are 960 kB, at least 83 s at 115,200 baud (*calculated*).

## 5. Reading the result

Pass:

- `problems` is empty. Otherwise it names the direction, the sensor and the cause: too weak, clipped, not steady, too short, directions that disagree.
- `judge` says "agrees" for x, y and z: the phone's scale is within twice its uncertainty of the gravity calibration.
- `place_effect` is between 0.8 and 1.25 (*assumed*). Further off, the plate bends or rocks: use a stiffer or smaller one.
- `frequency_ratio` is between 0.96 and 1.04: each sensor's clock is within ±2 % at most [IIS], so two may differ by twice that.

"LOOK" on one axis: repeat with fresh tape. If it stays, repeat that sensor's six positions.

`phonecal.store` keeps the result under the device's `calibration.phone`; the analysis goes on using the gravity calibration. `store(..., replace=True)` uses the phone's scale instead, for a sensor that cannot be turned over; it is refused unless places were changed and the uncertainty is below 2 %.

On made-up records with a 15 % uneven plate, a drifting phone and harmonics, the three scales came back within 0.2 % (*simulated*); without changing places the 15 % went straight into the result. Real mounting is what limits this method, and the simulation does not show it.

Results are kept in the project's private records, not in this guide.

Prepared with assistance from AI.
