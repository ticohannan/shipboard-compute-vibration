# When the wiring plan is not followed: what to expect, how to tell, what to do

Companion to [power-grounding-rs485.md](power-grounding-rs485.md). That guide gives the rules; this one says what each rule protects against, what a broken rule looks like in the rig's own displays and data, how to confirm it, and how to change wiring on board without making things worse. It serves three uses: the reasons behind the plan, finding a fault during a run, and deciding what is acceptable when something has to be wired differently.

Nothing here has been measured on a rig. The mechanisms are general electrical practice; which of them a particular rig shows, and how strongly, is found with the bench test in section 9 of the guide. Numbers are marked *assumed*, *calculated*, or with their source: **[PJRC]** `docs/hardware/teensy41.md`, **[XY]** `docs/hardware/xy-485.md`, **[CR]** `cr4110-teensy41.md`, **[485]** the RS485 standard (TIA/EIA-485).

## 1. What these sensors can and cannot pick up

The motion sensors and microphones are digital: each converts inside its own package and sends numbers. A ground loop or a noisy supply therefore does not simply add hum to their signals the way it would on an analog cable. Trouble reaches the data in four ways, and it helps to ask which one is at work:

| Way | What it does | Where it shows |
| --- | --- | --- |
| **Lost or damaged messages** | Noise on a bus changes or drops bits | Frame errors on RS485; failed or repeated sensor reads; gaps and flagged blocks in a recording |
| **Resets and lock-ups** | A supply dip or a discharge restarts a logger, or leaves a sensor or a bus stuck | A logger silent for seconds; `restarts` counted in STATUS; a part of a recording marked `resumed`; a sensor flat or absent until power is cycled |
| **Noise inside a sensor** | Supply ripple reaches the sensor's own analog front end | A raised noise floor; lines at the supply frequency and its multiples, or at a switching frequency; worst in microphones |
| **Analog inputs** | Any voltage between two grounds adds directly to the signal | Offset, ripple or steps in the current transducer's reading [CR] |

A fifth effect matters for this study in particular: a fault that comes and goes **with vibration** (a loose contact) produces errors that rise with vibration level, which is the very relation the study measures. Section 5 says how to keep the two apart.

## 2. Rule by rule: what breaks, and what it looks like

Each entry: the violation, why it matters, what would be seen, how to confirm, what to do. "Guide" means power-grounding-rs485.md.

### 2.1 A second path to earth (ground loop)

*Violations:* a USB cable from a computer to a logger during a run; a monitor on the bus master; a sensor board or camera body touching the chassis of the computer under test; shielded network cable; a second earthed supply added to the logic grounds.

*Why:* the logic grounds then touch earth in two places. Any voltage between those two points of earth, from supply-frequency leakage or from the load currents of large machines, drives a current round the ring and along the signal grounds. The voltage is small with everything on one power strip and larger between distant outlets or across a vessel's structure.

*What to expect:*
- Lines at the supply frequency and its multiples in a microphone or in the current reading, appearing when the extra cable is plugged in and gone when it is pulled.
- Occasional frame errors or failed sensor reads that keep step with something switching: a compressor, a pump, the test computer's load.
- USB devices on the laptop (cameras, the RS485 adapter) dropping out and reconnecting when a large load switches; a camera's picture freezing for a moment.
- Often nothing at all. A loop is a risk that depends on what else is running; a quiet hour at the dock does not show that it is harmless at sea.

*Confirm:* unplug the suspect connection and watch the symptom stop. With power off, a meter between the logic ground and the chassis shows continuity where there should be none (startup checklist, section C). `power.report_text` on the configuration lists which connections close a loop.

*Do:* open the extra path. If it cannot be opened (a sensor that must be bolted to metal), move the single earth bond to that point and open the old one, so that there is still only one.

### 2.2 The distant logger touches the structure

*Violation:* the logger fed over the bus cable, or its sensors, are fastened metal to metal on a structure that is itself earthed.

*Why:* this is a loop with a long side. A vessel's structure carries return and leakage currents from generators, motors and protection systems, so two points metres apart can differ by more than two outlets on one strip do. The difference appears between the two ends of the bus cable's ground conductors.

