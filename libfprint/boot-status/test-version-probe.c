// SPDX-License-Identifier: LGPL-2.1-or-later
/* Exercise the patched driver's actual boot_probe, its actions and its wrappers.
 * The simulated sensor serves only status, command ACK and version packets. */
#include <before-reset.h>
#include <stdarg.h>

/* Only the fields and libfprint action values used by the extracted function. */
typedef enum {
  FPI_DEVICE_ACTION_NONE, FPI_DEVICE_ACTION_PROBE, FPI_DEVICE_ACTION_OPEN,
  FPI_DEVICE_ACTION_CLOSE, FPI_DEVICE_ACTION_ENROLL, FPI_DEVICE_ACTION_VERIFY,
  FPI_DEVICE_ACTION_IDENTIFY, FPI_DEVICE_ACTION_CAPTURE, FPI_DEVICE_ACTION_LIST,
  FPI_DEVICE_ACTION_DELETE, FPI_DEVICE_ACTION_CLEAR_STORAGE
} FpiDeviceAction;

typedef struct {
  int spi_fd;
  struct gpiod_line_request *irq_req;
  struct gpiod_edge_event_buffer *irq_events;
  struct gpiod_chip *gpio_chip;
  guint irq_offset, reset_offset;
  GCancellable *action_cancellable;
  FpiDeviceAction action;
  gpointer listener;
  guint8 tls;
  gboolean tls_ready, session_desynced;
} FakeDevice;

#define FP_DEVICE(obj) (obj)
#define fp_dbg(...) ((void) 0)

typedef struct {
  FakeDevice *dev;
  int spi_fd;
  struct gpiod_line_request *irq_req;
  struct gpiod_edge_event_buffer *irq_events;
  guint irq_offset;
} FakeBus;

typedef enum {
  OK, UNKNOWN_MODEL, LATE, PRE_EMPTY, PRE_NO_FLAG, PRE_NO_COUNT, STATE_LOST,
  PRE_BAD_SUM, PRE_NEW_LAYOUT, POST_BAD_SUM, POST_NEW_LAYOUT, STILL_HIGH,
  VERSION_STILL_HIGH, POST_BUSY, DEADLINE_AT_POST,
  BUSY_INITIAL, BUSY_AFTER_HEADER, SHORT_WRITE, NO_ACK, SHORT_ACK, IRQ_LOST, IRQ_READ_ERROR,
  ACK_OUTER_SIZE, ACK_OUTER_TYPE, ACK_OUTER_CHECKSUM, ACK_FIELDS,
  VERSION_SIZE, SHORT_VERSION, REPLY_FIELDS, VERSION_FAMILY, VERSION_DIGIT,
  VERSION_NUL, DIFFERENT_VERSION, DOCUMENTED_VERSION, POST_SHORT_READ, DEADLINE_AT_ACK,
  CANCEL_INITIAL, CANCEL_AT_ACK, CANCEL_AFTER_VERSION, CANCEL_D5,
  CLEANUP_FIRST, CLEANUP_NO_GPIO, V1_CLEANUP, V2_CLEANUP,
  RESET_FAIL, RISE_FAIL, FALL_FAIL, D5_FAIL
} Fault;

typedef enum {
  INNER_ZERO = 1 << 0, INNER_SHORT = 1 << 1, INNER_LONG = 1 << 2,
  BAD_SUM = 1 << 3, ZERO_SUM = 1 << 4, NULL_SUM = 1 << 5,
  WRONG_COMMAND = 1 << 6, WRONG_ECHO = 1 << 7, WRONG_FLAGS = 1 << 8
} PacketChanges;

typedef struct {
  const char *name;
  FpiDeviceAction action;
  Fault fault;
  guint writes, reads;
  const char *pre, *version, *after, *check;
  PacketChanges changes;
  guint8 replacement_flags;
} Case;

#ifdef MRGF_POV_COUNTERS
#define EXTRA_COUNTERS " procedure=2 touch_accident=6 up_stop=7 down_stop=8 sensor_timeout=4 master_timeout=5"
#else
#define EXTRA_COUNTERS ""
#endif
#define COUNTERS " pov_count=3 cleared=0 wake_fp=0 wake_ec=0 captures=0" EXTRA_COUNTERS
#define HAS_DATA "v4 pov_valid=1 available=2" COUNTERS
#define EMPTY "v4 pov_valid=0 available=0" COUNTERS
#define VERIFY FPI_DEVICE_ACTION_VERIFY
#define IDENTIFY FPI_DEVICE_ACTION_IDENTIFY

#define CASE(name, action, fault, writes, reads, pre, version, after) \
  { name, action, fault, writes, reads, pre, version, after, NULL, 0, 0 }
#define ACK_WITH_FLAGS(name, changes, check, flags) \
  { name, VERIFY, ACK_FIELDS, 8, 4, HAS_DATA, "ack-invalid", NULL, check, changes, flags }
#define ACK(name, changes, check) \
  ACK_WITH_FLAGS (name, changes, check, 0x06)
#ifdef MRGF_ACK_FLAGS
#define FLAGS_CHECK(flags) "ack-flags observed=" #flags
#else
#define FLAGS_CHECK(flags) "ack-flags"
#endif
#define ACK_FLAGS(name, flags) ACK_WITH_FLAGS (name, WRONG_FLAGS, FLAGS_CHECK (flags), flags)
#define REPLY(name, changes, check) \
  { name, VERIFY, REPLY_FIELDS, 8, 6, HAS_DATA, "reply-invalid", NULL, check, changes, 0 }

