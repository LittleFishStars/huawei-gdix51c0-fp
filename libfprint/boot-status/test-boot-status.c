// SPDX-License-Identifier: LGPL-2.1-or-later
/* Synthetic state frames only. No hardware, D-Bus or stored credentials. */
#include "boot-status.h"
#include <string.h>

static guint messages;
static char line[256];

#ifdef MRGF_POV_COUNTERS
#define ZERO_COUNTERS " procedure=0 touch_accident=0 up_stop=0 down_stop=0 sensor_timeout=0 master_timeout=0"
#else
#define ZERO_COUNTERS ""
#endif

static void
record (const char *domain, GLogLevelFlags level, const char *message, gpointer unused)
{
  (void) domain;
  (void) unused;
  g_assert_cmpuint (level, ==, G_LOG_LEVEL_MESSAGE);
  g_strlcpy (line, message, sizeof line);
  messages++;
}

static void
encode (guint8 *packet, guint8 *data, guint n, guint8 cmd)
{
  gsize len;

  g_assert_true (goodix_wire_encode_command (cmd, data, n, packet, 26, &len));
  g_assert_cmpuint (len, ==, n + 4);
}

static void
expect (const guint8 *packet, gsize n, const char *expected)
{
  guint before = messages;
  mrgf_log_state ("mrgf-boot-v1 state", packet, n);
  g_assert_cmpuint (messages, ==, before + 1);
  g_assert_cmpstr (line, ==, expected);
}

int
main (int argc, char **argv)
{
  guint8 frame[27] = { 0 };
  guint8 data[22] = { [0] = 4, [2] = 0x30, [16] = 4, [17] = 0x25 };
  const char *invalid = "mrgf-boot-v1 state=invalid";
  const char *empty = "mrgf-boot-v1 state=v4 pov_valid=0 available=0 pov_count=3 "
                      "cleared=0 wake_fp=0 wake_ec=0 captures=0" ZERO_COUNTERS;
  const char *sample = "mrgf-boot-v1 state=v4 pov_valid=1 available=2 pov_count=3 "
                       "cleared=5 wake_fp=1 wake_ec=0 captures=4" ZERO_COUNTERS;
  g_log_set_handler (NULL, G_LOG_LEVEL_MESSAGE, record, NULL);
  g_unsetenv ("MRGF_BOOT_STATUS");
  encode (frame, data, 22, 0xae);
  mrgf_boot_event (MRGF_RESET, NULL, 0);
  g_assert_cmpuint (messages, ==, 0);
  g_setenv ("MRGF_BOOT_STATUS", "1", TRUE);
  mrgf_boot_event (MRGF_STATE, frame, 26);
  mrgf_boot_event (MRGF_PRESENT, NULL, 0);
  g_assert_cmpuint (messages, ==, 0);
  mrgf_boot_event (MRGF_RESET, NULL, 0);
  g_assert_cmpstr (line, ==, "mrgf-boot-v1 stage=before-reset");
  if (argc == 2 && strcmp (argv[1], "retry") == 0)
    {
      mrgf_boot_event (MRGF_RESET, NULL, 0);
      mrgf_boot_event (MRGF_STATE, frame, 26);
      g_assert_cmpuint (messages, ==, 2);
      g_assert_cmpstr (line, ==, "mrgf-boot-v1 state=interrupted");
      return 0;
    }
  mrgf_boot_event (MRGF_STATE, frame, 26);
  g_assert_cmpstr (line, ==, empty);
  mrgf_boot_event (MRGF_WAIT, NULL, 0);
  g_assert_cmpstr (line, ==, "mrgf-boot-v1 stage=verify-wait");
  mrgf_boot_event (MRGF_PRESENT, NULL, 0);
  g_assert_cmpstr (line, ==, "mrgf-boot-v1 stage=contact");
  mrgf_boot_event (MRGF_RESET, NULL, 0);
  mrgf_boot_event (MRGF_STATE, frame, 26);
  g_assert_cmpuint (messages, ==, 4);

  expect (NULL, 26, invalid);
  for (guint n = 0; n < 26; n++)
    expect (frame, n, invalid);
  expect (frame, 27, invalid);
  frame[25] ^= 1;
  expect (frame, 26, invalid);
  /* 0x88 happens to be the correct checksum for this particular frame.
   * Alter an unreported field before testing the unchecked sentinel. */
  frame[25] = GOODIX_WIRE_NULL_CHECKSUM;
  expect (frame, 26, empty);
  frame[11] ^= 1;
  expect (frame, 26, invalid);
  encode (frame, data, 21, 0xae);
  expect (frame, 26, invalid);
  encode (frame, data, 22, 0xac);
  expect (frame, 26, invalid);
  data[0] = 5;
  encode (frame, data, 22, 0xae);
  expect (frame, 26, "mrgf-boot-v1 state=unsupported version=5");
  data[0] = 4;
  data[17] = 0x22;
  encode (frame, data, 22, 0xae);
  expect (frame, 26, "mrgf-boot-v1 state=unsupported version=4");
  data[17] = 0x25;
  data[1] = 1;
  data[2] = 0x32;
  data[12] = 5;
  data[13] = 1;
  data[19] = 4;
  for (guint i = 0; i <= 255; i++)
    {
      data[1] = (guint8) (i | 1u);
      data[8] = i;
      data[13] = (i & 0xfc) | 1;
      encode (frame, data, 22, 0xae);
      expect (frame, 26, sample);
    }
  /* The counters alone never make a state eligible. Vary every bit of the
   * packed touch counter and the unreported bytes alongside it. */
  data[1] = 0;
  data[2] = 0x30;
  data[12] = data[13] = data[19] = 0;
  data[3] = 254;
  data[7] = 3;
  data[10] = 5;
  data[11] = 8;
  data[14] = 255;
  for (guint i = 0; i <= 255; i++)
    {
      data[5] = data[8] = data[15] = data[20] = data[21] = i;
      encode (frame, data, 22, 0xae);
      g_assert_false (mrgf_log_state ("mrgf-boot-v3 pre", frame, 26));
      const char *base = "mrgf-boot-v3 pre=v4 pov_valid=0 available=0 pov_count=3 "
                         "cleared=0 wake_fp=0 wake_ec=0 captures=0";
#ifdef MRGF_POV_COUNTERS
      g_autofree char *expected = g_strdup_printf ("%s procedure=255 touch_accident=%u up_stop=5 "
                                                  "down_stop=8 sensor_timeout=254 master_timeout=3",
                                                  base, i & 0x7fu);
      g_assert_cmpstr (line, ==, expected);
#else
      g_assert_cmpstr (line, ==, base);
#endif
    }
  return 0;
}