*What to expect:*
- The same signs as 2.1, stronger, and tied to machinery: starting an engine, a thruster or a winch.
- A current in the cable's ground conductors that lowers the distant logger's supply voltage: restarts at that logger only (2.6).
- In a bad case, a voltage beyond what an RS485 receiver accepts, −7 to +12 V between a signal line and the receiver's ground [485]: bursts of frame errors, then a transceiver that no longer answers.

*Confirm:* power off; meter between the distant logger's ground and the structure: it must read open. With power on, a meter on AC volts between that ground and the structure, with the logger lifted off its mount, shows what the mount would short together.

*Do:* insulate the mount and the box. If that is impossible, change that logger to an isolated transceiver and its own supply, with no power and no timing pulse on the cable (guide, section 3).

### 2.3 No reference wire with the RS485 pair

*Violation:* only A and B are run between stations on different supplies.

*Why:* each receiver measures A and B against its own ground. Without a wire joining the grounds, the two sides drift apart by whatever their supplies' leakage sets, and the pair's protection parts are the only thing limiting it.

*What to expect:* a bus that works on the bench and fails elsewhere, or works until a supply is swapped; errors that change when someone touches a box or plugs in a charger; in dry air, a reset or a dead transceiver after a discharge. Two-prong supplies let their outputs float at tens of volts through a very high impedance (*assumed*, typical of such supplies): harmless to touch, enough to upset a pair with no reference.

*Confirm:* AC volts between the grounds of two stations with the bus unplugged: more than a volt or two says the reference is needed (*assumed* threshold).

*Do:* run the reference wire. Never use the pair alone "for now".

### 2.4 Termination and bias wrong for the modules

*Violations:* termination fitted where the modules' own bias cannot hold the idle level; termination or bias on a station that is sometimes unplugged; termination in the middle of the line.

*Why:* modules with automatic direction control drive the line only while sending a 0 and leave 1 and idle to weak bias resistors [XY]. Too much termination pulls the idle level under what a receiver reads reliably (about 200 mV [485]). The line then sits undefined between frames.

*What to expect:* frame errors and stray bytes that do not depend on machinery or load; errors at the start of frames; a bus that degrades when the laptop is unplugged or when one more station is added; stations that answer some polls and miss others, evenly over time.

*Confirm:* all stations silent, meter on A minus B: under +0.3 V (*assumed* margin) is the cause. The guide's section 4 has the procedure.

*Do:* take termination off (acceptable for a short line at this speed), or add bias resistors at one end station that is always powered. Record it in the configuration: `"terminated": false` on the link.

### 2.5 A logger powered at VIN and USB together

*Violation:* a USB cable plugged into a Teensy that is fed at VIN, with the VUSB-VIN pads not cut [PJRC].

*Why:* the two 5 V sources are joined directly. Whichever is higher feeds the other.

*What to expect:* the computer's USB port shutting down (the operating system reports a power surge on the port) and taking other devices on the same hub with it, the RS485 adapter and the cameras included; a supply running hot; in the worst case a damaged port. It also makes a second earth path (2.1).

*Do:* cut the pads once, on the bench, and then the cable can be plugged in at any time for data. A board with cut pads does not run from USB alone: with VIN missing it looks dead, which is a wiring matter and not a failed board.

### 2.6 Supply voltage sagging at a logger

*Violations:* a long or thin feed; copper-clad aluminium cable; a poor screw joint; loads added to the same branch; lights or a motor on the loggers' rail without their own fuse and return wire.

*Why:* a logger's current is not steady: card writes and the transceiver draw short peaks. If the voltage at the board dips below what its regulator needs, the processor restarts; a smaller dip can upset a sensor or the card without a restart.

*What to expect:*
- `restarts` going up in STATUS and recordings in several parts marked `resumed`, at one logger, often at the moment something else on the rail switches.
- A sensor that stops answering or reads a constant value until power is cycled, because its interface locked up during the dip.
- Card write errors, or a card that needs checking after the run.
- Steps or clicks in a microphone when a light switches.

*Confirm:* a meter at the logger's supply terminals while it records, and again while the lights are switched: it should stay above 4.7 V (*assumed* limit). The loss on the cable can be *calculated* from the guide's section 3.

*Do:* shorten or double the feed, remake the joint, give the lights their own branch from the distribution point. A capacitor of some hundred microfarads across the supply at the distant logger steadies short peaks (*assumed* value).

### 2.7 Supplies joined that should not be

