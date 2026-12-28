/*
 * amalgame-ev-ocpi — small C helpers for the Amalgame sources (clock,
 * date-time parsing, base64, random tokens, UTF-8 length) and the
 * generated OCPI data model. The OCPI logic itself is in the .am files.
 */
#ifndef AMALGAME_EV_OCPI_H
#define AMALGAME_EV_OCPI_H

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <errno.h>
#include <pthread.h>
#ifndef _WIN32
#include <fcntl.h>
#include <unistd.h>
#endif

#include "Amalgame_Ev_Ocpi_Model.h"

/* Wall clock as OCPI DateTime (RFC 3339, UTC, seconds): 2026-12-26T10:00:00Z */
static inline char* amocpi_now_iso(void) {
    time_t secs = time(NULL);
    struct tm tmv;
#ifdef _WIN32
    gmtime_s(&tmv, &secs);
#else
    gmtime_r(&secs, &tmv);
#endif
    char* b = (char*) GC_MALLOC_ATOMIC(32);
    snprintf(b, 32, "%04d-%02d-%02dT%02d:%02d:%02dZ",
             tmv.tm_year + 1900, tmv.tm_mon + 1, tmv.tm_mday,
             tmv.tm_hour, tmv.tm_min, tmv.tm_sec);
    return b;
}

static inline char* amocpi_iso_of(int64_t secs) {
    time_t t = (time_t) secs;
    struct tm tmv;
#ifdef _WIN32
    gmtime_s(&tmv, &t);
#else
    gmtime_r(&t, &tmv);
#endif
    char* b = (char*) GC_MALLOC_ATOMIC(32);
    snprintf(b, 32, "%04d-%02d-%02dT%02d:%02d:%02dZ",
             tmv.tm_year + 1900, tmv.tm_mon + 1, tmv.tm_mday,
             tmv.tm_hour, tmv.tm_min, tmv.tm_sec);
    return b;
}

static inline int64_t amocpi_mono_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t) ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static inline int amocpi_digits(const char* s, int n, int* out) {
    int v = 0;
    for (int i = 0; i < n; i++) {
        if (s[i] < '0' || s[i] > '9') return 0;
        v = v * 10 + (s[i] - '0');
    }
    *out = v;
    return 1;
}

/* Days from 1970-01-01 to y-m-d (proleptic Gregorian). */
static inline int64_t amocpi_days(int64_t y, int m, int d) {
    y -= m <= 2;
    int64_t era = (y >= 0 ? y : y - 399) / 400;
    int64_t yoe = y - era * 400;
    int64_t doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
    int64_t doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    return era * 146097 + doe - 719468;
}

/* OCPI DateTime "YYYY-MM-DDThh:mm:ss[.fff][Z|+hh:mm]" -> seconds since
 * the epoch (UTC). OCPI 2.1.1 allowed the zone to be left out (UTC
 * assumed). -1 when the text is not a date-time. */
static inline int64_t amocpi_parse_time(const char* s) {
    if (s == NULL) return -1;
    size_t n = strlen(s);
    if (n < 19) return -1;
    int y, mo, d, h, mi, se;
    if (!amocpi_digits(s, 4, &y) || s[4] != '-' || !amocpi_digits(s + 5, 2, &mo) || s[7] != '-'
        || !amocpi_digits(s + 8, 2, &d) || (s[10] != 'T' && s[10] != 't' && s[10] != ' ')
        || !amocpi_digits(s + 11, 2, &h) || s[13] != ':' || !amocpi_digits(s + 14, 2, &mi)
        || s[16] != ':' || !amocpi_digits(s + 17, 2, &se)) return -1;
    if (mo < 1 || mo > 12 || d < 1 || d > 31 || h > 23 || mi > 59 || se > 60) return -1;
    size_t i = 19;
    if (i < n && s[i] == '.') {
        i++;
        size_t f = i;
        while (i < n && s[i] >= '0' && s[i] <= '9') i++;
        if (i == f) return -1;
    }
    int64_t off = 0;
    if (i < n) {
        if ((s[i] == 'Z' || s[i] == 'z') && i + 1 == n) {
            i++;
        } else if ((s[i] == '+' || s[i] == '-') && i + 6 == n && s[i + 3] == ':') {
            int oh, om;
            if (!amocpi_digits(s + i + 1, 2, &oh) || !amocpi_digits(s + i + 4, 2, &om)) return -1;
            off = (int64_t)(oh * 3600 + om * 60) * (s[i] == '+' ? 1 : -1);
            i = n;
        } else {
            return -1;
        }
    }
    return amocpi_days(y, mo, d) * 86400 + h * 3600 + mi * 60 + se - off;
}

/* Number of code points of a UTF-8 string. */
static inline int64_t amocpi_utf8_len(const char* s) {
    int64_t n = 0;
    if (s == NULL) return 0;
    for (const unsigned char* p = (const unsigned char*) s; *p; p++)
        if ((*p & 0xC0) != 0x80) n++;
    return n;
}

