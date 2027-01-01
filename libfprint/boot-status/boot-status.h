// SPDX-License-Identifier: LGPL-2.1-or-later
/* Decode just the public state fields. No device or match API here. */
#pragma once

#include "../../lib/goodix/common/goodix-wire.h"

/* Keep the counters in the same record as their validated state. The layout
 * follows goodix51c0_spi-reversing 6fbad93d, parse_mcu_state.py. None of
 * these counters is a timestamp or an indication of the user's identity. */
#ifdef MRGF_POV_COUNTERS
#define MRGF_STATE_MESSAGE(b, format, ...) \
  g_message (format " procedure=%u touch_accident=%u up_stop=%u down_stop=%u" \
             " sensor_timeout=%u master_timeout=%u", __VA_ARGS__, \
             (guint) (b)[14], (b)[5] & 0x7fu, (guint) (b)[10], (guint) (b)[11], \
             (guint) (b)[3], (guint) (b)[7])
#else
#define MRGF_STATE_MESSAGE(b, format, ...) g_message (format, __VA_ARGS__)
#endif

/* The return value gates only a follow-up diagnostic query. */
static gboolean
mrgf_log_state (const char *label, const guint8 *packet, gsize size)
{
  const guint8 *data = NULL;
  gsize n = 0;
  guint8 cmd = 0;

  if (!packet || size != 26 ||
      !goodix_wire_decode_command (packet, size, FALSE, &cmd, &data, &n) ||
      cmd != 0xae || n != 22)
    {
      g_message ("%s=invalid", label);
      return FALSE;
    }

  if (data[0] != 4 || data[16] != 0x04 || data[17] != 0x25)
    {
      g_message ("%s=unsupported version=%u", label, (guint) data[0]);
      return FALSE;
    }

  MRGF_STATE_MESSAGE (data, "%s=v4 pov_valid=%u available=%u pov_count=%u "
                      "cleared=%u wake_fp=%u wake_ec=%u captures=%u",
                      label, data[1] & 1u, data[2] & 15u, (guint) data[2] >> 4,
                      (guint) data[12], data[13] & 1u, (data[13] >> 1) & 1u,
                      (guint) data[19]);
  return (data[1] & 1u) != 0 && (data[2] & 15u) != 0;
}

#undef MRGF_STATE_MESSAGE

/* Observe only the first activation in the process. A retry cannot silently
 * replace the first state. The first boot probe is after open, before reset. */
typedef enum {
  MRGF_INIT,
  MRGF_RESET,
  MRGF_STATE,
  MRGF_WAIT,
  MRGF_PRESENT,
  MRGF_DONE
} MrgfBootStage;

static void
mrgf_boot_event (MrgfBootStage stage, const guint8 *packet, gsize size)
{
  static gint last = MRGF_INIT;

  if (g_strcmp0 (g_getenv ("MRGF_BOOT_STATUS"), "1") != 0)
    return;

  if (stage == MRGF_RESET &&
      !g_atomic_int_compare_and_exchange (&last, MRGF_INIT, MRGF_RESET))
    {
      if (g_atomic_int_exchange (&last, MRGF_DONE) == MRGF_RESET)
        g_message ("mrgf-boot-v1 state=interrupted");
      return;
    }
  if (stage != MRGF_RESET &&
      !g_atomic_int_compare_and_exchange (&last, stage - 1, stage))
    return;

  switch (stage)
    {
    case MRGF_RESET:
      g_message ("mrgf-boot-v1 stage=before-reset");
      break;
    case MRGF_STATE:
      mrgf_log_state ("mrgf-boot-v1 state", packet, size);
      break;
    case MRGF_WAIT:
      g_message ("mrgf-boot-v1 stage=verify-wait");
      break;
    case MRGF_PRESENT:
      g_message ("mrgf-boot-v1 stage=contact");
      break;
    case MRGF_INIT:
    case MRGF_DONE:
      break;
    }
}
