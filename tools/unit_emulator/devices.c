/* On-chip and board devices: interrupt controller, timers, ADC, display registers, UARTs, bus controllers, GPIO,
 * debug board, and the table of all devices. Addresses and bits are inferred from the drivers.
 * Part of mk4emu; home: the mk4-nav-re project of karpilin. */
#include "machine.h"
#include <string.h>
#include <stdlib.h>
#include <unistd.h>
#include <poll.h>
#include <stdarg.h>

/* ---------------- power log (--power-log): every write to the power hold and reset registers, every change of the
 * power line, resets and the switch-off with its reason; one line each: <emulated ms> <text>, and for a register write
 * (text starts with W) the place of the instruction as module+offset ---------------- */
static FILE*pw_logf;
int power_log_open(const char*p){ pw_logf=fopen(p,"w"); if(!pw_logf) perror(p); return pw_logf?0:-1; }
void power_log(const char*fmt,...){ if(!pw_logf) return; va_list ap; va_start(ap,fmt);
    fprintf(pw_logf,"%.3f ",(double)g_cpu.icount*1000/(double)g_cpu_hz); vfprintf(pw_logf,fmt,ap); va_end(ap);
    if(fmt[0]=='W'){ fputs(" pc=",pw_logf); describe_pc(pw_logf,g_cpu.ipc); }
    fputc(10,pw_logf); fflush(pw_logf); }

/* ---------------- interrupt controller 0xFFFEC000 ---------------- */
static u64 irq_pend; static u32 irc_mask, irc_mode; static u8 irc_level[64];
static void irq_update(void){
    int best=-1,bl=0;
    for(int s=1;s<64;s++) if(irq_pend>>s&1){ int l=irc_level[s]&15; if(l>(int)(irc_mask&15)&&l>bl){ bl=l; best=s; } }
    g_cpu.irq_req=best>=0; g_cpu.irq_ip=best>=0?(u32)best<<10:0;
}
void irq_set(int s,int level){ u64 o=irq_pend; if(level) irq_pend|=1ull<<s; else irq_pend&=~(1ull<<s); if(o!=irq_pend) irq_update(); }
/* The pulse of the GPS receiver is an edge: the request stays until the handler writes to the byte FFFEC00D. The upper three bits of
 * that byte name the edge source to acknowledge (the handlers of the bus errors write 60, 80 and A0 hex), 0 is the pulse. The driver
 * sets the two mode bits of the pulse, FFFEC00E bits 1:0, to 3; before that a pulse is not seen. Inferred from these writes. */
static u64 pps_n,pps_seen,pps_ack;
void irc_pulse(void){ pps_n++; if((irc_mode&3)==3){ pps_seen++; irq_set(29,1); } }
static u32 irc_rd(Dev*d,u32 o,int sz){ (void)d;
    u32 w=0; u32 a=o&~3u;
    if(a==0) w=~(u32)irq_pend; else if(a==4) w=~(u32)(irq_pend>>32);
    else if(a==8) w=irc_mask; else if(a==12) w=irc_mode;
    else if(a>=0x10&&a<0x50){ u32 i=a-0x10; w=irc_level[i]|irc_level[i+1]<<8|irc_level[i+2]<<16|(u32)irc_level[i+3]<<24; }
    return sz==4?w:sz==2?(w>>((~o&2)*8))&0xFFFF:(w>>((~o&3)*8))&0xFF;
}
static void irc_wr(Dev*d,u32 o,int sz,u32 v){
    u32 a=o&~3u; if(o==0xD&&sz==1&&!(v&0xE0)){ pps_ack+=irq_pend>>29&1; irq_pend&=~(1ull<<29); }
    if(sz!=4){ u32 w=irc_rd(d,a,4); int sh=sz==2?(int)(~o&2)*8:(int)(~o&3)*8; u32 m=(sz==2?0xFFFFu:0xFFu)<<sh; v=(w&~m)|(v<<sh); }
    if(a==8) irc_mask=v; else if(a==12) irc_mode=v;
    else if(a>=0x10&&a<0x50) for(int k=0;k<4;k++) irc_level[a-0x10+k]=(u8)(v>>(8*k));
    irq_update();
}

static void adc_poll(void); static void cu_poll(void); static void spk_poll(void);
/* ---------------- timers 0xFF905000 ---------------- */
static struct { u32 ctrl,stat,reload,presc; u64 next; } t0;
static u32 tmr_store[0x400/4];
static u64 t0_period(void){ /* 27 MHz input assumed (prescaler 27000 = 1 ms) */
    u64 cyc=(u64)(t0.presc?t0.presc:1)*(t0.reload?t0.reload:1); u64 p=cyc*g_cpu_hz/27000000; return p?p:1; }
void timer_poll(void){
    if((t0.ctrl&1) && g_cpu.icount>=t0.next){ t0.stat|=1; t0.next+=t0_period(); if(t0.next<g_cpu.icount) t0.next=g_cpu.icount+t0_period(); }
    irq_set(23,(t0.ctrl&4)&&(t0.stat&1));
    cu_poll(); adc_poll(); spk_poll(); atapi_poll();
}
/* compare units 0-7: +200+4n control (bit 0 interrupt enable, bit 1 write-1 acknowledge), +220+4n value matched
 * against the free-running counter +248 (1 MHz: 27 MHz / divider +24C, which the driver sets to 27) */
static const int cmpsrc[8]={28,26,19,15,9,7,4,1};
static struct { u32 ctrl,val; u8 pend; u64 at; } cu[8]; static u64 cu_next=~0ull;
static void cu_sched(void){ cu_next=~0ull; for(int i=0;i<8;i++) if((cu[i].ctrl&1)&&cu[i].at<cu_next) cu_next=cu[i].at; }
static void cu_set(int n){
    u64 t=machine_ticks(1000000); u32 dl=cu[n].val-(u32)t;
    u64 tt=t+(dl?dl:1ull<<32); cu[n].at=(u64)(((unsigned __int128)tt*g_cpu_hz+999999)/1000000);
}
static void cu_poll(void){
    if(g_cpu.icount<cu_next) return;
    for(int i=0;i<8;i++) if((cu[i].ctrl&1)&&g_cpu.icount>=cu[i].at){ cu[i].pend=1; cu_set(i); irq_set(cmpsrc[i],1); }
    cu_sched();
}
static u32 tmr_rd(Dev*d,u32 o,int sz){ (void)d;
    if(o>=0x200&&o<0x220) return cu[(o-0x200)>>2].ctrl|2;
    if(o>=0x220&&o<0x240) return cu[(o-0x220)>>2].val;
    switch(o){
    case 0x100: return t0.ctrl; case 0x104: return t0.stat; case 0x108: return t0.reload; case 0x10C: return t0.presc;
    case 0x000: return tmr_store[0]; case 0x008: return wheel_read();
    case 0x248: return (u32)machine_ticks(1000000);            /* rate is a guess: 1 MHz */
    }
    mmio_note(d->base+o,sz,0,tmr_store[(o&0x3FF)>>2]);
    return tmr_store[(o&0x3FF)>>2];
}
/* +110 bit 1, the power hold: dr_syscon pulses it low for a few instructions once a second (a watchdog trigger by the
 * look of it) and leaves it low when the shutdown is finished; lowboot leaves it low when it finds the power line high
 * at start. The unit counts as off when the bit has been low for HOLD_OFF_MS, counted from the first write that cleared
 * it after it was last set, while the power line is high. A register that was never written does not count: the first
 * write comes seconds after power-on. The time is invented; measured low time of a pulse: under 1 us. */
