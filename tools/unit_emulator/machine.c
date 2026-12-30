/* Main board: physical bus, register access log, idle skipping, run loop, end-of-run report.
 * Part of mk4emu; home: the mk4-nav-re project of karpilin. */
#include "machine.h"
#include <stdlib.h>
#include <string.h>

Cpu g_cpu;
u8 *g_ram; u32 g_ram_size=64u<<20;
u8 *g_rom; u32 g_rom_size=0x100000;
int g_mmio_trace; u64 g_cpu_hz=60000000;

/* ---- access log: open-addressed hash keyed by address/size/direction ---- */
typedef struct { u32 pa; u8 size, wr, used; u64 n; u32 pc, first, last; int changes; } LogEnt;
#define LOGN 16384
static LogEnt lg[LOGN]; static int lgn;
void mmio_note(u32 pa,int size,int wr,u32 val){
    u32 h=(pa*2654435761u ^ (u32)(size*8+wr))&(LOGN-1);
    while(lg[h].used && !(lg[h].pa==pa&&lg[h].size==size&&lg[h].wr==wr)) h=(h+1)&(LOGN-1);
    LogEnt *e=&lg[h];
    if(!e->used){ if(lgn>LOGN*3/4) return; lgn++; e->used=1; e->pa=pa; e->size=(u8)size; e->wr=(u8)wr; e->pc=g_cpu.ipc; e->first=e->last=val; }
    e->n++; if(e->last!=val) e->changes++; e->last=val;
}
static u32 show_addr(u32 pa){ return pa<0x20000000u?pa|0xA0000000u:pa; }

/* ---- forced register values (--reg) ---- */
static struct { u32 pa,val; } ov[64]; static int nov;
void machine_override(u32 pa,u32 val){ if(nov<64){ ov[nov].pa=pa; ov[nov++].val=val; } }

Dev *machine_find(u32 pa){
    static Dev *last;
    if(last && pa-last->base<last->size) return last;
    for(int i=0;i<g_ndevs;i++) if(pa-g_devs[i].base<g_devs[i].size) return last=&g_devs[i];
    return 0;
}

int bus_read(Cpu *c,u32 pa,int size,u32 *val){
    Dev *d=machine_find(pa); u32 v; (void)c;
    if(!d){
        *val=0; mmio_note(pa,size,0,0xDEADBEEFu);
        if(g_mmio_trace) fprintf(stderr,"[mmio] R%d %08x BUS ERROR pc=%08x\n",size,show_addr(pa),c->ipc);
        return 1;
    }
    if(d->rd) v=d->rd(d,pa-d->base,size);
    else {
        u32 w=d->store[(pa-d->base)>>2];
        v=size==4?w:size==2?(w>>((~pa&2)*8))&0xFFFF:(w>>((~pa&3)*8))&0xFF;
    }
    for(int i=0;i<nov;i++) if(ov[i].pa==pa) v=ov[i].val;
    if(!d->modelled) mmio_note(pa,size,0,v);
    if(g_mmio_trace && (!d->modelled||g_mmio_trace>1)) fprintf(stderr,"[mmio] R%d %08x -> %08x %s pc=%08x\n",size,show_addr(pa),v,d->name,c->ipc);
    *val=v; return 0;
}
int bus_write(Cpu *c,u32 pa,int size,u32 val){
    Dev *d=machine_find(pa);
    if(pa-ROM_PHYS<g_rom_size){ mmio_note(pa,size,1,val); return 0; }   /* write to ROM ignored */
    if(!d){
        mmio_note(pa,size,1,val);
        if(g_mmio_trace) fprintf(stderr,"[mmio] W%d %08x = %08x BUS ERROR pc=%08x\n",size,show_addr(pa),val,c->ipc);
        return 1;
    }
    if(!d->modelled) mmio_note(pa,size,1,val);
    if(g_mmio_trace && (!d->modelled||g_mmio_trace>1)) fprintf(stderr,"[mmio] W%d %08x = %08x %s pc=%08x\n",size,show_addr(pa),val,d->name,c->ipc);
    if(d->wr) d->wr(d,pa-d->base,size,val);
    else if(d->store){
        u32 *w=&d->store[(pa-d->base)>>2];
        if(size==4) *w=val;
        else { int sh=size==2?(int)(~pa&2)*8:(int)(~pa&3)*8; u32 m=(size==2?0xFFFFu:0xFFu)<<sh; *w=(*w&~m)|((val<<sh)&m); }
    }
    return 0;
}

