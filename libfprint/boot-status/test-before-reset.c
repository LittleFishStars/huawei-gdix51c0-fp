// SPDX-License-Identifier: LGPL-2.1-or-later
/* Link-time substitutes exercise the production probe without a device. */
#include "before-reset.h"
#include <stdarg.h>

static struct {
  gint64 now;
  guint writes, reads, polls, dmi, messages;
  guint short_write, short_read, delayed_read, busy_poll;
  gboolean irq_error, silent, wrong_model;
  guint8 header[4], packet[26];
  char line[256];
} sim;

static const MrgfProbe bus = {
  .fd = 123456, .irq = (struct gpiod_line_request *) &sim,
  .offset = 42, .deadline = 200000,
};

int
__wrap_clock_gettime (clockid_t id, struct timespec *now)
{
  g_assert_cmpint (id, ==, CLOCK_BOOTTIME);
  now->tv_sec = sim.now / G_USEC_PER_SEC;
  now->tv_nsec = (sim.now % G_USEC_PER_SEC) * 1000;
  return 0;
}

gint64
__wrap_g_get_real_time (void)
{
  return 101835999; /* 41835 ms in the minute, protocol example 0xa36b */
}

void
__wrap_g_usleep (gulong usec)
{
  sim.now += usec;
  g_assert_cmpint (sim.now, <=, bus.deadline);
}

gboolean
__wrap_g_file_get_contents (const char *name, char **data, gsize *len, GError **error)
{
  g_assert_cmpstr (name, ==, "/sys/class/dmi/id/product_name");
  g_assert_null (len);
  g_assert_null (error);
  sim.dmi++;
  *data = g_strdup (sim.wrong_model ? "other\n" : "MRGF-XX\n");
  return TRUE;
}

enum gpiod_line_value
__wrap_gpiod_line_request_get_value (struct gpiod_line_request *irq, unsigned int offset)
{
  g_assert_true (irq == bus.irq);
  g_assert_cmpuint (offset, ==, bus.offset);
  g_assert_cmpuint (++sim.polls, <=, 200);
  if (sim.irq_error)
    return GPIOD_LINE_VALUE_ERROR;
  if (sim.polls == sim.busy_poll ||
      (!sim.silent && sim.writes == 4 && sim.now >= 34000))
    return GPIOD_LINE_VALUE_ACTIVE;
  return GPIOD_LINE_VALUE_INACTIVE;
}

ssize_t
__wrap_write (int fd, const void *data, size_t n)
{
  static const guint8 expected[][9] = {
    { 0xa0, 8, 0, 0xa8 }, { 1, 5, 0, 0, 0, 0, 0, 0x88 },
    { 0xa0, 9, 0, 0xa9 }, { 0xaf, 6, 0, 0x55, 0x6b, 0xa3, 0, 0, 0x93 },
  };
  static const guint sizes[] = { 4, 8, 4, 9 };
  static const gint64 times[] = { 1000, 11000, 22000, 32000 };
  guint index = sim.writes++;

  g_assert_cmpint (fd, ==, bus.fd);
  g_assert_cmpuint (index, <, G_N_ELEMENTS (expected));
  g_assert_cmpint (sim.now, ==, times[index]);
  g_assert_cmpmem (data, n, expected[index], sizes[index]);
  return sim.writes == sim.short_write ? (ssize_t) n - 1 : (ssize_t) n;
}

int
__wrap_ioctl (int fd, unsigned long request, ...)
{
  va_list args;
  va_start (args, request);
  struct spi_ioc_transfer *tr = va_arg (args, struct spi_ioc_transfer *);
  va_end (args);

  g_assert_cmpint (fd, ==, bus.fd);
  g_assert_cmpuint (request, ==, SPI_IOC_MESSAGE (1));
  g_assert_cmpuint (sim.writes, ==, 4);
  g_assert_cmpuint (++sim.reads, <=, 2);
  g_assert_cmpuint (tr->len, ==, sim.reads == 1 ? 4 : 26);
  g_assert_cmpint (sim.now, ==, sim.reads == 1 ? 34000 : 35500);
  for (guint i = 0; i < tr->len; i++)
    g_assert_cmpuint (((guint8 *) (uintptr_t) tr->tx_buf)[i], ==, 0xff);
  memcpy ((void *) (uintptr_t) tr->rx_buf,
          sim.reads == 1 ? sim.header : sim.packet, tr->len);
  if (sim.delayed_read == sim.reads)
    sim.now = bus.deadline;
  return sim.short_read == sim.reads ? (int) tr->len - 1 : (int) tr->len;
}

static void
record (const char *domain, GLogLevelFlags level, const char *message, gpointer unused)
{
  (void) domain;
  (void) unused;
  g_assert_cmpuint (level, ==, G_LOG_LEVEL_MESSAGE);
  g_strlcpy (sim.line, message, sizeof sim.line);
  sim.messages++;
}