#ifndef HOLD_OFF_MS
#define HOLD_OFF_MS 100
#endif
static u64 hold_low=~0ull;                                  /* when the bit was cleared; ~0: it is set, or was never written */
int power_hold_released(void){ return hold_low!=~0ull&&g_cpu.icount>=hold_low+HOLD_OFF_MS*g_cpu_hz/1000; }
void power_line(int high){ if(g_power_pin==high) return; g_power_pin=high; power_log("power line %s",high?"high: the car wants the unit off":"low: the car keeps the unit on"); }
static void tmr_wr(Dev*d,u32 o,int sz,u32 v){
    if(o>=0x200&&o<0x220){ int n=(o-0x200)>>2; if((v&1)&&!(cu[n].ctrl&1)) cu_set(n); cu[n].ctrl=v&~2u; if(v&2) cu[n].pend=0;
        irq_set(cmpsrc[n],cu[n].pend&&(cu[n].ctrl&1)); cu_sched(); return; }
    if(o>=0x220&&o<0x240){ int n=(o-0x220)>>2; cu[n].val=v; cu_set(n); cu_sched(); return; }
    switch(o){
    case 0x100: if((v&1)&&!(t0.ctrl&1)) t0.next=g_cpu.icount+t0_period(); t0.ctrl=v; if(v&4) t0.stat=0; timer_poll(); return;
    case 0x000: tmr_store[0]=v; wheel_control(v); return;
    case 0x104: return;
    case 0x108: t0.reload=v; return; case 0x10C: t0.presc=v; return;
    case 0x110: if(v&2) hold_low=~0ull; else if(hold_low==~0ull) hold_low=g_cpu.icount;
        power_log("W FF905110 = %08x: hold bit %s",v,(v&2)?"high":"low"); break;
    }
    mmio_note(d->base+o,sz,1,v); tmr_store[(o&0x3FF)>>2]=v;
}

/* ---------------- ADC 0xFF907000 ----------------
 * +4 control (bit 0 start, 2 interrupt enable, 7 write-1 acknowledge), +C input selector (9 bits), +10 result (12 bits
 * at 8; the driver masks the low byte off, so nothing is put there).
 * The driver knows sixteen inputs by the selectors below. Their readings here are the ones the driver itself holds
 * before its first conversion, the best founded numbers there are, except the gyro (ADC_GYRO in machine.h), which
 * rests at mid-scale. What most of them measure is unknown. Every other selector reads mid-scale (invented).
 * --adc changes them. */
static const u16 adc_sel[16]={0x002,0x012,0x00A,0x01A,0x006,0x016,0x00E,0x01E,0x020,0x120,0x0A0,0x1A0,0x060,0x160,0x0E0,0x1E0};
static const u16 adc_rest[16]={2043,1489,1695,4095,18,2391,186,1024,2393,739,2702,3475,3475,3475,3276,7};
static u16 adc_v[512]; static u8 adc_ready; static u64 adc_n[512];
static void adc_init(void){
    if(adc_ready) return;
    adc_ready=1; for(int i=0;i<512;i++) adc_v[i]=0x800;
    for(int i=0;i<16;i++) adc_v[adc_sel[i]]=adc_rest[i];
    adc_v[ADC_GYRO]=0x800; }
void adc_set(int sel,u32 v){                                /* sel -1: all */
    adc_init(); if(v>0xFFF) v=0xFFF;
    for(int i=0;i<512;i++) if(sel<0||i==(sel&0x1FF)) adc_v[i]=(u16)v; }
static u32 adc_r[0x40]; static u8 adc_pend; static u64 adc_done=~0ull;
static void adc_poll(void){ if(g_cpu.icount>=adc_done){ adc_done=~0ull; adc_pend=1; adc_n[adc_r[3]&0x1FF]++; }
    irq_set(27,adc_pend&&(adc_r[1]&4)); }
static u32 adc_rd(Dev*d,u32 o,int sz){ (void)sz; if(o<0x1000||o>=0x1100){ u32 w=d->store[o>>2]; mmio_note(d->base+o,sz,0,w); return w; }
    o-=0x1000; if(o==0x10){ adc_init(); return (u32)adc_v[adc_r[3]&0x1FF]<<8; } return adc_r[(o>>2)&0x3F]; }
static void adc_wr(Dev*d,u32 o,int sz,u32 v){ if(o<0x1000||o>=0x1100){ d->store[o>>2]=v; mmio_note(d->base+o,sz,1,v); return; }
    o-=0x1000; if(o==4){ if(v&0x80) adc_pend=0; if(v&1) adc_done=g_cpu.icount+g_cpu_hz/20000; v&=~0x81u; }
    adc_r[(o>>2)&0x3F]=v; irq_set(27,adc_pend&&(adc_r[1]&4)); }

/* ---------------- speech output 0xFF903000 (from fm_speech) ----------------
 * DMA channel that feeds an OKI MSM6585 ADPCM decoder: +0 physical address, +4 length in bytes (writing it starts the clip),
 * +8 control (0 run, 1 write-1 acknowledge done, 2 write-1 acknowledge error, 3 interrupt enable),
 * +C status (1 done, 2 error, 3 interrupt enabled). Interrupt source 12 when a clip has been played.
 * Two 4-bit samples per byte at 16 kHz: the pitch of the voices in the .csf files is that of a woman and a man only at this rate.
 * An address in kseg0 or kseg1 is taken as the physical one behind it (the stock driver converts it itself).
 * Invented: a bad address gives the error bit; clearing the run bit ends the clip without an interrupt. */
#define SPK_RATE 8000u                                     /* bytes per second */
static struct { u32 addr,len,ctl,stat; u64 done; } spk={.done=~0ull}; static u64 spk_n,spk_bytes; static FILE*spk_txt,*spk_raw,*spk_wav; static u32 spk_wavn;
/* OKI 4-bit ADPCM, the high nibble first: 49 steps of 16 * 1.1^n, 12-bit samples, given here in the upper bits of 16. The voices are
 * encoded word by word from the zero state, so every clip starts with a new SpeechState. */