void machine_init(void){
    g_ram=calloc(1,g_ram_size); g_rom=malloc(g_rom_size); memset(g_rom,0xFF,g_rom_size);
    for(int i=0;i<g_ndevs;i++) {
        g_devs[i].store=malloc(g_devs[i].size+4);
        for(u32 k=0;k<=g_devs[i].size/4;k++) g_devs[i].store[k]=g_devs[i].fill;
    }
    devices_reset();
}
u64 machine_ticks(u32 hz){ return (u64)((unsigned __int128)g_cpu.icount*hz/g_cpu_hz); }

/* Idle detection: step until pc comes round again. If registers are back to the same values, no store
 * changed memory and no device was touched, only an interrupt can end the loop.
 * A stop in front of an instruction (breakpoint, watch) leaves pc and the registers as they were: that is no loop that
 * came round. After a pause (HALT_STOP) the next call goes on with the check where it was, with the same outcome. */
int g_idle_skip=1; u64 g_idle_insn;
static struct { u32 r[32],pc,npc,sr,hi,lo; int pass,on; } ip;      /* on: a pause cut this check short */
static int is_idle(u64 max){
    Cpu *c=&g_cpu; int same=0;
    if(ip.on){ if(c->irq_req) c->dirty=1; }                 /* a command given during the pause raised an interrupt; without a pause only a device access can */
    else {
        if(c->trace||c->nds) return 0;
        memcpy(ip.r,c->r,sizeof ip.r); ip.pc=c->pc; ip.npc=c->npc; ip.sr=c->cp0[12]; ip.hi=c->hi; ip.lo=c->lo; ip.pass=0; c->dirty=0; }
    ip.on=0; c->probe=1;
    for(;ip.pass<256&&!c->dirty&&c->icount<max;ip.pass++){
        cpu_run(c,c->icount+1);
        if(c->halt){ ip.on=c->halt==HALT_STOP; break; }
        if(c->pc==ip.pc){ same=!c->nds&&c->npc==ip.npc&&ip.sr==c->cp0[12]&&ip.hi==c->hi&&ip.lo==c->lo&&!memcmp(ip.r,c->r,sizeof ip.r)&&!c->dirty; break; }
    }
    c->probe=0; return same;
}
/* Load of the emulated processor: the share of the last emulated second (1.0 to 1.1 s) that was not skipped as idle.
 * It reads a little high, because the instructions that show a loop to be idle are executed and count as work.
 * -1 with --no-idle-skip: nothing is skipped then, so nothing is known. */
static struct { u64 at,idle; } ld[16]; static u64 ldn,ld_next;
static void load_note(void){ if(g_cpu.icount<ld_next) return; ld_next=g_cpu.icount+g_cpu_hz/10; ld[ldn&15].at=g_cpu.icount; ld[ldn++&15].idle=g_idle_insn; }
double machine_cpu_load(void){
    u64 at=0,idle=0; if(!g_idle_skip) return -1;
    for(u64 k=ldn;k>0&&ldn-k<16;k--){ at=ld[(k-1)&15].at; idle=ld[(k-1)&15].idle; if(g_cpu.icount-at>=g_cpu_hz) break; }   /* the newest note that is a second old, else the oldest */
    return g_cpu.icount>at?1-(double)(g_idle_insn-idle)/(double)(g_cpu.icount-at):0; }
/* A pause by the debugger (HALT_STOP) must not change the run: the devices are looked at every 2000 instructions,
 * counted from where a run began, so the slice a pause cut short is finished first when the run goes on (part), a
 * pause that came out of the polls goes on with the idle check it left out (owed), a check that was cut short is
 * finished (ip.on), and the idle count is kept. A run that is paused and continued to the same end is then the same
 * run, instruction for instruction. */