static const Case cases[] = {
  CASE ("retained", VERIFY, OK, 12, 8, HAS_DATA, "ok", HAS_DATA),
  CASE ("lost", IDENTIFY, STATE_LOST, 12, 8, HAS_DATA, "ok", EMPTY),
  CASE ("protocol-md-14210", VERIFY, DOCUMENTED_VERSION, 12, 8, HAS_DATA, "ok", HAS_DATA),
  CASE ("other-five-digits", VERIFY, DIFFERENT_VERSION, 12, 8, HAS_DATA, "ok", HAS_DATA),
  CASE ("empty", VERIFY, PRE_EMPTY, 4, 2, EMPTY, NULL, NULL),
  CASE ("no-valid-flag", VERIFY, PRE_NO_FLAG, 4, 2, "v4 pov_valid=0 available=2" COUNTERS, NULL, NULL),
  CASE ("no-available-frames", VERIFY, PRE_NO_COUNT, 4, 2, "v4 pov_valid=1 available=0" COUNTERS, NULL, NULL),
  CASE ("bad-pre-checksum", VERIFY, PRE_BAD_SUM, 4, 2, "invalid", NULL, NULL),
  CASE ("unsupported-pre-layout", VERIFY, PRE_NEW_LAYOUT, 4, 2, "unsupported version=5", NULL, NULL),
  CASE ("busy-initial", VERIFY, BUSY_INITIAL, 0, 0, "busy", NULL, NULL),
  CASE ("busy-after-version-command-header", VERIFY, BUSY_AFTER_HEADER, 7, 2, HAS_DATA, "busy", NULL),
  CASE ("short-version-command-write", VERIFY, SHORT_WRITE, 8, 2, HAS_DATA, "io", NULL),
  CASE ("pre-irq-never-falls", VERIFY, STILL_HIGH, 4, 2, HAS_DATA, "timeout", NULL),
  CASE ("version-irq-never-falls", VERIFY, VERSION_STILL_HIGH, 8, 6, HAS_DATA, "timeout", NULL),
  CASE ("missing-ack", VERIFY, NO_ACK, 8, 2, HAS_DATA, "timeout", NULL),
  CASE ("short-ack", VERIFY, SHORT_ACK, 8, 4, HAS_DATA, "io", NULL),
  CASE ("irq-falls-between-ack-and-version", VERIFY, IRQ_LOST, 8, 4, HAS_DATA, "irq-low", NULL),
  CASE ("irq-read-error-after-ack", VERIFY, IRQ_READ_ERROR, 8, 4, HAS_DATA, "io", NULL),
  CASE ("ack-outer-size", VERIFY, ACK_OUTER_SIZE, 8, 3, HAS_DATA, "header", NULL),
  CASE ("ack-outer-type", VERIFY, ACK_OUTER_TYPE, 8, 3, HAS_DATA, "header", NULL),
  CASE ("ack-outer-checksum", VERIFY, ACK_OUTER_CHECKSUM, 8, 3, HAS_DATA, "header", NULL),
  ACK ("ack-inner-zero", INNER_ZERO, "ack-length"),
  ACK ("ack-inner-short", INNER_SHORT, "ack-length"),
  ACK ("ack-inner-long", INNER_LONG, "ack-length"),
  ACK ("ack-checksum", BAD_SUM, "ack-checksum"),
  ACK ("ack-zero-checksum", ZERO_SUM, "ack-checksum"),
  ACK ("ack-null-checksum", NULL_SUM, "ack-checksum"),
  ACK ("ack-command", WRONG_COMMAND, "ack-command"),
  ACK ("ack-echo", WRONG_ECHO, "ack-echo"),
  ACK_FLAGS ("ack-status", 0x06),
  ACK_FLAGS ("ack-flags-zero", 0x00),
  ACK_FLAGS ("ack-flags-low-hex", 0x0a),
  ACK_FLAGS ("ack-flags-genuine-zero-checksum", 0x4f),
  ACK_FLAGS ("ack-flags-genuine-88-checksum", 0xc7),
  ACK_FLAGS ("ack-flags-high-bit", 0x80),
  ACK_FLAGS ("ack-flags-all-bits", 0xff),
  ACK ("ack-length-before-flags", INNER_LONG | WRONG_FLAGS, "ack-length"),
  ACK ("ack-checksum-before-flags", BAD_SUM | WRONG_FLAGS, "ack-checksum"),
  ACK ("ack-null-checksum-before-flags", NULL_SUM | WRONG_FLAGS, "ack-checksum"),
  ACK ("ack-length-before-checksum", INNER_SHORT | BAD_SUM, "ack-length"),
  ACK ("ack-checksum-before-command", BAD_SUM | WRONG_COMMAND, "ack-checksum"),
  ACK ("ack-command-before-echo", WRONG_COMMAND | WRONG_ECHO | WRONG_FLAGS, "ack-command"),
  ACK ("ack-echo-before-flags", WRONG_ECHO | WRONG_FLAGS, "ack-echo"),
  CASE ("version-outer-size", VERIFY, VERSION_SIZE, 8, 5, HAS_DATA, "header", NULL),
  CASE ("short-version", VERIFY, SHORT_VERSION, 8, 6, HAS_DATA, "io", NULL),
  REPLY ("version-inner-zero", INNER_ZERO, "reply-length"),
  REPLY ("version-inner-short", INNER_SHORT, "reply-length"),
  REPLY ("version-inner-long", INNER_LONG, "reply-length"),
  REPLY ("version-checksum", BAD_SUM, "reply-checksum"),
  REPLY ("version-zero-checksum", ZERO_SUM, "reply-checksum"),
  REPLY ("version-null-checksum", NULL_SUM, "reply-checksum"),
  REPLY ("version-command", WRONG_COMMAND, "reply-command"),
  REPLY ("version-length-before-checksum", INNER_SHORT | BAD_SUM, "reply-length"),
  REPLY ("version-checksum-before-command", BAD_SUM | WRONG_COMMAND, "reply-checksum"),
  CASE ("version-family", VERIFY, VERSION_FAMILY, 8, 6, HAS_DATA, "unsupported", NULL),
  CASE ("version-digit", VERIFY, VERSION_DIGIT, 8, 6, HAS_DATA, "unsupported", NULL),
  CASE ("version-terminator", VERIFY, VERSION_NUL, 8, 6, HAS_DATA, "unsupported", NULL),
  CASE ("bad-second-status", VERIFY, POST_BAD_SUM, 12, 8, HAS_DATA, "ok", "invalid"),
  CASE ("unsupported-second-status", VERIFY, POST_NEW_LAYOUT, 12, 8, HAS_DATA, "ok", "unsupported version=5"),
  CASE ("short-second-status", VERIFY, POST_SHORT_READ, 12, 8, HAS_DATA, "ok", "io"),
  CASE ("busy-before-second-status", VERIFY, POST_BUSY, 8, 6, HAS_DATA, "ok", "busy"),
  CASE ("shared-200ms-budget", VERIFY, DEADLINE_AT_ACK, 8, 3, HAS_DATA, "timeout", NULL),
  CASE ("shared-budget-at-second-status", VERIFY, DEADLINE_AT_POST, 12, 7, HAS_DATA, "ok", "timeout"),
  CASE ("cancelled-initial", VERIFY, CANCEL_INITIAL, 0, 0, "cancelled", NULL, NULL),
  CASE ("cancelled-during-ack", IDENTIFY, CANCEL_AT_ACK, 8, 3, HAS_DATA, "cancelled", NULL),
  CASE ("cancelled-after-version", VERIFY, CANCEL_AFTER_VERSION, 8, 6, HAS_DATA, "ok", "cancelled"),
  CASE ("cancelled-during-d5", VERIFY, CANCEL_D5, 12, 8, HAS_DATA, "ok", HAS_DATA),
  CASE ("cleanup-reset-before-verify", VERIFY, CLEANUP_FIRST, 0, 0, "operation", NULL, NULL),
  CASE ("cleanup-without-gpio-before-verify", VERIFY, CLEANUP_NO_GPIO, 12, 8, HAS_DATA, "ok", HAS_DATA),
  CASE ("v1-cancelled-after-cleanup", VERIFY, V1_CLEANUP, 0, 0, NULL, NULL, NULL),
  CASE ("v2-cancelled-after-cleanup", VERIFY, V2_CLEANUP, 4, 2, HAS_DATA, NULL, NULL),
  CASE ("other-model", VERIFY, UNKNOWN_MODEL, 0, 0, "skipped", NULL, NULL),
  CASE ("uptime-limit", VERIFY, LATE, 0, 0, "skipped", NULL, NULL),
  CASE ("open", FPI_DEVICE_ACTION_OPEN, OK, 0, 0, "operation", NULL, NULL),
  CASE ("probe", FPI_DEVICE_ACTION_PROBE, OK, 0, 0, "operation", NULL, NULL),
  CASE ("enroll", FPI_DEVICE_ACTION_ENROLL, OK, 0, 0, "operation", NULL, NULL),
  CASE ("capture", FPI_DEVICE_ACTION_CAPTURE, OK, 0, 0, "operation", NULL, NULL),
  CASE ("idle", FPI_DEVICE_ACTION_NONE, OK, 0, 0, "operation", NULL, NULL),
  CASE ("reset-error", VERIFY, RESET_FAIL, 12, 8, HAS_DATA, "ok", HAS_DATA),
  CASE ("rise-error", VERIFY, RISE_FAIL, 12, 8, HAS_DATA, "ok", HAS_DATA),
  CASE ("fall-error", VERIFY, FALL_FAIL, 12, 8, HAS_DATA, "ok", HAS_DATA),
  CASE ("d5-error", VERIFY, D5_FAIL, 12, 8, HAS_DATA, "ok", HAS_DATA),
};