*Violations:* the outputs of two supplies wired in parallel to share a load; a supply's minus used as a convenient ground for something on another supply without that connection being in the plan.

*What to expect:* one supply carrying everything and running hot while the other idles; current flowing in ground wires that were meant to carry none, which turns a tree into a loop (2.1); a fuse that no longer protects the branch it was sized for.

*Do:* one supply per rail. Join minus terminals only where the plan says, and write any new joint into the configuration's `grounds`.

### 2.8 The analog input's ground

*Violation:* the current transducer's output minus joined to a ground other than the logger that reads it, or its supply earthed elsewhere.

*What to expect:* an offset in the reading that changes when other equipment switches; ripple at the supply frequency riding on the reading; apparent changes in the test computer's draw that the computer did not make. This input is the first place a grounding fault shows, so it is also a useful detector.

*Confirm:* with no current through the transducer the reading should be at its zero and steady [CR]. Ripple or drift there is a ground problem.

### 2.9 A timing pulse wire picking up noise

*Violation:* the PPS wire run without its own ground conductor, next to switching cables, or across an isolated link without an isolator.

*What to expect:* extra edges between the real ones: `pps_rejected` counting up in STATUS while `pps_edges` still advances once a second; a logger's clock fit showing more scatter than the bench value. A pulse that arrives but is referenced to the wrong ground may not be seen at all: `pps_age_ms` growing.

*Do:* its own twisted pair with ground, the series resistor at the source, away from power cables. If it cannot be made clean, unplug it: the time marks on the bus still time the recording, with less precision.

### 2.10 Sensor leads near the computer's power stages

*Violations:* long SPI or I2C leads; leads lying along the graphics card's power cable; no ground wire beside a fast signal.

*What to expect:* errors that rise with the computer's load and vanish at idle: flagged blocks, failed identity checks on a sensor, an I2C bus stuck until power is cycled. Because the load is highest when the test computer works hardest, these errors can be mistaken for an effect of what is being tested.

*Confirm:* run the load with the rig at rest. Errors that follow the load and not the motion are electrical.

*Do:* shorten and reroute; ground wire beside each signal; a series resistor on the clock; a lower bus speed (guide, section 7).

### 2.11 Connections that loosen, and moisture

*What to expect from a loose contact:* errors or dropouts in bursts that follow the roughness of the ride; a sensor that vanishes and returns; restarts if the loose contact is in a supply wire. *From moisture and salt:* slow drift in the analog reading, I2C failures that come and go with humidity, green or white deposits on pins, faults that clear when the box is dried.

*Do:* locking connectors and strain relief before the trial; a spare of every cable; boxes closed, with a desiccant. Section 5 says how to tell a loose contact from the effect under study.

### 2.12 Plugging and unplugging during a run

Any connector made or broken while the rig records can inject a spike: grounds do not always meet first, and a person carries static charge. Expect a single damaged frame, a sensor lock-up, or a restart. The rule is to change nothing during a run; when something must be changed, enter a note first, so that the moment is marked in the record.

### 2.13 Supply disturbances from outside the rig

Generator changes, large motors starting and a UPS switching to battery reach the rig through the supply and through earth. *What to expect:* an error or a restart of the computer under test; a click in the microphones; a step in the current reading. These are entered by the person watching the power (startup checklist, section I), and the analysis counts failures near those moments apart from the rest (`analysis.split_by_flag`).

## 3. What a transient looks like, and what made it

| In the data | Likely electrical | Likely mechanical, and real |
| --- | --- | --- |
| A spike of one or two samples | On every sensor of one logger in the same sample, or on all axes with the same sign and size | On one sensor more than its neighbours, with a ringing tail lasting many samples |
| Timing between sensors | The same instant everywhere on a board | Arrives at different places at slightly different times and strengths |
| A step that stays | Offset change in the current reading or a microphone when something switches | A tilt change seen by the motion sensors together, and by the cameras |
| A burst of a single frequency | At the supply frequency or its multiples, steady in frequency | At a machine's speed, shifting when the machine's speed changes |
| A gap or flagged block | On one logger only, with a `restarts` count or bus errors beside it | Not a mechanical effect at all: treat as a rig fault |
| In the cameras | Nothing moves | The tags move at the same moment |

