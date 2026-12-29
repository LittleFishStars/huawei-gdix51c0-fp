// SPDX-License-Identifier: LGPL-2.1-or-later
/* Optional experiment, called before the driver's first reset. Use the already
 * open bus. No retries, unsolicited packet drain, polling SPI or image path. */
#pragma once

#include "boot-status.h"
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
} MrgfProbe;

static gint64
mrgf_boot_us (void)
{
  struct timespec now;

  if (clock_gettime (CLOCK_BOOTTIME, &now) != 0)
    return G_MAXINT64;
  return now.tv_sec * G_USEC_PER_SEC + now.tv_nsec / 1000;
}

/* A soft budget. It cannot preempt a blocking kernel transfer. */
static gboolean
mrgf_gap (const MrgfProbe *probe, guint usec)
{
  if (mrgf_boot_us () >= probe->deadline - usec)
    return FALSE;
  g_usleep (usec);
  return mrgf_boot_us () < probe->deadline;
}

/* Sample before the first delay as well as immediately before each write.
 * Leave a pending interrupt alone, including one arriving between CS cycles. */
static const char *
mrgf_check_idle (const MrgfProbe *probe)
{
  enum gpiod_line_value level;

  if (mrgf_boot_us () >= probe->deadline)
    return "timeout";
  level = gpiod_line_request_get_value (probe->irq, probe->offset);
  if (level != GPIOD_LINE_VALUE_INACTIVE)
    return level == GPIOD_LINE_VALUE_ACTIVE ? "busy" : "io";
  return mrgf_boot_us () >= probe->deadline ? "timeout" : NULL;
}

/* Match the pinned driver's default write spacing and separate CS cycles. */
static const char *
mrgf_send (const MrgfProbe *probe, const guint8 *payload, guint16 size)
{
  guint8 header[GOODIX_WIRE_OUTER_HEADER_SIZE];
  const char *failure;

  goodix_wire_encode_outer_header (0xa0, size, header);
  if (!mrgf_gap (probe, 1000))
    return "timeout";
  failure = mrgf_check_idle (probe);
  if (failure)
    return failure;
  if (write (probe->fd, header, sizeof header) != (ssize_t) sizeof header)
    return "io";
  if (!mrgf_gap (probe, 10000))
    return "timeout";
  failure = mrgf_check_idle (probe);
  if (failure)
    return failure;
  if (write (probe->fd, payload, size) != size)
    return "io";
  return NULL;
}

/* Require an exact full-duplex transfer. The only two read sizes are fixed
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

  if (size != GOODIX_WIRE_OUTER_HEADER_SIZE && size != sizeof padding)
    return FALSE;
  memset (padding, 0xff, sizeof padding);
  return ioctl (fd, SPI_IOC_MESSAGE (1), &transfer) == (int) size;
}

static const char *
mrgf_query (const MrgfProbe *probe, guint8 packet[26])
{
  static const guint8 prefix[] = { 1, 5, 0, 0, 0, 0, 0, 0x88 };
  guint8 request[9] = { 0xaf, 6, 0, 0x55 };
  guint8 header[GOODIX_WIRE_OUTER_HEADER_SIZE];
  guint8 type;
  guint16 size, ms;
  const char *failure;

  failure = mrgf_check_idle (probe);
  if (failure)
    return failure;
  failure = mrgf_send (probe, prefix, sizeof prefix);
  if (failure)
    return failure;
  if (!mrgf_gap (probe, 10000))
    return "timeout";

  /* get-mcu-state uses milliseconds within the minute and the driver's
   * timestamp checksum over the first seven bytes. No ACK is requested. */
  ms = (g_get_real_time () / 1000) % 60000;
  request[4] = ms & 0xff;
  request[5] = ms >> 8;
  request[8] = (guint8) (goodix_wire_checksum (request, 7) + 1);
  failure = mrgf_send (probe, request, sizeof request);
  if (failure)
    return failure;

  for (;;)
    {
      enum gpiod_line_value level;

      if (mrgf_boot_us () >= probe->deadline)
        return "timeout";
      level = gpiod_line_request_get_value (probe->irq, probe->offset);
      if (level == GPIOD_LINE_VALUE_ACTIVE)
        break;
      if (level != GPIOD_LINE_VALUE_INACTIVE)
        return "io";
      if (!mrgf_gap (probe, 1000))
        return "timeout";
    }

  if (mrgf_boot_us () >= probe->deadline)
    return "timeout";
  if (!mrgf_read_exact (probe->fd, header, sizeof header))
    return "io";
  if (!goodix_wire_decode_outer_header (header, &type, &size) ||
      type != 0xa0 || size != 26)
    return "header";
  if (!mrgf_gap (probe, 1500))
    return "timeout";
  if (!mrgf_read_exact (probe->fd, packet, 26))
    return "io";
  return mrgf_boot_us () >= probe->deadline ? "timeout" : NULL;
}

/* Only the first probe in this process can run the experiment. The caller
 * always continues through its normal reset and authentication sequence. */
static void
mrgf_before_reset (int fd, struct gpiod_line_request *irq, unsigned int offset)
{
  static gint attempted;
  g_autofree char *model = NULL;
  guint8 packet[26] = { 0 };
  const char *failure = "skipped";
  gint64 start;

  if (!g_atomic_int_compare_and_exchange (&attempted, 0, 1) ||
      g_strcmp0 (g_getenv ("MRGF_BOOT_STATUS"), "1") != 0 ||
      g_strcmp0 (g_getenv ("MRGF_BOOT_BEFORE_RESET"), "1") != 0)
    return;

  start = mrgf_boot_us ();
  if (fd >= 0 && irq && start < 90 * G_USEC_PER_SEC &&
      g_file_get_contents ("/sys/class/dmi/id/product_name", &model, NULL, NULL) &&
      g_str_equal (g_strchomp (model), "MRGF-XX"))
    {
      MrgfProbe probe = { fd, irq, offset, start + 200000 };
      failure = mrgf_query (&probe, packet);
    }

  if (failure)
    g_message ("mrgf-boot-v2 pre=%s", failure);
  else
    mrgf_log_state ("mrgf-boot-v2 pre", packet, sizeof packet);
}