static void
prepare (void)
{
  guint8 data[22] = { [0] = 4, [1] = 1, [2] = 0x31, [16] = 4, [17] = 0x25 };

  memset (&sim, 0, sizeof sim);
  goodix_wire_encode_outer_header (0xa0, 26, sim.header);
  g_assert_true (goodix_wire_encode_command (0xae, data, sizeof data, sim.packet,
                                            sizeof sim.packet, NULL));
}

static void
expect_failure (const char *reason, guint writes, guint reads)
{
  guint8 reply[26];
  g_assert_cmpstr (mrgf_query (&bus, reply), ==, reason);
  g_assert_cmpuint (sim.writes, ==, writes);
  g_assert_cmpuint (sim.reads, ==, reads);
  prepare ();
}

int
main (int argc, char **argv)
{
  g_assert_cmpint (argc, ==, 2);
  const char *mode = argv[1];
  g_log_set_handler (NULL, G_LOG_LEVEL_MESSAGE, record, NULL);
  g_unsetenv ("MRGF_BOOT_STATUS");
  g_unsetenv ("MRGF_BOOT_BEFORE_RESET");
  prepare ();
  sim.busy_poll = 1;
  expect_failure ("busy", 0, 0);
  for (guint i = 0; i < 4; i++)
    {
      sim.busy_poll = i + 2;
      expect_failure ("busy", i, 0);
    }
  sim.irq_error = TRUE;
  expect_failure ("io", 0, 0);
  sim.silent = TRUE;
  expect_failure ("timeout", 4, 0);
  for (guint i = 1; i <= 4; i++)
    {
      sim.short_write = i;
      expect_failure ("io", i, 0);
    }
  for (guint i = 1; i <= 2; i++)
    {
      sim.short_read = i;
      expect_failure ("io", 4, i);
      sim.delayed_read = i;
      expect_failure ("timeout", 4, i);
    }
  sim.header[3] ^= 1;
  expect_failure ("header", 4, 1);
  goodix_wire_encode_outer_header (0xb0, 26, sim.header);
  expect_failure ("header", 4, 1);
  const guint16 lengths[] = { 0, 6, 25, 27, 7680, 65535 };
  for (gsize i = 0; i < G_N_ELEMENTS (lengths); i++)
    {
      goodix_wire_encode_outer_header (0xa0, lengths[i], sim.header);
      expect_failure ("header", 4, 1);
    }

  /* Fresh process per mode. Even a skipped probe must consume the one shot. */
  if (!g_str_equal (mode, "pre-only"))
    g_setenv ("MRGF_BOOT_STATUS", "1", TRUE);
  if (!g_str_equal (mode, "v1"))
    g_setenv ("MRGF_BOOT_BEFORE_RESET", "1", TRUE);
  sim.wrong_model = g_str_equal (mode, "other");
  if (g_str_equal (mode, "late"))
    sim.now = 90 * G_USEC_PER_SEC;
  if (g_str_equal (mode, "invalid"))
    sim.packet[25] ^= 1;
  sim.silent = g_str_equal (mode, "silent");
  mrgf_before_reset (bus.fd, bus.irq, bus.offset, FALSE, NULL);
  g_setenv ("MRGF_BOOT_STATUS", "1", TRUE);
  g_setenv ("MRGF_BOOT_BEFORE_RESET", "1", TRUE);
  mrgf_before_reset (bus.fd, bus.irq, bus.offset, TRUE, NULL);

  if (g_str_equal (mode, "v1") || g_str_equal (mode, "pre-only"))
    {
      g_assert_cmpuint (sim.dmi + sim.polls + sim.writes + sim.reads + sim.messages, ==, 0);
      return 0;
    }
  g_assert_cmpuint (sim.messages, ==, 1);
  if (sim.wrong_model || g_str_equal (mode, "late"))
    {
      g_assert_cmpuint (sim.polls + sim.writes + sim.reads, ==, 0);
      g_assert_cmpstr (sim.line, ==, "mrgf-boot-v2 pre=skipped");
    }
  else if (sim.silent)
    g_assert_cmpstr (sim.line, ==, "mrgf-boot-v2 pre=timeout");
  else if (g_str_equal (mode, "invalid"))
    g_assert_cmpstr (sim.line, ==, "mrgf-boot-v2 pre=invalid");
  else
    g_assert_cmpstr (sim.line, ==, "mrgf-boot-v2 pre=v4 pov_valid=1 available=1 "
                     "pov_count=3 cleared=0 wake_fp=0 wake_ec=0 captures=0");
  mrgf_boot_event (MRGF_RESET, NULL, 0);
  g_assert_cmpstr (sim.line, ==, "mrgf-boot-v1 stage=before-reset");
  return 0;
}
