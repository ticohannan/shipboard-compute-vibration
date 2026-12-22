# rig_node on both Teensy nodes: first bench run over the RS485 control bus

Goal: show that `rig_node` answers through real transceivers, takes its configuration, finds its sensors and delivers data. This is the first item of the bench plan in [orchestration.md, section 11](../design/orchestration.md#11-node-firmware).

Everything below is *measured* on 2026-12-22 unless marked otherwise.

## 1. Setup

| Station | Address | Hardware | Link |
| --- | --- | --- | --- |
| Pi 5 | 1 | GPS on UART0, see section 4 | XY-485 on UART2: GPIO 4 TX (pin 7), GPIO 5 RX (pin 29), 3.3 V from pin 17 |
| Teensy A | 2 | 3 IIS3DWB on SPI, CS 10, 9, 6 | XY-485 on `Serial1` (1 TX, 0 RX) |
| Teensy B | 3 | 3 LSM6DSV16X on `Wire`, `Wire1`, `Wire2`; 2 ICS-43434 on I2S; CR4110 input on pin 14 with nothing connected | XY-485 on `Serial1` |
| Laptop | 16 | Windows 11, Python 3.14, packages of `host/requirements.txt` | USB-to-RS485 adapter (CH340), COM5 |

Bus: one daisy-chained pair plus a ground wire, a few metres, all terminations off, 115,200 baud. Details and throughput: [docs/hardware/xy-485.md](../hardware/xy-485.md#measured-on-the-bench-2026-12-22).

Both Teensys run `rig_node` from `main` as of 2026-12-22, named over USB with `id 2 teensy_a` and `id 3 teensy_b`. GPS PPS is wired to pin 3 of both Teensys as well as to the Pi; `rig_node` does not read it yet.

## 2. Bus master on the Pi

Without the Pi service, from the repository's `host` folder:

```
python3 -c "from rigkit.transport import SerialTransport, Bus; b=Bus(SerialTransport('/dev/ttyAMA2',115200),address=1); print(b.ping(2)); print(b.request_json(2,2))"
```

Both nodes answered PING, IDENT and STATUS.

## 3. Bus master on the laptop: the notebook

`orchestration.ipynb` with `SIMULATE = False` and `BUS_URL = "COM5"`, configuration `bench_example.json` (hash 9f3e12145650), whose Teensy wiring matches this bench.

The Pi service was not running, so the Pi did not answer. Three cells stop at the first node that does not answer (section 4 IDENT, 5.3 and 11.3); they were run with the node list `["teensy_a", "teensy_b"]` instead of `rig.remote_nodes()`, and the `pi` and `temp_0` entries were left out of 5.3 and 7. The notebook could skip non-answering nodes in those cells, so that a bench without the Pi needs no edits.

Results:

| Check | Teensy A | Teensy B |
| --- | --- | --- |
| Echo test, 4 payload sizes × 20 (5.2) | 80 of 80, 0 retries, 0 CRC errors | 80 of 80, 0 retries, 0 CRC errors |
| `sd_speed`, 64 MB (5.4) | write 18.9 MB/s, read 22.0 MB/s, slowest write 44.1 ms | write 18.5 MB/s, read 22.0 MB/s, slowest write 41.4 ms |
| Configuration sent and hash read back (11.3) | befb60816e06, matches | 917a49d02ca7, matches |
| `spi_whoami` (5.3) | 0x7B on all three | |
| `i2c_scan` (5.3) | | 0x6B on `Wire`, `Wire1`, `Wire2` |
| `bus_speed` (5.3), reads per second, 0 errors | 27,130, 27,116, 27,058 | IMUs 198 each; microphones 44,032 and 44,288; CR4110 20 |
| Free space reported (11) | 31.90 GB | 31.63 GB |

Notes on these numbers:

- `bus_speed` gives the IIS3DWB about 1 % more than the 26,775 to 26,852 samples/s measured over whole seconds in [iis3dwb-x3-teensy41.md](iis3dwb-x3-teensy41.md). A window of 0.5 s also counts the samples already waiting in each FIFO when it opens (*assumed*); about 140 of them explain the difference.
- Before the configuration was sent (11.3), `spi_whoami`, `i2c_scan` and `bus_speed` return empty results and CAPTURE answers `not found`. The notebook runs 5.3 before 11.3, so a fresh node needs 11.3 first.
- The microSD figures through `rig_node` agree with `microsd_bringup` (21.0 MB/s, 46.8 ms slowest write: [microsd-teensy41.md](microsd-teensy41.md)).

**Capture of `acc_gpu_end` (section 7), 2 s, 53,334 samples**, board lying on the bench at an angle:

| Axis | Mean, g | RMS about the mean, g | Peak frequency |
| --- | --- | --- | --- |
| x | −0.30623 | 0.01077 | 57 Hz |
| y | 0.55105 | 0.01088 | 57 Hz |
| z | −0.58970 | 0.01214 | 57 Hz |

The magnitude of the mean is 0.863 g (*calculated*), the same as the 0.859 g this sensor (chip select 6) gave in the bring-up of 2026-12-20: an offset of this board, for the six-position calibration of section 8 once it is mounted. The 57 Hz line is not yet explained; a capture with the bench quiet and one with nearby fans running would separate machinery from electrical pick-up.

**`imu_0` lost once.** After several resets of Teensy B, `i2c_scan` found nothing on `Wire` and `imu_0` read 0/s with 1 error, while the other buses worked. Removing power for 5 s brought it back; see [lsm6dsv16x-teensy41.md, section 4](lsm6dsv16x-teensy41.md#4-measurements).

## 4. Pi pins as wired

Different from the *assumed* pins of `bench_example.json`:

| Function | As wired | In `bench_example.json` |
| --- | --- | --- |
| GPS serial | UART0, GPIO 14 and 15 (pins 8 and 10), `dtparam=uart0=on` | UART4, GPIO 12 and 13 |
| GPS PPS | GPIO 18 (pin 12) | GPIO 18 |
| RS485 | UART2, GPIO 4 and 5 (pins 7 and 29), `/dev/ttyAMA2` | UART0 with the RS485 HAT |
| 1-Wire | not wired | GPIO 4, which UART2 now uses |

Either the configuration follows this wiring (1-Wire then needs another pin), or the GPS moves to UART4 and the bus to UART0. Not decided.

## 5. Still to show

From the bench plan: time marks arriving during logging, a two-hour run on the final cards with no flagged blocks, and I2C reads from the sampling interrupt staying reliable over that run.

Prepared with assistance from AI.
