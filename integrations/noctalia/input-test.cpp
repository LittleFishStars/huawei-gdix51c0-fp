#include "greeter/greeter.h"
#include "wayland/wayland_client.h"

#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <fcntl.h>
#include <unistd.h>
#include <wayland-client.h>
#include <xkbcommon/xkbcommon-keysyms.h>

static Greeter* target;
static int input = -1;
static void tap(std::uint32_t sym, std::uint32_t c) {
  target->onKeyboardEvent(sym, c, 0, true, false);
  target->onKeyboardEvent(sym, c, 0, false, false);
}
extern "C" int __real_wl_display_dispatch_pending(wl_display*);
extern "C" int __wrap_wl_display_dispatch_pending(wl_display* display) {
  const int n = __real_wl_display_dispatch_pending(display);
  char c;
  while (target && read(input, &c, 1) == 1) {
    if (c == 'p') {
      for (const char ch : "synthetic-test-token") {
        if (ch)
          tap(ch, ch);
      }
    } else if (c == 'r')
      tap(XKB_KEY_Return, 0);
    else if (c == 'x')
      tap(XKB_KEY_Escape, 0);
    else
      std::abort();
    auto* out = std::fopen(std::getenv("ACK_TEST"), "a");
    if (!out)
      std::abort();
    std::fputc(c, out);
    std::fclose(out);
  }
  return n;
}
int main() {
  std::atomic<bool> stop{false};
  WaylandClient client;
  Greeter greeter;
  if (!client.connect() || !greeter.initialize(client))
    return 1;
  for (int i = 0; i < 3; ++i)
    if (wl_display_roundtrip(client.display()) < 0)
      return 1;
  input = open(std::getenv("INPUT_TEST"), O_RDONLY | O_NONBLOCK | O_CLOEXEC);
  if (input < 0)
    return 1;
  target = &greeter;
  const int result = greeter.run(client, stop);
  target = nullptr;
  close(input);
  return result;
}
