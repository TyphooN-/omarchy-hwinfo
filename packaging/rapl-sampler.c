/* SPDX-License-Identifier: GPL-3.0-only */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <linux/magic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/statfs.h>
#include <sys/statvfs.h>
#include <time.h>
#include <unistd.h>

#define POWERCAP_TREE "/sys/devices/virtual/powercap"
#define OUTPUT_DIR "/run/omarchy-hwinfo"
#define DIRECTORY_FLAGS (O_RDONLY | O_NOFOLLOW | O_DIRECTORY | O_CLOEXEC)
#define MAX_ZONES 32
#define MAX_DIRECTORY_ENTRIES 256
#define SAMPLE_MS 2000
#define MAX_INTERVAL_MS 4000
#define MAX_WATTS 10000

static const char *const controllers[] = {"intel-rapl", "intel-rapl-mmio", "intel-rapl-tpmi", "amd-rapl"};

struct zone {
    int fd;
    char id[32];
    char name[32];
    uint64_t energy;
    uint64_t top;
    int64_t start_ms;
};

static int64_t boot_millis(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_BOOTTIME, &ts) != 0)
        return -1;
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static bool read_line(int directory, const char *name, char *line, size_t size)
{
    int fd = openat(directory, name, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK);
    if (fd < 0)
        return false;
    struct stat info;
    ssize_t n = fstat(fd, &info) == 0 && S_ISREG(info.st_mode) ? read(fd, line, size) : -1;
    close(fd);
    if (n < 2 || (size_t)n >= size || line[n - 1] != '\n' || memchr(line, '\0', (size_t)n))
        return false;
    line[n - 1] = '\0';
    return true;
}

static bool read_number(int fd, const char *attribute, uint64_t *value)
{
    char line[32];
    uint64_t total = 0;
    if (!read_line(fd, attribute, line, sizeof line) || strlen(line) > 20)
        return false;
    for (const char *p = line; *p; ++p) {
        if (*p < '0' || *p > '9')
            return false;
        unsigned digit = (unsigned)(*p - '0');
        if (total > (UINT64_MAX - digit) / 10)
            return false;
        total = total * 10 + digit;
    }
    *value = total;
    return true;
}

static bool zone_id(const char *id, const char *controller)
{
    size_t prefix = strlen(controller);
    if (strncmp(id, controller, prefix) != 0 || id[prefix] != ':')
        return false;
    const char *hex = id + prefix + 1;
    size_t n = strspn(hex, "0123456789abcdef");
    return n > 0 && n <= 8 && hex[n] == '\0';
}

static bool package_name(const char *name)
{
    if (strncmp(name, "package-", 8) != 0)
        return false;
    const char *id = name + 8;
    size_t n = strspn(id, "0123456789");
    if (!n || n > 6)
        return false;
    if (id[n] == '\0')
        return true;
    const char *die = id + n;
    if (strncmp(die, "-die-", 5) != 0)
        return false;
    die += 5;
    n = strspn(die, "0123456789");
    return n > 0 && n <= 6 && die[n] == '\0';
}

static void close_zones(struct zone *zones, size_t count)
{
    for (size_t i = 0; i < count; ++i)
        close(zones[i].fd);
}

static size_t start_zones(int tree, struct zone zones[MAX_ZONES])
{
    size_t count = 0;
    for (size_t i = 0; i < sizeof controllers / sizeof controllers[0]; ++i) {
        int fd = openat(tree, controllers[i], DIRECTORY_FLAGS);
        if (fd < 0)
            continue;
        DIR *directory = fdopendir(fd);
        if (!directory) {
            close(fd);
            continue;
        }
        for (unsigned seen = 0; seen < MAX_DIRECTORY_ENTRIES; ++seen) {
            struct dirent *entry = readdir(directory);
            if (!entry)
                break;
            if (!zone_id(entry->d_name, controllers[i]))
                continue;
            struct zone zone = {.fd = openat(fd, entry->d_name, DIRECTORY_FLAGS)};
            if (zone.fd < 0)
                continue;
            if (!read_line(zone.fd, "name", zone.name, sizeof zone.name) || !package_name(zone.name) ||
                !read_number(zone.fd, "max_energy_range_uj", &zone.top) ||
                !read_number(zone.fd, "energy_uj", &zone.energy) || zone.energy >= zone.top ||
                (zone.start_ms = boot_millis()) < 0) {
                close(zone.fd);
                continue;
            }
            if (count == MAX_ZONES) {
                close(zone.fd);
                closedir(directory);
                close_zones(zones, count);
                return 0;
            }
            memcpy(zone.id, entry->d_name, strlen(entry->d_name) + 1);
            zones[count++] = zone;
        }
        closedir(directory);
    }
    return count;
}

