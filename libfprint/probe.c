// SPDX-License-Identifier: LGPL-2.1-or-later
// Exercise the same libfprint SPI, GPIO and pre-pairing code as fprintd.
#include <fprint.h>
#include <stdlib.h>

int
main (void)
{
  g_autoptr(GError) error = NULL;
  g_autoptr(FpContext) context = NULL;
  g_autofree gchar *model = NULL;
  FpDevice *sensor = NULL;

  if (!g_file_get_contents ("/sys/class/dmi/id/product_name", &model, NULL, NULL) ||
      !g_str_equal (g_strstrip (model), "MRGF-XX"))
    {
      g_printerr ("Expected a MateBook X Pro MRGF-XX.\n");
      return EXIT_FAILURE;
    }

  g_unsetenv ("GDIX51C0_PROVISION_PSK");
  g_unsetenv ("GDIX51C0_WARM_SESSION");
  g_setenv ("FP_DRIVERS_ALLOWLIST", "gdix51c0", TRUE);
  context = fp_context_new ();
  GPtrArray *devices = fp_context_get_devices (context);
  for (guint i = 0; i < devices->len; i++)
    {
      FpDevice *dev = g_ptr_array_index (devices, i);
      if (g_str_equal (fp_device_get_driver (dev), "gdix51c0"))
        {
          if (sensor)
            {
              g_printerr ("More than one Goodix SPI device.\n");
              return EXIT_FAILURE;
            }
          sensor = dev;
        }
    }
  if (!sensor)
    {
      g_printerr ("GDIX51C0 missing from libfprint. Check spidev binding and udev.\n");
      return EXIT_FAILURE;
    }

  g_object_set_data (G_OBJECT (sensor), "mrgf-check-chip", GINT_TO_POINTER (1));
  if (!fp_device_open_sync (sensor, NULL, &error))
    {
      g_printerr ("GDIX51C0 probe failed: %s\n", error->message);
      return EXIT_FAILURE;
    }
  guint id = GPOINTER_TO_UINT (g_object_get_data (G_OBJECT (sensor), "mrgf-chip-id"));
  if (!fp_device_close_sync (sensor, NULL, &error))
    {
      g_printerr ("GDIX51C0 close failed: %s\n", error->message);
      return EXIT_FAILURE;
    }
  if (id != 0x2504)
    {
      g_printerr ("Expected chip 0x2504, got 0x%04x.\n", id);
      return EXIT_FAILURE;
    }
  g_print ("GDIX51C0 SPI OK, chip 0x%04x. No pairing or capture performed.\n", id);
  return EXIT_SUCCESS;
}
