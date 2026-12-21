# Three IIS3DWB sensors on one Teensy 4.1: SPI bus bring-up

Goal: show that one Teensy 4.1 reads three IIS3DWB vibration sensors at their full 26.7 kHz rate without losing samples. Single-sensor bring-up is in [iis3dwb-teensy41.md](iis3dwb-teensy41.md); do that first with a new board.

Sources for the numbers below:

- **[IIS]**: ST IIS3DWB datasheet DS12569 Rev 8, copy in `datasheets/iis3dwb/` (retrieved 2026-12-21)
- **[KIT]**: ST STEVAL-MKI208V1K data brief DB4012 Rev 4, copy in `datasheets/iis3dwb/` (retrieved 2026-12-21)
- **[PJRC]**: PJRC Teensy 4.1 page and pinout card, copies in `datasheets/teensy41/` (retrieved 2026-12-18)

Numbers not from these are marked *assumed*, *calculated* or *measured*.

## 1. Parts and wiring

Parts: Teensy 4.1, three STEVAL-MKI208V1K kits with their DIL24 adapters, breadboards and short jumpers. Power the Teensy from USB.

SCK, MOSI, MISO, 3.3V and GND are shared. Each sensor has its own chip select.

| Adapter pin [KIT] | Signal | Sensor 0 | Sensor 1 | Sensor 2 |
| --- | --- | --- | --- | --- |
| 1, 2 | VDD, VDDIO | 3.3V | 3.3V | 3.3V |
| 13 | GND | GND | GND | GND |
| 19 | CS | 10 | 9 | 6 |
| 20 | SCL (SPI clock) | 13 (SCK) | 13 (SCK) | 13 (SCK) |
| 21 | SDA (SPI data in) | 11 (MOSI) | 11 (MOSI) | 11 (MOSI) |
| 22 | SDO | 12 (MISO) | 12 (MISO) | 12 (MISO) |

Leave the other adapter pins unconnected.

## 2. Build and upload

Arduino IDE and Teensy core setup are in [iis3dwb-teensy41.md, section 2](iis3dwb-teensy41.md#2-arduino-ide-setup-on-windows-10).

1. Open `firmware/teensy/iis3dwb_x3_bringup/iis3dwb_x3_bringup.ino`.
2. Tools > Board > Teensy > Teensy 4.1, and Tools > USB Type > Serial.
3. Click Upload, then open the Serial Monitor.

Command-line build (optional): `arduino-cli compile --fqbn teensy:avr:teensy41 firmware/teensy/iis3dwb_x3_bringup`.

The sketch uses only the SPI library that ships with the Teensy core, so `firmware/teensy/libraries.txt` needs no entry.

## 3. Expected output

```
iis3dwb_x3_bringup start
sensor 0 (CS pin 10): WHO_AM_I=0x7B OK
sensor 1 (CS pin 9): WHO_AM_I=0x7B OK
sensor 2 (CS pin 6): WHO_AM_I=0x7B OK
sensor,samples_per_s,mean_x_g,mean_y_g,mean_z_g,rms_x_mg,rms_y_mg,rms_z_mg,tagErr,ovr
```

Then one line per second for each sensor, at ±4 g (0.122 mg/LSB [IIS]). Check:

- `samples_per_s` is within 26,400 to 26,934 (*calculated*: 26,667 Hz ±1 % typical [IIS]; the maximum error is ±2 % [IIS]).
- `tagErr` is 0: every FIFO word carries the accelerometer tag, so the reads are aligned.
- `ovr` is 0: the FIFO never overflowed, so no samples were lost.
- The axis pointing up reads about +1 g and the others about 0 g. Zero-g offset is ±60 mg typical, ±180 mg maximum [IIS].

SPI runs at 10 MHz, the IIS3DWB maximum [IIS]. If `tagErr` rises with longer leads, lower the clock in `spiSet`.

### One-second capture

Type `c0`, `c1` or `c2` in the Serial Monitor and press Enter. The sketch records 26,667 samples from that sensor and prints them as `i,x_mg,y_mg,z_mg`, with the measured sample rate in a `#` line above. Tap the bench during the capture to see a response. Recordings do not go in git.

### If WHO_AM_I is wrong

Wire the failing sensor as sensor 0 and run `firmware/teensy/iis3dwb_spi_probe/`. It checks whether MISO is stuck, reads WHO_AM_I at 0.5, 2 and 10 MHz in SPI modes 3 and 0, and prints a verdict with the wires to check.

On the Teensy the SPI clock line only reaches its mode 3 idle level on the first transfer, so the first register read can return 0x00 (*measured* with the probe sketch). `iis3dwb_x3_bringup` sends one dummy byte with every chip select high to avoid this.

## 4. Measurements

All *measured* on 2026-12-20 with three sensors on one Teensy 4.1:

| Item | Result |
| --- | --- |
| Sample rate | 26,775 to 26,852 Hz across the three sensors, 0.4 to 0.7 % above nominal (*calculated*) |
| Tag errors | 0 |
| FIFO overruns | 0 |
| Zero-g offset | Up to about 0.1 g, inside the ±180 mg limit [IIS] |

The rates differ by up to 0.29 % between sensors (*calculated*), about 10 s over an hour, so the three streams need a shared time mark.

Not done yet: six-position calibration to remove the offsets, and a check against a known vibration frequency.

Prepared with assistance from AI.