static bool delta_deciwatts(uint64_t before, uint64_t after, uint64_t top, int64_t elapsed, unsigned *tenths)
{
    if (elapsed < SAMPLE_MS || elapsed > MAX_INTERVAL_MS || before >= top || after >= top)
        return false;
    uint64_t delta;
    if (after < before) {
        /* Distinguish likely wraps from resets away from the counter boundary. */
        if (before < top - top / 5 || after > top / 5)
            return false;
        delta = top - before + after;
    } else {
        delta = after - before;
    }
    uint64_t divisor = (uint64_t)elapsed * 1000;  /* microjoules / milliseconds / 1000 */
    if (delta > divisor * MAX_WATTS)
        return false;
    /* Check the unrounded rate before scaling, so delta * 10 cannot overflow. */
    *tenths = (unsigned)((delta * 10 + divisor / 2) / divisor);
    return true;
}

static int finish_zones(int output, const struct zone *zones, size_t count, int64_t sampled_ms)
{
    if (sampled_ms < 0)
        return 1;
    /* One systemd worker. A crash can leave only this service-owned temp name. */
    const char *pending = ".power.json.pending";
    if (unlinkat(output, pending, 0) < 0 && errno != ENOENT)
        return 1;
    int fd = openat(output, pending, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0)
        return 1;
    FILE *stream = fdopen(fd, "w");
    if (!stream) {
        close(fd);
        unlinkat(output, pending, 0);
        return 1;
    }
    fprintf(stream, "{\"version\":1,\"sampled_ms\":%" PRId64 ",\"zones\":[", sampled_ms);
    const char *separator = "";
    for (size_t i = 0; i < count; ++i) {
        const struct zone *zone = &zones[i];
        char name[sizeof zone->name];
        uint64_t after, top;
        unsigned tenths;
        if (!read_line(zone->fd, "name", name, sizeof name) || strcmp(name, zone->name) != 0 ||
            !read_number(zone->fd, "max_energy_range_uj", &top) || top != zone->top ||
            !read_number(zone->fd, "energy_uj", &after))
            continue;
        /* A late read must not inflate watts or escape the interval bound. */
        int64_t end_ms = boot_millis();
        if (end_ms < 0 || !delta_deciwatts(zone->energy, after, top, end_ms - zone->start_ms, &tenths))
            continue;
        fprintf(stream, "%s{\"zone\":\"%s\",\"name\":\"%s\",\"watts\":%u.%u}",
                separator, zone->id, zone->name, tenths / 10, tenths % 10);
        separator = ",";
    }
    fputs("]}\n", stream);
    bool written = fflush(stream) == 0 && !ferror(stream) && fchmod(fd, 0644) == 0;
    int closed = fclose(stream);
    if (!written || closed != 0 || renameat(output, pending, output, "power.json") != 0) {
        unlinkat(output, pending, 0);
        return 1;
    }
    return 0;
}

int main(int argc, char **argv)
{
    (void)argv;
    if (argc != 1)
        return 2;  /* Not an externally parameterized reader. */
    int tree = open(POWERCAP_TREE, DIRECTORY_FLAGS);
    if (tree < 0 && errno == ENOENT)
        return 0;
    struct statfs fs;
    struct statvfs flags;
    if (tree < 0 || fstatfs(tree, &fs) != 0 || fs.f_type != SYSFS_MAGIC ||
        fstatvfs(tree, &flags) != 0 || !(flags.f_flag & ST_RDONLY)) {
        if (tree >= 0)
            close(tree);
        fputs("RAPL sampler requires its read-only sysfs mount\n", stderr);
        return 1;
    }
    int output = open(OUTPUT_DIR, DIRECTORY_FLAGS);
    struct stat info;
    if (output < 0 || geteuid() == 0 || fstat(output, &info) != 0 ||
        info.st_uid != geteuid() || (info.st_mode & 0022)) {
        if (output >= 0)
            close(output);
        close(tree);
        fputs("RAPL sampler requires its private-writable runtime directory and service user\n", stderr);
        return 1;
    }
    struct zone zones[MAX_ZONES];
    size_t count = start_zones(tree, zones);
    close(tree);
    int wait = 0;
    if (count) {
        const struct timespec interval = {.tv_sec = SAMPLE_MS / 1000};
        wait = clock_nanosleep(CLOCK_BOOTTIME, 0, &interval, NULL);
    }
    int result = wait == 0 ? finish_zones(output, zones, count, boot_millis()) : 1;
    close_zones(zones, count);
    close(output);
    if (result)
        fputs("RAPL sampler could not publish a complete interval\n", stderr);
    return result;
}