Three checks settle most cases: does it appear on sensors that share a board but not a location (electrical), does a camera see motion at that instant (mechanical), and does it line up with a note about switching or power (outside disturbance).

## 4. Finding a fault during a run

In this order, changing one thing at a time, with a note entered for each step:

1. **Which part is affected?** One sensor, one logger, the bus, or the computer under test. The link rows and counters on the live page answer this without touching anything.
2. **Does it follow load, motion, or neither?** Compare the times of the errors with the test computer's load, with the vibration level, and with the notes about machinery and power.
3. **Anything plugged in that the plan says is open?** A USB cable to a logger, a monitor, a charger moved to another outlet.
4. **Supply voltage** at the affected logger, under load.
5. **Bus idle voltage**, A minus B, all stations silent.
6. **Continuity** between logic ground and chassis or structure, with power off, at the next pause.
7. **Swap** the suspect cable or module for the spare.

Leave a run going if the fault is confined to something the run can do without; stop it if the loggers restart or the bus loses stations, because the record then has holes that later work cannot fill.

## 5. Keeping rig faults apart from the effect under study

The study relates errors of the computer under test to vibration. A rig fault can imitate that relation in two ways, and each has a check:

- **A loose contact in the rig** makes *rig* errors rise with vibration. These are errors of the loggers, the bus or the sensors, not of the computer under test. Keep the two counts apart: the quality check and the link rows describe the rig; the load results and the operating system's events describe the computer.
- **Electrical noise from the computer's load** makes rig errors rise with *load*, and load may be highest in the roughest part of a run by chance or by plan. Check with the same load at rest.

If rig errors and the computer's errors rise together, suspect something common to both, the supply first.

## 6. When wiring has to change on board

Sometimes a supply fails, a cable is damaged or a position turns out unusable. These rules are in order of importance; break a later one before an earlier one.

1. **Safety first:** no mains work at sea beyond plugging and unplugging; fuses stay in every branch; nothing improvised near fuel or water.
2. **One path between any two grounds.** Before adding a wire or a supply, ask what it joins, and whether those two are already joined another way.
3. **One bond to earth,** and know where it is.
4. **The reference wire stays with the RS485 pair.**
5. **Never two supplies on one logger,** and never two supply outputs in parallel.
6. **Write it down before the next run:** change the configuration (the `power` and `links` sections), let `power.report_text` and the drawings show the result, and make the list of changes with `python -m rigkit.views new.json rig.html --against old.json`. Start a new session, so that every recording says which wiring it was made with.
7. **Check again:** the meter checks of the startup checklist's section C, the bus idle voltage, and a ten-minute trial run.

Common forced changes, and what each costs:

| Change | Acceptable way | What it costs | Watch for |
| --- | --- | --- | --- |
| The shared 5 V supply fails | A separate USB charger or battery pack per logger, feeding VIN | More items to keep powered; each new supply is a possible earth path | Chargers with earthed outputs (2.1); packs that switch off at low current |
| The distant logger must be powered where it sits | Its own supply there, with the 5 V conductors of the bus cable disconnected at both ends and the reference wire kept | A second supply's leakage on the reference wire | If that supply's output is earthed, or the logger touches structure, use the isolated transceiver (2.2) |
| A logger must be reached over USB | Between runs only; unplug before the next run | Time | A cable left in (2.1, 2.5) |
| The bus cable is damaged | The spare cable, same pair assignment | None | Pairs swapped at one end: the bus is silent, and 5 V must not land on A or B. Check with a meter before connecting the modules |
| A transceiver fails | A spare of the same type | None | Termination jumper set as on the one it replaces |
| Frame errors with termination fitted | Remove termination, mark the link unterminated | None on a short line | 2.4 |
| The laptop's charger must move to another outlet | Run the laptop on battery for the run, or move the whole strip | Battery time | Two outlets, two earths (2.1) |
| A sensor must be fastened to metal | Move the earth bond to that point, or isolate that logger | Rework of the ground plan | Two bonds by oversight |
| The timing pulse is noisy | Unplug it | Less precise timing; the time marks still work | 2.9 |

What cannot be decided on board without measuring: whether a loop that exists is harmless. If one has to be accepted, record it in the configuration as joined, note it in the run's conditions, and compare the noise floors and error counts of the next run with the last run before the change.

Prepared with assistance from AI.
