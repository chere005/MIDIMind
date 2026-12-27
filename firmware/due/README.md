# Arduino Due

Twelve push buttons in 3 rows of 4, each with an LED above it, on an Arduino
Due. An LED is lit while its button is held, and the serial monitor (115200)
prints `button N down` and `button N up`.

Wokwi cannot simulate a Due. The simulator runs the same sketch on an Arduino
Mega stand-in, which has the same header layout and the same pin numbers.

## Commands

- `pio run -e due` builds for the real Due.
- `pio run -e mega_sim` builds for the simulator. Run it before starting Wokwi.

## Pins

Each button connects its pin to GND. Each LED has its own 220 ohm resistor.

| Button / LED | Button pins | LED outputs |
|---|---|---|
| 1, 2, 3, 4 | 35, 33, 31, 29 | chip 1 Q0, Q1, Q2, Q3 |
| 5, 6, 7, 8 | 43, 41, 39, 37 | chip 1 Q4, Q5, Q6, Q7 |
| 9, 10, 11, 12 | 51, 49, 47, 45 | chip 2 Q0, Q1, Q2, Q3 |

The two 74HC595 shift registers use pin 23 (data, DS), pin 25 (clock, SHCP)
and pin 27 (latch, STCP). Chip 1 Q7S feeds chip 2 DS.

## On a real Due

The Due is a 3.3 V board and its pins are not 5 V tolerant. Power both
74HC595s (VCC and MR) from the Due's **3.3V** pin, not 5V. The diagram shows
5V only because the simulated Mega has no 3.3 V pin.
