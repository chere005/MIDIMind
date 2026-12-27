# ESP32

Twelve push buttons in 3 rows of 4, each with an LED above it, on an ESP32 DevKitC. An LED is lit while its button is held, and the serial monitor (115200) prints `button N down` and `button N up`.

`pio run` builds it. Build before starting Wokwi.

## Pins

Each button connects its pin to GND. Each LED has its own 220 ohm resistor.

| Button / LED | Button pins | LED outputs |
|---|---|---|
| 1, 2, 3, 4 | 16, 17, 18, 19 | chip 1 Q0, Q1, Q2, Q3 |
| 5, 6, 7, 8 | 27, 14, 13, 4 | chip 1 Q4, Q5, Q6, Q7 |
| 9, 10, 11, 12 | 32, 33, 25, 26 | chip 2 Q0, Q1, Q2, Q3 |

The two 74HC595 shift registers use pin 23 (data, DS), pin 22 (clock, SHCP) and pin 21 (latch, STCP). Chip 1 Q7S feeds chip 2 DS. Both are powered from 3.3 V.
