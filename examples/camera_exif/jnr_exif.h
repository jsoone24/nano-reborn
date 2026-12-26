/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * jnr_exif.h: write the EXIF block of a camera photo. One header for C and C++, without other libraries.
 *
 * The block is a JPEG APP1 segment with a little-endian TIFF structure (CIPA DC-008, "Exif 2.31"). It goes directly after
 * the SOI marker. A field that is not known is left out: no field has a guessed value.
 */
#ifndef JNR_EXIF_H
#define JNR_EXIF_H

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

/* What the camera source knows about one frame. It also goes through a pipe as it is (jnrfdsink.c, gstjnrargus.c): both
 * ends are on the same computer and are built together. 0 means "not known" in each number. */
#define JNR_CAPTURE_MAGIC 0x31504a4eu
struct jnr_capture {
  uint32_t magic, size;        /* JNR_CAPTURE_MAGIC, sizeof(struct jnr_capture) */
  int64_t wall_us;             /* time of day when the program received the frame, microseconds since 1970 UTC */
  uint64_t sensor_ns;          /* sensor timestamp, nanoseconds; the clock is the driver's */
  uint64_t exposure_ns;        /* exposure time */
  uint32_t iso;                /* ISO value */
  float analog_gain, isp_gain; /* sensor analog gain, digital gain of the image processor */
  float lux;                   /* estimated scene brightness */
  char camera[64];             /* name of the camera */
};

/* bytes that jnr_exif_app1 can need */
#define JNR_EXIF_MAX 1024

static inline void jnr_capture_init(struct jnr_capture *c) {
  memset(c, 0, sizeof(*c));
  c->magic = JNR_CAPTURE_MAGIC;
  c->size = (uint32_t)sizeof(*c);
}

static inline int jnr_capture_valid(const struct jnr_capture *c) {
  return c->magic == JNR_CAPTURE_MAGIC && c->size == sizeof(*c) && memchr(c->camera, 0, sizeof(c->camera)) != NULL;
}

/* The markers before the image data. Returns 1 when the data begins as a JPEG file, and sets the size of the image (0 if
 * there is no frame header) and whether the file has an EXIF block already. */
static inline int jnr_jpeg_info(const uint8_t *p, size_t n, unsigned *width, unsigned *height, int *has_exif) {
  size_t i = 2;
  *width = *height = 0;
  *has_exif = 0;
  if (n < 4 || p[0] != 0xff || p[1] != 0xd8)
    return 0;
  while (i + 4 <= n && p[i] == 0xff) {
    unsigned m = p[i + 1], len;
    if (m == 0xff) { /* fill byte */
      i++;
      continue;
    }
    if (m == 0xda || m == 0xd9)
      break;
    len = (unsigned)p[i + 2] << 8 | p[i + 3];
    if (len < 2 || i + 2 + len > n)
      break;
    if (m == 0xe1 && len >= 8 && !memcmp(p + i + 4, "Exif\0\0", 6))
      *has_exif = 1;
    /* SOF0..SOF15 without DHT (c4), JPG (c8) and DAC (cc) */
    if (m >= 0xc0 && m <= 0xcf && m != 0xc4 && m != 0xc8 && m != 0xcc && len >= 7) {
      *height = (unsigned)p[i + 5] << 8 | p[i + 6];
      *width = (unsigned)p[i + 7] << 8 | p[i + 8];
    }
    i += 2 + len;
  }
  return 1;
}

/* ---- the TIFF structure: entries go to the directory, longer values to the area behind it */
struct jnr_tiff {
  uint8_t *b;     /* start of the TIFF header */
  size_t cap;     /* bytes of b */
  size_t ifd;     /* offset of the directory being written */
  size_t data;    /* offset of the next long value */
  unsigned count; /* entries so far */
  int bad;        /* no space */
};

static inline void jnr_le16(uint8_t *p, unsigned v) {
  p[0] = (uint8_t)v;
  p[1] = (uint8_t)(v >> 8);
}

static inline void jnr_le32(uint8_t *p, uint32_t v) {
  jnr_le16(p, v & 0xffff);
  jnr_le16(p + 2, v >> 16);
}

enum { JNR_ASCII = 2, JNR_SHORT = 3, JNR_LONG = 4, JNR_RATIONAL = 5, JNR_UNDEFINED = 7 };

static inline uint8_t *jnr_tiff_add(struct jnr_tiff *t, unsigned tag, unsigned type, uint32_t count, size_t bytes) {
  static uint8_t sink[JNR_EXIF_MAX];
  size_t at = t->ifd + 2 + 12 * (size_t)t->count;
  uint8_t *v;
  if (t->bad || at + 12 > t->cap || bytes > sizeof(sink)) {
    t->bad = 1;
    return sink;
  }
  jnr_le16(t->b + at, tag);
  jnr_le16(t->b + at + 2, type);
  jnr_le32(t->b + at + 4, count);
  t->count++;
  if (bytes <= 4)
    return t->b + at + 8;
  if (t->data + bytes + 1 > t->cap) {
    t->bad = 1;
    return sink;
  }
  jnr_le32(t->b + at + 8, (uint32_t)t->data);
  v = t->b + t->data;
  t->data += bytes + (bytes & 1); /* values begin on a word boundary */
  return v;
}

