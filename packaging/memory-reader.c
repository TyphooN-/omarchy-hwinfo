/* SPDX-License-Identifier: GPL-3.0-only */
/* Publish the active DDR4 timings of a Xeon E5 v4 memory controller, and whether
 * its data scrambler is on.
 *
 * Linux shows PCI configuration space beyond the first 64 bytes only through a file
 * that was opened with CAP_SYS_ADMIN. systemd opens the fixed list in the service unit
 * read-only and passes it here, so this process runs without any capability. It reads
 * the registers named below, on the devices named below, and never writes one.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <linux/magic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/statfs.h>
#include <unistd.h>

#include "record.h"

#define FIRST_FD 3  /* Where systemd starts to pass files, see sd_listen_fds(3). */
#define MAX_FILES 64
#define INTEL 0x8086
/* The scrambler seed is in the next register. It is neither read nor published. */
#define SCRAMBLING_REGISTER 0x1e0
#define LENGTH(array) (sizeof(array) / sizeof((array)[0]))

/* One PCI function for each memory channel: four on each of up to two controllers. */
static const uint16_t timing_devices[] = {0x6fb0, 0x6fb1, 0x6fb4, 0x6fb5, 0x6fd0, 0x6fd1, 0x6fd4, 0x6fd5};
/* The same channels again. These functions describe the module in each slot. */
static const uint16_t module_devices[] = {0x6faa, 0x6fab, 0x6fac, 0x6fad, 0x6f6a, 0x6f6b, 0x6f6c, 0x6f6d};
static const uint16_t scrambling_devices[] = {0x6fb2, 0x6fb3, 0x6fd2, 0x6fd3};
/* The clients decode these in the same order. */
static const uint16_t timing_registers[] = {0x200, 0x204, 0x208, 0x20c, 0x214, 0x218, 0x220, 0x22c,
                                            0x23c, 0x298, 0x2a0};
static const uint16_t module_registers[] = {0x80, 0x84, 0x88};

struct function {
    unsigned bus;
    uint16_t device;
    uint32_t registers[LENGTH(timing_registers)];
};

static bool contains(const uint16_t *list, size_t count, uint16_t value)
{
    for (size_t i = 0; i < count; ++i)
        if (list[i] == value)
            return true;
    return false;
}

static bool readonly_sysfs_file(int fd)
{
    struct stat info;
    struct statfs fs;
    int flags = fcntl(fd, F_GETFL);
    return flags >= 0 && (flags & O_ACCMODE) == O_RDONLY && fstat(fd, &info) == 0 && S_ISREG(info.st_mode) &&
           fstatfs(fd, &fs) == 0 && fs.f_type == SYSFS_MAGIC;
}

static bool read_register(int fd, uint16_t offset, uint32_t *value)
{
    uint8_t raw[4];
    if (pread(fd, raw, sizeof raw, offset) != (ssize_t)sizeof raw)
        return false;
    *value = (uint32_t)raw[0] | (uint32_t)raw[1] << 8 | (uint32_t)raw[2] << 16 | (uint32_t)raw[3] << 24;
    return true;
}

static bool read_registers(int fd, const uint16_t *offsets, size_t count, struct function *function)
{
    for (size_t i = 0; i < count; ++i)
        if (!read_register(fd, offsets[i], &function->registers[i]))
            return false;
    return true;
}

static void write_functions(FILE *stream, const char *name, const struct function *functions, size_t count,
                            size_t registers)
{
    fprintf(stream, ",\"%s\":[", name);
    for (size_t i = 0; i < count; ++i) {
        fprintf(stream, "%s{\"bus\":%u,\"device\":\"%04x\",\"registers\":[", i ? "," : "", functions[i].bus,
                functions[i].device);
        for (size_t j = 0; j < registers; ++j)
            fprintf(stream, "%s%" PRIu32, j ? "," : "", functions[i].registers[j]);
        fputs("]}", stream);
    }
    fputc(']', stream);
}

static int hex_digit(char c)
{
    return c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : -1;
}

/* The unit names each file after its PCI bus, because a descriptor does not tell. */
static bool bus_name(const char *name, size_t length, unsigned *bus)
{
    int high = length == 2 ? hex_digit(name[0]) : -1;
    int low = length == 2 ? hex_digit(name[1]) : -1;
    if (high < 0 || low < 0)
        return false;
    *bus = (unsigned)(high << 4 | low);
    return true;
}

static int publish(int output, int count, const char *names)
{
    struct function channels[MAX_FILES], modules[MAX_FILES];
    unsigned scrambling[MAX_FILES];
    size_t n_channels = 0, n_modules = 0, n_scrambling = 0;
    for (int i = 0; i < count && names; ++i) {
        const char *name = names;
        size_t length = strcspn(name, ":");
        names = name[length] ? name + length + 1 : NULL;
        int fd = FIRST_FD + i;
        struct function function = {0};
        uint32_t id, flags;
        if (!bus_name(name, length, &function.bus) || !readonly_sysfs_file(fd) || !read_register(fd, 0, &id) ||
            (id & 0xffff) != INTEL)
            continue;
        function.device = (uint16_t)(id >> 16);
        if (contains(timing_devices, LENGTH(timing_devices), function.device)) {
            if (read_registers(fd, timing_registers, LENGTH(timing_registers), &function))
                channels[n_channels++] = function;
        } else if (contains(module_devices, LENGTH(module_devices), function.device)) {
            if (read_registers(fd, module_registers, LENGTH(module_registers), &function))
                modules[n_modules++] = function;
        } else if (contains(scrambling_devices, LENGTH(scrambling_devices), function.device)) {
            if (read_register(fd, SCRAMBLING_REGISTER, &flags))
                scrambling[n_scrambling++] = flags & 7;
        }
    }

    struct record record;
    int64_t sampled_ms = boot_millis();
    if (sampled_ms < 0 || !record_start(&record, output, ".memory.json.pending", "memory.json"))
        return 1;
    fprintf(record.stream, "{\"version\":1,\"sampled_ms\":%" PRId64, sampled_ms);
    write_functions(record.stream, "channels", channels, n_channels, LENGTH(timing_registers));
    write_functions(record.stream, "modules", modules, n_modules, LENGTH(module_registers));
    fputs(",\"scrambling\":[", record.stream);
    for (size_t i = 0; i < n_scrambling; ++i)
        fprintf(record.stream, "%s%u", i ? "," : "", scrambling[i]);
    fputs("]}\n", record.stream);
    return record_finish(&record);
}

static bool environment_number(const char *name, unsigned long *value)
{
    const char *text = getenv(name);
    if (!text || *text < '0' || *text > '9')
        return false;
    char *end;
    errno = 0;
    *value = strtoul(text, &end, 10);
    return errno == 0 && *end == '\0';
}

int main(int argc, char **argv)
{
    (void)argv;
    if (argc != 1)
        return 2;  /* Not an externally parameterized reader. */
    unsigned long pid, count;
    const char *names = getenv("LISTEN_FDNAMES");
    if (!environment_number("LISTEN_PID", &pid) || pid != (unsigned long)getpid() ||
        !environment_number("LISTEN_FDS", &count) || count > MAX_FILES || !names) {
        fputs("Memory reader requires the files that its service unit opens\n", stderr);
        return 1;
    }
    int output = open_output();
    if (output < 0) {
        fputs("Memory reader requires its private-writable runtime directory and service user\n", stderr);
        return 1;
    }
    int result = publish(output, (int)count, names);
    close(output);
    if (result)
        fputs("Memory reader could not publish its record\n", stderr);
    return result;
}
