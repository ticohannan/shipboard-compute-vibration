# Adafruit Ultimate GPS breakout (product 746), CD-PA1616S module and external antenna (product 960) reference files

Downloaded on 2026-12-21. Unmodified; some files renamed for clarity. The Adafruit PCB design files (`.sch`, `.brd`) are released by Adafruit under the Creative Commons Attribution-ShareAlike 3.0 license; the full text is in `adafruit_746_pcb_license.txt`.

The breakout carries the CDTop CD-PA1616S module, built on the MediaTek MT3339 chipset (CD-PA1616S datasheet, section 1.1). Adafruit's product page says the PA1616S replaced an earlier, discontinued module as a drop-in replacement. The Eagle files below still show that earlier module (part name PA6H).

| File | Content | Publisher | Source URL | Bytes | SHA-256 |
| --- | --- | --- | --- | --- | --- |
| CD-PA1616S_datasheet_V04.pdf | CD-PA1616S GPS patch antenna module datasheet. The title page reads "Data Sheet V.04"; the file on Adafruit's server is named v03 | CDTop Technology (hosted by Adafruit) | https://cdn-shop.adafruit.com/product-files/746/CD+PA1616S+Datasheet.v03.pdf | 1464559 | f041c26af4d3f244a33f8f0c6f6d5286e239173a9ea510346dc9c8c7cd3814c4 |
| adafruit-ultimate-gps_learn-guide.pdf | Adafruit learn guide "Adafruit Ultimate GPS" (PDF of all pages) | Adafruit Industries | https://cdn-learn.adafruit.com/downloads/pdf/adafruit-ultimate-gps.pdf | 6458051 | 1f148b95d9cd59707c3df49200346b3b22ff83ace3edd2bf5fd3d2cd21a128bb |
| adafruit_746_ultimate-gps.sch | Eagle schematic of the breakout ("Adafruit Ultimate GPS.sch") | Adafruit Industries | https://github.com/adafruit/Adafruit-Ultimate-GPS (commit 70430c1, 2022-03-18) | 395355 | 125b84473458b9d1cb98bf663840489c26e92cb14b46d8eea1fe84437719b988 |
| adafruit_746_ultimate-gps.brd | Eagle board layout of the breakout ("Adafruit Ultimate GPS.brd") | Adafruit Industries | https://github.com/adafruit/Adafruit-Ultimate-GPS (commit 70430c1, 2022-03-18) | 233080 | c96754d8951fbebea9df1a92edbf44dfc95f798195e27a9ee84d290d72c33dac |
| adafruit_746_pcb_license.txt | License for the PCB design files (CC BY-SA 3.0) | Adafruit Industries | https://github.com/adafruit/Adafruit-Ultimate-GPS (commit 70430c1) | 22239 | 075dad5e5fc96c27014fabc269f4f5732909cffd178a486f546d982b6cf86b74 |
| adafruit_746_product-page.html | Breakout product page (HTML only) | Adafruit Industries | https://www.adafruit.com/product/746 | 114342 | 75960b900a5c83c3e54fad2e513c8c129d95a910719aa603ffa702e12e2917b5 |
| adafruit_960_GPS-01_antenna_datasheet.pdf | External active antenna, 28 dB, 5 m RG174 cable, SMA plug: specification | Adafruit Industries (antenna maker not named) | https://cdn-shop.adafruit.com/datasheets/GPS-01.pdf | 506804 | 718ffe363f3dea791773e58b83e51b9c0b19560332d15a5aad1df0c59bfc2665 |
| adafruit_960_product-page.html | External active antenna product page (HTML only) | Adafruit Industries | https://www.adafruit.com/product/960 | 85415 | 859ab7808cb1e8a09407903d2b1207de72f35a1f4688193d1c37a48f5c793b16 |

## Not copied

| Document | Source URL | Reason |
| --- | --- | --- |
| GlobalTop PMTK command packet, Rev. A11: the `$PMTK` configuration commands (output sentences, update rate, baud rate) | https://cdn-shop.adafruit.com/datasheets/PMTK_A11.pdf | Every page states that the document is GlobalTop's property and is not to be distributed or reproduced without permission |
