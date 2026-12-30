/* Command line, start-up and end of a run: batch mode, live mode (live.c) and lockstep mode (control.c).
 * Exit codes: see the usage text.
 * Part of mk4emu; home: the mk4-nav-re project of karpilin. */
#include "machine.h"
#include <stdlib.h>
#include <string.h>
#include <signal.h>
#include <time.h>

static void on_sig(int s){ (void)s; g_cpu.halt=HALT_SIGNAL; }
static u32 num(const char*s){ return (u32)strtoull(s,0,0); }
static void usage(void){ fprintf(stderr,
"mk4emu --rom FILE | --load FILE@ADDR --entry ADDR | --boot-nand --nand FILE [options]   (console UART on stdin/stdout, diagnostics on stderr)\n"
"  --load FILE@ADDR    load a file into RAM (kseg0 address); repeatable\n"
"  --entry ADDR        start here instead of the reset vector\n"
"  --poke ADDR=VAL     store a word in RAM before start; repeatable. These three are applied again at every reset\n"
"  --reg PADDR=VAL     force reads of a hardware register; repeatable\n"
"  --nand FILE         NAND image (page data + spare)\n"
"  --nand-save FILE    write the (possibly modified) NAND image at exit; the input is never changed\n"
"  --nvram FILE        contents of the NVSRAM at start, 8192 bytes (default: all zero; live mode with --state loads its own)\n"
"  --nvram-save FILE   write the NVSRAM at exit\n"
"  --boot-nand         stand-in for boot stages 1 and 2: start /compunit/boot/code/lowboot from the flash, or the reserve lowboo1\n"
"                      when that is missing or damaged. --load, --poke and --entry come after it and win\n"
"  --boot-fallback FILE   with --boot-nand: start this file at 0x80020000 when neither is usable\n"
"  --nand-log FILE     one line per page read, page program and block erase: emulated ms, block, page, pc\n"
"  --nand-fail-after N drop every page program and block erase after the first N, as if the supply had failed\n"
"  --ram MB            RAM size (default 64)     --prid X   (default 0x2200)\n"
"  --tlb               core has the 64-entry TLB (sets CCFG bit 15)\n"
"  --console spil:N|dbg:N   which UART is wired to stdio (default: both spil:1, the OS console, and dbg:0, the boot console)\n"
"  --max-insn N        stop after N instructions --cpu-hz N instructions per emulated second\n"
"  --break ADDR        stop at ADDR; repeatable\n"
"  --break MODULE+OFF  stop at this offset (hex) in an OS-9000 module, from the moment the kernel knows the module; repeatable\n"
"  --trace FILE [--trace-range LO:HI] [--trace-from N]   instruction trace\n"
"  --mmio-trace[=2]    print unmodelled (2: all) register accesses as they happen\n"
"  --exc               print CPU exceptions      --quiet    no report at exit\n"
"  --shot FILE.png     write the composed picture at exit\n"
"  --dump FILE         write RAM to FILE at exit\n"
"  --disc FILE         disc image in the drive: 2048-byte sectors or raw CD (2352); without it the drive is empty\n"
"  --disc-patch FILE   replace bytes of the disc's user data, the image is not changed; repeatable.\n"
"                      Lines: <byte offset, decimal or 0x hex> <hex bytes>, # starts a comment\n"
"  --atapi-log FILE    log every packet command; after a READ that delivered data: READ <emulated ms> <LBA> <sectors>\n"
"  --drive-latency US  time from a packet to the answer of a command without disc access (default 3000, at least 100)\n"
"  --drive-seek MS     more time for a READ that does not start where the last one ended (default 0)\n"
"  --drive-rate KB/S   transfer rate of READ in units of 1000 bytes/s, at least 10 (default: 400 us per sector)\n"
"  --drive-eject MS    time the loader moves after an eject command (default 0)\n"
"  --drive-attention   the disc present at power-on reports UNIT ATTENTION 6/28/00 once, as one that is put in later always does\n"
"  --bus-log FILE      log frames sent and injected on the four SC28L92 lines (I-Bus is one of them)\n"
"  --speech-log PREFIX list the clips sent to the speech output in PREFIX.txt, their data in PREFIX.adpcm, their sound in PREFIX.wav\n"
"  --bus-script FILE   inject frames: lines of <ms> <line 0-3> <hex bytes without checksum>\n"
"  --gps LAT,LON[,ALT] connect a GPS receiver with a fix at this place, altitude in metres (default: nothing connected; 45 m)\n"
"  --gps-set KEY=VALUE property of the receiver; repeatable: sats=0..12 (default 6; below 3 no fix, 3 = 2D), antenna=ok|open|short,\n"
"                      cold=SECONDS without time and fix, date=YYYY-MM-DD[Thh:mm:ss] (UTC), weeks=full|rolled, pps=off|on, alt=METRES\n"
"  --gps-log FILE      log the packets on the line to the GPS receiver: <ms> IN|OUT <id and data in hex>, OUT = sent by the unit\n"
"  --power-off-at MS   raise the power line at this time; the unit saves its settings about 60 s later, releases its\n"
"                      power hold and the run ends (exit code 6)\n"
"  --power-on-at MS    lower the power line again at this time. Within about 56 s of --power-off-at the unit carries on;\n"
"                      later it finishes saving and then resets itself\n"
"  --reset-continue    batch runs: when the software resets the unit, reset in place and go on (default: end with exit code 3)\n"
"  --power-log FILE    log writes to the power hold (FF905110) and reset (FF908014) registers, the power line, resets, switch-off\n"
"  --adc SEL=VAL       12-bit reading of the ADC input with this 9-bit selector, e.g. 0x1A0=3475; all=VAL sets every input;\n"
"                      repeatable, in the order given (the gyro, selector 2, is written again by every W command)\n"
"  --no-idle-skip      execute the kernel idle loop instead of jumping to the next event\n"
"  --syscalls FILE     log every system call: time, process, call, its block, where from; and its result when it returns\n"
"  --syscalls-only A,B only these calls (names such as I_OPEN or open, or hex codes)\n"
"  --syscalls-pid A,B  only these processes (numbers, or names of their modules)\n"
"  --spil-log PREFIX   write the output of the four SPIL UARTs to PREFIX0..PREFIX3\n"
"  --spil-fast         SPIL channels 1-3 send a byte in no time and console input is not paced (as before)\n"
"  --gdc-regs FILE     write the display registers at exit: lines of <address> <value>\n"
"  --gdc-log FILE      chronological display register writes, same format\n"
"lockstep mode, time advances only on command:\n"
"  --control PATH|fd:N  Unix socket to create, or number of an inherited connected socket; not with live options or --max-insn\n"
"live options:\n"
"  --realtime          run at the speed of the clock on the wall\n"
"  --web PORT [--web-bind ADDR]   page with screen and controls (default address 127.0.0.1)\n"
"  --web-page FILE     the page (default: live.html beside the program, else in the directory above)\n"
"  --bus-sock PORT     bus port for other programs, 127.0.0.1 only\n"
"  --state DIR         keep DIR/nand.img and DIR/nvram.bin up to date (nvram.bin is also loaded at start)\n"
"  --discs DIR         where the page finds disc images\n"
"  --vehicle-sim FILE  start this program (vehicle_sim.py) as a client of the bus port\n"
"the car, in all modes:\n"
"  --car LIST          modules on the I-Bus: comma list of ike,bmbt,rad,cdc,gm,lcm,pdc,rls,tv,tel, or full, or none, in place of the\n"
"                      stand-in for cluster and board monitor that live and lockstep runs have without it; not with --vehicle-sim\n"
"  --car-set \"NAME=VALUE ...\"   state of the car at start, as the command J takes it; repeatable\n"
"  --monitor 4:3|16:9  what the board monitor calls itself (default 4:3); the software goes by it from its next start on\n"
"live and lockstep:\n"
"  --ignition N        state reported at start (default 3)\n"
"  --no-answers        no built-in stand-in for cluster and board monitor, and no modules of --car\n"
"  --auto-power        the power line follows the car: low while the ignition is on or a frame from the car came within 2 s,\n"
"                      else high, so that ignition off alone makes the unit save and switch off (an invented rule); not\n"
"                      with --power-off-at or --power-on-at\n"
"A reset asked for by the software is carried out in place in live mode and in lockstep mode (RAM, flash and time are kept).\n"
"exit codes: 0 --max-insn reached, lockstep quit or live mode ended; 1 a file or socket failed; 2 usage; 3 the firmware asked for a\n"
"reset (batch runs without --reset-continue, or a reset loop); 4 --break reached; 5 interrupted by a signal or by the loss of the\n"
"lockstep client; 6 the unit switched itself off (batch runs); 7 --boot-nand found nothing to start\n"); exit(2); }

