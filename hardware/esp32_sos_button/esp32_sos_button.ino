/*
 * ElderCare Copilot - Physical ESP32 SOS Button Firmware
 * Target Board: ESP32 DevKit-D (ESP32-WROOM-32D)
 *
 * Features:
 *  - Dynamic Wi-Fi & endpoint/credential setup via WiFiManager captive portal
 *  - Persistent NVS storage via Preferences (no hardcoded secrets in firmware)
 *  - Debounced physical SOS pushbutton on GPIO 18 (INPUT_PULLUP, active LOW)
 *  - NTP UTC timestamp sync for accurate `client_timestamp`
 *  - Reuses existing FastAPI endpoint: POST /api/emergency/sos
 *  - Safe exponential-backoff retries within the 60s server deduplication window
 *
 * Hardware Wiring:
 *  - Pushbutton leg 1 -> GPIO 18
 *  - Pushbutton leg 2 -> GND
 *  - Onboard status LED -> GPIO 2 (standard on ESP32 DevKit-D)
 *
 * Re-entering Setup Portal:
 *  - Hold GPIO 18 SOS button while powering on / resetting ESP32 for 3 seconds.
 */

#include <WiFi.h>
#include <WiFiClient.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <Preferences.h>
#include <WiFiManager.h>
#include <time.h>

// -----------------------------------------------------------------------------
// Pin & Timing Configuration
// -----------------------------------------------------------------------------
#define SOS_BUTTON_PIN       18
#define STATUS_LED_PIN        2

#define DEBOUNCE_MS          50UL
#define BOOT_RESET_HOLD_MS 3000UL
#define LOCAL_COOLDOWN_MS  5000UL
#define WIFI_RECONNECT_MS 15000UL
#define HTTP_TIMEOUT_MS   10000UL
#define MAX_RETRY_ATTEMPTS    4     // Initial try + 4 retries (~41s total, inside 60s server window)

// For HTTPS endpoints, paste your server/CA Root PEM certificate below.
// Set ALLOW_INSECURE_TLS_FOR_DEV to 1 ONLY for local development without a CA cert.
#define ALLOW_INSECURE_TLS_FOR_DEV 0
const char* ROOT_CA_PEM = "";

// -----------------------------------------------------------------------------
// Persistent Configuration (stored in ESP32 NVS, never hardcoded)
// -----------------------------------------------------------------------------
Preferences prefs;

char cfgBackendUrl[161]  = "";
char cfgElderId[65]      = "";
char cfgDeviceToken[129] = "";
char cfgNotes[129]       = "Physical SOS button pressed (ESP32)";

bool shouldSaveConfig = false;

// -----------------------------------------------------------------------------
// Button Debounce & Retry State
// -----------------------------------------------------------------------------
int lastButtonReading     = HIGH;
int stableButtonState     = HIGH;
unsigned long lastDebounceTime = 0;
unsigned long lastAcceptedPressMs = 0;
unsigned long lastWifiReconnectAttemptMs = 0;

bool pendingSos           = false;
uint8_t retryCount        = 0;
unsigned long nextRetryAtMs = 0;
String pendingTimestampIso = "";
bool hasPendingTimestamp   = false;

// -----------------------------------------------------------------------------
// Helpers
// -----------------------------------------------------------------------------
void blinkLed(int times, int onMs, int offMs) {
  for (int i = 0; i < times; i++) {
    digitalWrite(STATUS_LED_PIN, HIGH);
    delay(onMs);
    digitalWrite(STATUS_LED_PIN, LOW);
    if (i < times - 1) {
      delay(offMs);
    }
  }
}

void saveConfigCallback() {
  shouldSaveConfig = true;
}

String trimTrailingSlash(const String& url) {
  String out = url;
  out.trim();
  while (out.endsWith("/")) {
    out.remove(out.length() - 1);
  }
  return out;
}

String jsonEscape(const String& input) {
  String out;
  out.reserve(input.length() + 8);
  for (size_t i = 0; i < input.length(); i++) {
    char c = input[i];
    switch (c) {
      case '"':  out += "\\\""; break;
      case '\\': out += "\\\\"; break;
      case '\b': out += "\\b";  break;
      case '\f': out += "\\f";  break;
      case '\n': out += "\\n";  break;
      case '\r': out += "\\r";  break;
      case '\t': out += "\\t";  break;
      default:
        if ((uint8_t)c < 0x20) {
          char hexBuf[7];
          snprintf(hexBuf, sizeof(hexBuf), "\\u%04x", (unsigned int)(uint8_t)c);
          out += hexBuf;
        } else {
          out += c;
        }
        break;
    }
  }
  return out;
}