typedef enum { NO_PACKET, PRE_STATE, ACK_PACKET, VERSION_PACKET, POST_STATE } Packet;

static struct {
  FakeDevice dev;
  Fault fault;
  PacketChanges changes;
  guint8 replacement_flags;
  gint64 start, now, release_at;
  guint writes, reads, polls, model_reads;
  Packet pending;
  gboolean read_header, partial_write, version_ok, in_cleanup, fail_d5;
  GString *normal, *version_bus;
  GPtrArray *messages;
} sim;

static FpiDeviceAction
fpi_device_get_current_action (FakeDevice *dev)
{
  g_assert_true (dev == &sim.dev);
  return dev->action;
}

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
  return 101835999; /* 41835 milliseconds in this minute. */
}

static void
normal_step (const char *name)
{
  if (sim.normal->len)
    g_string_append_c (sim.normal, ' ');
  g_string_append (sim.normal, name);
}

/* For packet faults, record every GPIO sample, transfer and delay between
 * the first status event and the normal driver's drain. */
static void
version_bus_step (const char *name, gulong value)
{
  if (sim.version_bus && sim.messages->len && !sim.normal->len)
    {
      g_string_append_c (sim.version_bus, ' ');
      g_string_append (sim.version_bus, name);
      if (value)
        g_string_append_printf (sim.version_bus, "%lu", value);
    }
}

