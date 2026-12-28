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
#include <x86intrin.h>

#include "record.h"

#define POWERCAP_TREE "/sys/devices/virtual/powercap"
#define UNCORE_TREE "/sys/devices/system/cpu/intel_uncore_frequency"
#define MAX_ZONES 32
#define MAX_SAMPLES (2 * MAX_ZONES)
#define MAX_DIRECTORY_ENTRIES 256
#define SAMPLE_MS 2000
#define MAX_INTERVAL_MS 4000
#define MAX_WATTS 10000
/* Linux reports the seven-bit uncore multiplier times a nominal 100 MHz. */
#define RATIO_KHZ 100000
#define MAX_RATIO 127

static const char *const controllers[] = {"intel-rapl", "intel-rapl-mmio", "intel-rapl-tpmi", "amd-rapl"};

struct zone {
    int fd;
    const struct zone *parent;
    char id[40];
    char name[32];
    uint64_t energy;
    uint64_t top;
    int64_t start_ms;
};

struct tick {
    uint64_t cycles;
    int64_t raw_ns;
    int64_t boot_ms;
};

static bool readonly_sysfs(int fd)
{
    struct statfs fs;
    struct statvfs flags;
    return fstatfs(fd, &fs) == 0 && fs.f_type == SYSFS_MAGIC &&
           fstatvfs(fd, &flags) == 0 && (flags.f_flag & ST_RDONLY);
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

static bool begin_zone(struct zone *zone, int directory, const char *id, const struct zone *parent)
{
    if (strlen(id) >= sizeof zone->id)
        return false;
    zone->fd = openat(directory, id, DIRECTORY_FLAGS);
    if (zone->fd < 0)
        return false;
    if (!read_line(zone->fd, "name", zone->name, sizeof zone->name) ||
        (parent ? (strcmp(zone->name, "core") != 0 && strcmp(zone->name, "dram") != 0)
                : !package_name(zone->name)) ||
        !read_number(zone->fd, "max_energy_range_uj", &zone->top) ||
        !read_number(zone->fd, "energy_uj", &zone->energy) || zone->energy >= zone->top ||
        (zone->start_ms = boot_millis()) < 0) {
        close(zone->fd);
        return false;
    }
    zone->parent = parent;
    memcpy(zone->id, id, strlen(id) + 1);
    return true;
}

/* Only immediate core/DRAM children of already admitted packages. Reserve
 * separate capacity so extra domains cannot displace package samples. */
static size_t start_domains(struct zone zones[MAX_SAMPLES], size_t packages)
{
    size_t count = packages;
    for (size_t i = 0; i < packages; ++i) {
        const struct zone *parent = &zones[i];
        int fd = fcntl(parent->fd, F_DUPFD_CLOEXEC, 3);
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
            struct zone child = {0};
            if (!zone_id(entry->d_name, parent->id) || !begin_zone(&child, fd, entry->d_name, parent))
                continue;
            if (count - packages == MAX_ZONES) {
                close(child.fd);
                closedir(directory);
                close_zones(zones + packages, count - packages);
                return packages;
            }
            zones[count++] = child;
        }
        closedir(directory);
    }
    return count;
}

static size_t start_zones(int tree, struct zone zones[MAX_SAMPLES])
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
            struct zone zone = {0};
            if (!begin_zone(&zone, fd, entry->d_name, NULL))
                continue;
            if (count == MAX_ZONES) {
                close(zone.fd);
                closedir(directory);
                close_zones(zones, count);
                return 0;
            }
            zones[count++] = zone;
        }
        closedir(directory);
    }
    return start_domains(zones, count);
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