bool getUtcIsoTimestamp(String& outIso) {
  time_t nowSec = time(nullptr);
  // Sanity check: must be synced past Nov 2023 (1700000000)
  if (nowSec < 1700000000L) {
    return false;
  }
  struct tm utcTm;
  gmtime_r(&nowSec, &utcTm);
  char buf[25];
  strftime(buf, sizeof(buf), "%Y-%m-%dT%H:%M:%SZ", &utcTm);
  outIso = String(buf);
  return true;
}

void loadConfigFromNvs() {
  prefs.begin("eldercare", true);
  String url   = prefs.getString("backend_url", "");
  String elder = prefs.getString("elder_id", "");
  String token = prefs.getString("device_token", "");
  String notes = prefs.getString("notes", "Physical SOS button pressed (ESP32)");
  prefs.end();

  strlcpy(cfgBackendUrl, url.c_str(), sizeof(cfgBackendUrl));
  strlcpy(cfgElderId, elder.c_str(), sizeof(cfgElderId));
  strlcpy(cfgDeviceToken, token.c_str(), sizeof(cfgDeviceToken));
  strlcpy(cfgNotes, notes.c_str(), sizeof(cfgNotes));
}

void saveConfigToNvs(const char* url, const char* elder, const char* token, const char* notes) {
  prefs.begin("eldercare", false);
  String cleanUrl = trimTrailingSlash(String(url));
  prefs.putString("backend_url", cleanUrl);

  String cleanElder = String(elder);
  cleanElder.trim();
  prefs.putString("elder_id", cleanElder);

  // Preserve existing token if portal input was left blank
  String cleanToken = String(token);
  cleanToken.trim();
  if (cleanToken.length() > 0) {
    prefs.putString("device_token", cleanToken);
  }

  String cleanNotes = String(notes);
  cleanNotes.trim();
  if (cleanNotes.length() == 0) {
    cleanNotes = "Physical SOS button pressed (ESP32)";
  }
  prefs.putString("notes", cleanNotes);
  prefs.end();

  loadConfigFromNvs();
}

bool isConfigComplete() {
  return strlen(cfgBackendUrl) > 0 && strlen(cfgElderId) > 0 && strlen(cfgDeviceToken) > 0;
}

bool isBootPortalRequested() {
  if (digitalRead(SOS_BUTTON_PIN) != LOW) {
    return false;
  }
  unsigned long start = millis();
  while (digitalRead(SOS_BUTTON_PIN) == LOW) {
    if (millis() - start >= BOOT_RESET_HOLD_MS) {
      return true;
    }
    delay(20);
  }
  return false;
}

void setupWifiAndConfig() {
  loadConfigFromNvs();

  bool forcePortal = !isConfigComplete() || isBootPortalRequested();

  WiFiManager wm;
  wm.setSaveConfigCallback(saveConfigCallback);
  wm.setConfigPortalTimeout(180);

  // Do not pre-fill the secret token in the portal HTML; leave blank to keep existing token
  WiFiManagerParameter pBackendUrl("backend_url", "Backend Base URL (e.g. http://192.168.43.10:8000)", cfgBackendUrl, 160);
  WiFiManagerParameter pElderId("elder_id", "Elder ID (e.g. elder_202604_xxxx)", cfgElderId, 64);
  WiFiManagerParameter pDeviceToken("device_token", "SOS Device Token (ec_dev_..., blank keeps current)", "", 128);
  WiFiManagerParameter pNotes("notes", "Default Alert Notes", cfgNotes, 128);

  wm.addParameter(&pBackendUrl);
  wm.addParameter(&pElderId);
  wm.addParameter(&pDeviceToken);
  wm.addParameter(&pNotes);

  WiFi.mode(WIFI_STA);

  bool connected = false;
  if (forcePortal) {
    Serial.println("[Setup] Opening WiFiManager configuration portal: ElderCare-SOS-Setup");
    blinkLed(3, 150, 150);
    connected = wm.startConfigPortal("ElderCare-SOS-Setup");
  } else {
    Serial.println("[Setup] Connecting to saved Wi-Fi / mobile hotspot...");
    connected = wm.autoConnect("ElderCare-SOS-Setup");
  }

  if (shouldSaveConfig) {
    saveConfigToNvs(
      pBackendUrl.getValue(),
      pElderId.getValue(),
      pDeviceToken.getValue(),
      pNotes.getValue()
    );
    Serial.println("[Setup] Saved configuration to ESP32 NVS.");
  }

  if (connected) {
    Serial.print("[WiFi] Connected! IP: ");
    Serial.println(WiFi.localIP());
    configTime(0, 0, "pool.ntp.org", "time.nist.gov");
    blinkLed(2, 100, 100);
  } else {
    Serial.println("[WiFi] Not connected yet; will retry in background loop.");
  }
}

