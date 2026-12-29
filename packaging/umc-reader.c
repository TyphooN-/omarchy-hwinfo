/* SPDX-License-Identifier: GPL-3.0-only */
/* Active AMD UMC timings only. No user-selected paths, commands or registers. */
#define _GNU_SOURCE
#include <fcntl.h>
#include <linux/magic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/statfs.h>
#include <sys/sysmacros.h>
#include <unistd.h>

#define DEVICE "/dev/ryzen_smu"
#define FLAGS (O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK)
#define CHANNELS 12
#define RANKS 4

static int open_device(void)
{
    /* Check registration before opening the node, then check the actual fd. */
    struct stat node, info;
    struct statfs fs;
    if (lstat(DEVICE, &node) || !S_ISCHR(node.st_mode) || major(node.st_rdev) != 10)
        return -1;
    int sys = open("/sys/class/misc/ryzen_smu/dev", FLAGS);
    if (sys < 0)
        return -1;
    char expected[32], actual[32];
    int len = snprintf(expected, sizeof expected, "10:%u\n", minor(node.st_rdev));
    bool match = !fstat(sys, &info) && S_ISREG(info.st_mode) &&
                 !fstatfs(sys, &fs) && fs.f_type == SYSFS_MAGIC &&
                 read(sys, actual, sizeof actual) == len && !memcmp(expected, actual, len);
    close(sys);
    if (!match)
        return -1;
    int fd = open(DEVICE, FLAGS);
    if (fd >= 0 && (fstat(fd, &info) || !S_ISCHR(info.st_mode) || info.st_rdev != node.st_rdev)) {
        close(fd);
        return -1;
    }
    return fd;
}

/* ryzen_smu_ioctl.h: kind, selector, status, args[6]. Only SMN_READ (3).
 * An unsuccessful transaction is treated like an unmapped SMN word, not zero. */
static uint32_t smn(int fd, uint32_t address)
{
    uint32_t tx[9] = {3, address};
    if (ioctl(fd, _IOWR(0xb7, 0, uint32_t[9]), tx) || tx[2] != 1)
        return UINT32_MAX;
    return tx[3];
}

static unsigned bits(uint32_t word, unsigned start, unsigned width)
{
    return (word >> start) & ((1u << width) - 1);
}

/* UMC DTR register numbers (byte offset / 4), not a range to dump. Field
 * positions from CoreFreq amd_reg.h (DTR1..35) and ZenSMU's umc.rs for
 * generation-specific widths, pre/postambles, type 6 and per-CS refresh. */
