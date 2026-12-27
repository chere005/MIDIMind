#include <Arduino.h>

// Wiring (see diagram.json). Each button connects its GPIO to GND.
// Grid of 4 columns x 3 rows, numbered left to right, top to bottom.
const int BUTTON_COUNT = 12;
const int BUTTON_PINS[BUTTON_COUNT] = {
    16, 17, 18, 19,  // buttons 1-4
    27, 14, 13, 4,   // buttons 5-8
    32, 33, 25, 26,  // buttons 9-12
};

// Two daisy-chained 74HC595s drive the LEDs, each through 220 ohm:
// LEDs 1-8 = chip 1 Q0-Q7, LEDs 9-12 = chip 2 Q0-Q3.
const int LATCH_PIN = 21;  // STCP
const int CLOCK_PIN = 22;  // SHCP
const int DATA_PIN = 23;   // DS of chip 1

const unsigned long DEBOUNCE_MS = 15;

struct Button {
  bool lastReading;
  bool pressed;
  unsigned long lastChangeMs;
};

Button buttons[BUTTON_COUNT] = {};

// Bit 0 is LED 1. Chip 2's byte goes first because it is pushed through chip 1.
void writeLeds(uint16_t pattern) {
  digitalWrite(LATCH_PIN, LOW);
  shiftOut(DATA_PIN, CLOCK_PIN, MSBFIRST, pattern >> 8);
  shiftOut(DATA_PIN, CLOCK_PIN, MSBFIRST, pattern & 0xFF);
  digitalWrite(LATCH_PIN, HIGH);
}

void setup() {
  // Clear the LEDs first: the shift registers power up in a random state.
  pinMode(LATCH_PIN, OUTPUT);
  pinMode(CLOCK_PIN, OUTPUT);
  pinMode(DATA_PIN, OUTPUT);
  digitalWrite(CLOCK_PIN, LOW);
  writeLeds(0);

  for (int pin : BUTTON_PINS) {
    pinMode(pin, INPUT_PULLUP);
  }

  Serial.begin(115200);
  Serial.println("esp32-sim ready: hold a button to light the LED above it");
}

void loop() {
  static uint16_t shownLeds = 0;
  uint16_t leds = 0;
  unsigned long now = millis();

  for (int i = 0; i < BUTTON_COUNT; i++) {
    Button &button = buttons[i];
    bool reading = digitalRead(BUTTON_PINS[i]) == LOW;

    if (reading != button.lastReading) {
      button.lastReading = reading;
      button.lastChangeMs = now;
    }

    // Accept a new state only once the reading has held steady.
    if (reading != button.pressed && now - button.lastChangeMs >= DEBOUNCE_MS) {
      button.pressed = reading;
      Serial.printf("button %d %s\n", i + 1, reading ? "down" : "up");
    }

    if (button.pressed) {
      leds |= 1 << i;
    }
  }

  if (leds != shownLeds) {
    writeLeds(leds);
    shownLeds = leds;
  }

  delay(1);
}
