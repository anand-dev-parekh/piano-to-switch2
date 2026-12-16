// main.cpp - runs on the ESP32-S3.
//
// Receives 11-byte packets from the Mac (packet.py, used by piano_bridge.py and
// ps5_bridge.py) and forwards them to the Switch 2 via espp::Switch2Pro.
//
// Plug the Mac into the board's "UART"/"COM" port for this data (UART0, through
// the USB-serial chip). Logs and rumble go out of the same port in the other
// direction (logs are also copied to the native "USB" port). Build and flash steps:
// docs/flashing.md.

#include <algorithm>
#include <cstdint>
#include <system_error>

#include "driver/uart.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "sdkconfig.h"

#include "logger.hpp"
#include "nvs.hpp"
#include "switch2_pro.hpp"

// Bit positions - must match BUTTONS in packet.py
enum Btn : int {
  A = 0, B, X, Y, L, R, ZL, ZR,
  PLUS, MINUS, HOME, CAPTURE,
  UP, DOWN, LEFT, RIGHT, LSTICK, RSTICK
};

static constexpr int kPacketSize = 11;
static constexpr int kBaud = 921600;  // must match BAUD in packet.py
static constexpr int kUartTxPin = 43; // UART0's default pins, wired to the USB-serial chip
static constexpr int kUartRxPin = 44;

// The Mac sends at least every 100 ms. If it goes quiet this long (script quit,
// cable pulled), release everything so no button stays stuck down.
static constexpr int64_t kMacTimeoutUs = 500'000;
// The Switch 2 asks "press L + R on the controller you want to use" when
// streaming starts. Auto-hold them this long, like espp's example.
static constexpr int64_t kLrHoldUs = 1'000'000;
static constexpr int64_t kStatusUs = 1'000'000;

struct State {
  uint32_t buttons = 0;
  float lx = 0, ly = 0, rx = 0, ry = 0;  // each [-1, 1], up/right positive
};

static inline float axis(uint8_t raw) { return static_cast<int8_t>(raw) / 127.0f; }

// The Switch interprets raw stick values using calibration it reads from the
// controller. espp answers with data captured from a real Pro Controller 2
// (src/switch2_pro_flash.hpp, 0x130A8 and 0x130E8), where center isn't exactly
// 2048 and full tilt is only ~1500-1600 units away. Sending the plain 0..4095
// range made the Switch see full tilt at ~75%, so convert to that stick's range.
struct AxisCal {
  int center, up, down;  // 12-bit units: rest position, travel toward +1, toward -1
};
static constexpr AxisCal kLeftX{1971, 1582, 1594}, kLeftY{2102, 1510, 1520};
static constexpr AxisCal kRightX{2092, 1489, 1578}, kRightY{2112, 1590, 1570};

// [-1, 1] tilt -> the [-1, 1] value that espp turns into the right raw number.
static inline float calibrate(float v, const AxisCal &c) {
  const float raw = c.center + v * (v >= 0 ? c.up : c.down);
  return raw / 4095.0f * 2.0f - 1.0f;
}

// Feed one byte; returns true when it completes a valid packet (then in `out`).
static bool parse_byte(uint8_t b, State &out) {
  static uint8_t pkt[kPacketSize];
  static int have = 0;

  // Re-sync on the 0xAA 0x55 header so a dropped byte can't misalign us.
  if (have == 0 && b != 0xAA) return false;
  if (have == 1 && b != 0x55) {
    have = (b == 0xAA) ? 1 : 0;
    return false;
  }
  pkt[have++] = b;
  if (have < kPacketSize) return false;
  have = 0;

  uint8_t checksum = 0;
  for (int i = 2; i < 10; i++) checksum ^= pkt[i];
  if (checksum != pkt[10]) return false;  // corrupted packet, drop it

  out.buttons = uint32_t(pkt[2]) | uint32_t(pkt[3]) << 8 | uint32_t(pkt[4]) << 16 |
                uint32_t(pkt[5]) << 24;
  out.lx = axis(pkt[6]);
  out.ly = axis(pkt[7]);
  out.rx = axis(pkt[8]);
  out.ry = axis(pkt[9]);
  return true;
}