void speech_decode(SpeechState*s,const u8*b,size_t n,s16*o){
    static const s16 step[49]={16,17,19,21,23,25,28,31,34,37,41,45,50,55,60,66,73,80,88,97,107,118,130,143,157,173,190,209,230,253,279,307,337,371,
        408,449,494,544,598,658,724,796,876,963,1060,1166,1282,1411,1552};
    static const s8 move[8]={-1,-1,-1,-1,2,4,6,8};
    for(size_t i=0;i<2*n;i++){ int c=i&1?b[i/2]&15:b[i/2]>>4,k=step[s->index];
        int d=(k>>3)+(c&4?k:0)+(c&2?k>>1:0)+(c&1?k>>2:0), v=s->value+(c&8?-d:d), x=s->index+move[c&7];
        s->value=v<-2048?-2048:v>2047?2047:v; s->index=x<0?0:x>48?48:x; o[i]=(s16)(s->value*16); } }
static void le(u8*p,u32 v,int n){ for(int i=0;i<n;i++) p[i]=(u8)(v>>(8*i)); }
static void wav_add(const u8*b,u32 n){                     /* the clips one after the other, without the pauses; the file is complete after each */
    u8 h[44]="RIFF....WAVEfmt "; le(h+16,16,4); le(h+20,1,2); le(h+22,1,2); le(h+24,2*SPK_RATE,4); le(h+28,4*SPK_RATE,4); le(h+32,2,2); le(h+34,16,2); memcpy(h+36,"data",4);
    spk_wavn+=n*4; le(h+4,36+spk_wavn,4); le(h+40,spk_wavn,4); fseek(spk_wav,0,SEEK_SET); fwrite(h,1,sizeof h,spk_wav); fseek(spk_wav,0,SEEK_END);
    SpeechState s={0,0}; s16 o[2048]; u8 q[sizeof o];
    for(u32 i=0,k;i<n;i+=k){ k=n-i>1024?1024:n-i; speech_decode(&s,b+i,k,o); for(u32 j=0;j<2*k;j++) le(q+2*j,(u32)o[j],2); fwrite(q,4,k,spk_wav); }
    fflush(spk_wav); }
void speech_log(const char*prefix){ char b[512]; snprintf(b,sizeof b,"%s.txt",prefix); if(!(spk_txt=fopen(b,"w"))) perror(b);
    snprintf(b,sizeof b,"%s.adpcm",prefix); if(!(spk_raw=fopen(b,"wb"))) perror(b);
    snprintf(b,sizeof b,"%s.wav",prefix); if(!(spk_wav=fopen(b,"wb"))) perror(b); else wav_add(0,0); }
/* The last clips for the lockstep commands "speech" and "clip": at most CLIPS of them and CLIP_BYTES together, a longer one alone. */
#define CLIPS 1024
#define CLIP_BYTES (8u<<20)
static SpeechClip clips[CLIPS]; static u64 clip0; static size_t clip_held;   /* clips clip0 to spk_n-1 are kept */
u64 speech_clips(u64*first){ if(first) *first=clip0; return spk_n; }
const SpeechClip *speech_clip(u64 n){ return n>=clip0&&n<spk_n?&clips[n%CLIPS]:0; }
static void spk_clip(const u8*b,u32 n){                    /* a clip starts */
    while(clip0<spk_n&&(spk_n-clip0==CLIPS||clip_held+n>CLIP_BYTES)){ SpeechClip*o=&clips[clip0++%CLIPS]; clip_held-=o->len; free(o->data); o->data=0; }
    SpeechClip*c=&clips[spk_n%CLIPS]; *c=(SpeechClip){g_cpu.icount,n,crc32_of(b,n),malloc(n)}; if(!c->data) abort();
    memcpy(c->data,b,n); clip_held+=n; live_speech(spk_n,b,n); spk_n++; spk_bytes+=n;
    if(spk_txt){ fprintf(spk_txt,"%.1f ms %u bytes %.2f s\n",(double)g_cpu.icount*1000/g_cpu_hz,n,(double)n/SPK_RATE); fflush(spk_txt); }
    if(spk_raw){ fwrite(b,1,n,spk_raw); fflush(spk_raw); }
    if(spk_wav) wav_add(b,n); }
static void spk_irq(void){ irq_set(12,(spk.ctl&8)&&(spk.stat&6)); }
static void spk_poll(void){ if(g_cpu.icount>=spk.done){ spk.done=~0ull; spk.stat|=2; spk_irq(); } }
static u32 spk_rd(Dev*d,u32 o,int sz){ if(sz==4) switch(o-0x2000){ case 0: return spk.addr; case 4: return spk.len; case 8: return spk.ctl; case 12: return spk.stat|(spk.ctl&8); }
    u32 w=d->store[o>>2]; w=sz==4?w:sz==2?(w>>((~o&2)*8))&0xFFFF:(w>>((~o&3)*8))&0xFF; mmio_note(d->base+o,sz,0,w); return w; }
static void spk_wr(Dev*d,u32 o,int sz,u32 v){
    if(sz==4) switch(o-0x2000){
    case 0: spk.addr=v; return;
    case 4: { spk.len=v; if(!(spk.ctl&1)||!v) return;
        u32 a=spk.addr>=0x80000000u&&spk.addr<0xC0000000u?spk.addr&0x1FFFFFFFu:spk.addr;
        if(a>=g_ram_size||v>g_ram_size-a){ spk.stat|=4; spk_irq(); return; }
        spk.done=g_cpu.icount+(u64)v*g_cpu_hz/SPK_RATE; spk.stat&=~2u; spk_irq(); spk_clip(g_ram+a,v);
        return; }
    case 8: spk.stat&=~(v&6); spk.ctl=v&~6u; if(!(v&1)) spk.done=~0ull; spk_irq(); return;
    case 12: return; }
    mmio_note(d->base+o,sz,1,v); u32*w=&d->store[o>>2]; if(sz==4) *w=v; else { int sh=sz==2?(int)(~o&2)*8:(int)(~o&3)*8; u32 m=(sz==2?0xFFFFu:0xFFu)<<sh; *w=(*w&~m)|((v<<sh)&m); }
}
static void spk_report(FILE*f){ fprintf(f,"== speech: %llu clips, %llu bytes, %.1f s\n",(unsigned long long)spk_n,(unsigned long long)spk_bytes,(double)spk_bytes/SPK_RATE); }

/* ---------------- display controller 0xFF800000 ----------------
 * Register storage plus the frame interrupt (IRC source 8). Clock rates 108/32 MHz are inferred. */
static u32 gdc[0x400]; static u64 gdc_next; static u64 gdc_frames; static FILE *gdc_logf;
u64 g_gdc_presents[2]; u32 g_gdc_shown[2];             /* plane address in effect: latched when the update lock 108/148 is released */
const u32 *gdc_regs(void){ return gdc; }
void gdc_log(const char*path){ gdc_logf=fopen(path,"w"); if(!gdc_logf) perror(path); }
int gdc_save_regs(const char*path){ FILE*f=fopen(path,"w"); if(!f) return -1;
    for(int i=0;i<0x400;i++) if(gdc[i]) fprintf(f,"%08x %08x\n",0xFF800000u+4*i,gdc[i]);
    fclose(f); return 0; }
