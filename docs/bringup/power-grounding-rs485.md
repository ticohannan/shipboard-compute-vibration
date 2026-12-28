# Power, grounding and the RS485 line: how to plan and test them

A generic guide for a rig of this kind: loggers on microcontrollers, a small computer as bus master, a laptop, and a computer under test, all near each other, with one logger some metres away. It gives the rules, the reasons and a bench test. What each rule protects against, what a broken rule looks like in the data, and how to change wiring on board are in [wiring-faults-and-symptoms.md](wiring-faults-and-symptoms.md). The plan for a particular rig, with its real supplies, positions and cable runs, is kept with that rig's private records.

Nothing here has been measured. Sources: **[PJRC]** `docs/hardware/teensy41.md`; **[XY]** `docs/hardware/xy-485.md`; **[CR]** `docs/bringup/cr4110-teensy41.md`; **[LED]** `leds-sync-and-light.md`. Numbers not from these are marked *assumed* or *calculated*.

## 1. Writing the plan down

The configuration takes an optional `power` section (`rigkit.power`):

| Part | Holds |
| --- | --- |
| `sources` | Each supply: `type` (`ac`, `dc`, `battery`), `volts`, `rating_a`, whether its output is `earthed`, and the source it sits `behind` (a UPS, the mains) |
| `loads` | What each supply feeds: `source`, where the supply goes `into` (VIN, USB-C), `fuse_a`, `typical_a`, `peak_a` |
| `grounds` | Every ground connection that is not the supply wiring itself: `between` two names, `at` what place, `state` `joined` or `open` |

From the notebook or a terminal in `host/`:

```
from rigkit import config, power
cfg = config.load("laptop/configs/bench_example.json")
print(power.report_text(cfg))
```

It lists each source with the current its loads add up to, the groups of grounds that are joined and whether each reaches earth, any ground loop (a connection that closes a ring, with the ring), and the connections that must stay open, marked where closing one would make a loop. `config.validate` reports a load on an unknown source, a fuse below its load's peak current, and a source loaded above its rating.

The same plan as pictures: notebook section 3.6, or `python -m rigkit.views <config.json> rig.html` from `host/`, which writes one page with the bus, the power tree, the grounds, the pin maps and the wiring list. Add `--against <old.json>` for a list of every wire to remove, move or add between two configurations.

The example configuration carries such a section with assumed values.

## 2. Rules

1. **One mains point.** Plug every part of the rig into one power strip. Earthed devices then share one earth, and the voltage between their chassis is small.
2. **Logic grounds form a tree.** Join the grounds of the loggers, the bus master and their supplies so that there is exactly one path between any two. A second path is a ground loop: mains-frequency and switching currents flow round it and through the signal wires.
3. **One bond to earth.** The tree should meet earth in one place, known and written down. A laptop with an earthed charger makes that bond through any USB adapter that is not isolated.
4. **Keep the other paths open.** Sensor boards and camera bodies mounted on a computer's chassis, a USB cable from a computer to a logger, a monitor on the bus master, shielded network cable: each is a second path. Insulate the mounts, unplug the cables during runs, use unshielded network cable (Ethernet is transformer-coupled and needs no ground).
5. **Supplies with outputs that are not earthed.** Check each with a meter: no continuity from the output's minus to the plug's earth pin.
6. **A fuse per branch**, at the supply end, sized above the branch's peak current and below what its wire can carry.
7. **No power on a logger's VIN while its USB cable is plugged in**, unless the VUSB-VIN pads on the Teensy 4.1 have been cut [PJRC]. With the pads cut the board runs from VIN only and USB carries data only.

## 3. Powering the loggers

| Choice | For | Against |
| --- | --- | --- |
| One 5 V supply to every logger's VIN | One supply to back up; one ground tree; no USB plug carrying power; a distant logger needs no outlet | Pads to cut [PJRC]; voltage drop on a long feed |
| A USB charger per logger | Boards unchanged | The micro-USB plug is the weakest connector under vibration; an outlet at every logger |
| A battery pack per logger | No ground path; rides through power cuts | Many packs switch off at low current (*assumed*: below 50 to 100 mA); capacity for a long run |

Voltage drop on a long 5 V feed, *calculated* for 24 AWG copper at 0.084 Ω/m: a pair of length L metres has 0.17 Ω × L out and back. At 0.3 A (*assumed* logger peak) and 6 m that is 0.3 V on one pair and 0.15 V on two pairs in parallel. Avoid copper-clad aluminium cable, which has about 1.6 times the resistance (*assumed*).

A supply shared over the cable joins the two loggers' grounds along that cable. That is the single path of rule 2, as long as the distant logger touches no other ground: its box and sensor mounts must insulate it from the structure it sits on. Where a sensor has to be fastened metal to metal, give that logger an isolated RS485 transceiver and its own supply, and send no power or other signal down the cable.

## 4. The RS485 line

- **A line, not a star.** Stations hang on one cable; the two ends are the stations furthest apart. Stubs to stations in between stay short (*assumed*: under 0.3 m at 115,200 baud).
- **Ends are stations that are always powered.** A station that is sometimes unplugged (a laptop) goes in the middle and carries neither termination nor bias.
- **A reference wire always runs with the pair**, joining the stations' grounds at the modules' GND pins (a terminal marked Earth may not be joined to GND: [XY]), unless the transceivers are isolated; then the isolated sides' common terminals are joined instead.
- **Cable.** Twisted pair. Network cable serves for short runs: one pair for A and B, the others for ground, supply and a timing pulse.