void
__wrap_g_usleep (gulong usec)
{
  version_bus_step ("sleep", usec);
  if (sim.normal->len)
    {
      g_assert_cmpuint (usec, ==, sim.in_cleanup ? G_USEC_PER_SEC : 200000);
      normal_step (sim.in_cleanup ? "cleanup-settle" : "settle");
    }
  sim.now += usec;
}

gboolean
__wrap_g_file_get_contents (const char *path, char **out, gsize *len, GError **error)
{
  g_assert_cmpstr (path, ==, "/sys/class/dmi/id/product_name");
  g_assert_null (len);
  g_assert_null (error);
  sim.model_reads++;
  *out = g_strdup (sim.fault == UNKNOWN_MODEL ? "other\n" : "MRGF-XX\n");
  return TRUE;
}

static gboolean
irq_high (void)
{
  if (sim.fault == BUSY_INITIAL || (sim.fault == BUSY_AFTER_HEADER && sim.writes == 7))
    return TRUE;
  if (sim.fault == POST_BUSY && sim.version_ok)
    return TRUE;
  if ((sim.pending == ACK_PACKET && sim.fault == NO_ACK) ||
      (sim.pending == VERSION_PACKET && sim.fault == IRQ_LOST))
    return FALSE;
  return sim.pending != NO_PACKET || sim.now < sim.release_at;
}

enum gpiod_line_value
__wrap_gpiod_line_request_get_value (struct gpiod_line_request *irq, unsigned int offset)
{
  version_bus_step ("irq", 0);
  g_assert_true (irq == sim.dev.irq_req);
  g_assert_cmpuint (offset, ==, sim.dev.irq_offset);
  g_assert_cmpuint (sim.normal->len, ==, 0);
  g_assert_cmpuint (++sim.polls, <, 400);
  if (sim.pending == VERSION_PACKET && sim.fault == IRQ_READ_ERROR)
    return GPIOD_LINE_VALUE_ERROR;
  return irq_high () ? GPIOD_LINE_VALUE_ACTIVE : GPIOD_LINE_VALUE_INACTIVE;
}

ssize_t
__wrap_write (int fd, const void *buf, size_t len)
{
  static const guint8 nop[] = { 1, 5, 0, 0, 0, 0, 0, 0x88 };
  static const guint8 state[] = { 0xaf, 6, 0, 0x55, 0x6b, 0xa3, 0, 0, 0x93 };
  static const guint8 version[] = { 0xa8, 3, 0, 0, 0, 0xff };
  static const struct { const guint8 *data; gsize size; Packet next; } commands[] = {
    { nop, sizeof nop, NO_PACKET }, { state, sizeof state, PRE_STATE },
    { nop, sizeof nop, NO_PACKET }, { version, sizeof version, ACK_PACKET },
    { nop, sizeof nop, NO_PACKET }, { state, sizeof state, POST_STATE },
  };
  guint index = sim.writes / 2;

  version_bus_step ("write", len);
  g_assert_cmpint (fd, ==, sim.dev.spi_fd);
  g_assert_cmpuint (sim.normal->len, ==, 0);
  g_assert_false (irq_high ());
  g_assert_cmpuint (index, <, G_N_ELEMENTS (commands));
  if ((sim.writes++ % 2) == 0)
    {
      guint8 header[4];
      goodix_wire_encode_outer_header (0xa0, commands[index].size, header);
      g_assert_cmpmem (buf, len, header, sizeof header);
      sim.partial_write = TRUE;
    }
  else
    {
      g_assert_true (sim.partial_write);
      g_assert_cmpmem (buf, len, commands[index].data, commands[index].size);
      if (sim.fault == SHORT_WRITE && sim.writes == 8)
        return (ssize_t) len - 1;
      sim.partial_write = FALSE;
      sim.pending = commands[index].next;
    }
  return (ssize_t) len;
}

