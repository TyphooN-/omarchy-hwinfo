/* SPDX-License-Identifier: GPL-3.0-only */
/* Shared by the system readers: publish one complete JSON record at a time in
 * the runtime directory that systemd creates for their service account.
 */
#ifndef OMARCHY_HWINFO_RECORD_H
#define OMARCHY_HWINFO_RECORD_H

#include <errno.h>
#include <fcntl.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define OUTPUT_DIR "/run/omarchy-hwinfo"
#define DIRECTORY_FLAGS (O_RDONLY | O_NOFOLLOW | O_DIRECTORY | O_CLOEXEC)

struct record {
    FILE *stream;
    int output;
    const char *pending;
    const char *name;
};

static int64_t boot_millis(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_BOOTTIME, &ts) != 0)
        return -1;
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int open_output(void)
{
    int output = open(OUTPUT_DIR, DIRECTORY_FLAGS);
    struct stat info;
    if (output >= 0 && geteuid() != 0 && fstat(output, &info) == 0 &&
        info.st_uid == geteuid() && !(info.st_mode & 0022))
        return output;
    if (output >= 0)
        close(output);
    return -1;
}

static bool record_start(struct record *record, int output, const char *pending, const char *name)
{
    /* One systemd worker per record. A crash can leave only this service-owned temp name. */
    if (unlinkat(output, pending, 0) < 0 && errno != ENOENT)
        return false;
    int fd = openat(output, pending, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0)
        return false;
    FILE *stream = fdopen(fd, "w");
    if (!stream) {
        close(fd);
        unlinkat(output, pending, 0);
        return false;
    }
    *record = (struct record){.stream = stream, .output = output, .pending = pending, .name = name};
    return true;
}

static int record_finish(const struct record *record)
{
    FILE *stream = record->stream;
    bool written = fflush(stream) == 0 && !ferror(stream) && fchmod(fileno(stream), 0644) == 0;
    int closed = fclose(stream);
    if (!written || closed != 0 || renameat(record->output, record->pending, record->output, record->name) != 0) {
        unlinkat(record->output, record->pending, 0);
        return 1;
    }
    return 0;
}

#endif