/* ── base64 (RFC 4648, with padding) ────────────────────────────── */
static const char amocpi_b64[] =
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

static inline char* amocpi_base64_encode(const char* s) {
    if (s == NULL) s = "";
    size_t n = strlen(s);
    char* out = (char*) GC_MALLOC_ATOMIC(4 * ((n + 2) / 3) + 1);
    size_t o = 0;
    const unsigned char* p = (const unsigned char*) s;
    for (size_t i = 0; i < n; i += 3) {
        uint32_t v = (uint32_t) p[i] << 16;
        if (i + 1 < n) v |= (uint32_t) p[i + 1] << 8;
        if (i + 2 < n) v |= p[i + 2];
        out[o++] = amocpi_b64[(v >> 18) & 63];
        out[o++] = amocpi_b64[(v >> 12) & 63];
        out[o++] = i + 1 < n ? amocpi_b64[(v >> 6) & 63] : '=';
        out[o++] = i + 2 < n ? amocpi_b64[v & 63] : '=';
    }
    out[o] = 0;
    return out;
}

static inline int amocpi_b64_val(int c) {
    if (c >= 'A' && c <= 'Z') return c - 'A';
    if (c >= 'a' && c <= 'z') return c - 'a' + 26;
    if (c >= '0' && c <= '9') return c - '0' + 52;
    if (c == '+' || c == '-') return 62;
    if (c == '/' || c == '_') return 63;
    return -1;
}

/* Decodes standard or URL-safe base64, padding optional. NULL when the
 * text is not base64 or decodes to something with a NUL or a control
 * character (a token is printable text). */
static inline char* amocpi_base64_decode(const char* s) {
    if (s == NULL) return NULL;
    size_t n = strlen(s);
    while (n > 0 && s[n - 1] == '=') n--;
    if (n == 0 || n % 4 == 1) return NULL;
    char* out = (char*) GC_MALLOC_ATOMIC(n * 3 / 4 + 2);
    size_t o = 0;
    uint32_t acc = 0;
    int bits = 0;
    for (size_t i = 0; i < n; i++) {
        int v = amocpi_b64_val((unsigned char) s[i]);
        if (v < 0) return NULL;
        acc = (acc << 6) | (uint32_t) v;
        bits += 6;
        if (bits >= 8) {
            bits -= 8;
            unsigned char c = (unsigned char)((acc >> bits) & 0xFF);
            if (c < 0x20 || c == 0x7F) return NULL;
            out[o++] = (char) c;
        }
    }
    out[o] = 0;
    return out;
}

/* Random token / id: a UUID v4 (36 characters, within every OCPI limit). */
static inline char* amocpi_uuid(void) {
    unsigned char r[16];
    int got = 0;
#ifndef _WIN32
    int fd = open("/dev/urandom", O_RDONLY);
    if (fd >= 0) { got = read(fd, r, sizeof r) == (ssize_t) sizeof r; close(fd); }
#endif
    if (!got) {
        static uint64_t x = 0;
        if (x == 0) x = (uint64_t) time(NULL) * 2654435761u ^ (uint64_t)(uintptr_t) &got;
        for (int i = 0; i < 16; i++) { x ^= x << 13; x ^= x >> 7; x ^= x << 17; r[i] = (unsigned char) x; }
    }
    r[6] = (r[6] & 0x0F) | 0x40;
    r[8] = (r[8] & 0x3F) | 0x80;
    char* b = (char*) GC_MALLOC_ATOMIC(40);
    snprintf(b, 40, "%02x%02x%02x%02x-%02x%02x-%02x%02x-%02x%02x-%02x%02x%02x%02x%02x%02x",
             r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8], r[9], r[10], r[11], r[12], r[13], r[14], r[15]);
    return b;
}

/* ── parsed model tables, one per version, parsed on first use ──── */
__attribute__((weak)) void* amocpi_tables[3];
static inline void* amocpi_table_get(int64_t k) { return (k >= 0 && k < 3) ? amocpi_tables[k] : NULL; }
static inline void amocpi_table_set(int64_t k, void* t) { if (k >= 0 && k < 3) amocpi_tables[k] = t; }

/* ── a process-wide lock for the in-memory store and the party list ─ */
__attribute__((weak)) pthread_mutex_t amocpi_lock_m = PTHREAD_MUTEX_INITIALIZER;
static inline void amocpi_lock(void) { pthread_mutex_lock(&amocpi_lock_m); }
static inline void amocpi_unlock(void) { pthread_mutex_unlock(&amocpi_lock_m); }

/* The whole delay: nanosleep returns early on a signal (the garbage
 * collector stops the threads with signals), sleep the rest. */
static inline void amocpi_sleep_ms(int64_t ms) {
    struct timespec ts = { (time_t)(ms / 1000), (long)((ms % 1000) * 1000000) };
    struct timespec rem;
    while (nanosleep(&ts, &rem) != 0 && errno == EINTR) { ts = rem; }
}

#endif