**Termination and bias with automatic-direction modules.** The XY-485 has no direction pin [XY]: modules of this kind switch the driver on only while sending a 0 and leave the 1 and the idle state to bias resistors on the board, whose values the seller does not give ([XY] has a calculation for 4.7 kΩ). A receiver needs about 200 mV between A and B to read a 1 (the RS485 standard's threshold; check the transceiver's datasheet). Termination pulls A and B together and works against the bias (*calculated* for a 3.3 V supply):

| Termination | Bias current for 200 mV | External bias resistors, A to 3.3 V and B to GND |
| --- | --- | --- |
| None | whatever the modules provide | none expected |
| 120 Ω at one end | 1.7 mA | about 910 Ω each |
| 120 Ω at both ends | 3.3 mA | about 470 Ω each |

A short line does not need termination for signal quality: at 115,200 baud a bit lasts 8.7 µs, and a signal crosses 10 m of cable in about 50 ns (*calculated*, *assumed* 5 ns/m), so reflections are over long before the bit is sampled.

Bench procedure, with the cable at its full length:

1. All termination jumpers off, every station powered and silent: measure A minus B with a meter. It should be above +0.3 V (*assumed* margin).
2. Run heartbeats and node polling for ten minutes and note the frame error counters on the live page.
3. Fit termination at the two end stations and repeat 1 and 2.
4. If the idle voltage fell below 0.3 V or errors appeared, either leave termination off and say so in the configuration's `basis`, or add the bias resistors at one always-powered end station.

The configuration checker asks for exactly two terminated stations on an RS485 link. A line run without termination on purpose is marked `"terminated": false` on the link, with the measurement named in its `basis`; the checker then asks that no station has termination on.

## 5. A timing pulse to several boards

A GPS module's 3.3 V PPS output can drive the inputs of the bus master and of the loggers together, if all share the module's ground. On a wire of some metres put about 100 Ω in series at the source (*assumed*) and give it its own pair with a ground conductor. Across an isolated link the pulse needs its own isolator; without one, leave it out and rely on the time marks on the bus.

## 6. Lights

Lights for the cameras take their current from the supply through their own fuse and return it to the supply's minus on their own wire. The switching transistor's emitter joins the logger's ground at the supply's distribution point, not at a sensor. Resistor and transistor values: [LED].

## 7. Wiring near a computer under load

- SPI at 10 MHz: short leads (*assumed* target under 30 cm), each signal beside a ground wire. If read errors appear under load, try 33 to 100 Ω in series with the clock at the logger (*assumed*), then a lower clock rate.
- I2C at 400 kHz: at most 400 pF on a bus (I2C specification), about a metre of cable (*assumed*). An I2C sensor cannot sit metres from its logger.
- Keep sensor leads away from the computer's power cables; cross them at right angles; tie every lead down close to its connector.
- On a vessel or vehicle: no breadboards or loose jumpers; screw terminals with ferrules or locking connectors; strain relief; boxes that keep moisture out.

## 8. Power quality

A supply dip can cause an error in the computer under test that looks like the effect being studied. Put that computer behind its own UPS (sine-wave output) and the instruments behind another, so that neither disturbs the other and the loggers do not restart. The rig does not measure the line voltage, and a UPS's own readings may not be available, so someone watches the supply during a run and enters what they see: the live page has buttons for it ("Power dip seen", "UPS on battery", "Power back to normal", "Generator on", "Generator off"), and a typed note with the word power, UPS, generator or breaker counts the same. `analysis.event_times`, `flag_windows` and `split_by_flag` then count the test computer's failures near those times apart from the rest (notebook section 13.7).

## 9. Bench test: does a loop or a noisy supply reach the sensors?

The motion sensors and microphones here are digital, so trouble shows in two ways, and both are noted at each step: a raised noise floor or lines at the mains frequency and its multiples (`rigkit.quality`, the spectrum explorer), and communication errors (frame errors on the bus, failed sensor reads, gaps in sample counts). An analog input, such as the current transducer's [CR], is the most exposed.

Start from a reference: one logger on a battery pack, no USB, no bus, its sensors lying on foam away from any computer, one minute recorded. Then add one thing at a time and record again:

1. The RS485 line with its reference wire.
2. The shared supply in place of the battery.
3. Sensors mounted on the computer under test, computer off.
4. Computer on, idle; then at full load.
5. Network switch and cables.
6. Cameras plugged into the laptop, laptop on battery; then its charger plugged in.
7. The laptop's RS485 adapter on the line.
8. Other supplies and their sensors (the current transducer with current flowing).
9. Lights on, then switched during a recording.
10. The long cable and the distant logger.
11. For comparison only: a USB cable from the laptop to a logger.

A step passes when the noise floor and the mains lines stay within 1.5 times the reference (*assumed* limit) and no error counter moves. A step that fails names the connection to change. Results belong in the rig's private records.

Prepared with assistance from AI.