static void
change_command (Packet packet, guint8 *body, guint size, PacketChanges changes, guint8 flags)
{
  guint checksum_at = size - 1;

  if (changes & INNER_ZERO)
    body[1] = 0;
  if (changes & INNER_LONG)
    body[2] = 1;
  if (changes & INNER_SHORT)
    {
      body[1]--;
      checksum_at--;
    }
  /* These other commands give a genuine 0x88 checksum on the otherwise
   * intact examples. The alternate ACK echo gives a genuine zero. */
  if (changes & WRONG_COMMAND)
    body[0] = packet == ACK_PACKET ? 0x70 : 0x85;
  if (changes & WRONG_ECHO)
    body[GOODIX_WIRE_COMMAND_HEADER_SIZE] = 0xf0;
  if (changes & WRONG_FLAGS)
    body[GOODIX_WIRE_COMMAND_HEADER_SIZE + 1] = flags;

  body[checksum_at] = goodix_wire_checksum (body, checksum_at);
  if (changes == WRONG_COMMAND || (changes == WRONG_FLAGS && flags == 0xc7))
    g_assert_cmpuint (body[checksum_at], ==, GOODIX_WIRE_NULL_CHECKSUM);
  if (changes == WRONG_ECHO || (changes == WRONG_FLAGS && flags == 0x4f))
    g_assert_cmpuint (body[checksum_at], ==, 0);
  if (changes & BAD_SUM)
    body[checksum_at] ^= 1;
  if (changes & ZERO_SUM)
    {
      g_assert_cmpuint (body[checksum_at], !=, 0);
      body[checksum_at] = 0;
    }
  if (changes & NULL_SUM)
    {
      g_assert_cmpuint (body[checksum_at], !=, GOODIX_WIRE_NULL_CHECKSUM);
      body[checksum_at] = GOODIX_WIRE_NULL_CHECKSUM;
      g_assert_true (goodix_wire_validate_command (body, size, TRUE, NULL));
    }
  if (changes == INNER_SHORT)
    {
      gsize len;
      g_assert_true (goodix_wire_validate_command (body, size, FALSE, &len));
      g_assert_cmpuint (len, ==, size - GOODIX_WIRE_COMMAND_OVERHEAD - 1);
    }
}

static void
fill_body (Packet packet, guint8 *body, guint size)
{
  guint8 data[22] = { [0] = 4, [1] = 1, [2] = 0x32, [16] = 4, [17] = 0x25 };
  guint8 cmd = 0xae;
  guint data_size = sizeof data;
  gboolean damage_checksum = FALSE;
  if (sim.fault == DOCUMENTED_VERSION && (packet == ACK_PACKET || packet == VERSION_PACKET))
    {
      /* goodix51c0_spi-reversing, 6fbad93d, PROTOCOL.md lines 248-291.
       * Use the published inner packets directly, including their checksums. */
      static const guint8 ack[] = { 0xb0, 0x03, 0x00, 0xa8, 0x07, 0x48 };
      static const guint8 version[] = {
        0xa8, 0x17, 0x00, 0x47, 0x46, 0x5f, 0x48, 0x43, 0x34, 0x36, 0x30, 0x53, 0x45,
        0x43, 0x5f, 0x41, 0x50, 0x50, 0x5f, 0x31, 0x34, 0x32, 0x31, 0x30, 0x00, 0x68,
      };
      g_assert_cmpuint (size, ==, packet == ACK_PACKET ? sizeof ack : sizeof version);
      memcpy (body, packet == ACK_PACKET ? ack : version, size);
      return;
    }

  if (packet == ACK_PACKET)
    {
      cmd = 0xb0;
      data_size = 2;
      data[0] = 0xa8;
      data[1] = sim.fault == SHORT_ACK ? 0xff : 0x07;
    }
  else if (packet == VERSION_PACKET)
    {
      cmd = 0xa8;
      memcpy (data, "GF_HC460SEC_APP_14213", sizeof data);
      if (sim.fault == DIFFERENT_VERSION)
        memcpy (data + 16, "00002", 5);
      if (sim.fault == VERSION_FAMILY)
        data[0] = 'H';
      if (sim.fault == VERSION_DIGIT)
        data[20] = 'A';
      if (sim.fault == VERSION_NUL)
        data[21] = '!';
    }
  else
    {
      gboolean pre = packet == PRE_STATE;
      gboolean empty = pre ? sim.fault == PRE_EMPTY : sim.fault == STATE_LOST;
      data[3] = 4;
      data[5] = 0x86;
      data[7] = 5;
      data[10] = 7;
      data[11] = 8;
      data[14] = 2;
      if (empty || (pre && sim.fault == PRE_NO_FLAG))
        data[1] = 0;
      if (empty || (pre && sim.fault == PRE_NO_COUNT))
        data[2] = 0x30;
      if (sim.fault == (pre ? PRE_NEW_LAYOUT : POST_NEW_LAYOUT))
        data[0] = 5;
      damage_checksum = sim.fault == (pre ? PRE_BAD_SUM : POST_BAD_SUM);
    }
  g_assert_true (goodix_wire_encode_command (cmd, data, data_size, body, size, NULL));
  if ((packet == ACK_PACKET && sim.fault == ACK_FIELDS) ||
      (packet == VERSION_PACKET && sim.fault == REPLY_FIELDS))
    change_command (packet, body, size, sim.changes, sim.replacement_flags);
  if (damage_checksum)
    body[size - 1] ^= 1;
}

