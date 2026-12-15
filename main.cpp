// main.cpp - runs on the ESP32-S3.
//
// Start from espp's switch2_pro example project (keep its sdkconfig.defaults:
// it pins BLE to core 1 and enlarges the NimBLE buffers), and replace the
// example's main.cpp with this file.
//
// Plug the Mac into the board's USB port labeled "UART"/"COM" (the one wired
// to UART0 through the USB-serial chip). espp's sdkconfig routes logs to the
// OTHER port (native "USB", USB-Serial-JTAG), so piano data and logs don't mix.
//
// Receives 11-byte packets from piano_bridge.py and forwards them to the
// Switch 2 via espp::Switch2Pro::set_input_report().

#include <cstdint>
#include <system_error>

#include "driver/uart.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"

#include "nvs.hpp"
#include "switch2_pro.hpp"

// Bit positions - must match BUTTONS in piano_bridge.py
enum Btn : int {
  A = 0, B, X, Y, L, R, ZL, ZR,
  PLUS, MINUS, HOME, CAPTURE,
  UP, DOWN, LEFT, RIGHT, LSTICK, RSTICK
};

static constexpr int kPacketSize = 11;
static constexpr int kBaud = 921600;  // must match BAUD in piano_bridge.py

static inline bool pressed(uint32_t mask, int bit) { return (mask >> bit) & 1u; }
static inline float axis(uint8_t raw) { return static_cast<int8_t>(raw) / 127.0f; }

extern "C" void app_main(void) {
  // Bond (console address + key) is stored in NVS, so init it first.
  espp::Nvs nvs;
  std::error_code ec;
  nvs.init(ec);

  espp::Switch2Pro controller({.device_name = "Pro Controller"});
  controller.init();  // self-test, build GATT table, start advertising

  uart_driver_install(UART_NUM_0, 1024, 0, 0, nullptr, 0);
  uart_set_baudrate(UART_NUM_0, kBaud);

  // Keep ONE report and mutate it (like espp's example). Don't reset() it per
  // packet: that would also wipe the battery level set here.
  espp::switch2::Pro2InputReport report;
  report.set_power(/*battery_level=*/9, /*charging=*/false, /*external_power=*/false);  // full

  // When streaming starts, the Switch 2 asks "press L + R on the controller you
  // want to use". Auto-hold L+R for ~1 s then, exactly like espp's example.
  constexpr int64_t kLrHoldUs = 1'000'000;
  int64_t lr_until_us = 0;
  bool prev_streaming = false;
  uint32_t m = 0;          // last button mask from the Mac
  float sticks[4] = {0, 0, 0, 0};

  uint8_t pkt[kPacketSize];
  int have = 0;

  while (true) {
    const bool streaming = controller.is_input_streaming();
    if (streaming && !prev_streaming) lr_until_us = esp_timer_get_time() + kLrHoldUs;
    prev_streaming = streaming;
    const bool lr_auto = esp_timer_get_time() < lr_until_us;

    uint8_t b;
    if (uart_read_bytes(UART_NUM_0, &b, 1, pdMS_TO_TICKS(15)) != 1) {
      // No new byte: still refresh the report so the L+R auto-hold starts/ends on time.
      report.set_l(pressed(m, L) || lr_auto);
      report.set_r(pressed(m, R) || lr_auto);
      controller.set_input_report(report);
      continue;
    }

    // Re-sync on the 0xAA 0x55 header so a dropped byte can't misalign us.
    if (have == 0 && b != 0xAA) continue;
    if (have == 1 && b != 0x55) { have = 0; continue; }
    pkt[have++] = b;
    if (have < kPacketSize) continue;
    have = 0;

    uint8_t checksum = 0;
    for (int i = 2; i < 10; i++) checksum ^= pkt[i];
    if (checksum != pkt[10]) continue;  // corrupted packet, drop it

    const uint32_t prev_m = m;
    m = pkt[2] | (pkt[3] << 8) | (pkt[4] << 16) | (uint32_t(pkt[5]) << 24);
    for (int i = 0; i < 4; i++) sticks[i] = axis(pkt[6 + i]);

    // Any new key press while the console is asleep / disconnected -> wake it,
    // like pressing a button on a real controller. No-op if not bonded.
    if (m & ~prev_m && !controller.is_connected()) controller.wake_console();

    report.set_a(pressed(m, A));
    report.set_b(pressed(m, B));
    report.set_x(pressed(m, X));
    report.set_y(pressed(m, Y));
    report.set_l(pressed(m, L) || lr_auto);
    report.set_r(pressed(m, R) || lr_auto);
    report.set_zl(pressed(m, ZL));
    report.set_zr(pressed(m, ZR));
    report.set_plus(pressed(m, PLUS));
    report.set_minus(pressed(m, MINUS));
    report.set_home(pressed(m, HOME));
    report.set_capture(pressed(m, CAPTURE));
    report.set_up(pressed(m, UP));
    report.set_down(pressed(m, DOWN));
    report.set_left(pressed(m, LEFT));
    report.set_right(pressed(m, RIGHT));
    report.set_lstick(pressed(m, LSTICK));
    report.set_rstick(pressed(m, RSTICK));

    // Each axis in [-1, 1]. If up/down feels inverted in-game, negate the Y values.
    report.set_left_stick(sticks[0], sticks[1]);
    report.set_right_stick(sticks[2], sticks[3]);

    // espp stores this and streams it to the console every connection interval.
    controller.set_input_report(report);
  }
}
