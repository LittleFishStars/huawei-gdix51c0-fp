// SPDX-License-Identifier: LGPL-2.1-or-later
/* Optional experiment, called before the driver's first reset. Use the already
 * open bus. No retries, unsolicited packet drain, polling SPI or image path. */
#pragma once

#include "boot-status.h"
#include <gio/gio.h>
#include <gpiod.h>
#include <linux/spi/spidev.h>
#include <stdint.h>
#include <string.h>
#include <sys/ioctl.h>
#include <time.h>
#include <unistd.h>

typedef struct {
  int fd;
  struct gpiod_line_request *irq;
  unsigned int offset;
  gint64 deadline;
  GCancellable *cancellable;
} MrgfProbe;

static gint64
mrgf_boot_us (void)
{
  struct timespec now;

  if (clock_gettime (CLOCK_BOOTTIME, &now) != 0)
    return G_MAXINT64;
  return now.tv_sec * G_USEC_PER_SEC + now.tv_nsec / 1000;
}

/* A soft budget shared by every command, including the version exchange. */
static const char *
mrgf_stop (const MrgfProbe *probe)
{
  if (probe->cancellable && g_cancellable_is_cancelled (probe->cancellable))
    return "cancelled";
  return mrgf_boot_us () >= probe->deadline ? "timeout" : NULL;
}

static const char *
mrgf_gap (const MrgfProbe *probe, guint usec)
{
  const char *failure = mrgf_stop (probe);
  if (failure)
    return failure;
  if (mrgf_boot_us () >= probe->deadline - usec)
    return "timeout";
  g_usleep (usec);
  return mrgf_stop (probe);
}

/* Sample before the first delay as well as immediately before each write.
 * Leave a pending interrupt alone, including one arriving between CS cycles. */
static const char *
mrgf_check_idle (const MrgfProbe *probe)
{
  enum gpiod_line_value level;
  const char *failure = mrgf_stop (probe);

  if (failure)
    return failure;
  level = gpiod_line_request_get_value (probe->irq, probe->offset);
  if (level != GPIOD_LINE_VALUE_INACTIVE)
    return level == GPIOD_LINE_VALUE_ACTIVE ? "busy" : "io";
  return mrgf_stop (probe);
}

/* Match the pinned driver's default write spacing and separate CS cycles. */
static const char *
mrgf_send (const MrgfProbe *probe, const guint8 *payload, guint16 size)
{
  guint8 header[GOODIX_WIRE_OUTER_HEADER_SIZE];
  const char *failure;

  goodix_wire_encode_outer_header (0xa0, size, header);
  failure = mrgf_gap (probe, 1000);
  if (failure)
    return failure;
  failure = mrgf_check_idle (probe);
  if (failure)
    return failure;
  if (write (probe->fd, header, sizeof header) != (ssize_t) sizeof header)
    return "io";
  failure = mrgf_gap (probe, 10000);
  if (failure)
    return failure;
  failure = mrgf_check_idle (probe);
  if (failure)
    return failure;
  if (write (probe->fd, payload, size) != size)
    return "io";
  return NULL;
}

/* Require an exact full-duplex transfer. All three read sizes are fixed
 * by the caller and never derived from a length supplied by the sensor. */
static gboolean
mrgf_read_exact (int fd, guint8 *rx, guint size)
{
  guint8 padding[26];
  struct spi_ioc_transfer transfer = {
    .tx_buf = (uintptr_t) padding,
    .rx_buf = (uintptr_t) rx,
    .len = size,
  };

  if (size != GOODIX_WIRE_OUTER_HEADER_SIZE && size != 6 && size != sizeof padding)
    return FALSE;
  memset (padding, 0xff, sizeof padding);
  return ioctl (fd, SPI_IOC_MESSAGE (1), &transfer) == (int) size;
}

static const char *
mrgf_wait_level (const MrgfProbe *probe, enum gpiod_line_value expected)
{
  for (;;)
    {
      enum gpiod_line_value level;
      const char *failure = mrgf_stop (probe);
      if (failure)
        return failure;
      level = gpiod_line_request_get_value (probe->irq, probe->offset);
      if (level == expected)
        return mrgf_stop (probe);
      if (level == GPIOD_LINE_VALUE_ERROR)
        return "io";
      failure = mrgf_gap (probe, 1000);
      if (failure)
        return failure;
    }
}

