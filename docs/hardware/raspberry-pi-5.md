# Raspberry Pi 5: specifications used in this project

Role: RS485 bus master. It schedules synchronized starts and stops on both Teensy nodes, polls their status and keeps the run log. It does not log vibration data; each Teensy does that locally.

Sources, retrieved 2026-12-21, copies in [datasheets/raspberry-pi-5/](../../datasheets/raspberry-pi-5/):

- **[BRIEF]**: Raspberry Pi 5 product brief (published November 2026)
- **[RP1]**: RP1 peripherals datasheet (build date 2023-11-07)

| Item | Value |
| --- | --- |
| Processor | Broadcom BCM2712, quad-core Arm Cortex-A76 at 2.4 GHz [BRIEF] |
| Memory options and list prices | 1 GB $45, 2 GB $77.50, 4 GB $110, 8 GB $175, 16 GB $385 [BRIEF] |
| Power | 5 V, 5 A DC via USB-C with Power Delivery [BRIEF] |
| Storage | microSD slot with SDR104 high-speed mode; PCIe 2.0 x1 for an M.2 HAT [BRIEF] |
| USB | 2 × USB 3.0, 2 × USB 2.0 [BRIEF] |
| Network | Gigabit Ethernet; dual-band 802.11ac Wi-Fi; Bluetooth 5.0 [BRIEF] |
| GPIO | Standard 40-pin header [BRIEF], driven by the RP1 I/O controller [BRIEF] |
| UARTs in RP1 | 6 (uart0 to uart5) [RP1] |
| Real-time clock | On board, needs an external battery to keep time when unpowered [BRIEF] |
| Operating temperature | 0 to 70 °C [BRIEF] |
| MTBF (ground benign) | 93,800 h [BRIEF] |
| Production lifetime | Until at least January 2036 [BRIEF] |

## Notes for this project

- 2 GB is enough for the bus master role. Its $77.50 list price in the November 2026 brief matches the figure used in the bill of materials.
- The RS485 link can be the Waveshare isolated RS485 HAT, or an XY-485 module on a Pi UART (GPIO 14 TX, GPIO 15 RX at 3.3 V; *assumed* standard header pin use, check the RP1 pin function table before wiring).
- Operating range is 0 to 70 °C [BRIEF]: keep the Pi out of hot engine-room air and away from moisture; the brief warns against water, moisture and conductive surfaces [BRIEF].
- Fit the RTC battery so the Pi keeps time between runs when GPS is not yet locked.

Prepared with assistance from AI.
