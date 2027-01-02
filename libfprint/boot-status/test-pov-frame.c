// SPDX-License-Identifier: LGPL-2.1-or-later
/* Synthetic bytes only. No device, image files, enrolled prints or login API. */
#include <string.h>
#include "goodix-chicago-runtime.h"
#include "goodix-chicago-template.h"
#include "goodix-image.h"
#include "pov-frame.h"
#include <real-decoder.inc>

#define FRAME_SIZE 7693u
#define PIXEL_OFFSET 8u
#define CRC_OFFSET (FRAME_SIZE - 5)

G_STATIC_ASSERT (MRGF_POV_PACKED_SIZE == DRIVER_FRAME_BYTES);
G_STATIC_ASSERT (DRIVER_FRAME_BYTES == CRC_OFFSET - PIXEL_OFFSET);
G_STATIC_ASSERT (DRIVER_FRAME_PIXELS == GOODIX_CHICAGO_PIXELS);

/* Independent vectors. Divide (packed ^ (0xffffffff followed by zeros))
 * shifted left 32 bits by 0x104c11db7 over GF(2). Store the low word first.
 * The last byte makes the sum of the whole command 0xaa modulo 256. */
static const guint8 zero_frame[FRAME_SIZE] = {
  0xd2, 0x0a, 0x1e, 0xaa, [CRC_OFFSET] = 0xb1, 0x49, 0xc0, 0xf0, 0x5c
};

static void
test_boundaries (void)
{
  guint8 pair[2 * FRAME_SIZE];

  memcpy (pair, zero_frame, FRAME_SIZE);
  memcpy (pair + FRAME_SIZE, zero_frame, FRAME_SIZE);
  g_assert_null (mrgf_pov_candidate_pixels (NULL, FRAME_SIZE));
  for (gsize n = 0; n < FRAME_SIZE; n++)
    g_assert_null (mrgf_pov_candidate_pixels (pair, n));
  g_assert_null (mrgf_pov_candidate_pixels (pair, FRAME_SIZE + 1));
  g_assert_null (mrgf_pov_candidate_pixels (pair, sizeof pair));
  g_assert_true (mrgf_pov_candidate_pixels (pair, FRAME_SIZE) == pair + PIXEL_OFFSET);

  /* A valid short command followed by padding and an intact image CRC. */
  pair[1] = 2;
  pair[2] = 0;
  pair[4] = goodix_wire_checksum (pair, 4);
  g_assert_true (goodix_wire_validate_command (pair, FRAME_SIZE, FALSE, NULL));
  g_assert_null (mrgf_pov_candidate_pixels (pair, FRAME_SIZE));
  pair[1] = 0;
  g_assert_null (mrgf_pov_candidate_pixels (pair, FRAME_SIZE));
  pair[1] = 0x0b;
  pair[2] = 0x1e;
  g_assert_null (mrgf_pov_candidate_pixels (pair, FRAME_SIZE));
}

static void
test_kind (void)
{
  guint8 frame[FRAME_SIZE];

  memcpy (frame, zero_frame, sizeof frame);
  /* Include T0, T1, odd continuation bytes, ACK and other operations. */
  for (guint cmd = 0; cmd <= 255; cmd++)
    {
      frame[0] = cmd;
      frame[FRAME_SIZE - 1] = goodix_wire_checksum (frame, FRAME_SIZE - 1);
      g_assert_true ((mrgf_pov_candidate_pixels (frame, sizeof frame) != NULL) == (cmd == 0xd2));
    }
  frame[0] = 0xd2;
  frame[FRAME_SIZE - 1] = 0x88;
  for (guint tag = 0; tag <= 255; tag++)
    {
      frame[3] = tag;
      g_assert_true ((mrgf_pov_candidate_pixels (frame, sizeof frame) != NULL) == (tag == 0xaa));
    }
}