/* decimal value of an option, within limits */
static u32 count(const char*s,unsigned long lo,unsigned long hi){ char*e; unsigned long v=strtoul(s,&e,10); if(*s<'0'||*s>'9'||*e||v<lo||v>hi) usage(); return (u32)v; }

int main(int argc,char**argv){
    const char*fallback=0,*disc=0,*shot=0,*control=0,*rom=0,*nand=0,*nsave=0,*nvr=0,*nvsave=0,*gregs=0,*dump=0,*tracef=0; u64 max=~0ull,tfrom=0; u32 prid=0x2200,entry=0,tlo=0,thi=0xFFFFFFFFu; int tlb=0,bnand=0,quiet=0,ec=0,rc=0,rgo=0;
    const char*loads[16]; int nl=0; const char*pokes[64]; int np=0; u32 brk[8]; int nb=0; double poff=-1,pon=-1; const char*cset[16]; int nc=0; const char*mbrk[32]; int nmb=0;
    for(int i=1;i<argc;i++){ char*a=argv[i];
#define ARG (i+1<argc?argv[++i]:(usage(),""))
        if(!strcmp(a,"--rom")) rom=ARG; else if(!strcmp(a,"--nand")) nand=ARG; else if(!strcmp(a,"--nand-save")) nsave=ARG;
        else if(!strcmp(a,"--nvram")) nvr=ARG; else if(!strcmp(a,"--nvram-save")) nvsave=ARG;
        else if(!strcmp(a,"--boot-nand")) bnand=1; else if(!strcmp(a,"--boot-fallback")) fallback=ARG; else if(!strcmp(a,"--nand-log")){ if(nand_log(ARG)) return 1; }
        else if(!strcmp(a,"--nand-fail-after")){ char*s=ARG,*e; g_nand_fail=strtoull(s,&e,0); if(*s<'0'||*s>'9'||*e) usage(); }
        else if(!strcmp(a,"--load")&&nl<16) loads[nl++]=ARG; else if(!strcmp(a,"--entry")) entry=num(ARG);
        else if(!strcmp(a,"--poke")&&np<64) pokes[np++]=ARG;
        else if(!strcmp(a,"--reg")){ char*s=ARG; char*e=strchr(s,'='); if(!e)usage(); u32 p=num(s); if(p>=0x80000000u&&p<0xC0000000u)p&=0x1FFFFFFFu; machine_override(p,num(e+1)); }
        else if(!strcmp(a,"--ram")) g_ram_size=num(ARG)<<20; else if(!strcmp(a,"--prid")) prid=num(ARG);
        else if(!strcmp(a,"--tlb")) tlb=1; else if(!strcmp(a,"--max-insn")) max=strtoull(ARG,0,0);
        else if(!strcmp(a,"--cpu-hz")) g_cpu_hz=strtoull(ARG,0,0);
        else if(!strcmp(a,"--console")){ char*s=ARG; g_console_spil=g_console_16550=-1; if(!strncmp(s,"spil:",5)) g_console_spil=atoi(s+5); else if(!strncmp(s,"dbg:",4)) g_console_16550=atoi(s+4); else usage(); }
        else if(!strcmp(a,"--break")&&i+1<argc&&(argv[i+1][0]<'0'||argv[i+1][0]>'9'||strchr(argv[i+1],'+'))&&nmb<32) mbrk[nmb++]=ARG;   /* MODULE+OFFSET: debug.c */
        else if(!strcmp(a,"--break")&&nb<8) brk[nb++]=num(ARG); else if(!strcmp(a,"--trace")) tracef=ARG;
        else if(!strcmp(a,"--trace-from")) tfrom=strtoull(ARG,0,0);
        else if(!strcmp(a,"--trace-range")){ char*s=ARG; char*e=strchr(s,':'); if(!e)usage(); tlo=num(s); thi=num(e+1); }
        else if(!strcmp(a,"--mmio-trace")) g_mmio_trace=1; else if(!strcmp(a,"--mmio-trace=2")) g_mmio_trace=2;
        else if(!strcmp(a,"--exc")) ec=1; else if(!strcmp(a,"--quiet")) quiet=1; else if(!strcmp(a,"--dump")) dump=ARG; else if(!strcmp(a,"--shot")) shot=ARG;
        else if(!strcmp(a,"--bus-log")) bus_log(ARG); else if(!strcmp(a,"--bus-script")){ if(bus_script(ARG)) return 1; }
        else if(!strcmp(a,"--adc")){ char*v=ARG,*e,*z; int all=!strncmp(v,"all=",4); unsigned long s=strtoul(v,&e,0);
            if(all) e=v+3; else if(e==v||*e!='='||s>0x1FF) usage();
            unsigned long r=strtoul(e+1,&z,0); if(z==e+1||*z||r>0xFFF) usage();
            adc_set(all?-1:(int)s,(u32)r); }
        else if(!strcmp(a,"--disc"))disc=ARG; else if(!strcmp(a,"--disc-patch")){ if(atapi_patch(ARG)) return 1; }
        else if(!strcmp(a,"--atapi-log")){ if(atapi_log(ARG)) return 1; }
        else if(!strcmp(a,"--drive-latency")) g_drive_latency=count(ARG,100,10000000); else if(!strcmp(a,"--drive-seek")) g_drive_seek=count(ARG,0,60000);
        else if(!strcmp(a,"--drive-rate")) g_drive_rate=count(ARG,10,100000); else if(!strcmp(a,"--drive-eject")) g_drive_eject=count(ARG,0,60000);
        else if(!strcmp(a,"--drive-attention")) g_drive_attention=1;
        else if(!strcmp(a,"--control")) control=ARG; else if(!strcmp(a,"--no-answers")) g_answers=0; else if(!strcmp(a,"--ignition")) g_ign=atoi(ARG)&7;
        else if(!strcmp(a,"--car")){ if(mods_option(ARG)) usage(); } else if(!strcmp(a,"--car-set")&&nc<16) cset[nc++]=ARG;
        else if(!strcmp(a,"--monitor")){ char*s=ARG; g_wide=!strcmp(s,"16:9"); if(!g_wide&&strcmp(s,"4:3")) usage(); }
        else if(!strcmp(a,"--gps")){ char*v=ARG,*e; double la=strtod(v,&e); if(*e!=',') usage(); vehicle_place(la,strtod(e+1,&e)); if(*e==','){ char h[64]; snprintf(h,sizeof h,"alt=%s",e+1); if(gps_set(h)) usage(); } else if(*e) usage(); g_gps_on=g_gps_present=1; }
        else if(!strcmp(a,"--gps-set")){ char*s=ARG; const char*w=gps_set(s); if(w){ fprintf(stderr,"--gps-set %s: expected %s\n",s,w); return 2; } }
        else if(!strcmp(a,"--gps-log")) gps_log(ARG);
        else if(!strcmp(a,"--power-off-at")) poff=atof(ARG); else if(!strcmp(a,"--power-on-at")) pon=atof(ARG);
        else if(!strcmp(a,"--power-log")){ if(power_log_open(ARG)) return 1; }
        else if(!strcmp(a,"--reset-continue")) rgo=1; else if(!strcmp(a,"--auto-power")) g_auto_power=1;
        else if(!strcmp(a,"--no-idle-skip")) g_idle_skip=0; else if(!strcmp(a,"--spil-fast")) g_spil_fast=1;
        else if(!strcmp(a,"--syscalls")) { g_cpu.sysc=fopen(ARG,"w"); if(!g_cpu.sysc){ perror("--syscalls"); return 1; } }
        else if(!strcmp(a,"--syscalls-only")){ if(os9_syscall_filter(ARG,0)) usage(); } else if(!strcmp(a,"--syscalls-pid")) os9_syscall_filter(0,ARG);
        else if(!strcmp(a,"--spil-log")) spil_log(ARG); else if(!strcmp(a,"--speech-log")) speech_log(ARG);
        else if(!strcmp(a,"--gdc-regs")) gregs=ARG; else if(!strcmp(a,"--gdc-log")) gdc_log(ARG);
        else { int k=live_option(a,i+1<argc?argv[i+1]:0); if(!k) usage(); i+=k-1; }
    }
    if((!rom&&!nl&&!bnand)||(bnand&&!nand)||(fallback&&!bnand)) usage();
    if(control&&(g_live||max!=~0ull||tracef)) usage();
    /* the automatic line would undo --power-off-at at once, and a batch run has no ignition to switch */
    if(g_auto_power&&(poff>=0||pon>=0||!(control||g_live))){ fprintf(stderr,"--auto-power is for live and lockstep mode, and not together with --power-off-at or --power-on-at\n"); return 2; }
    if(disc&&atapi_open(disc)) return 1;          /* after all --disc-patch options */
    machine_init(); cpu_reset(&g_cpu,prid,(3u<<19)|(2u<<16));   /* Config: 8 KB I-cache, 4 KB D-cache (guess) */
    if(rom){ FILE*f=fopen(rom,"rb"); if(!f){perror(rom);return 1;} size_t n=fread(g_rom,1,g_rom_size,f); fclose(f); fprintf(stderr,"rom: %zu bytes\n",n); }
    else machine_builtin_rom();
    if(nand&&nand_open(nand)){ fprintf(stderr,"cannot open NAND image\n"); return 1; }
    /* --boot-nand, --load, --poke and --entry are handed to the machine, which carries them out in this order now and again at every reset */
    if(bnand) machine_boot_nand(fallback);
    for(int i=0;i<nl;i++){ char b[1024]; snprintf(b,sizeof b,"%s",loads[i]); char*at=strrchr(b,'@'); if(!at)usage(); *at=0; u32 p=num(at+1)&0x1FFFFFFFu;
        if(p>=g_ram_size) usage();
        if(machine_boot_load(b,p)){ perror(b); return 1; } }
    for(int i=0;i<np;i++){ const char*e=strchr(pokes[i],'='); if(!e)usage(); u32 p=num(pokes[i])&0x1FFFFFFFu; if(machine_boot_poke(p,num(e+1)))usage(); }
    machine_boot_entry(entry); if(machine_boot()){ fprintf(stderr,"boot: nothing to start\n"); return 7; }
    if(nvr&&nvram_load(nvr)){ fprintf(stderr,"%s: cannot read 8192 bytes of NVSRAM\n",nvr); return 1; }
    if(tlb){ g_cpu.tlb_on=1; Dev*d=machine_find(0xFFFEE000u); d->store[0]|=0x8000; }
    memcpy(g_cpu.brk,brk,sizeof brk); g_cpu.nbrk=nb; g_cpu.exc_log=ec;
    for(int i=0;i<nmb;i++){ const char*r=debug_break(mbrk[i]); if(r){ fprintf(stderr,"--break %s: %s\n",mbrk[i],r); return 2; } }
    struct sigaction sa={0}; sa.sa_handler=on_sig; sigaction(SIGINT,&sa,0); sigaction(SIGTERM,&sa,0);   /* no SA_RESTART: must end a blocking read */
    if(poff>=0) g_power_off_at=(u64)(poff*g_cpu_hz/1000);
    if(pon>=0) g_power_on_at=(u64)(pon*g_cpu_hz/1000);
    mods_start(); for(int i=0;i<nc;i++){ const char*w=mods_set(cset[i]); if(w){ fprintf(stderr,"--car-set %s: %s\n",cset[i],w); return 2; } }
    if(control){ g_control=g_car=g_no_stdin=1; if(disc) snprintf(g_disc_name,sizeof g_disc_name,"%s",disc); if(control_open(control)) return 1; }
    if(live_start(argv,disc)) return 1;
    struct timespec t0,t1; clock_gettime(CLOCK_MONOTONIC,&t0);
    if(tracef){ if(tfrom) machine_run(tfrom<max?tfrom:max); g_cpu.trace=fopen(tracef,"w"); if(!g_cpu.trace){ perror(tracef); return 1; } g_cpu.trace_lo=tlo; g_cpu.trace_hi=thi; }
    if(control){ if(control_run()) rc=5; }
    else for(;;){ machine_run(max);                         /* live mode, and batch runs with --reset-continue, go on after a reset */
        if(!machine_wants_reset()||!(g_live||rgo)||machine_reset()) break; }
    if(!rc) rc=machine_wants_reset()||g_cpu.halt==HALT_LOOP?3:g_cpu.halt==HALT_BREAK?4:g_cpu.halt==HALT_SIGNAL&&!g_live?5:g_cpu.halt==HALT_OFF&&!g_live?6:0;
    if(control&&rc!=5) rc=0;
    clock_gettime(CLOCK_MONOTONIC,&t1); double s=(t1.tv_sec-t0.tv_sec)+(t1.tv_nsec-t0.tv_nsec)*1e-9;
    fflush(stdout); live_end();
    if(!quiet){ machine_report(stderr); fprintf(stderr,"== %.2f s host time, %.0f M instructions/s\n",s,g_cpu.icount/s/1e6); }
    if(nsave&&nand&&nand_save(nsave)){ perror(nsave); rc=1; }
    if(nvsave&&nvram_save(nvsave)){ perror(nvsave); rc=1; }
    if(gregs&&gdc_save_regs(gregs)){ perror(gregs); rc=1; }
    if(shot&&picture_save(shot)){ perror(shot); rc=1; }
    if(dump){ FILE*f=fopen(dump,"wb"); int bad=!f||fwrite(g_ram,1,g_ram_size,f)!=g_ram_size; if(f&&fclose(f)) bad=1; if(bad){ perror(dump); rc=1; } }
    return rc;
}
