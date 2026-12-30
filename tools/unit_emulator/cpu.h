/* CPU core interface (big-endian MIPS I + TX39 extras, 64-entry TLB, idle-loop probe).
 * Part of mk4emu; home: the mk4-nav-re project of karpilin. */
#ifndef CPU_H
#define CPU_H
#include <stdint.h>
#include <stdio.h>

typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef uint64_t u64;
typedef int8_t s8; typedef int16_t s16; typedef int32_t s32; typedef int64_t s64;

enum { C0_INDEX=0, C0_ENTRYLO=2, C0_CONFIG=3, C0_PAGEMASK=5, C0_CACHE=7, C0_BADVADDR=8,
       C0_ENTRYHI=10, C0_STATUS=12, C0_CAUSE=13, C0_EPC=14, C0_PRID=15, C0_DEBUG=16, C0_DEPC=17 };
enum { EXC_INT=0, EXC_MOD=1, EXC_TLBL=2, EXC_TLBS=3, EXC_ADEL=4, EXC_ADES=5, EXC_IBE=6, EXC_DBE=7,
       EXC_SYS=8, EXC_BP=9, EXC_RI=10, EXC_CPU=11, EXC_OV=12 };
#define ST_IEC   0x00000001u
#define ST_KUC   0x00000002u
#define ST_ISC   0x00010000u
#define ST_BEV   0x00400000u
#define TLB_N 64

typedef struct { u32 hi, lo, mask; } TlbEnt;
typedef struct Cpu {
    u32 r[32], hi, lo;
    u32 pc, npc;            /* next instruction, and the one after it */
    u32 ipc;                /* instruction being executed */
    u8  ds, nds;            /* current / next instruction is in a branch delay slot */
    u8  tlb_on;             /* core has a TLB (kuseg/kseg2 translated); set by the machine */
    u32 cp0[32];
    TlbEnt tlb[TLB_N];
    u32 irq_ip;             /* Cause[15:10] as driven by the interrupt controller: the source number */
    u8  irq_req;            /* controller requests an interrupt (gated by Status bit 15 and IEc) */
    u64 icount;
    u8  probe, dirty;       /* idle-loop probe: dirty = a store changed memory or a device was touched */
    u8  dbg;                /* the one flag the loop tests for debugging: bit 0 = the page being executed holds an address of
                               brk[] (kept by cpu_run), bit 1 = debug.c wants to see every instruction before it runs */
    int halt;               /* set to leave cpu_run */
    /* fetch window: one physically contiguous page */
    u32 fvpage; const u8 *fptr;
    u64 exc_count[32];
    int exc_log;            /* print each exception */
    u32 brk[8]; int nbrk;
    FILE *sysc;             /* system call log */
    FILE *trace; u32 trace_lo, trace_hi;
    u32 hist[64]; u32 histn; /* recent taken control-flow targets */
} Cpu;

void cpu_reset(Cpu *c, u32 prid, u32 config);
void cpu_run(Cpu *c, u64 until);        /* until icount reaches 'until', c->halt or breakpoint */
void cpu_exception(Cpu *c, int code, u32 extra_cause);
void cpu_flush_fetch(Cpu *c);
/* translate for debug/devices; returns 0 on success */
int  cpu_translate(Cpu *c, u32 va, int write, u32 *pa);

/* ---- provided by the machine ---- */
extern u8 *g_ram; extern u32 g_ram_size;
extern u8 *g_rom; extern u32 g_rom_size;     /* phys 0x1FC00000 */
#define ROM_PHYS 0x1FC00000u
/* slow path; return 0 = ok, 1 = bus error */
int bus_read(Cpu *c, u32 pa, int size, u32 *val);
int bus_write(Cpu *c, u32 pa, int size, u32 val);
/* debugging aids, called only while they are switched on: c->sysc (system call log), c->dbg (debug.c) */
void boot_marker(Cpu *c);               /* at a SYSCALL exception, always (machine.c) */
void log_syscall(Cpu *c);               /* at a SYSCALL exception */
void log_sysret(Cpu *c);                /* at RFE: c->pc is where the program goes on */
int  debug_insn(Cpu *c, u32 pc, u32 w); /* before instruction w at pc; 1 = stop in front of it, c->halt is set */
#endif