static void
test_integrity (void)
{
  guint8 frame[FRAME_SIZE];
  const guint offsets[] = {
    PIXEL_OFFSET, PIXEL_OFFSET + 3840, CRC_OFFSET - 1,
    CRC_OFFSET, CRC_OFFSET + 1, CRC_OFFSET + 2, CRC_OFFSET + 3
  };

  memcpy (frame, zero_frame, sizeof frame);
  frame[FRAME_SIZE - 1] ^= 1;
  g_assert_null (mrgf_pov_candidate_pixels (frame, sizeof frame));
  frame[FRAME_SIZE - 1] = 0x88;
  g_assert_true (mrgf_pov_candidate_pixels (frame, sizeof frame) == frame + PIXEL_OFFSET);
  for (guint i = 0; i < G_N_ELEMENTS (offsets); i++)
    {
      frame[offsets[i]] ^= 1;
      g_assert_null (mrgf_pov_candidate_pixels (frame, sizeof frame));
      frame[FRAME_SIZE - 1] = goodix_wire_checksum (frame, FRAME_SIZE - 1);
      g_assert_null (mrgf_pov_candidate_pixels (frame, sizeof frame));
      frame[FRAME_SIZE - 1] = 0x88;
      frame[offsets[i]] ^= 1;
    }
  /* A conventional big-endian CRC has the same command sum. */
  memcpy (frame + CRC_OFFSET, (guint8[]) { 0xc0, 0xf0, 0xb1, 0x49, 0x5c }, 5);
  g_assert_null (mrgf_pov_candidate_pixels (frame, sizeof frame));
}

static GBytes *
synthetic_calibration (guint16 base[GOODIX_CHICAGO_PIXELS])
{
  for (guint i = 0; i < GOODIX_CHICAGO_PIXELS; i++)
    base[i] = 2048;
  return goodix_chicago_calibration_generate (base);
}

static void
test_bad_calibration (void)
{
  guint16 base[GOODIX_CHICAGO_PIXELS];
  gsize size;
  guint8 *bytes = g_bytes_unref_to_data (synthetic_calibration (base), &size);
  bytes[GOODIX_CHICAGO_OFFSET_MAP_OFFSET] ^= 1;
  g_autoptr(GBytes) broken = g_bytes_new_take (bytes, size);
  g_autoptr(GError) error = NULL;
  g_assert_null (goodix_chicago_preprocessor_new (broken, base, &error));
  g_assert_error (error, G_IO_ERROR, G_IO_ERROR_INVALID_DATA);
}

static GoodixChicagoRuntimeProbe *
prepare (const guint16 *raw, const guint16 *base, GBytes *calibration,
         GoodixChicagoRuntimeReject expected)
{
  g_autoptr(GError) error = NULL;
  GoodixChicagoRuntimeReject reject;
  g_autoptr(GoodixChicagoPreprocessor) pre =
    goodix_chicago_preprocessor_new (calibration, base, &error);
  g_assert_no_error (error);
  g_assert_nonnull (pre);
  GoodixChicagoRuntimeProbe *probe =
    goodix_chicago_runtime_prepare_probe (pre, raw, &reject, &error);
  g_assert_no_error (error);
  g_assert_cmpint (reject, ==, expected);
  g_assert_true ((probe != NULL) == (expected == GOODIX_CHICAGO_RUNTIME_REJECT_NONE));
  return probe;
}

static void
test_rejections (void)
{
  static const struct {
    guint8 group[6];
    guint8 tail[5];
    GoodixChicagoRuntimeReject reject;
  } cases[] = {
    { { 0 }, { 0xb1, 0x49, 0xc0, 0xf0, 0x5c }, GOODIX_CHICAGO_RUNTIME_REJECT_BAD_INPUT },
    { { 0xff, 0xff, 0xff, 0xff, 0xff, 0xff }, { 0xdd, 0x88, 0xd5, 0x47, 0x85 },
      GOODIX_CHICAGO_RUNTIME_REJECT_BAD_INPUT },
    { { 8, 0, 0, 0x80, 0x80, 8 }, { 0xaa, 0xaf, 0x77, 0xe6, 0x50 },
      GOODIX_CHICAGO_RUNTIME_REJECT_NO_FEATURES },
  };
  guint8 frame[FRAME_SIZE];
  guint16 raw[DRIVER_FRAME_PIXELS], base[GOODIX_CHICAGO_PIXELS];
  g_autoptr(GBytes) calibration = synthetic_calibration (base);

  memcpy (frame, zero_frame, PIXEL_OFFSET);
  for (guint i = 0; i < G_N_ELEMENTS (cases); i++)
    {
      for (guint j = PIXEL_OFFSET; j < CRC_OFFSET; j += 6)
        memcpy (frame + j, cases[i].group, 6);
      memcpy (frame + CRC_OFFSET, cases[i].tail, 5);
      const guint8 *packed = mrgf_pov_candidate_pixels (frame, sizeof frame);
      g_assert_nonnull (packed);
      driver_decode (packed, DRIVER_FRAME_BYTES, raw, DRIVER_FRAME_PIXELS);
      g_assert_null (prepare (raw, base, calibration, cases[i].reject));
    }
}