// -----------------------------------------------------------------------------
// SOS Dispatch
// -----------------------------------------------------------------------------
String buildSosPayloadJson() {
  String json = "{";
  json += "\"elder_id\":\"" + jsonEscape(String(cfgElderId)) + "\",";
  json += "\"location\":null,";
  json += "\"notes\":\"" + jsonEscape(String(cfgNotes)) + "\",";
  if (hasPendingTimestamp && pendingTimestampIso.length() > 0) {
    json += "\"client_timestamp\":\"" + jsonEscape(pendingTimestampIso) + "\"";
  } else {
    json += "\"client_timestamp\":null";
  }
  json += "}";
  return json;
}

// Returns true if alert was delivered or permanently rejected (stop retrying),
// false if transient error occurred and retry should be scheduled.
bool attemptSendSos() {
  if (!isConfigComplete()) {
    Serial.println("[SOS] Missing backend_url, elder_id, or device_token. Hold button on boot to configure.");
    blinkLed(5, 80, 80);
    return true;
  }

  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("[SOS] Wi-Fi disconnected; cannot send yet.");
    return false;
  }

  // Refresh timestamp if we did not have NTP time when the button was pressed
  if (!hasPendingTimestamp) {
    hasPendingTimestamp = getUtcIsoTimestamp(pendingTimestampIso);
  }

  String endpoint = String(cfgBackendUrl) + "/api/emergency/sos";
  String payload = buildSosPayloadJson();

  Serial.print("[SOS] POST ");
  Serial.println(endpoint);

  HTTPClient http;
  http.setTimeout(HTTP_TIMEOUT_MS);

  bool begun = false;
  WiFiClient plainClient;
  WiFiClientSecure secureClient;

  if (endpoint.startsWith("https://")) {
    if (strlen(ROOT_CA_PEM) > 0) {
      secureClient.setCACert(ROOT_CA_PEM);
    } else if (ALLOW_INSECURE_TLS_FOR_DEV) {
      Serial.println("[SOS][WARN] Using insecure TLS (dev only). Set ROOT_CA_PEM for production.");
      secureClient.setInsecure();
    } else {
      Serial.println("[SOS][ERROR] HTTPS requires ROOT_CA_PEM (or ALLOW_INSECURE_TLS_FOR_DEV=1).");
      blinkLed(5, 80, 80);
      return true;
    }
    begun = http.begin(secureClient, endpoint);
  } else if (endpoint.startsWith("http://")) {
    begun = http.begin(plainClient, endpoint);
  } else {
    Serial.println("[SOS][ERROR] Invalid backend_url scheme. Must start with http:// or https://");
    blinkLed(5, 80, 80);
    return true;
  }

  if (!begun) {
    Serial.println("[SOS] HTTPClient.begin() failed.");
    return false;
  }

  http.addHeader("Content-Type", "application/json");
  http.addHeader("Authorization", "Bearer " + String(cfgDeviceToken));

  digitalWrite(STATUS_LED_PIN, HIGH);
  int httpCode = http.POST(payload);
  String responseBody = (httpCode > 0) ? http.getString() : "";
  http.end();
  digitalWrite(STATUS_LED_PIN, LOW);

  Serial.printf("[SOS] HTTP Status: %d\n", httpCode);
  if (responseBody.length() > 0) {
    Serial.print("[SOS] Response: ");
    Serial.println(responseBody);
  }

  if (httpCode == 200 || httpCode == 201) {
    Serial.println("[SOS] Alert delivered successfully!");
    blinkLed(3, 180, 120);
    return true;
  }

  if (httpCode >= 400 && httpCode < 500) {
    Serial.println("[SOS][ERROR] Permanent client/auth error (4xx). Check elder_id and device_token.");
    blinkLed(6, 70, 70);
    return true;
  }

  // Network error (httpCode <= 0) or 5xx server error -> transient, retry safely
  Serial.println("[SOS] Transient failure; will retry with backoff.");
  return false;
}

