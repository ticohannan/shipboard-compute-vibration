# Teensy 4.1: specifications used in this project

Role: logger at each node. It reads the sensors over SPI and I2C, logs to microSD, takes GPS PPS for timing and talks RS485 on a serial port.

All values below are **documented**: PJRC Teensy 4.1 product page, https://www.pjrc.com/store/teensy41.html, retrieved 2026-12-18. Processor electrical limits are in the NXP data sheet in [datasheets/teensy41/](../../datasheets/teensy41/). Board drawings and pinout cards are in the same folder.

## Processor and memory

| Item | Value |
| --- | --- |
| Processor | NXP i.MX RT1060 series, ARM Cortex-M7 at 600 MHz |
| Floating point | Hardware, 32 and 64 bit |
| Program flash | 8 MB chip, 7936 KB usable |
| RAM | 1024 KB, of which 512 KB tightly coupled |
| EEPROM | 4 KB, emulated in flash |
| Memory expansion | Pads for 2 extra QSPI chips (PSRAM or flash); surface-mount soldering, not used here |
| DMA | 32 general-purpose channels |

## Interfaces relevant here

| Item | Value | Use in this project |
| --- | --- | --- |
| SPI ports | 3 | IIS3DWB vibration sensors, ADXL375 option |
| I2C ports | 3 | LSM6DSV16X, ADXL375 |
| Serial ports | 8 | GPS NMEA, RS485 control bus |
| SD card | Native 4-bit SDIO microSD socket | Local data logging |
| USB device | 480 Mbit/s | Programming, file download |
| Digital I/O | 55 pins | GPS PPS input |
| RTC | 32.768 kHz crystal; keeps time on a 3 V coin cell at VBAT | Wall-clock time through power loss |
| Internal temperature sensor | Main chip temperature | Status reports |

## Electrical limits

- I/O pins accept 0 to 3.3 V and are **not 5 V tolerant**. Output high is 3.3 V; recommended maximum output current is 4 mA per pin. All sensor, GPS and RS485 modules must use 3.3 V logic.
- Power: 5 V on VIN, or USB. VIN and VUSB are connected on the board. Do not apply power to VIN while a USB cable is plugged in, or power can flow back into the computer. To use USB (file download, serial monitor) while the node runs from its regulator, cut the VUSB-VIN pads on the bottom of the board first. This is cutting a trace, not soldering.
- The 3.3 V pin can supply up to 250 mA (recommended maximum) to external circuits.
- Processor core voltage is 1.25 V at 600 MHz and 1.15 V at 528 MHz and below; software sets it.

## Supply

PJRC states that SparkFun now manufactures Teensy products and sells them directly. This project uses the Teensy 4.1 with pre-soldered headers (SparkFun DEV-16996).

Prepared with assistance from AI.
