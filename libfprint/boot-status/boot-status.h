// SPDX-License-Identifier: LGPL-2.1-or-later
/* Observe an existing MCU state reply. This module has no device or match API. */
#pragma once

#include "../../lib/goodix/common/goodix-wire.h"

/* Public 22-byte v4 layout for the 0x2504. These are MCU hints only.
 * Never return a result to the authentication path or dump the reply. */
static void
mrgf_observe_state (const guint8 *packet, gsize size)
{
  const guint8 *data = NULL;
  gsize n = 0;
  guint8 cmd = 0;

  if (!packet || size != 26 ||
      !goodix_wire_decode_command (packet, size, FALSE, &cmd, &data, &n) ||
      cmd != 0xae || n != 22)
    {
      g_message ("mrgf-boot-v1 state=invalid");
      return;
    }

  if (data[0] != 4 || data[16] != 0x04 || data[17] != 0x25)
    {
      g_message ("mrgf-boot-v1 state=unsupported version=%u", (guint) data[0]);
      return;
    }

  g_message ("mrgf-boot-v1 state=v4 pov_valid=%u available=%u pov_count=%u "
             "cleared=%u wake_fp=%u wake_ec=%u captures=%u",
             data[1] & 1u, data[2] & 15u, (guint) data[2] >> 4,
             (guint) data[12], data[13] & 1u, (data[13] >> 1) & 1u,
             (guint) data[19]);
}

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
      mrgf_observe_state (packet, size);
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