static const char *
mrgf_read_packet (const MrgfProbe *probe, guint8 *packet, guint16 expected)
{
  guint8 header[GOODIX_WIRE_OUTER_HEADER_SIZE];
  guint8 type;
  guint16 size;
  const char *failure = mrgf_stop (probe);

  if (failure)
    return failure;
  if (!mrgf_read_exact (probe->fd, header, sizeof header))
    return "io";
  if (!goodix_wire_decode_outer_header (header, &type, &size) ||
      type != 0xa0 || size != expected)
    return "header";
  failure = mrgf_gap (probe, 1500);
  if (failure)
    return failure;
  if (!mrgf_read_exact (probe->fd, packet, expected))
    return "io";
  return mrgf_stop (probe);
}

static const char *
mrgf_prefix (const MrgfProbe *probe)
{
  static const guint8 prefix[] = { 1, 5, 0, 0, 0, 0, 0, 0x88 };
  const char *failure = mrgf_check_idle (probe);

  if (failure)
    return failure;
  failure = mrgf_send (probe, prefix, sizeof prefix);
  if (failure)
    return failure;
  return mrgf_gap (probe, 10000);
}

static const char *
mrgf_query (const MrgfProbe *probe, guint8 packet[26])
{
  guint8 request[9] = { 0xaf, 6, 0, 0x55 };
  guint16 ms;
  const char *failure = mrgf_prefix (probe);

  if (failure)
    return failure;
  /* get-mcu-state uses milliseconds within the minute and the driver's
   * timestamp checksum over the first seven bytes. No ACK is requested. */
  ms = (g_get_real_time () / 1000) % 60000;
  request[4] = ms & 0xff;
  request[5] = ms >> 8;
  request[8] = (guint8) (goodix_wire_checksum (request, 7) + 1);
  failure = mrgf_send (probe, request, sizeof request);
  if (failure)
    return failure;
  failure = mrgf_wait_level (probe, GPIOD_LINE_VALUE_ACTIVE);
  return failure ? failure : mrgf_read_packet (probe, packet, 26);
}

#ifdef MRGF_VERSION_PHASES
/* Both callers have already rejected a fixed-size, fully read packet. The
 * decoder accepts a shorter checksummed prefix, but this probe needs the
 * exact payload size. Once that matches, only the strict checksum can make
 * the pinned wire validator fail. */
static const char *
mrgf_version_packet_failure (const guint8 *packet, gsize size, guint8 request, gboolean ack)
{
  guint16 declared = (guint16) packet[1] | ((guint16) packet[2] << 8);
  const char *check;

  if (declared != size - GOODIX_WIRE_COMMAND_HEADER_SIZE)
    check = ack ? "ack-length" : "reply-length";
  else if (!goodix_wire_validate_command (packet, size, FALSE, NULL))
    check = ack ? "ack-checksum" : "reply-checksum";
  else if (!ack || packet[0] != 0xb0)
    check = ack ? "ack-command" : "reply-command";
  else if (packet[GOODIX_WIRE_COMMAND_HEADER_SIZE] != request)
    check = "ack-echo";
  else
#ifdef MRGF_ACK_FLAGS
    {
      g_message ("mrgf-boot-v3 check=ack-flags observed=0x%02x",
                 (guint) packet[GOODIX_WIRE_COMMAND_HEADER_SIZE + 1]);
      return "ack-invalid";
    }
#else
    check = "ack-flags";
#endif

  g_message ("mrgf-boot-v3 check=%s", check);
  return ack ? "ack-invalid" : "reply-invalid";
}

#define MRGF_VERSION_INVALID(phase) phase
#else
#define MRGF_VERSION_INVALID(phase) "invalid"
#endif

/* The documented A8 exchange has a six-byte ACK and a 26-byte response.
 * This probe requires IRQ to stay asserted between the two packets. */