static const char *const types[8] = {"DDR4", "DDR5", "LPDDR4", "LPDDR5", [6] = "LPDDR5"};
struct field {
    const char *name;
    uint8_t dtr, shift, width4, width5;
    bool zero_valid;
};
#define FIELD(name, reg, pos, width) {#name, reg, pos, width, width, false}
static const struct field fields[] = {
    {"tRCPB", 2, 8, 0, 8, false}, {"tRPPB", 2, 24, 0, 6, false},
    FIELD(tRRD_S, 3, 0, 5), FIELD(tRRD_L, 3, 8, 5), FIELD(tRRD_DLR, 3, 16, 5), FIELD(tRTP, 3, 24, 5),
    {"tFAW", 4, 0, 7, 8, false}, FIELD(tFAW_SLR, 4, 18, 6), FIELD(tFAW_DLR, 4, 25, 6),
    FIELD(tCWL, 5, 0, 6), FIELD(tWTR_S, 5, 8, 5), FIELD(tWTR_L, 5, 16, 7),
    {"tWR", 6, 0, 7, 8, false}, {"tPPD", 7, 0, 4, 4, true}, FIELD(tRCPage, 7, 20, 12),
    FIELD(tRDRDDD, 8, 0, 4), FIELD(tRDRDSD, 8, 8, 4), FIELD(tRDRDSC, 8, 16, 4),
    FIELD(tRDRDSC_DLR, 8, 20, 4), {"tRDRDSCL", 8, 24, 4, 6, false}, {"tRDRDBAN", 8, 30, 0, 2, true},
    FIELD(tWRWRDD, 9, 0, 4), FIELD(tWRWRSD, 9, 8, 4), FIELD(tWRWRSC, 9, 16, 4),
    FIELD(tWRWRSC_DLR, 9, 20, 4), FIELD(tWRWRSCL, 9, 24, 6), {"tWRWRBAN", 9, 30, 0, 2, true},
    {"tWRRD", 10, 0, 4, 4, true}, {"tRDWR", 10, 8, 5, 6, false}, FIELD(tWRRDSC_DLR, 10, 16, 5),
    FIELD(tZQCS, 11, 0, 8), FIELD(tZQoper, 11, 8, 12), FIELD(tREFI, 12, 0, 16),
    FIELD(tMRD, 13, 0, 6), FIELD(tMOD, 13, 8, 6), FIELD(tMRD_PDA, 13, 16, 6), FIELD(tMOD_PDA, 13, 24, 6),
    FIELD(tXS, 14, 0, 11), FIELD(tDLL, 14, 16, 11),
    FIELD(tALERT_CRC, 15, 0, 7), FIELD(tALERT_PARITY, 15, 8, 7), FIELD(tRANK_BUSY, 15, 24, 7),
    FIELD(tPD, 17, 0, 5), FIELD(tPOWERDOWN, 17, 17, 8), FIELD(tPRE_PD, 17, 25, 6),
    {"tSTAGsb", 20, 0, 0, 9, true}, {"tSTAG", 20, 16, 8, 11, false},
    FIELD(tXP, 21, 0, 6), FIELD(tCACSH, 21, 8, 6), {"tCPDED", 21, 16, 4, 5, false}, FIELD(tCKE, 21, 24, 5),
    FIELD(tRDDATA, 22, 0, 7), {"tPHYWRL", 22, 8, 5, 8, false}, {"tPHYRDL", 22, 16, 6, 8, false},
    {"tPHYWRD", 22, 24, 3, 3, true}, FIELD(tPARIN_LAT, 22, 28, 2), FIELD(tWRMPR, 35, 24, 6),
};
#define LENGTH(a) (sizeof(a) / sizeof((a)[0]))

struct channel {
    unsigned id, ps, type;
    bool gen5;
    uint32_t clock, primary, dtr[36], preamble, rfc[RANKS], sb[RANKS];
};

static bool sample(int fd, unsigned id, struct channel *ch)
{
    uint32_t base = 0x50000 + (id << 20);
    uint32_t cap = smn(fd, base + 0xdf0);
    if (cap & (1u << 19))
        return false;
    uint32_t cs[RANKS];
    unsigned mask = 0;
    for (unsigned i = 0; i < RANKS; ++i) {
        cs[i] = smn(fd, base + 4 * i);
        if (cs[i] != UINT32_MAX && (cs[i] & 1))
            mask |= 1u << i;
    }
    if (!mask)
        return false;
    uint32_t cfg = smn(fd, base + 0x100);
    unsigned type = cfg & 7;
    unsigned ps = smn(fd, base + 0xd6c) & 7;
    if (!types[type] || ps > 3)
        return false;
    /* Never substitute P0 if the active bank is unavailable. */
    uint32_t bank = base + 0x200 + 0x100 * ps;
    *ch = (struct channel){.id = id, .ps = ps, .type = type, .gen5 = type != 0 && type != 2,
                           .clock = smn(fd, bank)};
    unsigned ratio = bits(ch->clock, 0, ch->gen5 ? 16 : 7);
    if (ch->gen5 ? (ratio < 100 || ratio > 6000) : (ratio < 6 || ratio > 78))
        return false;
    ch->primary = smn(fd, bank + 4);
    ch->dtr[2] = smn(fd, bank + 8);
    if (ch->primary == UINT32_MAX || ch->dtr[2] == UINT32_MAX || !bits(ch->primary, 0, 6) ||
        !bits(ch->primary, 8, 7) || !bits(ch->primary, 16, 6) || !bits(ch->dtr[2], 16, 6))
        return false;
    unsigned last = 2;
    for (unsigned i = 0; i < LENGTH(fields); ++i) {
        unsigned reg = fields[i].dtr;
        if (reg != last)
            ch->dtr[reg] = smn(fd, bank + 4 * reg);
        last = reg;
    }
    if (ch->gen5)
        ch->preamble = smn(fd, bank + 0xa4);
    for (unsigned i = 0; i < RANKS; ++i) {
        if (!(mask & (1u << i)))
            continue;
        ch->rfc[i] = smn(fd, bank + 0x60 + 4 * i);
        if (ch->gen5)
            ch->sb[i] = smn(fd, bank + 0xc0 + 4 * i);
    }
    for (unsigned i = 0; i < RANKS; ++i)
        if (cs[i] != smn(fd, base + 4 * i))
            return false;
    return cap == smn(fd, base + 0xdf0) && cfg == smn(fd, base + 0x100) &&
           ch->clock == smn(fd, bank) && ps == (smn(fd, base + 0xd6c) & 7);
}

