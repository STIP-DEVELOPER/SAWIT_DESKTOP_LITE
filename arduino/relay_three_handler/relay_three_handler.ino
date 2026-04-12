const int RELAY_LEFT = 8;
const int RELAY_CENTER = 9;
const int RELAY_RIGHT = 10;


const int RELAY_ON = HIGH;
const int RELAY_OFF = LOW;

const unsigned long DELAY_CENTER_MS = 1000UL;
const unsigned long DELAY_SIDE_MS = 3000UL;

bool leftSideActive = false;
bool rightSideActive = false;

void updateBusySignal() {
  bool busy = leftSideActive || rightSideActive;
  static bool lastBusy = false;
  if (busy != lastBusy) {
    lastBusy = busy;
    Serial.print(busy ? '1' : '0');
  }
}

void discardSerialRxPending() {
  while (Serial.available() > 0) {
    (void)Serial.read();
  }
}

void turnOffSideRelays() {
  digitalWrite(RELAY_LEFT, RELAY_OFF);
  digitalWrite(RELAY_RIGHT, RELAY_OFF);
  leftSideActive = false;
  rightSideActive = false;
}

void setup() {
  Serial.begin(9600);
  pinMode(RELAY_LEFT, OUTPUT);
  pinMode(RELAY_CENTER, OUTPUT);
  pinMode(RELAY_RIGHT, OUTPUT);
  turnOffSideRelays();
  digitalWrite(RELAY_CENTER, RELAY_OFF);
  Serial.print('0');
}

void handleL() {
  if (leftSideActive || rightSideActive) {
    return;
  }

  digitalWrite(RELAY_LEFT, RELAY_ON);
  digitalWrite(RELAY_CENTER, RELAY_ON);
  leftSideActive = true;
  updateBusySignal();

  delay(DELAY_CENTER_MS);
  digitalWrite(RELAY_CENTER, RELAY_OFF);

  delay(DELAY_SIDE_MS - DELAY_CENTER_MS);
  digitalWrite(RELAY_LEFT, RELAY_OFF);
  leftSideActive = false;
  updateBusySignal();
}

void handleR() {
  if (leftSideActive || rightSideActive) {
    return;
  }

  digitalWrite(RELAY_RIGHT, RELAY_ON);
  digitalWrite(RELAY_CENTER, RELAY_ON);
  rightSideActive = true;
  updateBusySignal();

  delay(DELAY_CENTER_MS);
  digitalWrite(RELAY_CENTER, RELAY_OFF);

  delay(DELAY_SIDE_MS - DELAY_CENTER_MS);
  digitalWrite(RELAY_RIGHT, RELAY_OFF);
  rightSideActive = false;
  updateBusySignal();
}

void loop() {
  if (Serial.available() <= 0) {
    return;
  }

  char c = (char)Serial.read();
  if (c == 'L' || c == 'R') {
    discardSerialRxPending();
    if (c == 'L') {
      handleL();
    } else {
      handleR();
    }
    discardSerialRxPending();
  }
}