void machine_run(u64 max){
    static u64 part; static int owed,kept;
    if(g_cpu.icount>=max) return;                           /* nothing to do, and what a pause left over is still to be done */
    int quiet=part||owed?kept:0;
    while(!g_cpu.halt && g_cpu.icount<max){
        if(!ip.on){
            if(!owed){
                u64 n=part>g_cpu.icount?part:g_cpu.icount+2000; part=0; if(n>max) n=max;
                cpu_run(&g_cpu,n);
                if(g_cpu.halt==HALT_STOP&&g_cpu.icount<n){ part=n; kept=quiet; return; }
                timer_poll(); gdc_poll(); spil_poll(); load_note(); if(g_live) live_poll(); else if(g_control) control_poll(); else if(car_poll()) g_cpu.halt=HALT_OFF;
                if(g_debug_pending) debug_resolve();        /* a breakpoint by module name waits for its module */
                if(g_cpu.halt==HALT_STOP){ owed=g_cpu.icount<max; kept=quiet; return; }      /* at the end of the run no check is left out */
            }
            owed=0;
            if(!g_idle_skip || g_cpu.irq_req || ++quiet<2 || g_cpu.halt) continue;
            quiet=0;
        }
        if(is_idle(max)){ u64 e=devices_next_event(); if(e>max) e=max;
            if(e>g_cpu.icount){ g_idle_insn+=e-g_cpu.icount; g_cpu.icount=e; }
            timer_poll(); gdc_poll(); spil_poll(); }
        if(ip.on) return;
    }
    part=0; owed=0;
}

/* ---- boot ROM stand-in, and what the boot stages before lowboot leave behind ----
 * The first-stage ROM is not on the disc and the second stage is unknown. The emulator plays both: --boot-nand reads
 * lowboot from the flash (bootnand.c), the --load files and --poke words are put into RAM and the processor starts at --entry or in that
 * lowboot, at power-on and again at every reset.
 * The stand-in ROM holds only what the software reaches for: word 0 and the reset pointer at +244 (lowboot's own reset
 * jumps to BFC00000, dr_smnand calls through +244 after fatal flash errors) lead to a stub at +400 that clears
 * FF908014 bit 0, so that every way to reset ends in the one request the GPIO model understands. */
static int rom_builtin;
static void rom_word(u32 o,u32 v){ g_rom[o]=(u8)(v>>24); g_rom[o+1]=(u8)(v>>16); g_rom[o+2]=(u8)(v>>8); g_rom[o+3]=(u8)v; }
void machine_builtin_rom(void){
    memset(g_rom,0,g_rom_size); rom_builtin=1;
    rom_word(0x000,0x0BF00100);                              /* j BFC00400 */
    rom_word(0x214,0x524D4654);                              /* "RMFT": lowboot's timer module (llrrtimer) installs only if it finds this */
    rom_word(0x244,0xBFC00400);
    rom_word(0x400,0x3C08FF91); rom_word(0x404,0xAD008014); rom_word(0x408,0x1000FFFF);   /* lui t0,FF91; sw zero,-7FEC(t0); b . */
}
static struct { u8*data; size_t n; u32 pa; } bl[16]; static struct { u32 pa,val; } bp[64]; static int nbl,nbp; static u32 boot_entry;
int machine_boot_load(const char*path,u32 pa){              /* pa: physical address in RAM; the file is read once and kept */
    FILE*f=fopen(path,"rb"); if(!f||nbl==16||pa>=g_ram_size){ if(f) fclose(f); return -1; }
    bl[nbl].data=malloc(g_ram_size-pa); bl[nbl].n=fread(bl[nbl].data,1,g_ram_size-pa,f); bl[nbl].pa=pa; fclose(f);
    fprintf(stderr,"load: %zu bytes at %08x\n",bl[nbl].n,pa|0x80000000u); nbl++; return 0; }