static u64 gdc_period(void){
    u64 h=(u64)gdc[0x700/4]+gdc[0x704/4]+gdc[0x708/4]+gdc[0x70C/4], v=(u64)gdc[0x718/4]+gdc[0x71C/4]+gdc[0x720/4]+gdc[0x724/4];
    u64 dv=(u64)(gdc[0x804/4]?gdc[0x804/4]:1)*(gdc[0x808/4]?gdc[0x808/4]:1);
    if(!h||!v||h>4096||v>4096||dv>4096) return g_cpu_hz/60;
    u64 p=h*v*dv*g_cpu_hz/((gdc[0x800/4]&1)?32000000u:108000000u); return p<2000?2000:p; }
void gdc_poll(void){
    if(!(gdc[0x738/4]&1)&&!(gdc[0x900/4]&1)) return;
    if(g_cpu.icount>=gdc_next){ gdc_next+=gdc_period(); if(gdc_next<g_cpu.icount) gdc_next=g_cpu.icount+gdc_period();
        gdc_frames++; if(gdc[0x900/4]&1) irq_set(8,1); }
}
/* The driver uses whole words only. Bytes and halfwords are taken as parts of the big-endian word and still listed in the
 * access report, because it is not known whether the chip accepts them. */
static u32 gdc_rd(Dev*d,u32 o,int sz){ u32 w=o<0x1000?gdc[o>>2]:0; if(sz!=4) w=sz==2?(w>>((~o&2)*8))&0xFFFF:(w>>((~o&3)*8))&0xFF;
    if(o>=0x1000||sz!=4) mmio_note(d->base+o,sz,0,w);
    return w; }
static void gdc_wr(Dev*d,u32 o,int sz,u32 v){
    if(o>=0x1000||sz!=4) mmio_note(d->base+o,sz,1,v);
    if(o>=0x1000) return;
    u32 now=v;                                           /* the bits of this access alone: an old 1 left in the word must not acknowledge again */
    if(sz!=4){ u32 w=gdc[o>>2]; int sh=sz==2?(int)(~o&2)*8:(int)(~o&3)*8; u32 m=(sz==2?0xFFFFu:0xFFu)<<sh; now=(v<<sh)&m; v=(w&~m)|now; o&=~3u; }
    gdc[o>>2]=v; if(gdc_logf){ fprintf(gdc_logf,"%08x %08x\n",d->base+o,v); }
    if(o==0x904&&(now&1)) irq_set(8,0);
    if(!(gdc[0x108/4]&1)) g_gdc_shown[0]=gdc[0x100/4];
    if(!(gdc[0x148/4]&1)) g_gdc_shown[1]=gdc[0x140/4];
    if(o==0x100) g_gdc_presents[0]++;
    if(o==0x140) g_gdc_presents[1]++;
}
void gdc_report(FILE*f){ fprintf(f,"== display: %ux%u on=%u frames=%llu presents: map(100)=%llu menu(140)=%llu\n",gdc[0x70C/4],gdc[0x724/4],gdc[0x738/4]&1,
    (unsigned long long)gdc_frames,(unsigned long long)g_gdc_presents[0],(unsigned long long)g_gdc_presents[1]); if(gdc_logf) fflush(gdc_logf); }

/* ---------------- console input ----------------
 * One queue for everything typed at the firmware's console: standard input in batch runs, the side commands K and B
 * (car.c) in live and lockstep runs. Both consoles read it: the OS console on its SPIL channel and the boot console
 * on the 16550 of the debug board. The bytes arrive on emulated time, one byte time of the console's SPIL channel
 * apart and never faster, so a typed line comes in as from a terminal and a lockstep run repeats exactly. */
int g_console_spil=1, g_console_16550=1, g_spil_fast;
static u8 inq[4096]; static int inh,int_; static int in_eof;
static u64 in_nxt,in_at; int g_no_stdin;                /* in_at: when the first byte of the queue has arrived. g_no_stdin: lockstep mode, never look at standard input */
static u64 spil_byte(int n,int rx);
static u64 in_byte(void){ return g_spil_fast?0:spil_byte(g_console_spil,1); }
int console_input(const u8*b,int n){                    /* -1: the queue cannot take all of it, nothing is taken */
    if(n<0||n>((int_-inh-1)&4095)) return -1;
    if(inh==int_){ u64 t=g_cpu.icount+in_byte(); if(in_at<t) in_at=t; }
    for(int i=0;i<n;i++){ inq[inh]=b[i]; inh=(inh+1)&4095; }
    return 0; }
static void in_poll(void){
    if(g_no_stdin) in_eof=1;
    if(in_eof||g_cpu.icount<in_nxt) return;
    in_nxt=g_cpu.icount+200000;
    struct pollfd p={0,POLLIN,0}; u8 b;
    while(((inh+1)&4095)!=int_&&poll(&p,1,0)>0){
        if(read(0,&b,1)<=0){ in_eof=1; return; }
        if(b=='\n') b='\r';
        console_input(&b,1); }
}
static int in_ready(void){ return inh!=int_&&(g_spil_fast||g_cpu.icount>=in_at); }
static u32 in_get(void){ if(!in_ready()) return 0; u32 b=inq[int_]; int_=(int_+1)&4095;
    u64 t=in_at+in_byte(); in_at=t>g_cpu.icount?t:g_cpu.icount+in_byte();     /* a late reader gets the next byte one byte time after this one */
    return b; }
static void con_out(u32 v){ v&=0xFF; if(v=='\r') v='\n'; else if(v=='\n') return; car_console((int)v); putchar((int)v); fflush(stdout); }

/* ---------------- SPIL UARTs 0xFF904000 + 0x100*n ----------------
 * From scspiluart: +0 RX control, +4 TX control (bit 8 interrupt enable, bit 9 write-1 acknowledge),
 * +8 status (0 RX interrupt, 1 RX data, 8 TX interrupt, 10 TX busy, 12 TX empty), +C baud, +10 data (byte).
 * A byte written to channel 1, 2 or 3 is under way for its byte time: busy instead of empty, then the TX interrupt.
 * The console shows it at once all the same. --spil-fast: empty and interrupt at once, as it was before.
 * Channel 0 has its own, older timing in sensors.c (interrupt after the byte time, always empty). */
static struct { u32 rxc,txc,baud; u8 txint; u64 txat,ntx,nrx; FILE *log; } sp[4]; static const int spsrc[4]={22,16,18,21};   /* txat: end of the byte under way, 0 = none */
void spil_log(const char*prefix){ for(int i=0;i<4;i++){ char b[512]; snprintf(b,sizeof b,"%s%d",prefix,i); if(!(sp[i].log=fopen(b,"w"))) perror(b); } }
/* Bits of a control word: 7:6 clock divider, 5 parity, 2:1 data bits - 5, 0 a second stop bit. Rate = 13.5 MHz / 16 /
 * 2^(3 - divider) / (mean of the two divider bytes + 1): with this rule, and only with it, every entry of the driver's
 * rate table is the standard rate of its number (1800 to 115200 baud; 2B2B at divider 2 is 9600). */