static int finish_zones(int output, const struct zone *zones, size_t count, int64_t sampled_ms, bool domains)
{
    struct record record;
    const char *path = domains ? "domains.json" : "power.json";
    const char *pending = domains ? ".domains.json.pending" : ".power.json.pending";
    if (sampled_ms < 0 || !record_start(&record, output, pending, path))
        return 1;
    fprintf(record.stream, "{\"version\":1,\"sampled_ms\":%" PRId64 ",\"zones\":[", sampled_ms);
    const char *separator = "";
    for (size_t i = 0; i < count; ++i) {
        const struct zone *zone = &zones[i];
        const struct zone *parent = zone->parent;
        if ((parent != NULL) != domains)
            continue;
        char name[sizeof zone->name];
        if (parent && (!read_line(parent->fd, "name", name, sizeof name) || strcmp(name, parent->name) != 0))
            continue;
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
        fprintf(record.stream, "%s{\"zone\":\"%s\",\"name\":\"%s%s%s\",\"watts\":%u.%u}",
                separator, zone->id, parent ? parent->name : "", parent ? "/" : "", zone->name,
                tenths / 10, tenths % 10);
        separator = ",";
    }
    fputs("]}\n", record.stream);
    return record_finish(&record);
}

static bool read_tick(struct tick *tick)
{
    *tick = (struct tick){0};
    for (unsigned attempt = 0; attempt < 8; ++attempt) {
        struct timespec ts;
        int64_t boot_ms = boot_millis();
        uint64_t before = __rdtsc();
        if (boot_ms < 0 || clock_gettime(CLOCK_MONOTONIC_RAW, &ts) != 0)
            return false;
        uint64_t between = __rdtsc() - before;
        /* An interruption between the two clocks would skew the rate. */
        if (between > 20000)
            continue;
        tick->cycles = before + between / 2;
        tick->raw_ns = (int64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
        tick->boot_ms = boot_ms;
        return true;
    }
    return false;
}

/* The raw clock runs at the rate that the kernel measured for the TSC at boot,
 * so this recovers that rate without access to the kernel log. 0 means unknown.
 */
static uint64_t tsc_khz(const struct tick *start, const struct tick *end)
{
    int64_t elapsed = end->raw_ns - start->raw_ns;
    /* Only the boot clock counts suspend, which may also stop or reset the TSC. */
    int64_t asleep_ms = end->boot_ms - start->boot_ms - elapsed / 1000000;
    /* BOOTTIME drives the sleep. NTP can slew it slightly relative to MONOTONIC_RAW. */
    if (!start->cycles || end->cycles <= start->cycles || asleep_ms > 50 ||
        end->boot_ms - start->boot_ms < SAMPLE_MS || elapsed < (int64_t)(SAMPLE_MS - 5) * 1000000 ||
        elapsed > (int64_t)MAX_INTERVAL_MS * 1000000)
        return 0;
    uint64_t cycles = end->cycles - start->cycles;
    uint64_t ns = (uint64_t)elapsed;
    if (cycles > ns * 10)  /* No CPU has a 10 GHz TSC. This also bounds the product below. */
        return 0;
    return (cycles * 1000000 + ns / 2) / ns;
}

static const char *domain_number(const char *text, unsigned *value)
{
    size_t n = strspn(text, "0123456789");
    if (n < 2 || n > 4)
        return NULL;
    *value = 0;
    for (size_t i = 0; i < n; ++i)
        *value = *value * 10 + (unsigned)(text[i] - '0');
    return text + n;
}

static bool uncore_domain(const char *name, unsigned *package, unsigned *die)
{
    const char *rest = strncmp(name, "package_", 8) == 0 ? domain_number(name + 8, package) : NULL;
    rest = rest && strncmp(rest, "_die_", 5) == 0 ? domain_number(rest + 5, die) : NULL;
    return rest && *rest == '\0';
}

static void write_uncore(FILE *stream, int tree)
{
    int fd = tree < 0 ? -1 : openat(tree, ".", DIRECTORY_FLAGS);
    DIR *directory = fd < 0 ? NULL : fdopendir(fd);
    if (!directory) {
        if (fd >= 0)
            close(fd);
        return;
    }
    unsigned count = 0;
    for (unsigned seen = 0; seen < MAX_DIRECTORY_ENTRIES && count < MAX_ZONES; ++seen) {
        struct dirent *entry = readdir(directory);
        if (!entry)
            break;
        unsigned package, die;
        uint64_t khz;
        if (!uncore_domain(entry->d_name, &package, &die))
            continue;
        int domain = openat(fd, entry->d_name, DIRECTORY_FLAGS);
        if (domain < 0)
            continue;
        bool valid = read_number(domain, "current_freq_khz", &khz);
        close(domain);
        if (!valid || khz == 0 || khz % RATIO_KHZ != 0 || khz > MAX_RATIO * RATIO_KHZ)
            continue;
        fprintf(stream, "%s{\"package\":%u,\"die\":%u,\"khz\":%" PRIu64 "}", count ? "," : "", package, die, khz);
        ++count;
    }
    closedir(directory);
}

static int finish_clocks(int output, int uncore, uint64_t khz)
{
    struct record record;
    int64_t sampled_ms = boot_millis();
    if (sampled_ms < 0 || !record_start(&record, output, ".clocks.json.pending", "clocks.json"))
        return 1;
    fprintf(record.stream, "{\"version\":1,\"sampled_ms\":%" PRId64 ",\"tsc_khz\":", sampled_ms);
    if (khz)
        fprintf(record.stream, "%" PRIu64, khz);
    else
        fputs("null", record.stream);
    fputs(",\"uncore\":[", record.stream);
    write_uncore(record.stream, uncore);
    fputs("]}\n", record.stream);
    return record_finish(&record);
}

static int finish(int output, int uncore, const struct zone *zones, size_t count, const struct tick *start)
{
    struct tick end;
    /* Before the counters, because a slow read there must not stretch this interval. */
    uint64_t khz = read_tick(&end) ? tsc_khz(start, &end) : 0;
    int64_t stamp = boot_millis();
    int power = finish_zones(output, zones, count, stamp, false);
    power |= finish_zones(output, zones, count, stamp, true);
    return finish_clocks(output, uncore, khz) | power;
}

static int sample_interval(int output, int uncore, const struct zone *zones, size_t count, const struct tick *start)
{
    /* Even an empty powercap tree can supply a useful TSC interval. */
    const struct timespec interval = {.tv_sec = SAMPLE_MS / 1000};
    if (clock_nanosleep(CLOCK_BOOTTIME, 0, &interval, NULL) != 0)
        return 1;
    return finish(output, uncore, zones, count, start);
}

int main(int argc, char **argv)
{
    (void)argv;
    if (argc != 1)
        return 2;  /* Not an externally parameterized reader. */
    int tree = open(POWERCAP_TREE, DIRECTORY_FLAGS);
    if (tree < 0 && errno == ENOENT)
        return 0;
    if (tree < 0 || !readonly_sysfs(tree)) {
        if (tree >= 0)
            close(tree);
        fputs("RAPL sampler requires its read-only sysfs mount\n", stderr);
        return 1;
    }
    int output = open_output();
    if (output < 0) {
        close(tree);
        fputs("RAPL sampler requires its private-writable runtime directory and service user\n", stderr);
        return 1;
    }
    /* Without the kernel's uncore driver, the unit leaves an empty directory here. */
    int uncore = open(UNCORE_TREE, DIRECTORY_FLAGS);
    if (uncore >= 0 && !readonly_sysfs(uncore)) {
        close(uncore);
        uncore = -1;
    }
    struct zone zones[MAX_SAMPLES];
    size_t count = start_zones(tree, zones);
    close(tree);
    struct tick start;
    read_tick(&start);
    int result = sample_interval(output, uncore, zones, count, &start);
    close_zones(zones, count);
    if (uncore >= 0)
        close(uncore);
    close(output);
    if (result)
        fputs("RAPL sampler could not publish a complete interval\n", stderr);
    return result;
}