int machine_boot_poke(u32 pa,u32 val){ if(nbp==64||pa>g_ram_size-4) return -1; bp[nbp].pa=pa; bp[nbp++].val=val; return 0; }
void machine_boot_entry(u32 va){ boot_entry=va; }
static int boot_nand; static const char*boot_file;
void machine_boot_nand(const char*fallback){ boot_nand=1; boot_file=fallback; }
int machine_boot(void){
    u32 e=boot_entry;                                        /* the flash first, as it is now: the other options may change what comes from it */
    if(boot_nand){ u32 n=boot_from_nand(boot_file); if(!n) return -1; if(!e) e=n; }
    for(int i=0;i<nbl;i++) memcpy(g_ram+bl[i].pa,bl[i].data,bl[i].n);
    for(int i=0;i<nbp;i++){ u32 v=__builtin_bswap32(bp[i].val); memcpy(g_ram+bp[i].pa,&v,4); }
    if(e){ g_cpu.pc=e; g_cpu.npc=e+4; }
    return 0;
}

/* ---- reset ----
 * The software asks for a reset of the unit through GPIO FF908014 bit 0 (devices.c). The store only stops the processor;
 * the mode decides what follows (main.c, control.c): end of the run, or machine_reset().
 * machine_reset() is the reset in place: RAM, NVSRAM, flash, drive and disc, display, timers, UARTs and the emulated time
 * stay as they are; the processor, the interrupt controller and the GPIO registers start anew, and the boot stages are
 * played again. Whether RAM survives a reset in the real unit is not known. Returns -1 when the last reset is less
 * than 1 ms of emulated time ago: software that resets at once would loop for ever. The machine then stays stopped, with
 * HALT_LOOP in place of HALT_RESET, so that nobody takes the refused reset for one that was carried out.
 * The same when --boot-nand finds no lowboot in the flash any more. */
u64 g_resets; static u64 reset_at=~0ull; const char*g_loop_why="";
void machine_request_reset(void){ if(!g_cpu.halt) g_cpu.halt=HALT_RESET; }
int machine_wants_reset(void){ return g_cpu.halt==HALT_RESET; }
int machine_reset(void){
    Cpu*c=&g_cpu; char s[120];
    if(reset_at!=~0ull&&c->icount-reset_at<g_cpu_hz/1000){ fprintf(stderr,"reset: again within 1 ms, a reset loop; giving up\n"); g_loop_why="reset again within 1 ms"; c->halt=HALT_LOOP; return -1; }
    snprintf(s,sizeof s,"[emulator] reset %llu at %llu ms: the software asked for it; RAM, flash and time are kept",(unsigned long long)++g_resets,(unsigned long long)machine_ticks(1000));
    fprintf(stderr,"%s\n",s+11); car_console('\n'); live_console(s); power_log("%s",s+11);
    u32 thi=c->trace_hi; cpu_reset(c,c->cp0[C0_PRID],c->cp0[C0_CONFIG]); c->trace_hi=thi;   /* registers, CP0 and TLB as at power-on */
    devices_reset(); if(machine_boot()){ fprintf(stderr,"reset: the flash holds nothing to start; giving up\n"); g_loop_why="reset, and the flash holds nothing to start"; c->halt=HALT_LOOP; return -1; }
    os9_reset(); debug_reset(); reset_at=c->icount; g_kernel_at=g_led_at=~0ull; if(c->halt==HALT_RESET) c->halt=0;
    return 0;
}