static const char *
mrgf_query_version (const MrgfProbe *probe)
{
  static const guint8 request[] = { 0xa8, 3, 0, 0, 0, 0xff };
  static const char family[] = "GF_HC460SEC_APP_";
  guint8 ack[6], version[26], cmd;
  const guint8 *data;
  gsize len;
  enum gpiod_line_value level;
  const char *failure = mrgf_wait_level (probe, GPIOD_LINE_VALUE_INACTIVE);

  if (failure)
    return failure;
  failure = mrgf_prefix (probe);
  if (failure)
    return failure;
  failure = mrgf_send (probe, request, sizeof request);
  if (failure)
    return failure;
  failure = mrgf_wait_level (probe, GPIOD_LINE_VALUE_ACTIVE);
  if (failure)
    return failure;
  failure = mrgf_read_packet (probe, ack, sizeof ack);
  if (failure)
    return failure;
  if (!goodix_wire_decode_command (ack, sizeof ack, FALSE, &cmd, &data, &len) ||
      cmd != 0xb0 || len != 2 || data[0] != request[0] || data[1] != 7)
    return MRGF_VERSION_INVALID (mrgf_version_packet_failure (ack, sizeof ack, request[0], TRUE));

  level = gpiod_line_request_get_value (probe->irq, probe->offset);
  if (level != GPIOD_LINE_VALUE_ACTIVE)
    return level == GPIOD_LINE_VALUE_INACTIVE ? MRGF_VERSION_INVALID ("irq-low") : "io";
  failure = mrgf_read_packet (probe, version, sizeof version);
  if (failure)
    return failure;
  if (!goodix_wire_decode_command (version, sizeof version, FALSE, &cmd, &data, &len) ||
      cmd != request[0] || len != sizeof version - GOODIX_WIRE_COMMAND_OVERHEAD)
    return MRGF_VERSION_INVALID (mrgf_version_packet_failure (version, sizeof version, request[0], FALSE));
  if (len != sizeof family + 5 || memcmp (data, family, sizeof family - 1) ||
      data[len - 1] != '\0')
    return "unsupported";
  for (gsize i = sizeof family - 1; i < len - 1; i++)
    if (!g_ascii_isdigit (data[i]))
      return "unsupported";
  return mrgf_wait_level (probe, GPIOD_LINE_VALUE_INACTIVE);
}

#undef MRGF_VERSION_INVALID

static gboolean
mrgf_observe_state (const MrgfProbe *probe, const char *label)
{
  guint8 packet[26];
  const char *failure = mrgf_query (probe, packet);

  if (failure)
    {
      g_message ("%s=%s", label, failure);
      return FALSE;
    }
  return mrgf_log_state (label, packet, sizeof packet);
}

static gint mrgf_probe_attempted;

static inline gboolean
mrgf_version_probe_enabled (void)
{
  return g_strcmp0 (g_getenv ("MRGF_BOOT_BEFORE_RESET"), "version") == 0 &&
         g_strcmp0 (g_getenv ("MRGF_BOOT_STATUS"), "1") == 0;
}

/* Activation can be cancelled before boot_probe. Its cleanup still resets
 * the sensor, so a later verify in the same process has lost the cold state. */
static inline void
mrgf_note_cleanup_reset (void)
{
  if (mrgf_version_probe_enabled () &&
      g_atomic_int_compare_and_exchange (&mrgf_probe_attempted, 0, 1))
    g_message ("mrgf-boot-v3 pre=operation");
}

/* Consume the opportunity even if an OPEN, ENROLL or a cancelled verification
 * owns the first reset. Retrying later would observe a different initial state. */
static void
mrgf_before_reset (int fd, struct gpiod_line_request *irq, unsigned int offset,
                   gboolean match_action, GCancellable *cancellable)
{
  g_autofree char *model = NULL;
  const char *mode, *label, *failure;
  gboolean check_version;
  gint64 start;

  if (!g_atomic_int_compare_and_exchange (&mrgf_probe_attempted, 0, 1) ||
      g_strcmp0 (g_getenv ("MRGF_BOOT_STATUS"), "1") != 0)
    return;
  mode = g_getenv ("MRGF_BOOT_BEFORE_RESET");
  check_version = g_strcmp0 (mode, "version") == 0;
  if (!check_version && g_strcmp0 (mode, "1") != 0)
    return;

  label = check_version ? "mrgf-boot-v3 pre" : "mrgf-boot-v2 pre";
  if (check_version && !match_action)
    {
      g_message ("%s=operation", label);
      return;
    }
  start = mrgf_boot_us ();
  if (fd < 0 || !irq || start >= 90 * G_USEC_PER_SEC ||
      !g_file_get_contents ("/sys/class/dmi/id/product_name", &model, NULL, NULL) ||
      !g_str_equal (g_strchomp (model), "MRGF-XX"))
    {
      g_message ("%s=skipped", label);
      return;
    }

  MrgfProbe probe = { fd, irq, offset, start + 200000, check_version ? cancellable : NULL };
  if (!mrgf_observe_state (&probe, label) || !check_version)
    return;

  failure = mrgf_query_version (&probe);
  g_message ("mrgf-boot-v3 version=%s", failure ? failure : "ok");
  if (!failure)
    mrgf_observe_state (&probe, "mrgf-boot-v3 after-version");
}