int
__wrap_ioctl (int fd, unsigned long request, ...)
{
  va_list args;
  va_start (args, request);
  struct spi_ioc_transfer *xfer = va_arg (args, struct spi_ioc_transfer *);
  va_end (args);
  guint8 *rx = (guint8 *) (uintptr_t) xfer->rx_buf;
  const guint8 *tx = (const guint8 *) (uintptr_t) xfer->tx_buf;
  Packet packet = sim.pending;
  guint size = packet == ACK_PACKET ? 6 : 26;

  version_bus_step ("read", xfer->len);
  g_assert_cmpint (fd, ==, sim.dev.spi_fd);
  g_assert_cmpuint (request, ==, SPI_IOC_MESSAGE (1));
  g_assert_cmpuint (sim.normal->len, ==, 0);
  g_assert_true (packet != NO_PACKET && irq_high ());
  g_assert_cmpuint (xfer->len, ==, sim.read_header ? size : 4);
  for (guint i = 0; i < xfer->len; i++)
    g_assert_cmpuint (tx[i], ==, 0xff);
  sim.reads++;
  if (!sim.read_header)
    {
      guint8 outer = 0xa0;
      if (packet == ACK_PACKET && sim.fault == ACK_OUTER_TYPE)
        outer = 0xb0;
      if ((packet == ACK_PACKET && sim.fault == ACK_OUTER_SIZE) ||
          (packet == VERSION_PACKET && sim.fault == VERSION_SIZE))
        size = 65535;
      goodix_wire_encode_outer_header (outer, size, rx);
      if (packet == ACK_PACKET && sim.fault == ACK_OUTER_CHECKSUM)
        rx[3] ^= 1;
      sim.read_header = TRUE;
      if ((packet == ACK_PACKET && sim.fault == DEADLINE_AT_ACK) ||
          (packet == POST_STATE && sim.fault == DEADLINE_AT_POST))
        sim.now = sim.start + 200000;
      if (packet == ACK_PACKET && sim.fault == CANCEL_AT_ACK)
        g_cancellable_cancel (sim.dev.action_cancellable);
    }
  else
    {
      fill_body (packet, rx, size);
      if ((packet == ACK_PACKET && sim.fault == SHORT_ACK) ||
          (packet == VERSION_PACKET && sim.fault == SHORT_VERSION) ||
          (packet == POST_STATE && sim.fault == POST_SHORT_READ))
        return (int) xfer->len - 1;
      sim.read_header = FALSE;
      /* The simulated IRQ stays high across ACK and version unless a case
       * overrides it. The public wire example does not record IRQ levels. */
      sim.pending = packet == ACK_PACKET ? VERSION_PACKET : NO_PACKET;
      sim.release_at = sim.now + 3500;
      if ((packet == PRE_STATE && sim.fault == STILL_HIGH) ||
          (packet == VERSION_PACKET && sim.fault == VERSION_STILL_HIGH))
        sim.release_at = G_MAXINT64;
    }
  return (int) xfer->len;
}

/* Once the production code reaches the normal drain, it must recover through
 * its original GPIO reset. Draining host-side edges does not clear an unread
 * sensor reply or a partially written command in this model. */
static void
fake_irq_drain (struct gpiod_line_request *irq, struct gpiod_edge_event_buffer *events)
{
  g_assert_true (irq == sim.dev.irq_req && events == sim.dev.irq_events);
  if (!sim.normal->len)
    g_assert_cmpint (sim.now - sim.start, <=, 200000);
  normal_step ("drain");
}

static gboolean
fake_reset_pulse (struct gpiod_chip *chip, guint offset, GError **error)
{
  g_assert_true (chip == sim.dev.gpio_chip);
  g_assert_cmpuint (offset, ==, sim.dev.reset_offset);
  normal_step ("reset");
  if (sim.fault == RESET_FAIL)
    {
      g_set_error_literal (error, G_IO_ERROR, G_IO_ERROR_FAILED, "test reset");
      return FALSE;
    }
  sim.partial_write = sim.read_header = FALSE;
  sim.pending = NO_PACKET;
  sim.release_at = 0;
  return TRUE;
}

static gboolean
fake_irq_wait (struct gpiod_line_request *irq, struct gpiod_edge_event_buffer *events,
               gboolean high, guint offset, guint timeout, const char *label, GError **error)
{
  g_assert_true (irq == sim.dev.irq_req && events == sim.dev.irq_events);
  g_assert_cmpuint (offset, ==, sim.dev.irq_offset);
  g_assert_cmpuint (timeout, ==, 3 * G_USEC_PER_SEC);
  g_assert_cmpstr (label, ==, high ? "boot-rise" : "boot-fall");
  normal_step (high ? "rise" : "fall");
  if (sim.fault == (high ? RISE_FAIL : FALL_FAIL))
    {
      g_set_error_literal (error, G_IO_ERROR, G_IO_ERROR_TIMED_OUT, label);
      return FALSE;
    }
  return TRUE;
}

static gboolean
fake_cmd_no_ack (FakeBus *bus, const guint8 *payload, gsize len, const char *label, GError **error)
{
  static const guint8 ordinary[] = { 0xd5, 3, 0, 0, 0, 0xd3 };
  g_assert_true (bus->dev == &sim.dev && bus->irq_req == sim.dev.irq_req);
  g_assert_true (bus->irq_events == sim.dev.irq_events);
  g_assert_cmpuint (bus->irq_offset, ==, sim.dev.irq_offset);
  g_assert_cmpint (bus->spi_fd, ==, sim.dev.spi_fd);
  g_assert_cmpmem (payload, len, ordinary, sizeof ordinary);
  g_assert_cmpstr (label, ==, "force-unlock-tls");
  g_assert_false (sim.partial_write || sim.read_header || sim.pending != NO_PACKET);
  normal_step ("d5");
  if (sim.fault == CANCEL_D5)
    g_cancellable_cancel (sim.dev.action_cancellable);
  if (sim.fail_d5)
    {
      g_set_error_literal (error, G_IO_ERROR, G_IO_ERROR_CLOSED, "test d5");
      return FALSE;
    }
  return TRUE;
}