static int spil_bits(u32 c){ return 1+5+(int)(c>>1&3)+(int)(c>>5&1)+1+(int)(c&1); }
static double spil_baud(int n){ u32 b=sp[n].baud; return b?13.5e6/16/(8>>(sp[n].txc>>6&3))/(((b&0xFF)+(b>>8&0xFF))/2.0+1):0; }
static u64 spil_byte(int n,int rx){                     /* in instructions; a channel that was never set up counts as 9600 8N1 */
    if(n<0||n>3||!sp[n].baud) return g_cpu_hz*10/9600;
    u32 c=rx?sp[n].rxc:sp[n].txc,b=sp[n].baud;
    return (u64)spil_bits(c)*8*(8>>(c>>6&3))*((b&0xFF)+(b>>8&0xFF)+2)*g_cpu_hz/13500000; }
static void spil_sent(int n){ if(sp[n].txat&&g_cpu.icount>=sp[n].txat){ sp[n].txat=0; sp[n].txint=1; } }
static int spil_rx(int n){ return n==0?gps_ready():n==g_console_spil&&in_ready(); }
static void spil_irq(int i){ irq_set(spsrc[i],((sp[i].rxc&0x100)&&spil_rx(i))||((sp[i].txc&0x100)&&sp[i].txint)); }
static void du_poll(void); static void du_report(FILE*f);
void spil_poll(void){ if(gps_poll()) sp[0].txint=1;
    du_poll(); in_poll(); for(int i=0;i<4;i++){ spil_sent(i); spil_irq(i); } }
static u32 spil_rd(Dev*d,u32 o,int sz){ int n=(o>>8)&3; u32 r=o&0xFC;
    switch(r){ case 0: return sp[n].rxc; case 4: return sp[n].txc; case 0xC: return sp[n].baud;
    case 8: spil_sent(n); spil_irq(n); return (sp[n].txat?0x400u:0x1000u)|(spil_rx(n)?3u:0)|(sp[n].txint?0x100u:0);
    case 0x10: { u32 v=n==0?gps_read():n==g_console_spil?in_get():0; sp[n].nrx++; spil_irq(n); return v; } }
    mmio_note(d->base+o,sz,0,0); return 0;
}
static void spil_wr(Dev*d,u32 o,int sz,u32 v){ int n=(o>>8)&3; u32 r=o&0xFC;
    switch(r){ case 0: sp[n].rxc=v&~0x200u; return;          /* the RX interrupt follows the data flag */
    case 4: if(v&0x200) sp[n].txint=0; sp[n].txc=v&~0x200u; spil_irq(n); return;
    case 0xC: sp[n].baud=v; return;
    case 0x10: if(sz==4) v&=0xFF; sp[n].ntx++; if(sp[n].log) fputc((int)(v&0xFF),sp[n].log); if(n==g_console_spil) con_out(v);
        if(n==0) gps_write((u8)v);                       /* the GPS driver acknowledges after writing, so its interrupt must come a byte time later */
        else if(g_spil_fast) sp[n].txint=1;
        else sp[n].txat=(sp[n].txat?sp[n].txat:g_cpu.icount)+spil_byte(n,0);   /* written while busy: one byte after the other */
        return; }
    mmio_note(d->base+o,sz,1,v);
}
static u64 spil_next(void){ u64 e=~0ull; for(int i=1;i<4;i++) if(sp[i].txat&&sp[i].txat<e) e=sp[i].txat;
    if(inh!=int_&&in_at>g_cpu.icount&&in_at<e) e=in_at;
    return e; }
void spil_report(FILE*f){ du_report(f); spk_report(f); if(pps_n) fprintf(f,"== GPS pulses: %llu sent, %llu taken as interrupt, %llu acknowledged\n",(unsigned long long)pps_n,(unsigned long long)pps_seen,(unsigned long long)pps_ack); 
     fprintf(f,"== ADC conversions per selector (reading at the end):"); for(int i=0;i<512;i++) if(adc_n[i]) fprintf(f," %03x:%llu(%u)",i,(unsigned long long)adc_n[i],adc_v[i]); fputc(10,f);
     for(int i=0;i<4;i++){ fprintf(f,"%s%d: tx=%llu rx=%llu baud=%08x%s",i?"  ":"== SPIL ",i,(unsigned long long)sp[i].ntx,(unsigned long long)sp[i].nrx,sp[i].baud,i==3?"\n":""); if(sp[i].log) fflush(sp[i].log); }
     fprintf(f,"== SPIL control words (RX,TX) and what they mean:"); for(int i=0;i<4;i++) if(sp[i].baud) fprintf(f,"  %d: %03x,%03x %.0f baud %d bits per byte",i,sp[i].rxc,sp[i].txc,spil_baud(i),spil_bits(sp[i].txc)); fputc(10,f);
     fprintf(f,"== console input: %d bytes not read\n",(inh-int_)&4095); }

/* ---------------- two SC28L92 DUARTs, 0x0A000000 and 0x0A100000 (public data sheet part) ----------------
 * register n is the byte at 3+4n, channel B at +0x20. Both interrupt lines are IRC source 31. Lines:
 * 0=920a 1=920b 2=921a 3=921b. Every line is treated as a single-wire bus: transmitted bytes are echoed.
 * The mode registers MR0-MR2 (behind one address, with the pointer of the data sheet), the clock select and OPCR are
 * kept and read back, because the driver sets them up by reading, changing and writing; they have no effect here.
 * A byte that arrives at a full FIFO is lost and sets the overrun bit of SR until command 4x. */
#define DU_BYTE (g_cpu_hz*11/9600)
#define DU_BURST 1024
static struct { u8 rxq[1024]; int rh,rt; u8 fifo[16]; int fn; u8 txq[16]; int tn; u64 txat,rxat; u8 txen,rxen; u64 ntx,nrx;
    u8 frame[DU_BURST]; int fl; u64 fat; u8 mr[3],mrp,csr,over; u64 nover,cut; } du[4]={{.mrp=1},{.mrp=1},{.mrp=1},{.mrp=1}};   /* the pointer starts at MR1 */
static u8 du_imr[2],du_acr[2],du_opr[2],du_opcr[2]; static FILE*bus_logf;
static void du_fifo(int l,u8 b){ if(!du[l].rxen) return; if(du[l].fn<16) du[l].fifo[du[l].fn++]=b; else { du[l].over=1; du[l].nover++; } }
static struct { u64 at; int line,n; u8 b[40]; } bev[8192]; static int bevn,bevi;
void bus_log(const char*p){ bus_logf=fopen(p,"w"); if(!bus_logf) perror(p); }
static double ms_now(void){ return (double)g_cpu.icount*1000/g_cpu_hz; }
static void bus_line(int l,const char*w,const u8*b,int n){ if(!bus_logf) return; fprintf(bus_logf,"%.1f ms line%d %s",ms_now(),l,w); for(int i=0;i<n;i++) fprintf(bus_logf," %02x",b[i]); fputc(10,bus_logf); fflush(bus_logf); }
static void bus_frame(int l,const char*w,const u8*b,int n){ car_frame(l,w[0]=='O',b,n); bus_line(l,w,b,n); }
/* What the unit sent on a line up to a pause of two byte times. On lines 0, 2 and 3 that is one frame. Line 1 is the
 * I-Bus, where frames follow each other without a pause: they are found by their length byte and their checksum
 * (ibus_frame in car.c). Bytes that are no frame are skipped one at a time and reported as BAD; they are never passed on
 * as a frame. A burst of good frames keeps its single OUT line in the log. more: the burst goes on but the buffer is full;
 * then a frame at its end that is not complete yet stays in the buffer (at most 256 bytes, so there is always room again). */