static void timing(const char *key, unsigned cycles)
{
    if (cycles)
        printf(",\"%s\":%u", key, cycles);
}

static void emit(const struct channel *ch)
{
    printf("{\"id\":%u,\"pstate\":%u,\"timings\":{\"CL\":%u", ch->id, ch->ps, bits(ch->primary, 0, 6));
    timing("tRAS", bits(ch->primary, 8, 7));
    timing("tRCD_RD", bits(ch->primary, 16, 6));
    timing("tRCD_WR", bits(ch->primary, 24, 6));
    timing("tRP", bits(ch->dtr[2], 16, 6));
    timing("tRC", bits(ch->dtr[2], 0, 8));
    unsigned cmd = bits(ch->clock, ch->gen5 ? 16 : 9, 2);
    timing("CR", cmd == 2 ? 2 : cmd == (unsigned)ch->gen5 ? 1 : 0);
    for (unsigned i = 0; i < LENGTH(fields); ++i) {
        const struct field *f = &fields[i];
        unsigned width = ch->gen5 ? f->width5 : f->width4;
        uint32_t word = ch->dtr[f->dtr];
        if (!width || word == UINT32_MAX || (!word && f->dtr != 7))
            continue;
        unsigned v = bits(word, f->shift, width);
        if (v || f->zero_valid)
            printf(",\"%s\":%u", f->name, v);
    }
    if (ch->preamble && ch->preamble != UINT32_MAX) {
        unsigned rd = bits(ch->preamble, 0, 3);
        timing("tRDPRE", rd < 2 ? rd + 1 : rd);
        timing("tWRPRE", bits(ch->preamble, 8, 3) + 1);
        printf(",\"tRDPOST\":%u,\"tWRPOST\":%u", bits(ch->preamble, 4, 3), bits(ch->preamble, 12, 3));
    }
    printf("},\"modes\":{\"GDM\":\"%s\"},\"refresh\":[", bits(ch->clock, ch->gen5 ? 18 : 11, 1) ? "ON" : "OFF");
    const char *sep = "";
    for (unsigned i = 0; i < RANKS; ++i) {
        uint32_t word = ch->rfc[i];
        unsigned rfc1 = bits(word, 0, ch->gen5 ? 16 : 11);
        if (word == UINT32_MAX || !rfc1)
            continue;
        printf("%s{\"cs\":%u", sep, i);
        timing("tRFC1", rfc1);
        if (ch->gen5) {
            timing("tRFC2", bits(word, 16, 16));
            if (ch->sb[i] != UINT32_MAX) {
                timing("tRFCsb", bits(ch->sb[i], 0, 11));
                timing("tREFSBRD", bits(ch->sb[i], 16, 8));
            }
        } else {
            timing("tRFC2", bits(word, 11, 11));
            timing("tRFC4", bits(word, 22, 10));
        }
        putchar('}');
        sep = ",";
    }
    printf("]}");
}

int main(int argc, char **argv)
{
    (void)argv;
    if (argc != 1 || !geteuid() || getuid() != geteuid())
        return 1;
    int fd = open_device();
    if (fd < 0)
        return 1;
    struct channel channels[CHANNELS];
    unsigned n = 0;
    for (unsigned i = 0; i < CHANNELS; ++i)
        if (sample(fd, i, &channels[n]))
            ++n;
    close(fd);
    if (!n)
        return 1;
    for (unsigned i = 1; i < n; ++i)
        if (channels[i].type != channels[0].type)
            return 1;
    printf("{\"version\":1,\"type\":\"%s\",\"channels\":[", types[channels[0].type]);
    for (unsigned i = 0; i < n; ++i) {
        if (i)
            putchar(',');
        emit(&channels[i]);
    }
    puts("]}");
    return fflush(stdout) || ferror(stdout);
}