void scheduleNextRetry() {
  if (retryCount >= MAX_RETRY_ATTEMPTS) {
    Serial.println("[SOS][ERROR] Max retry attempts reached. Giving up to avoid stale/duplicate alerts.");
    pendingSos = false;
    retryCount = 0;
    blinkLed(6, 70, 70);
    return;
  }
  // Backoff: 3s, 6s, 12s, 20s (~41s total, inside 60s backend cooldown)
  static const unsigned long BACKOFF_MS[MAX_RETRY_ATTEMPTS] = {3000UL, 6000UL, 12000UL, 20000UL};
  unsigned long waitMs = BACKOFF_MS[retryCount];
  retryCount++;
  nextRetryAtMs = millis() + waitMs;
  Serial.printf("[SOS] Scheduled retry #%u in %lu ms\n", retryCount, waitMs);
}

void triggerSosWorkflow() {
  unsigned long nowMs = millis();
  if (pendingSos) {
    Serial.println("[SOS] Alert dispatch already in progress; ignoring extra press.");
    return;
  }
  if (lastAcceptedPressMs != 0 && (nowMs - lastAcceptedPressMs) < LOCAL_COOLDOWN_MS) {
    Serial.println("[SOS] Local debounce cooldown active; ignoring press.");
    return;
  }

  lastAcceptedPressMs = nowMs;
  pendingSos = true;
  retryCount = 0;
  pendingTimestampIso = "";
  hasPendingTimestamp = getUtcIsoTimestamp(pendingTimestampIso);

  Serial.println("[SOS] Physical SOS button pressed! Dispatching alert...");
  if (attemptSendSos()) {
    pendingSos = false;
    retryCount = 0;
  } else {
    scheduleNextRetry();
  }
}

// -----------------------------------------------------------------------------
// Arduino Lifecycle
// -----------------------------------------------------------------------------
void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.println("\n=== ElderCare Copilot ESP32 SOS Button ===");

  pinMode(SOS_BUTTON_PIN, INPUT_PULLUP);
  pinMode(STATUS_LED_PIN, OUTPUT);
  digitalWrite(STATUS_LED_PIN, LOW);

  setupWifiAndConfig();
}

void loop() {
  unsigned long nowMs = millis();

  // 1. Non-blocking Wi-Fi reconnect if hotspot temporarily drops
  if (WiFi.status() != WL_CONNECTED) {
    if (nowMs - lastWifiReconnectAttemptMs >= WIFI_RECONNECT_MS) {
      lastWifiReconnectAttemptMs = nowMs;
      Serial.println("[WiFi] Disconnected from hotspot. Attempting reconnect...");
      WiFi.reconnect();
    }
  } else {
    // Ensure NTP is configured once connected if setup() started offline
    if (time(nullptr) < 1700000000L) {
      static unsigned long lastNtpInitMs = 0;
      if (lastNtpInitMs == 0 || (nowMs - lastNtpInitMs >= 60000UL)) {
        lastNtpInitMs = nowMs;
        configTime(0, 0, "pool.ntp.org", "time.nist.gov");
      }
    }
  }

  // 2. Reliable debounced button press detection on GPIO 18 (INPUT_PULLUP -> LOW when pressed)
  int reading = digitalRead(SOS_BUTTON_PIN);
  if (reading != lastButtonReading) {
    lastDebounceTime = nowMs;
  }
  if ((nowMs - lastDebounceTime) >= DEBOUNCE_MS) {
    if (reading != stableButtonState) {
      stableButtonState = reading;
      if (stableButtonState == LOW) {
        triggerSosWorkflow();
      }
    }
  }
  lastButtonReading = reading;

  // 3. Process pending SOS retry if scheduled
  if (pendingSos && (long)(nowMs - nextRetryAtMs) >= 0) {
    if (attemptSendSos()) {
      pendingSos = false;
      retryCount = 0;
    } else {
      scheduleNextRetry();
    }
  }
}