static void du_burst(int l,int more){
    u8*b=du[l].frame; int n=du[l].fl,all=n,bad=0; du[l].fl=0;
    if(l!=1){ bus_frame(l,"OUT",b,n); return; }
    if(more) for(n=0;n<all;){ int k=ibus_frame(b+n,all-n); if(!k&&(all-n<2||(b[n+1]>=3&&b[n+1]+2>all-n))) break; n+=k?k:1; }
    for(int i=0,k;i<n;i+=k?k:1) if(!(k=ibus_frame(b+i,n-i))) bad++;
    for(int i=0,j;i<n;i=j){ int k=ibus_frame(b+i,n-i);
        if(k){ j=i+k; car_frame(l,1,b+i,k); if(bad) bus_line(l,"OUT",b+i,k); }
        else { for(j=i+1;j<n&&!ibus_frame(b+j,n-j);j++){} car_bad(l,b+i,j-i); bus_line(l,"BAD",b+i,j-i); } }
    if(!bad) bus_line(l,"OUT",b,n);
    if((du[l].fl=all-n)) memmove(b,b+n,(size_t)(all-n)); }
/* script line: <milliseconds> <line> <hex bytes, checksum appended by the emulator> */
int bus_script(const char*p){ FILE*f=fopen(p,"r"); if(!f){ perror(p); return -1; } char s[512];
    while(fgets(s,sizeof s,f)){ char*q=s,*e; double t=strtod(q,&e); if(e==q) continue; q=e; int l=(int)strtol(q,&e,10); q=e; int n=0; u8 x=0;
        for(;;){ unsigned long v=strtoul(q,&e,16); if(e==q||n>=39) break; q=e; bev[bevn].b[n++]=(u8)v; x^=(u8)v; }
        if(!n) continue;
        if(bevn==8192){ fprintf(stderr,"%s: more than 8192 frames, the rest is ignored\n",p); break; }
        bev[bevn].b[n++]=x; bev[bevn].n=n; bev[bevn].line=l&3; bev[bevn++].at=(u64)(t*g_cpu_hz/1000); }
    fclose(f); return 0; }
/* bus sense: input IP2 (channel A) / IP3 (channel B) is high while the bus is idle; from the state table of dr_sc28l92 */
/* IP0/IP1: low while the channel transmits, rising edge = transmission complete. A falling sense line during
 * our own transmission would be taken as a collision, so only received traffic pulls it low. */
static u8 du_ip[2]={0xF,0xF},du_dip[2]; static u64 du_idle[4];
static void du_line(int l,u8 m,int idle){ int c=l>>1; if(!(du_ip[c]&m)==!idle) return; du_ip[c]^=m; du_dip[c]|=m; if(idle) du_idle[l]=g_cpu.icount; }
static u8 du_isr(int c){ u8 v=(du_dip[c]&du_acr[c]&15)?0x80:0; for(int k=0;k<2;k++){ int l=c*2+k; if(du[l].txen&&du[l].tn<16) v|=1<<(4*k); if(du[l].fn) v|=2<<(4*k); } return v; }
static void du_irq(void){ irq_set(31,(du_isr(0)&du_imr[0])||(du_isr(1)&du_imr[1])); }
static void du_push(int l,u8 b){ int n=(du[l].rh+1)&1023; if(n!=du[l].rt){ if(du[l].rh==du[l].rt&&du[l].rxat<g_cpu.icount) du[l].rxat=g_cpu.icount+DU_BYTE; du[l].rxq[du[l].rh]=b; du[l].rh=n; } }
/* frames from the page and the bus port: one queue per line */
#define LQ 128
static struct { int n; u8 b[260]; } lq[4][LQ]; static int lqh[4],lqt[4];
int bus_inject(int l,const u8*b,int n){ int h=(lqh[l]+1)%LQ; if(h==lqt[l]||n<1||n>260) return -1; lq[l][lqh[l]].n=n; memcpy(lq[l][lqh[l]].b,b,(size_t)n); lqh[l]=h; return 0; }
static int lq_free(int l){ return !du[l].tn&&!du[l].fl&&du[l].rh==du[l].rt; }
static void du_poll(void){
    for(int l=0;l<4;l++) if(lqh[l]!=lqt[l]&&lq_free(l)&&g_cpu.icount>=du_idle[l]+g_cpu_hz/100){ int k=lqt[l]; lqt[l]=(k+1)%LQ;
        bus_frame(l,"IN ",lq[l][k].b,lq[l][k].n); for(int i=0;i<lq[l][k].n;i++) du_push(l,lq[l][k].b[i]); }
    while(bevi<bevn&&g_cpu.icount>=bev[bevi].at){ int l=bev[bevi].line;
        if(du[l].tn||du[l].rh!=du[l].rt||g_cpu.icount<du_idle[l]+g_cpu_hz/100){ bev[bevi].at=g_cpu.icount+g_cpu_hz/200; break; }   /* wait for a free bus */
        bus_frame(l,"IN ",bev[bevi].b,bev[bevi].n); for(int i=0;i<bev[bevi].n;i++) du_push(l,bev[bevi].b[i]); bevi++; }
    for(int l=0;l<4;l++){
        if(du[l].tn&&g_cpu.icount>=du[l].txat){ u8 b=du[l].txq[0]; memmove(du[l].txq,du[l].txq+1,15); du[l].tn--; du[l].txat+=DU_BYTE;
            du[l].ntx++; if(du[l].fl==DU_BURST&&l==1) du_burst(l,1);
            if(du[l].fl<DU_BURST) du[l].frame[du[l].fl++]=b; else du[l].cut++;
            du[l].fat=g_cpu.icount+2*DU_BYTE;
            du_fifo(l,b); }
        else if(!du[l].tn&&du[l].rh!=du[l].rt&&g_cpu.icount>=du[l].rxat){ u8 b=du[l].rxq[du[l].rt]; du[l].rt=(du[l].rt+1)&1023; du[l].rxat=g_cpu.icount+DU_BYTE;
            du_fifo(l,b);
            du[l].nrx++; }
        du_line(l,(u8)(4<<(l&1)),du[l].rh==du[l].rt); du_line(l,(u8)(1<<(l&1)),!du[l].tn);
        if(du[l].fl&&!du[l].tn&&g_cpu.icount>=du[l].fat) du_burst(l,0);
    }
    du_irq();
}
static u64 du_next(void){ u64 e=~0ull; for(int l=0;l<4;l++) if(lqh[l]!=lqt[l]&&lq_free(l)&&du_idle[l]+g_cpu_hz/100<e) e=du_idle[l]+g_cpu_hz/100; if(bevi<bevn&&bev[bevi].at<e) e=bev[bevi].at; for(int l=0;l<4;l++){ if(du[l].tn&&du[l].txat<e) e=du[l].txat; if(du[l].rh!=du[l].rt&&du[l].rxat<e) e=du[l].rxat; if(du[l].fl&&du[l].fat<e) e=du[l].fat; } return e; }
static u32 du_rd(Dev*d,u32 o,int sz){ int c=o>>20&1,r=(o&0x3F)>>2,l=c*2+(r>>3); (void)sz; (void)d; u32 v=0;
    switch(r){ case 0: case 8: v=du[l].mr[du[l].mrp]; if(du[l].mrp<2) du[l].mrp++; break;
    case 1: case 9: v=(du[l].fn?1:0)|(du[l].fn>=16?2:0)|(du[l].txen&&du[l].tn<16?4:0)|(du[l].txen&&!du[l].tn?8:0)|(du[l].over?0x10:0); break;
    case 3: case 11: if(du[l].fn){ v=du[l].fifo[0]; memmove(du[l].fifo,du[l].fifo+1,15); du[l].fn--; du_irq(); } break;
    case 4: v=du_ip[c]|du_dip[c]<<4; du_dip[c]=0; du_irq(); break;
    case 5: v=du_isr(c); break; case 13: v=du_ip[c]; break; }
    return v; }