static void
fake_irq_poll_set_fd (int fd)
{
  g_assert_cmpint (fd, ==, sim.dev.spi_fd);
  normal_step ("owner");
}

/* Every tested cleanup precedes listener and session creation. */
static void
fake_listener_free (gpointer listener G_GNUC_UNUSED)
{
  g_assert_not_reached ();
}

static void
fake_tls_free (gpointer session G_GNUC_UNUSED)
{
  g_assert_not_reached ();
}

#include "real-boot-probe.inc"

static void
record_message (const char *domain, GLogLevelFlags level, const char *message, gpointer user)
{
  /* The simulated pre-state IRQ drops after 3.5 ms. All modes must have
   * completed exactly this exchange when logging each field/version event
   * and again immediately before falling back to the normal reset. */
#define ACK_BUS " irq sleep1000 irq sleep1000 irq sleep1000 irq sleep1000 irq" \
                " irq sleep1000 irq write4 sleep10000 irq write8 sleep10000" \
                " sleep1000 irq write4 sleep10000 irq write6 irq read4 sleep1500 read6"
  if (sim.version_bus && sim.messages->len)
    g_assert_cmpstr (sim.version_bus->str, ==, sim.fault == ACK_FIELDS ? ACK_BUS :
                     ACK_BUS " irq read4 sleep1500 read26");
#undef ACK_BUS
  (void) domain;
  (void) user;
  g_assert_cmpuint (level, ==, G_LOG_LEVEL_MESSAGE);
  if (sim.in_cleanup)
    g_assert_cmpstr (sim.normal->str, ==, "owner drain");
  else
    g_assert_cmpuint (sim.normal->len, ==, 0);
  g_ptr_array_add (sim.messages, g_strdup (message));
  if (!strcmp (message, "mrgf-boot-v3 version=ok"))
    {
      sim.version_ok = TRUE;
      if (sim.fault == CANCEL_AFTER_VERSION)
        g_cancellable_cancel (sim.dev.action_cancellable);
    }
  /* Original transport errors must win when a cancellation is already pending. */
  if (!strcmp (message, "mrgf-boot-v1 stage=before-reset") &&
      (sim.fault == RESET_FAIL || sim.fault == RISE_FAIL ||
       sim.fault == FALL_FAIL || sim.fail_d5))
    g_cancellable_cancel (sim.dev.action_cancellable);
}

static void
expect_diagnostics (const Case *test, gboolean phases)
{
  const char *names[] = { "pre", "check", "version", "after-version" };
  const char *values[] = { test->pre, phases ? test->check : NULL, test->version, test->after };
  guint count = 0;
  if (!phases && (g_strcmp0 (test->version, "ack-invalid") == 0 ||
                  g_strcmp0 (test->version, "irq-low") == 0 ||
                  g_strcmp0 (test->version, "reply-invalid") == 0))
    values[2] = "invalid";
  for (guint i = 0; i < G_N_ELEMENTS (names); i++)
    if (values[i])
      {
        guint version = test->fault == V2_CLEANUP ? 2 : 3;
        g_autofree char *expected = g_strdup_printf ("mrgf-boot-v%u %s=%s", version, names[i], values[i]);
        g_assert_cmpuint (count, <, sim.messages->len);
        g_assert_cmpstr (g_ptr_array_index (sim.messages, count++), ==, expected);
      }
  g_assert_cmpuint (sim.messages->len, ==, count + 1);
  g_assert_cmpstr (g_ptr_array_index (sim.messages, count), ==, "mrgf-boot-v1 stage=before-reset");
  g_assert_cmpuint (sim.writes, ==, test->writes);
  g_assert_cmpuint (sim.reads, ==, test->reads);
}

static void
cleanup_before_verify (Fault fault)
{
  struct gpiod_chip *chip = sim.dev.gpio_chip;
  sim.in_cleanup = TRUE;
  sim.dev.action = FPI_DEVICE_ACTION_OPEN;
  g_cancellable_cancel (sim.dev.action_cancellable);
  if (fault == CLEANUP_NO_GPIO)
    sim.dev.gpio_chip = NULL;
  RUN_SESSION_DEACTIVATE (&sim.dev);
  g_assert_cmpstr (sim.normal->str, ==, fault == CLEANUP_NO_GPIO ?
                   "owner drain" : "owner drain reset cleanup-settle drain");
  g_assert_cmpuint (sim.messages->len, ==, fault == CLEANUP_FIRST ? 1 : 0);
  if (fault == CLEANUP_FIRST)
    g_assert_cmpstr (g_ptr_array_index (sim.messages, 0), ==, "mrgf-boot-v3 pre=operation");
  g_assert_cmpuint (sim.reads + sim.writes + sim.model_reads, ==, 0);
  sim.dev.gpio_chip = chip;
  sim.dev.action = VERIFY;
  sim.in_cleanup = FALSE;
  sim.start = sim.now;
  g_string_truncate (sim.normal, 0);
  /* Legacy modes deliberately retain a pending cancellation to test their
   * original return value after D5. The v3 cases start a fresh action. */
  if (fault != V1_CLEANUP && fault != V2_CLEANUP)
    g_cancellable_reset (sim.dev.action_cancellable);
}

