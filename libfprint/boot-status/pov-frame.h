// SPDX-License-Identifier: LGPL-2.1-or-later
/* Offline candidate layout for one complete MRGF image command, without the
 * transport header. A valid layout says nothing about origin, age or identity. */
#pragma once

#include "goodix-crc.h"
#include "goodix-wire.h"

#define MRGF_POV_PACKED_SIZE 7680u

/* Borrow only the packed pixels from packet. Never search for an embedded
 * command or combine fragments. See report.md for the evidence and limits. */
static const guint8 *
mrgf_pov_candidate_pixels (const guint8 *packet, gsize size)
{
  const gsize prefix = 5;
  const gsize payload_size = prefix + MRGF_POV_PACKED_SIZE + 4;
  const guint8 *payload, *pixels, *tail;
  gsize length;
  guint8 command;
  guint32 expected;

  /* The common decoder can accept trailing bytes. Require both lengths to
   * agree. Only this image format permits 0x88 in lieu of the command sum. */
  if (!packet || size != GOODIX_WIRE_COMMAND_OVERHEAD + payload_size ||
      !goodix_wire_decode_command (packet, size, TRUE, &command, &payload, &length) ||
      length != payload_size || command != GOODIX_WIRE_COMMAND_ID (0xd, 1) ||
      payload[0] != 0xaa)
    return NULL;

  pixels = payload + prefix;
  tail = pixels + MRGF_POV_PACKED_SIZE;
  /* CRC-32/MPEG-2 over packed pixels only. Low 16-bit word first, each
   * word big-endian. This check is mandatory even with a command sum. */
  expected = ((guint32) tail[2] << 24) | ((guint32) tail[3] << 16) |
             ((guint32) tail[0] << 8) | tail[1];
  if (goodix_crc32_mpeg2 (pixels, MRGF_POV_PACKED_SIZE) != expected)
    return NULL;

  return pixels;
}