static inline void jnr_tiff_text(struct jnr_tiff *t, unsigned tag, const char *s) {
  size_t n = strlen(s) + 1;
  memcpy(jnr_tiff_add(t, tag, JNR_ASCII, (uint32_t)n, n), s, n);
}

static inline void jnr_tiff_short(struct jnr_tiff *t, unsigned tag, unsigned v) {
  jnr_le16(jnr_tiff_add(t, tag, JNR_SHORT, 1, 2), v);
}

static inline void jnr_tiff_long(struct jnr_tiff *t, unsigned tag, uint32_t v) {
  jnr_le32(jnr_tiff_add(t, tag, JNR_LONG, 1, 4), v);
}

static inline void jnr_tiff_rational(struct jnr_tiff *t, unsigned tag, uint32_t num, uint32_t den) {
  uint8_t *p = jnr_tiff_add(t, tag, JNR_RATIONAL, 1, 8);
  jnr_le32(p, num);
  jnr_le32(p + 4, den);
}

/* the printable ASCII characters of a name; others become '?'. Returns its length without spaces at the end */
static inline size_t jnr_ascii(char *to, size_t cap, const char *from) {
  size_t i = 0;
  for (; from && from[i] && i + 1 < cap; i++)
    to[i] = from[i] >= 32 && from[i] < 127 ? from[i] : '?';
  while (i && to[i - 1] == ' ')
    i--;
  to[i] = 0;
  return i;
}

/* Write the APP1 segment for one photo to out (JNR_EXIF_MAX bytes are enough) and return its size; 0 if cap is too small.
 *   c         what the camera source knows; NULL or unknown fields are left out
 *   host      name of the computer (HostComputer), NULL to leave it out
 *   software  name of the program that wrote the photo, NULL to leave it out
 *   width, height   size of the image, 0 to leave it out */