static void fill_report(espp::switch2::Pro2InputReport &report, const State &s, bool lr_auto) {
  auto on = [&](Btn bit) { return ((s.buttons >> bit) & 1u) != 0; };
  report.set_a(on(A));
  report.set_b(on(B));
  report.set_x(on(X));
  report.set_y(on(Y));
  report.set_l(on(L) || lr_auto);
  report.set_r(on(R) || lr_auto);
  report.set_zl(on(ZL));
  report.set_zr(on(ZR));
  report.set_plus(on(PLUS));
  report.set_minus(on(MINUS));
  report.set_home(on(HOME));
  report.set_capture(on(CAPTURE));
  report.set_up(on(UP));
  report.set_down(on(DOWN));
  report.set_left(on(LEFT));
  report.set_right(on(RIGHT));
  report.set_lstick(on(LSTICK));
  report.set_rstick(on(RSTICK));
  // If up/down feels inverted in-game, negate the Y values.
  report.set_left_stick(calibrate(s.lx, kLeftX), calibrate(s.ly, kLeftY));
  report.set_right_stick(calibrate(s.rx, kRightX), calibrate(s.ry, kRightY));
}

static esp_err_t init_uart() {
  uart_config_t cfg = {};
  cfg.baud_rate = kBaud;
  cfg.data_bits = UART_DATA_8_BITS;
  cfg.parity = UART_PARITY_DISABLE;
  cfg.stop_bits = UART_STOP_BITS_1;
  cfg.flow_ctrl = UART_HW_FLOWCTRL_DISABLE;
  cfg.source_clk = UART_SCLK_DEFAULT;
  esp_err_t err = uart_driver_install(UART_NUM_0, 1024, 0, 0, nullptr, 0);
  if (err == ESP_OK) err = uart_param_config(UART_NUM_0, &cfg);
  if (err == ESP_OK)
    err = uart_set_pin(UART_NUM_0, kUartTxPin, kUartRxPin, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE);
  return err;
}

#if CONFIG_KEYCON_RUMBLE
// Rumble goes the other way: Switch -> board -> Mac -> PS5 controller.

struct Rumble {
  uint16_t low = 0, high = 0;  // strength of the deep and the sharp vibration, 0..1023
  bool operator==(const Rumble &) const = default;
};
static Rumble stronger(Rumble a, Rumble b) {
  return {std::max(a.low, b.low), std::max(a.high, b.high)};
}

// `data` is what the Switch writes: byte 0 is always 0, then 16 bytes for the left
// side and 16 for the right. A side is one header byte (0x5n, 0x6n or 0x7n for 1, 2
// or 3 groups; n counts up) and then 5 bytes per group: two 10-bit frequencies and
// two 10-bit strengths, packed as in SDL's EncodeHDRumble. The PS5 controller only
// takes one low and one high strength, so keep the strongest group of either side.
// Returns false if there is no rumble data (zeros in front of a plain command).
static bool decode_rumble(const uint8_t *data, size_t size, Rumble &out) {
  if (size < 33) return false;
  bool found = false;
  out = {};
  for (const uint8_t *side : {data + 1, data + 17}) {
    if ((side[0] & 0xC0) != 0x40) continue;
    const int groups = (side[0] >> 4) & 3;
    found = true;
    for (int i = 0; i < groups; i++) {
      const uint8_t *d = side + 1 + 5 * i;
      const Rumble group{.low = static_cast<uint16_t>(d[3] >> 6 | d[4] << 2),
                         .high = static_cast<uint16_t>(d[1] >> 2 | (d[2] & 0x0F) << 6)};
      out = stronger(out, group);
    }
  }
  return found;
}