/* ---- reporting ---- */
/* n bytes of guest memory for looking only: RAM and ROM, never a device. Processes run identity-mapped in kuseg. */
const u8 *machine_peek(u32 va,u32 n){
    if(va<g_ram_size) va|=0x80000000u;
    if(va<0x80000000u||va>=0xC0000000u||!g_ram) return 0;
    va&=0x1FFFFFFFu;
    if(va<g_ram_size) return n<=g_ram_size-va?g_ram+va:0;
    if(va-ROM_PHYS<g_rom_size) return n<=g_rom_size-(va-ROM_PHYS)?g_rom+(va-ROM_PHYS):0;
    return 0;
}
/* the module comes from the kernel's module directory, or from a search for module headers when there is no kernel yet (os9.c) */
void describe_pc(FILE *f,u32 pc){
    char name[32]; u32 base;
    if(os9_where(pc,&base,name,sizeof name)) fprintf(f,"%08x %s+0x%x",pc,name,(pc&0x1FFFFFFFu)-(base&0x1FFFFFFFu));
    else if(rom_builtin&&pc-0xBFC00000u<0x1000) fprintf(f,"%08x %s",pc,pc-0xBFC00400u<16?"RESET STUB (firmware asked for a system reset)":"ROM STAND-IN");
    else if(pc-0xBFC00000u<0x4308) fprintf(f,"%08x lowboot+0x%x",pc,pc-0xBFC00000u); else fprintf(f,"%08x",pc);
}
static int cmp(const void*a,const void*b){ const LogEnt*x=*(LogEnt*const*)a,*y=*(LogEnt*const*)b;
    return x->pa<y->pa?-1:x->pa>y->pa?1:x->wr-y->wr; }
void machine_report(FILE *f){
    Cpu *c=&g_cpu;
    fprintf(f,"\n== stopped after %llu instructions (%llu skipped as idle), pc=",(unsigned long long)c->icount,(unsigned long long)g_idle_insn); describe_pc(f,c->pc);
    fprintf(f," ra="); describe_pc(f,c->r[31]); fprintf(f,"\n");
    for(int i=0;i<32;i++) fprintf(f,"%s%-2d=%08x%s",i<10?" r":" r",i,c->r[i],(i&7)==7?"\n":"");
    fprintf(f," sr=%08x cause=%08x epc=%08x badva=%08x hi=%08x lo=%08x\n",c->cp0[12],c->cp0[13],c->cp0[14],c->cp0[8],c->hi,c->lo);
    fprintf(f,"== exceptions:"); for(int i=0;i<32;i++) if(c->exc_count[i]) fprintf(f," code%d=%llu",i,(unsigned long long)c->exc_count[i]);
    fprintf(f,"\n== recent jump targets (oldest first):\n");
    for(int i=16;i>0;i--) if(c->histn>=(u32)i){ fprintf(f,"   "); describe_pc(f,c->hist[(c->histn-i)&63]); fprintf(f,"\n"); }
    os9_report(f);
    gdc_report(f); atapi_report(f); nand_report(f); spil_report(f);
    LogEnt *v[LOGN]; int n=0; for(int i=0;i<LOGN;i++) if(lg[i].used) v[n++]=&lg[i];
    qsort(v,n,sizeof *v,cmp);
    fprintf(f,"== accesses to unmodelled hardware (%d distinct):\n",n);
    for(int i=0;i<n;i++){ Dev*d=machine_find(v[i]->pa);
        fprintf(f,"  %c%d %08x x%-8llu first=%08x last=%08x %-10s ",v[i]->wr?'W':'R',v[i]->size,show_addr(v[i]->pa),(unsigned long long)v[i]->n,v[i]->first,v[i]->last,
            d?d->name:(v[i]->pa-ROM_PHYS<g_rom_size?"ROM-WRITE":"BUS-ERROR")); describe_pc(f,v[i]->pc); fprintf(f,"\n"); }
}
/* how far the start has come, for the status: the first system call after power-on or a reset means that the kernel runs,
 * and the first SetStat (A3h, code in the halfword at +16) 7F2Fh is sysgo switching the power LED on. ~0: not yet. */
u64 g_kernel_at=~0ull, g_led_at=~0ull;
void boot_marker(Cpu *c){
    if(g_led_at!=~0ull) return;
    if(g_kernel_at==~0ull) g_kernel_at=c->icount;
    const u8*p=machine_peek(c->r[4],20); if(p&&p[0]==0&&p[1]==0xA3&&p[16]==0x7F&&p[17]==0x2F) g_led_at=c->icount; }
long long mark_ms(u64 at){ return at==~0ull?-1:(long long)((unsigned __int128)at*1000/g_cpu_hz); }