static inline size_t jnr_exif_app1(const struct jnr_capture *c, const char *host, const char *software, unsigned width,
                                   unsigned height, uint8_t *out, size_t cap) {
  enum { HEAD = 10, IFD0_MAX = 11, EXIF_MAX = 17 }; /* marker, length and "Exif\0\0"; the most entries of each directory */
  struct jnr_tiff t;
  char s[192], when[32] = "", zone[16] = "", fraction[8] = "";
  size_t exif_ptr, total;
  int have_time = c && c->wall_us > 0;
  if (cap < HEAD + 8 + 2 + 12 * IFD0_MAX + 4)
    return 0;
  memset(out, 0, cap);
  if (have_time) {
    time_t sec = (time_t)(c->wall_us / 1000000);
    struct tm tm;
    long off;
    if (localtime_r(&sec, &tm) && tm.tm_year + 1900 <= 9999) {
      strftime(when, sizeof(when), "%Y:%m:%d %H:%M:%S", &tm);
      off = tm.tm_gmtoff / 60;
      snprintf(zone, sizeof(zone), "%c%02d:%02d", off < 0 ? '-' : '+', (int)(labs(off) / 60 % 100), (int)(labs(off) % 60));
      snprintf(fraction, sizeof(fraction), "%03d", (int)(c->wall_us / 1000 % 1000));
    } else {
      have_time = 0;
    }
  }
  t.b = out + HEAD;
  t.cap = cap - HEAD;
  t.bad = 0;
  if (t.cap > 65535 - 8)
    t.cap = 65535 - 8;
  memcpy(t.b, "II\x2a\0", 4);
  jnr_le32(t.b + 4, 8);

  /* IFD0; tags in rising order */
  t.ifd = 8;
  t.count = 0;
  t.data = t.ifd + 2 + 12 * IFD0_MAX + 4;
  if (c && jnr_ascii(s, sizeof(s), c->camera))
    jnr_tiff_text(&t, 0x0110, s); /* Model */
  jnr_tiff_short(&t, 0x0112, 1);  /* Orientation: the pixels are upright, nvvidconv turns them */
  jnr_tiff_rational(&t, 0x011a, 72, 1); /* XResolution, YResolution: 72 when unknown (the standard) */
  jnr_tiff_rational(&t, 0x011b, 72, 1);
  jnr_tiff_short(&t, 0x0128, 2); /* ResolutionUnit: inch */
  if (software && jnr_ascii(s, sizeof(s), software))
    jnr_tiff_text(&t, 0x0131, s); /* Software */
  if (have_time)
    jnr_tiff_text(&t, 0x0132, when); /* DateTime */
  if (host && jnr_ascii(s, sizeof(s), host))
    jnr_tiff_text(&t, 0x013c, s); /* HostComputer */
  jnr_tiff_short(&t, 0x0213, 1);  /* YCbCrPositioning: centred, as in JFIF */
  exif_ptr = t.ifd + 2 + 12 * (size_t)t.count + 8;
  jnr_tiff_long(&t, 0x8769, 0); /* Exif IFD, filled in below */
  jnr_le16(t.b + t.ifd, t.count);

  /* Exif IFD */
  t.ifd = t.data;
  if (t.ifd + 2 + 12 * EXIF_MAX + 4 > t.cap)
    return 0;
  jnr_le32(t.b + exif_ptr, (uint32_t)t.ifd);
  t.count = 0;
  t.data = t.ifd + 2 + 12 * EXIF_MAX + 4;
  if (c && c->exposure_ns) { /* ExposureTime: 1/x s below one second when that is exact to 1 %, else microseconds */
    double us = (double)c->exposure_ns / 1000.0, inv = 1e6 / us, r = (double)(uint64_t)(inv + 0.5);
    if (r >= 1 && r < 4e9 && fabs(inv - r) <= 0.01 * inv)
      jnr_tiff_rational(&t, 0x829a, 1, (uint32_t)r);
    else if (us < 4e9)
      jnr_tiff_rational(&t, 0x829a, (uint32_t)(us + 0.5), 1000000);
  }
  if (c && c->iso) /* PhotographicSensitivity; 65535 also stands for higher values */
    jnr_tiff_short(&t, 0x8827, c->iso > 65535 ? 65535 : c->iso);
  memcpy(jnr_tiff_add(&t, 0x9000, JNR_UNDEFINED, 4, 4), "0231", 4); /* ExifVersion */
  if (have_time) {
    jnr_tiff_text(&t, 0x9003, when); /* DateTimeOriginal, DateTimeDigitized */
    jnr_tiff_text(&t, 0x9004, when);
    jnr_tiff_text(&t, 0x9010, zone); /* OffsetTime, OffsetTimeOriginal, OffsetTimeDigitized */
    jnr_tiff_text(&t, 0x9011, zone);
    jnr_tiff_text(&t, 0x9012, zone);
  }
  memcpy(jnr_tiff_add(&t, 0x9101, JNR_UNDEFINED, 4, 4), "\1\2\3\0", 4); /* ComponentsConfiguration: Y Cb Cr */
  if (c && (c->analog_gain > 0 || c->isp_gain > 0 || c->lux > 0 || c->sensor_ns)) {
    /* EXIF has no number field for these; UserComment is free text. The longest text has 8 + 55 + 59 +
     * 17 + 39 = 178 characters (a float has at most 39 digits before the point): it always fits in s. */
    int n = snprintf(s, sizeof(s), "ASCII%c%c%c", 0, 0, 0);
    if (c->analog_gain > 0)
      n += snprintf(s + n, sizeof(s) - (size_t)n, "AnalogGain=%.3f ", (double)c->analog_gain);
    if (c->isp_gain > 0)
      n += snprintf(s + n, sizeof(s) - (size_t)n, "IspDigitalGain=%.3f ", (double)c->isp_gain);
    if (c->lux > 0)
      n += snprintf(s + n, sizeof(s) - (size_t)n, "SceneLux=%.3g ", (double)c->lux);
    if (c->sensor_ns)
      n += snprintf(s + n, sizeof(s) - (size_t)n, "SensorTimestampNs=%llu ", (unsigned long long)c->sensor_ns);
    n--; /* the last space */
    memcpy(jnr_tiff_add(&t, 0x9286, JNR_UNDEFINED, (uint32_t)n, (size_t)n), s, (size_t)n);
  }
  if (have_time) {
    jnr_tiff_text(&t, 0x9290, fraction); /* SubSecTime, SubSecTimeOriginal, SubSecTimeDigitized */
    jnr_tiff_text(&t, 0x9291, fraction);
    jnr_tiff_text(&t, 0x9292, fraction);
  }
  memcpy(jnr_tiff_add(&t, 0xa000, JNR_UNDEFINED, 4, 4), "0100", 4); /* FlashpixVersion */
  jnr_tiff_short(&t, 0xa001, 0xffff);                               /* ColorSpace: not stated */
  if (width && height) {
    jnr_tiff_long(&t, 0xa002, width); /* PixelXDimension, PixelYDimension */
    jnr_tiff_long(&t, 0xa003, height);
  }
  jnr_le16(t.b + t.ifd, t.count);
  if (t.bad)
    return 0;

  total = HEAD + t.data;
  memcpy(out, "\xff\xe1", 2);
  out[2] = (uint8_t)((total - 2) >> 8);
  out[3] = (uint8_t)(total - 2);
  memcpy(out + 4, "Exif\0\0", 6);
  return total;
}

/* The board's name from the device tree, "" if there is none. */
static inline const char *jnr_board_name(char *to, size_t cap) {
  char b[128];
  size_t n = 0;
  FILE *f = fopen("/proc/device-tree/model", "rb");
  if (f) {
    n = fread(b, 1, sizeof(b) - 1, f);
    fclose(f);
  }
  b[n] = 0;
  jnr_ascii(to, cap, b);
  return to;
}

#endif