// The Bluetooth task writes these and the main loop reads them.
static portMUX_TYPE rumble_lock = portMUX_INITIALIZER_UNLOCKED;
static Rumble rumble_latest, rumble_peak;  // peak: strongest since the main loop last looked
static bool rumble_fresh = false;          // anything received since then?
static int64_t rumble_time_us = 0;

// espp receives the Switch's rumble data but has no callback for it. So we put our
// own handler in front of espp's on those Bluetooth channels, like middleware:
// every event still goes to espp first, unchanged (pairing uses 0x0016 too).
class RumbleCallbacks : public NimBLECharacteristicCallbacks {
public:
  void install(NimBLECharacteristic *c) {
    espp_ = c->getCallbacks();
    c->setCallbacks(this);
  }
  // Runs on the Bluetooth task, so only store the result; the main loop sends it.
  void onWrite(NimBLECharacteristic *c, NimBLEConnInfo &conn) override {
    espp_->onWrite(c, conn);
    const auto value = c->getValue();
    Rumble rumble;
    if (!decode_rumble(value.data(), value.size(), rumble)) return;
    const int64_t now = esp_timer_get_time();
    portENTER_CRITICAL(&rumble_lock);
    rumble_latest = rumble;
    rumble_peak = stronger(rumble_peak, rumble);
    rumble_fresh = true;
    rumble_time_us = now;
    portEXIT_CRITICAL(&rumble_lock);
  }
  void onRead(NimBLECharacteristic *c, NimBLEConnInfo &conn) override { espp_->onRead(c, conn); }
  void onSubscribe(NimBLECharacteristic *c, NimBLEConnInfo &conn, uint16_t value) override {
    espp_->onSubscribe(c, conn, value);
  }
  void onStatus(NimBLECharacteristic *c, NimBLEConnInfo &conn, int code) override {
    espp_->onStatus(c, conn, code);
  }

private:
  NimBLECharacteristicCallbacks *espp_ = nullptr;
};

static bool install_rumble() {
  using namespace espp::switch2;
  static RumbleCallbacks vibration, vibration_command;
  auto *server = NimBLEDevice::getServer();
  auto *service = server ? server->getServiceByUUID(SERVICE2_UUID) : nullptr;
  if (!service) return false;
  auto *c12 = service->getCharacteristic(VIBRATION_UUID);          // rumble only
  auto *c16 = service->getCharacteristic(VIBRATION_COMMAND_UUID);  // rumble + command
  if (!c12 || !c16) return false;
  vibration.install(c12);
  vibration_command.install(c16);
  return true;
}

static constexpr int64_t kRumbleMinUs = 10'000;       // send changes at most this often
static constexpr int64_t kRumbleHeartbeatUs = 100'000;  // resend, in case a message got damaged
// The Switch repeats a held rumble every ~5 ms and ends it with zeros. If it goes
// quiet without the zeros (disconnected), stop the rumble ourselves.
static constexpr int64_t kRumbleTimeoutUs = 200'000;

// Send the current rumble to the Mac: [0xAA, 0x56, low, high, low XOR high].
// Must match RumbleParser in packet.py. It shares the port with the text logs.
static void send_rumble(int64_t now) {
  static Rumble last;
  static int64_t last_us = 0;
  if (now - last_us < kRumbleMinUs) return;

  portENTER_CRITICAL(&rumble_lock);
  Rumble rumble = rumble_fresh ? rumble_peak : rumble_latest;
  // (signed: a write can land just after `now` was read)
  if (now - rumble_time_us > kRumbleTimeoutUs) rumble = {};
  rumble_peak = {};
  rumble_fresh = false;
  portEXIT_CRITICAL(&rumble_lock);

  if (rumble == last && now - last_us < kRumbleHeartbeatUs) return;
  last = rumble;
  last_us = now;
  // Halved to fit a byte. SDL never goes above ~453 of 1023, so capping at 510 is fine.
  const auto byte = [](uint16_t v) { return static_cast<uint8_t>(std::min<int>(v, 510) / 2); };
  const uint8_t low = byte(rumble.low), high = byte(rumble.high);
  const uint8_t msg[] = {0xAA, 0x56, low, high, static_cast<uint8_t>(low ^ high)};
  uart_write_bytes(UART_NUM_0, msg, sizeof(msg));
}
#endif  // CONFIG_KEYCON_RUMBLE