static void du_wr(Dev*d,u32 o,int sz,u32 v){ int c=o>>20&1,r=(o&0x3F)>>2,l=c*2+(r>>3); (void)sz; (void)d;
    switch(r){ case 0: case 8: du[l].mr[du[l].mrp]=(u8)v; if(du[l].mrp<2) du[l].mrp++; break;
    case 1: case 9: du[l].csr=(u8)v; break;
    case 2: case 10: if(v&1) du[l].rxen=1; if(v&2) du[l].rxen=0; if(v&4) du[l].txen=1; if(v&8) du[l].txen=0;
        switch(v>>4&15){ case 1: du[l].mrp=1; break; case 11: du[l].mrp=0; break; case 4: du[l].over=0; break;
        case 2: du[l].fn=0; du[l].rxen=0; du[l].over=0; break; case 3: du[l].tn=0; du[l].txen=0; break; }
        break;
    case 3: case 11: if(du[l].tn<16){ if(!du[l].tn) du[l].txat=g_cpu.icount+DU_BYTE; du[l].txq[du[l].tn++]=(u8)v; du_line(l,(u8)(1<<(l&1)),0); } break;
    case 4: du_acr[c]=(u8)v; break; case 5: du_imr[c]=(u8)v; break; case 13: du_opcr[c]=(u8)v; break;
    case 14: du_opr[c]|=(u8)v; break; case 15: du_opr[c]&=(u8)~v; break; }
    du_irq(); }
static void du_report(FILE*f){ fprintf(f,"== DUART lines:"); for(int i=0;i<4;i++) fprintf(f," %d: tx=%llu rx=%llu",i,(unsigned long long)du[i].ntx,(unsigned long long)du[i].nrx); fprintf(f," imr=%02x,%02x acr=%02x,%02x opr=%02x,%02x\n",du_imr[0],du_imr[1],du_acr[0],du_acr[1],du_opr[0],du_opr[1]);
    fprintf(f,"== DUART set-up (MR0,MR1,MR2 CSR, overruns):"); for(int i=0;i<4;i++) fprintf(f," %d: %02x,%02x,%02x %02x %llu",i,du[i].mr[0],du[i].mr[1],du[i].mr[2],du[i].csr,(unsigned long long)du[i].nover);
    fprintf(f," opcr=%02x,%02x; line 1: %llu bytes from the unit that were no frame\n",du_opcr[0],du_opcr[1],(unsigned long long)g_bus_bad);
    for(int i=0;i<4;i++) if(du[i].cut) fprintf(f,"== DUART line %d: %llu bytes beyond the %d of one frame left out of log and T lines\n",i,(unsigned long long)du[i].cut,DU_BURST); }

/* emulated time of the next thing that can raise an interrupt */
u64 devices_next_event(void){
    u64 e=g_cpu.icount+g_cpu_hz/10;
    if((t0.ctrl&1)&&t0.next<e) e=t0.next;
    if((gdc[0x900/4]&1)&&gdc_next<e) e=gdc_next;
    if(cu_next<e) e=cu_next;
    { u64 q=du_next(); if(q<e) e=q; q=gps_next(); if(q<e) e=q; q=mods_next(); if(q<e) e=q; }
    if(track_next()<e) e=track_next();
    if(!g_power_pin&&g_power_off_at<e) e=g_power_off_at;
    if(g_power_on_at<e) e=g_power_on_at;
    if(g_power_pin&&hold_low!=~0ull&&hold_low+HOLD_OFF_MS*g_cpu_hz/1000<e) e=hold_low+HOLD_OFF_MS*g_cpu_hz/1000;
    if(adc_done<e) e=adc_done;
    if(spk.done<e) e=spk.done;
    if(atapi_next()<e) e=atapi_next();
    if(!in_eof&&in_nxt<e) e=in_nxt;
    { u64 q=spil_next(); if(q<e) e=q; }
    return e;
}

/* ---------------- debug board, chip select 0x0B000000 ----------------
 * 16550 register n is the byte at 0x62+4n (io16550 driver, port address 0xAB000020). */