static void
run_case (const Case *test, gboolean phases, gboolean fail_d5)
{
  static const char success_trace[] = "drain reset rise fall settle drain d5";
  const char *trace = success_trace;
  g_autoptr(GError) error = NULL;
  g_autoptr(GCancellable) cancellable = g_cancellable_new ();
  g_autoptr(GString) version_bus = test->check ? g_string_new (NULL) : NULL;
  sim.dev = (FakeDevice) {
    .spi_fd = 42341, .irq_req = (struct gpiod_line_request *) &sim,
    .irq_events = (struct gpiod_edge_event_buffer *) &sim.reads,
    .gpio_chip = (struct gpiod_chip *) &sim.writes, .irq_offset = 53, .reset_offset = 24,
    .action = test->action, .action_cancellable = cancellable,
  };
  sim.start = sim.now = test->fault == LATE ? 90 * G_USEC_PER_SEC : G_USEC_PER_SEC;
  sim.normal = g_string_new (NULL);
  sim.version_bus = version_bus;
  sim.messages = g_ptr_array_new_with_free_func (g_free);
  sim.fault = test->fault;
  sim.changes = test->changes;
  sim.replacement_flags = test->replacement_flags;
  sim.fail_d5 = fail_d5 || test->fault == D5_FAIL;
  if (test->fault == CANCEL_INITIAL)
    g_cancellable_cancel (cancellable);
  g_setenv ("MRGF_BOOT_STATUS", "1", TRUE);
  if (test->fault == V1_CLEANUP)
    g_unsetenv ("MRGF_BOOT_BEFORE_RESET");
  else
    g_setenv ("MRGF_BOOT_BEFORE_RESET", test->fault == V2_CLEANUP ? "1" : "version", TRUE);
  guint handler = g_log_set_handler (NULL, G_LOG_LEVEL_MESSAGE, record_message, NULL);
  if (test->fault == CLEANUP_FIRST || test->fault == CLEANUP_NO_GPIO ||
      test->fault == V1_CLEANUP || test->fault == V2_CLEANUP)
    cleanup_before_verify (test->fault);
  gboolean ok = RUN_BOOT_PROBE (&sim.dev, &error);
  expect_diagnostics (test, phases);
  if (test->fault == RESET_FAIL)
    {
      trace = "drain reset";
      g_assert_error (error, G_IO_ERROR, G_IO_ERROR_FAILED);
    }
  else if (test->fault == RISE_FAIL || test->fault == FALL_FAIL)
    {
      trace = test->fault == RISE_FAIL ? "drain reset rise" : "drain reset rise fall";
      g_assert_error (error, G_IO_ERROR, G_IO_ERROR_TIMED_OUT);
    }
  else if (sim.fail_d5)
    g_assert_error (error, G_IO_ERROR, G_IO_ERROR_CLOSED);
  else if (test->fault == CANCEL_INITIAL || test->fault == CANCEL_AT_ACK ||
           test->fault == CANCEL_AFTER_VERSION || test->fault == CANCEL_D5)
    {
      g_assert_error (error, G_IO_ERROR, G_IO_ERROR_CANCELLED);
      g_assert_true (sim.dev.session_desynced);
    }
  else
    g_assert_no_error (error);
  g_assert_cmpint (ok, ==, error == NULL);
  g_assert_cmpstr (sim.normal->str, ==, trace);

  /* Run another verification on the same process and device. */
  g_clear_error (&error);
  g_cancellable_reset (cancellable);
  g_ptr_array_set_size (sim.messages, 0);
  g_string_truncate (sim.normal, 0);
  sim.dev.action = VERIFY;
  sim.fault = OK;
  sim.fail_d5 = FALSE;
  sim.start = sim.now;
  guint model_reads = sim.model_reads, polls = sim.polls;
  g_assert_true (RUN_BOOT_PROBE (&sim.dev, &error));
  g_assert_no_error (error);
  g_assert_cmpstr (sim.normal->str, ==, success_trace);
  g_assert_cmpuint (sim.messages->len, ==, 1);
  g_assert_cmpstr (g_ptr_array_index (sim.messages, 0), ==, "mrgf-boot-v1 state=interrupted");
  g_assert_cmpuint (sim.model_reads, ==, model_reads);
  g_assert_cmpuint (sim.polls, ==, polls);
  g_assert_cmpuint (sim.writes, ==, test->writes);
  g_assert_cmpuint (sim.reads, ==, test->reads);
  g_log_remove_handler (NULL, handler);
  g_ptr_array_unref (sim.messages);
  g_string_free (sim.normal, TRUE);
}

int
main (int argc, char **argv)
{
  if (argc == 2 && strcmp (argv[1], "--list") == 0)
    {
      for (guint i = 0; i < G_N_ELEMENTS (cases); i++)
        g_print ("%s\n", cases[i].name);
      return 0;
    }
  g_assert_true (argc == 3 || argc == 4);
  gboolean phases = strcmp (argv[1], "version-phases") == 0 ||
                    strcmp (argv[1], "pov-counters") == 0 ||
                    strcmp (argv[1], "ack-flags") == 0;
  g_assert_true (phases || strcmp (argv[1], "default") == 0);
  if (argc == 4)
    g_assert_cmpstr (argv[3], ==, "--fail-d5");
  for (guint i = 0; i < G_N_ELEMENTS (cases); i++)
    if (strcmp (cases[i].name, argv[2]) == 0)
      {
        run_case (&cases[i], phases, argc == 4);
        return 0;
      }
  g_error ("Unknown test case %s", argv[2]);
}