extern "C" void app_main(void) {
  espp::Logger logger({.tag = "keycon", .level = espp::Logger::Verbosity::INFO});

  // The pairing (console address + key) is stored in NVS, so init it first.
  espp::Nvs nvs;
  std::error_code ec;
  nvs.init(ec);
  if (ec) {
    logger.error("NVS init failed: {}", ec.message());
    return;
  }

  if (esp_err_t err = init_uart(); err != ESP_OK) {
    logger.error("UART init failed: {}", esp_err_to_name(err));
    return;
  }

  espp::Switch2Pro controller({
      .device_name = "Pro Controller",
      .wake_console_on_boot_enabled = false,  // only wake the console on a key press
      // Send when something changes (plus a ~50 ms keepalive) instead of on every
      // 5 ms interval. Continuous mode makes 200 reports/s but the link carries
      // ~197, so a queue builds up and every press waits behind stale reports.
      .continuous_streaming_enabled = false,
      .log_level = espp::Logger::Verbosity::INFO,
  });
  if (!controller.init()) {
    logger.error("failed to initialize Switch2Pro");
    return;
  }
#if CONFIG_KEYCON_RUMBLE
  const bool rumble_ok = install_rumble();
  if (rumble_ok) logger.info("rumble: on");
  else logger.warn("rumble: channels not found, continuing without rumble");
#endif
  logger.info("ready, waiting for packets on the UART/COM port");

  // Keep ONE report and mutate it. Don't reset() it per packet: that would also
  // wipe the battery level set here.
  espp::switch2::Pro2InputReport report;
  report.set_power(/*battery_level=*/9, /*charging=*/false, /*external_power=*/false);  // full

  State state;
  bool mac_alive = false;
  bool prev_streaming = false;
  int64_t last_packet_us = 0;
  int64_t lr_until_us = 0;
  int64_t next_status_us = 0;
  uint32_t packets = 0;  // since the last status line

  while (true) {
    // Wait up to 10 ms for a byte, so the timeouts below still run when idle.
    uint8_t b;
    const bool got_byte = uart_read_bytes(UART_NUM_0, &b, 1, pdMS_TO_TICKS(10)) == 1;
    const uint32_t prev_buttons = state.buttons;
    const bool got_packet = got_byte && parse_byte(b, state);
    if (got_byte && !got_packet) continue;  // mid-packet: keep reading

    const int64_t now = esp_timer_get_time();
    if (got_packet) {
      last_packet_us = now;
      packets++;
      if (!mac_alive) logger.info("receiving packets from the Mac");
      mac_alive = true;
      // New press while the console is asleep -> wake it, like a real
      // controller. No-op if not paired.
      if ((state.buttons & ~prev_buttons) && !controller.is_connected()) controller.wake_console();
    } else if (mac_alive && now - last_packet_us > kMacTimeoutUs) {
      logger.warn("no packets from the Mac, releasing everything");
      mac_alive = false;
      state = {};
    }

    const bool streaming = controller.is_input_streaming();
    if (streaming && !prev_streaming) lr_until_us = now + kLrHoldUs;
    prev_streaming = streaming;

    // espp stores this and streams it to the console every connection interval.
    fill_report(report, state, now < lr_until_us);
    controller.set_input_report(report);

#if CONFIG_KEYCON_RUMBLE
    if (rumble_ok) send_rumble(now);
#endif

    if (now >= next_status_us) {
      logger.info("connected={} streaming={} packets={} buttons={:#07x} L=({:.2f},{:.2f}) R=({:.2f},{:.2f})",
                  controller.is_connected(), streaming, packets, state.buttons, state.lx, state.ly,
                  state.rx, state.ry);
      packets = 0;
      next_status_us = now + kStatusUs;
    }
  }
}