static struct { u8 ier,lcr,mcr,scr,dll,dlm; } ua;
static u32 dbg_rd(Dev*d,u32 o,int sz){
    if(o>=0x62&&o<=0x7E&&(o&3)==2) switch((o-0x62)>>2){
        case 0: return (ua.lcr&0x80)?ua.dll:(g_console_16550>=0?in_get():0);
        case 1: return (ua.lcr&0x80)?ua.dlm:ua.ier;
        case 2: return 0x01;                                     /* no interrupt pending */
        case 3: return ua.lcr; case 4: return ua.mcr;
        case 5: return 0x60|((g_console_16550>=0&&in_ready())?1:0);
        case 6: return 0xB0;                                     /* CTS DSR DCD */
        case 7: return ua.scr;
    }
    u32 w=d->store[o>>2]; w=sz==4?w:sz==2?(w>>((~o&2)*8))&0xFFFF:(w>>((~o&3)*8))&0xFF;
    mmio_note(d->base+o,sz,0,w); return w;
}
static void dbg_wr(Dev*d,u32 o,int sz,u32 v){
    if(o>=0x62&&o<=0x7E&&(o&3)==2){ switch((o-0x62)>>2){
        case 0: if(ua.lcr&0x80) ua.dll=(u8)v; else if(g_console_16550>=0) con_out(v); break;
        case 1: if(ua.lcr&0x80) ua.dlm=(u8)v; else ua.ier=(u8)v; break;
        case 3: ua.lcr=(u8)v; break; case 4: ua.mcr=(u8)v; break; case 7: ua.scr=(u8)v; break; } return; }
    mmio_note(d->base+o,sz,1,v);   /* reads keep returning the fill value */
}
u32 nand_rd(Dev*,u32,int),dma_rd(Dev*,u32,int); void nand_wr(Dev*,u32,int,u32),dma_wr(Dev*,u32,int,u32);
/* GPIO: storage, except input bit 1 (low = the car keeps the unit powered) and the pin interrupts, source 10:
 * +8 two mode bits per pin (0 = off), +C pending, +10 write 1 to acknowledge (from gpicirq). Only pin 5, the eject key, is ever raised.
 * +14 bit 0 is the unit's reset line: the software only ever clears it (lowboot's reset routine, dr_syscon for SetStat 7F32h
 * and when the power comes back after the final switch-off), so it reads 1 after a reset and the change 1 -> 0 is the request.
 * Bit 1 of the same register is set and cleared by read-modify-write, hence the edge test. */
static u32 gpio_pend;
void gpio_edge(int pin){ Dev*d=machine_find(0xFF908000u); if(d->store[2]>>(2*pin)&3){ gpio_pend|=1u<<pin; irq_set(10,1); } }
static u32 gpio_rd(Dev*d,u32 o,int sz){ if(g_cpu.icount>=g_power_off_at){ g_power_off_at=~0ull; power_line(1); }
    u32 w=d->store[o>>2]; if((o&~3u)==0xC) w=gpio_pend;
    if(o<4) w=(w&~2u)|(g_power_pin?2:0);                   /* an input: the software writes back what it read, and that must not stick */
    w=sz==4?w:sz==2?(w>>((~o&2)*8))&0xFFFF:(w>>((~o&3)*8))&0xFF; mmio_note(d->base+o,sz,0,w); return w; }
static void gpio_wr(Dev*d,u32 o,int sz,u32 v){ mmio_note(d->base+o,sz,1,v); if(o==0x10){ gpio_pend&=~v; irq_set(10,gpio_pend!=0); } u32*w=&d->store[o>>2],old=*w; if(sz==4) *w=v; else { int sh=sz==2?(int)(~o&2)*8:(int)(~o&3)*8; u32 m=(sz==2?0xFFFFu:0xFFu)<<sh; *w=(*w&~m)|((v<<sh)&m); }
    if((o&~3u)==0x14){ power_log("W FF908014 = %08x (was %08x)%s",*w,old,(old&~*w&1)?": reset request":""); if(old&~*w&1) machine_request_reset(); } }
/* NVSRAM 10000000 as a file of 8192 bytes, in the byte order the software sees (--nvram, --nvram-save, live --state) */
void nvram_bytes(u8*o){ Dev*d=machine_find(0x10000000u); for(int i=0;i<0x800;i++){ u32 v=d->store[i]; o[4*i]=(u8)(v>>24); o[4*i+1]=(u8)(v>>16); o[4*i+2]=(u8)(v>>8); o[4*i+3]=(u8)v; } }
int nvram_load(const char*p){ u8 b[0x2000]; FILE*f=fopen(p,"rb"); if(!f) return -1; size_t n=fread(b,1,sizeof b,f); fclose(f); if(n!=sizeof b) return -1;
    Dev*d=machine_find(0x10000000u); for(int i=0;i<0x800;i++) d->store[i]=(u32)b[4*i]<<24|b[4*i+1]<<16|b[4*i+2]<<8|b[4*i+3]; return 0; }
int nvram_save(const char*p){ u8 b[0x2000]; nvram_bytes(b); FILE*f=fopen(p,"wb"); if(!f) return -1; int ok=fwrite(b,1,sizeof b,f)==sizeof b; return fclose(f)||!ok?-1:0; }
/* what a reset does to the devices: interrupt controller and GPIO registers go back to their
 * start values, a latched GPS pulse is lost, the flash chip is ready for a command. Everything else
 * keeps its state (timers and their time, UARTs, drive, display, speech, flash, the power hold bit); lowboot sets those up itself. */
void devices_reset(void){
    irc_mask=irc_mode=0; memset(irc_level,0,sizeof irc_level); irq_update();
    Dev*d=machine_find(0xFF908000u); memset(d->store,0,d->size); d->store[5]=1; gpio_pend=0; irq_set(10,0); irq_set(29,0); nand_reset(); }
Dev g_devs[]={
    {"IRC",      0xFFFEC000u,0x100, irc_rd, irc_wr, 0,1,0,0},
    {"TIMER",    0xFF905000u,0x400, tmr_rd, tmr_wr, 0,1,0,0},
    {"SPIL",     0xFF904000u,0x400, spil_rd,spil_wr,0,1,0,0},
    /* storage-only stubs: read back what was written, initially 'fill' */
    {"NVSRAM",   0x10000000u,0x2000, 0,0, 0,1,0,0},
    {"SC28L92",  0x0A000000u,0x200000,du_rd,du_wr, 0,1,0,0},
    {"DBGBOARD", 0x0B000000u,0x10000,dbg_rd,dbg_wr,0xFFFFFFFFu,1,0,0},
    {"CS080",    0x08000000u,0x10000,0,0, 0xFFFFFFFFu,0,0,0},
    {"CS0C0",    0x0C000000u,0x10000,0,0, 0xFFFFFFFFu,0,0,0},
    {"APU",      0xFF000000u,0x1000, 0,0, 0,0,0,0},
    {"GDC",      0xFF800000u,0x2000, gdc_rd,gdc_wr,0,1,0,0},
    /* entries must not overlap: machine_find caches the last hit */
    {"I2C/SPCH", 0xFF901000u,0x3000, spk_rd,spk_wr, 0,1,0,0},
    {"RC/ADC",   0xFF906000u,0x2000, adc_rd,adc_wr, 0,1,0,0},
    {"GPIO",     0xFF908000u,0x1000, gpio_rd,gpio_wr, 0,1,0,0},
    {"IDE",      0xFFC00000u,0x1000, atapi_rd,atapi_wr,0,1,0,0},
    {"NAND",     0xFFFE6000u,0x1000, nand_rd,nand_wr,0,1,0,0},
    {"DCCR",     0xFFFE8000u,0x1000, 0,0, 0,0,0,0},
    {"ROMC",     0xFFFEA000u,0x1000, 0,0, 0,0,0,0},
    {"DMAC",     0xFFFEB000u,0x1000, dma_rd,dma_wr,0,1,0,0},
    {"CCFG",     0xFFFEE000u,0x1000, 0,0, 0,0,0,0},
};
int g_ndevs=sizeof g_devs/sizeof *g_devs;

