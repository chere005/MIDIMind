# Firmware

The same circuit for two boards. Both are PlatformIO projects with a Wokwi `diagram.json`.

| Folder | Board |
|---|---|
| [`esp32`](esp32) | ESP32 DevKitC |
| [`due`](due) | Arduino Due (simulated on a Mega, which has the same pin numbers) |

- 12 push buttons, each from its own pin to ground.
- 12 LEDs, each through 220 ohm, driven by two daisy-chained 74HC595 shift registers on three pins.
- An LED is lit while its button is held. The serial monitor prints `button N down` and `button N up`.

Sending MIDI is not written yet.

## Simulator

Open `esp32` or `due` as a folder in VS Code with the PlatformIO and Wokwi extensions, build, then run "Wokwi: Start Simulator".