static void
test_driver_path (void)
{
  guint8 frame[FRAME_SIZE];
  guint16 raw[DRIVER_FRAME_PIXELS], direct[DRIVER_FRAME_PIXELS];
  guint16 stream[DRIVER_FRAME_PIXELS], base[GOODIX_CHICAGO_PIXELS];
  guint8 sensor[GOODIX_CHICAGO_SENSOR_ID_LEN] = { 1 };
  g_autoptr(GError) error = NULL;
  g_autoptr(GBytes) calibration = synthetic_calibration (base);

  memcpy (frame, zero_frame, PIXEL_OFFSET);
  for (guint i = 0; i < DRIVER_FRAME_BYTES; i++)
    frame[PIXEL_OFFSET + i] = (guint8) i;
  memcpy (frame + CRC_OFFSET, (guint8[]) { 0x8a, 0x93, 0x0f, 0xd1, 0x09 }, 5);
  const guint8 *packed = mrgf_pov_candidate_pixels (frame, sizeof frame);
  g_assert_nonnull (packed);
  driver_decode (packed, DRIVER_FRAME_BYTES, raw, DRIVER_FRAME_PIXELS);
  g_assert_cmpuint (goodix_raw12_decode (frame + PIXEL_OFFSET, DRIVER_FRAME_BYTES, stream,
                                         G_N_ELEMENTS (stream)), ==, 5120);
  for (guint row = 0; row < 64; row++)
    for (guint col = 0; col < 80; col++)
      direct[row * 80 + col] = stream[col * 64 + row];
  g_assert_cmpmem (raw, sizeof raw, direct, sizeof direct);
  g_assert_cmpuint (raw[0], ==, 0x001);
  g_assert_cmpuint (raw[1], ==, 0x061);
  g_assert_cmpuint (raw[80], ==, 0x030);
  g_assert_cmpuint (raw[5119], ==, 0xfef);

  /* Compare the two paths against an in-memory arithmetic fixture only.
   * No assertions about biometric recognition follow from its score. */
  g_autoptr(GoodixChicagoRuntimeProbe) candidate =
    prepare (raw, base, calibration, GOODIX_CHICAGO_RUNTIME_REJECT_NONE);
  g_autoptr(GoodixChicagoRuntimeProbe) reference =
    prepare (direct, base, calibration, GOODIX_CHICAGO_RUNTIME_REJECT_NONE);
  g_autoptr(GBytes) fixture = goodix_chicago_runtime_probe_pack (reference, &error);
  g_assert_no_error (error);
  g_assert_nonnull (fixture);
  g_autoptr(GVariant) data = goodix_chicago_print_data_build (sensor, calibration, fixture);
  GoodixChicagoMatchTemplateResult a = { 0 }, b = { 0 };
  g_assert_true (goodix_chicago_runtime_match_print_data (reference, data, sensor,
                                                         calibration, &a, &error));
  g_assert_no_error (error);
  g_assert_true (goodix_chicago_runtime_match_print_data (candidate, data, sensor,
                                                         calibration, &b, &error));
  g_assert_no_error (error);
  g_assert_cmpint (a.score, ==, b.score);
  sensor[0] = 2;
  g_assert_false (goodix_chicago_runtime_match_print_data (candidate, data, sensor,
                                                          calibration, &b, &error));
  g_assert_error (error, G_IO_ERROR, G_IO_ERROR_INVALID_DATA);
}

int
main (int argc, char **argv)
{
  g_test_init (&argc, &argv, NULL);
  g_test_add_func ("/pov/boundaries", test_boundaries);
  g_test_add_func ("/pov/kind", test_kind);
  g_test_add_func ("/pov/integrity", test_integrity);
  g_test_add_func ("/pov/bad-calibration", test_bad_calibration);
  g_test_add_func ("/pov/rejections", test_rejections);
  g_test_add_func ("/pov/driver-path", test_driver_path);
  return g_test_run ();
}
