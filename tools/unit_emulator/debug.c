/* Debugger for firmware work: places in the code where a line is logged (hook), the run pauses (break) or ends
 * (--break MODULE+OFFSET), one watch range for writes, a call trace, the list of frames on the bus lines, and the
 * lockstep commands for all of it and for memory, registers and the kernel's tables (os9.c).
 * The CPU loop calls debug_insn() before every instruction, but only while g_cpu.dbg is set, and that is set only
 * while a place, the watch or the trace exists: a run that uses none of it pays one test per instruction.
 * Nothing here changes what the machine does, except `poke`. A pause (HALT_STOP) ends machine_run() between two
 * instructions; the next `run` goes on from there.
 * Part of mk4emu; home: the mk4-nav-re project of karpilin. */
#define _GNU_SOURCE
#include "machine.h"
#include <ctype.h>
#include <stdarg.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>

static double ms_now(void){ return (double)g_cpu.icount*1000/(double)g_cpu_hz; }
static int in_ram(u32 a){ return (a<g_ram_size||(a>=0x80000000u&&a<0xC0000000u))&&(a&0x1FFFFFFFu)<g_ram_size; }

/* ---- the log: text lines for the `log` command; a full log drops lines and says how many ---- */
#define LOG_MAX (40u<<20)
static char *lg; static size_t lgn,lgc; static u64 lg_lost;
static void log_add(const char*s,size_t k){
    if(lgn+k>LOG_MAX){ lg_lost++; return; }
    if(lgn+k>lgc){ lgc=(lgn+k)*2+4096; lg=realloc(lg,lgc); }
    memcpy(lg+lgn,s,k); lgn+=k; }
static void note(const char*fmt,...){ char s[400]; va_list ap; va_start(ap,fmt); int n=vsnprintf(s,sizeof s-1,fmt,ap); va_end(ap);
    if(n>(int)sizeof s-2) n=(int)sizeof s-2;
    s[n++]='\n'; log_add(s,(size_t)n); }
/* who runs, the arguments, where the call came from */
static void context(FILE*f,Cpu*c){
    char nm[32]; u32 tr[14],pid=os9_current(nm,sizeof nm); int n=os9_trail(c->r[29],tr,14);
    fprintf(f," pid=%u %s a=%x,%x,%x,%x gp=%x sp=%x ra=",pid,pid?nm:"-",c->r[4],c->r[5],c->r[6],c->r[7],c->r[28],c->r[29]); describe_pc(f,c->r[31]);
    fputs(" bt=",f); for(int i=0;i<n;i++){ describe_pc(f,tr[i]); fputc(';',f); }
    u32 upc,usp; if(os9_user(&upc,&usp)){ fputs(" user=",f); describe_pc(f,upc); fputc(';',f); n=os9_trail(usp,tr,14); for(int i=0;i<n;i++){ describe_pc(f,tr[i]); fputc(';',f); } } }

/* ---- places ---- */
#define NPLACE 2000
enum { P_HOOK=1, P_BREAK, P_FINAL };
typedef struct { u32 addr,off,seq; u8 kind; char mod[32],name[40]; u64 hits; } Place;       /* addr 0: the module is not in RAM yet */
static Place pl[NPLACE]; static u16 *slot;                  /* slot: for every word of RAM the number of its place + 1 */
static int nset; static u32 nseq;                           /* places with an address; places made so far: the newer of two at one address stays */
int g_debug_pending;                                        /* places that wait for their module: machine_run() calls debug_resolve() */
static u32 wlo,whi; static int wstop;                       /* watch range, physical; whi 0 = none */
static struct { u32 lo,hi,from,to,ra; int on,st,tail; FILE*f; } ct;                      /* call trace */
static char why[240];                                       /* why the run paused */
static int frame_stop;
static u32 skip_pc,skip_sp; static int skip_on;             /* the instruction a pause stood in front of has been reported: let it run */

static void arm(void){ int on=nset||whi||ct.on; g_cpu.dbg=(u8)((g_cpu.dbg&1)|(on?2:0)); if(!on) skip_on=0; }      /* bit 0 belongs to the breakpoints of cpu.c */
static void place_text(const Place*p,char*o,size_t cap){ if(p->mod[0]) snprintf(o,cap,"%s+0x%x",p->mod,p->off); else snprintf(o,cap,"%08x",p->addr); }
static void slot_set(int i,u32 addr){ if(!slot) slot=calloc(g_ram_size/4+1,sizeof *slot); slot[(addr&0x1FFFFFFFu)>>2]=(u16)(i+1); pl[i].addr=addr; nset++; }
static void place_drop(int i){
    if(pl[i].addr){ slot[(pl[i].addr&0x1FFFFFFFu)>>2]=0; nset--; } else g_debug_pending--;
    pl[i].kind=0; if(!nset){ free(slot); slot=0; } }
static int hexnum(const char*t,u32*v){ char*e; if(!*t) return 0; unsigned long long x=strtoull(t,&e,16); if(*e||x>0xFFFFFFFFull) return 0; *v=(u32)x; return 1; }
/* WHERE: a hex address (it starts with a digit), or MODULE or MODULE+OFFSET with the offset in hex. 1 = address, 2 = module, 0 = neither */
static int where_parse(const char*t,u32*addr,char*mod,size_t cap,u32*off){
    const char*plus=strchr(t,'+'); *off=*addr=0; mod[0]=0;
    if(!plus&&*t>='0'&&*t<='9') return hexnum(t,addr);
    size_t n=plus?(size_t)(plus-t):strlen(t); if(!n||n>=cap) return 0;
    memcpy(mod,t,n); mod[n]=0; for(size_t i=0;i<n;i++) if((u8)mod[i]<33||(u8)mod[i]>126||mod[i]=='"'||mod[i]=='\\') return 0;      /* names go into JSON as they are */
    return !plus||hexnum(plus+1,off)?2:0; }
static int place_find(u32 addr,const char*mod,u32 off){
    for(int i=0;i<NPLACE;i++) if(pl[i].kind&&(addr?((pl[i].addr^addr)&0x1FFFFFFFu)==0&&pl[i].addr:!pl[i].addr&&pl[i].off==off&&!strcasecmp(pl[i].mod,mod))) return i;
    return -1; }
/* a second place at the same address replaces the first */
static const char *place_set(int kind,const char*where,const char*name,char*told,size_t cap){
    u32 addr,off,size=0,h=0; char mod[32]; int k=where_parse(where,&addr,mod,sizeof mod,&off),i;
    if(!k) return "where: a hex address that starts with a digit, or MODULE+OFFSET";
    if(k==1){ if((addr&3)||!in_ram(addr)) return "not the address of an instruction in RAM"; if(addr<0x80000000u) addr|=0x80000000u; }      /* 0 means: not known yet */
    else { if(off&3) return "the offset is not a multiple of 4";
        if((h=os9_module(mod,&size))){ if(off>=size) return "the offset is not in the module"; addr=h+off; } }
    if((i=place_find(addr,mod,off))>=0) place_drop(i);
    else for(i=0;i<NPLACE&&pl[i].kind;i++){}
    if(i==NPLACE) return "all 2000 places are in use";
    Place*p=&pl[i]; memset(p,0,sizeof *p); p->kind=(u8)kind; p->off=off; p->seq=++nseq; snprintf(p->mod,sizeof p->mod,"%s",mod);
    snprintf(p->name,sizeof p->name,"%s",name&&*name?name:where); for(char*q=p->name;*q;q++) if(*q=='"'||*q=='\\'||(u8)*q<33) *q='_';
    if(addr){ slot_set(i,addr); if(told) snprintf(told,cap,"%08x",addr); } else { g_debug_pending++; if(told) snprintf(told,cap,"pending"); }
    arm(); return 0; }
static const char *place_remove(int kind,const char*where){
    u32 addr,off,size; char mod[32]; int i,n=0;
    if(!where){ for(i=0;i<NPLACE;i++) if(pl[i].kind==kind) place_drop(i); arm(); return 0; }
    int k=where_parse(where,&addr,mod,sizeof mod,&off); if(!k) return "where: a hex address that starts with a digit, or MODULE+OFFSET";
    if(k==2){ u32 h=os9_module(mod,&size); if((i=place_find(0,mod,off))>=0&&pl[i].kind==kind){ place_drop(i); n++; } addr=h?h+off:0; }
    if(addr&&(i=place_find(addr,"",0))>=0&&pl[i].kind==kind){ place_drop(i); n++; }
    arm(); return n?0:"nothing is set there"; }
const char *debug_break(const char*where){ return place_set(P_FINAL,where,0,0,0); }
/* called by machine_run() after every slice while a place waits: has the kernel entered the module in its directory? */
void debug_resolve(void){
    for(int i=0;i<NPLACE&&g_debug_pending;i++){ Place*p=&pl[i]; u32 size,h; if(!p->kind||p->addr) continue;
        if(!(h=os9_module(p->mod,&size))) continue;
        g_debug_pending--;
        if(p->off>=size){ note("%.3f %s+0x%x: the module is only 0x%x bytes long, the place is dropped",ms_now(),p->mod,p->off,size);
            if(p->kind==P_FINAL) fprintf(stderr,"--break %s+0x%x: the module is only 0x%x bytes long\n",p->mod,p->off,size);
            p->kind=0; continue; }
        int j=place_find(h+p->off,"",0);                    /* set by address, or under another name of the module */
        if(j>=0){ int old=pl[j].seq<p->seq?j:i; note("%.3f %s+0x%x and %s are the same place, %s is dropped",ms_now(),p->mod,p->off,pl[j].name,pl[old].name);
            if(old==i){ p->kind=0; continue; }
            place_drop(j); }
        slot_set(i,h+p->off); note("%.3f %s+0x%x is at %08x now",ms_now(),p->mod,p->off,p->addr); }
    arm(); }

/* reset of the unit in place: a place given by MODULE+OFFSET waits for the module of the new start, one given by address stays */
void debug_reset(void){
    skip_on=0; ct.st=0; note("%.3f reset of the unit",ms_now());
    for(int i=0;i<NPLACE;i++) if(pl[i].kind&&pl[i].mod[0]&&pl[i].addr){ slot[(pl[i].addr&0x1FFFFFFFu)>>2]=0; pl[i].addr=0; nset--; g_debug_pending++; }
    if(!nset){ free(slot); slot=0; }
    arm(); }

static void hit(Cpu*c,Place*p){
    char*t; size_t z; FILE*f=open_memstream(&t,&z); if(!f) return;
    fprintf(f,"%.3f %s",ms_now(),p->name); context(f,c); fputc(10,f); fclose(f);
    log_add(t,z); if(p->kind==P_FINAL) fputs(t,stderr);
    free(t); }
static void wrote(Cpu*c,u32 pc,u32 a,u32 n,u32 v,const char*how){
    char*t; size_t z; FILE*f=open_memstream(&t,&z); const u8*o=machine_peek(a,n); if(!f) return;
    fprintf(f,"%.3f WRITE %08x=%x (%s, was",ms_now(),a,v,how); for(u32 i=0;o&&i<n;i++) fprintf(f," %02x",o[i]);
    fputs(") pc=",f); describe_pc(f,pc); context(f,c); fputc(10,f); fclose(f);
    log_add(t,z); free(t); }

int debug_insn(Cpu*c,u32 pc,u32 w){
    u32 pa=pc&0x1FFFFFFFu; int stop=0;
    if(skip_on&&pc==skip_pc&&c->r[29]==skip_sp) skip_on=0;
    else {
        if(slot&&pa<g_ram_size){ int h=slot[pa>>2];
            if(h){ Place*p=&pl[h-1]; p->hits++; hit(c,p);
                if(p->kind!=P_HOOK){ stop=p->kind==P_FINAL?HALT_BREAK:HALT_STOP; snprintf(why,sizeof why,"break %s at ",p->name); } } }
        if(whi){ u32 op=w>>26;                              /* sb sh swl sw swr; what a device or a DMA channel writes is not seen */
            if(op>=40&&op<=46&&op!=44&&op!=45){ u32 a=c->r[(w>>21)&31]+(u32)(s32)(int16_t)w,n=op==40?1:op==41?2:4,v=c->r[(w>>16)&31],lo=a;
                if(op==42) n=4-(a&3);                       /* swl: from the address to the end of its word */
                if(op==46){ lo=a&~3u; n=(a&3)+1; }          /* swr: from the start of the word to the address */
                if(op==40) v&=0xFF; else if(op==41) v&=0xFFFF;
                if((lo&0x1FFFFFFFu)<whi&&(lo&0x1FFFFFFFu)+n>wlo){ wrote(c,pc,lo,n,v,op==40?"1 byte":op==41?"2 bytes":op==43?"4 bytes":op==42?"swl, register":"swr, register");
                    if(wstop&&!stop){ stop=HALT_STOP; snprintf(why,sizeof why,"write to %08x at ",lo); } } } }
        if(stop){ char*t; size_t z; FILE*f=open_memstream(&t,&z);
            if(f){ describe_pc(f,pc); fclose(f); size_t k=strlen(why); snprintf(why+k,sizeof why-k,"%s",t); free(t); }
            c->halt=stop; skip_on=1; skip_pc=pc; skip_sp=c->r[29]; return 1; } }
    if(ct.on){                                              /* a call counts when its target is reached after the delay slot: the arguments are complete then */
        if(ct.st==2) ct.st=1;
        else if(ct.st==1){ ct.st=0;
            if(pc==ct.to){ char s[200]; u32 d[3]={ct.from,ct.to,ct.ra}; int n=snprintf(s,sizeof s,"%.3f",ms_now());
                for(int i=0;i<3;i++){ u32 x=d[i]&0x1FFFFFFFu; n+=x>=ct.lo&&x<ct.hi?snprintf(s+n,sizeof s-(size_t)n," +%x",x-ct.lo):snprintf(s+n,sizeof s-(size_t)n," %08x",d[i]); }
                n+=snprintf(s+n,sizeof s-(size_t)n," sp=%x%s %x %x %x %x\n",c->r[29],ct.tail?" tail":"",c->r[4],c->r[5],c->r[6],c->r[7]);
                if(ct.f) fwrite(s,1,(size_t)n,ct.f); else log_add(s,(size_t)n); } }
        if(pa>=ct.lo&&pa<ct.hi){ u32 rs=c->r[(w>>21)&31]; int k=0;
            if((w&0xFC00003Fu)==9){ ct.to=rs; k=1; }                                        /* jalr */
            else if((w>>16)==0x0411){ ct.to=pc+4+((u32)(s32)(int16_t)w<<2); k=1; }           /* bal */
            else if((w>>26)==3){ ct.to=((pc+4)&0xF0000000u)|((w&0x03FFFFFFu)<<2); k=1; }      /* jal */
            else if((w&0xFC00003Fu)==8&&((w>>21)&31)!=31){ ct.to=rs; k=2; }                  /* jr through another register than ra: a jump to a function */
            if(k){ ct.st=2; ct.from=pc; ct.tail=k==2; ct.ra=k==2?c->r[31]:pc+8; } } }
    return 0; }

/* ---- bus frames: the last FRN of them, numbered from 0 for the whole run ---- */
#define FRN 65536
static struct { u64 at; u8 line,fw; u16 n; u8*b; } fr[FRN]; static u64 frn;
void debug_frame(int line,int from_fw,const u8*b,int n){
    if(g_control&&n>0){ u64 i=frn%FRN; free(fr[i].b); fr[i].b=malloc((size_t)n); memcpy(fr[i].b,b,(size_t)n);
        fr[i].at=g_cpu.icount; fr[i].line=(u8)line; fr[i].fw=(u8)from_fw; fr[i].n=(u16)n; frn++; }
    if(frame_stop&&from_fw&&!g_cpu.halt){ g_cpu.halt=HALT_STOP; snprintf(why,sizeof why,"frame"); } }
void debug_run(int until_frame){ frame_stop=until_frame; why[0]=0; }       /* before every `run` */
unsigned long long debug_frames(void){ return frn; }
const char *debug_stop(void){
    if(g_cpu.halt==HALT_BREAK&&!why[0]){ char*t; size_t z; FILE*f=open_memstream(&t,&z);      /* a plain --break address (cpu.c) */
        if(f){ describe_pc(f,g_cpu.pc); fclose(f); snprintf(why,sizeof why,"break at %s",t); free(t); } }
    if(g_cpu.halt==HALT_LOOP) return g_loop_why;
    return g_cpu.halt==HALT_STOP||g_cpu.halt==HALT_BREAK?why:""; }

/* ---- commands ---- */
static const char *tok(const char**s,char*o,size_t cap){ size_t n=0; while(**s==' ') ++*s; while(**s&&**s!=' '){ if(n<cap-1) o[n++]=**s; ++*s; } o[n]=0; return n?o:0; }
static int rest_empty(const char*s){ while(*s==' ') s++; return !*s; }
#define FAIL(m) do{ fputs(m,f); kind=DBG_ERR; goto done; }while(0)
int debug_command(const char*s,char**out,size_t*len){
    static const char *const names[]={"mem","peek","poke","regs","bt","ps","events","mods","modules","svcs","break","unbreak","hook","unhook","places","watch","calltrace","log","bus",0};
    char cmd[16],a[600],b[600]; const char*p=s,*e; u32 x,y; int kind=DBG_TEXT,i; Cpu*c=&g_cpu;
    if(!tok(&p,cmd,sizeof cmd)) return DBG_NO;
    for(i=0;names[i]&&strcmp(names[i],cmd);i++){}
    if(!names[i]) return DBG_NO;
    FILE*f=open_memstream(out,len); if(!f){ *out=0; *len=0; return DBG_NO; }
    if(!strcmp(cmd,"mem")){
        if(!tok(&p,a,sizeof a)||!hexnum(a,&x)||!tok(&p,b,sizeof b)||!hexnum(b,&y)||!rest_empty(p)) FAIL("mem <address> <length>, both in hex");
        const u8*m=machine_peek(x,y); if(!m||!in_ram(x)) FAIL("not all of it is in RAM");
        fwrite(m,1,y,f); kind=DBG_BYTES; }
    else if(!strcmp(cmd,"peek")){ y=1;
        if(!tok(&p,a,sizeof a)||!hexnum(a,&x)||(tok(&p,b,sizeof b)&&!hexnum(b,&y))||!rest_empty(p)||y<1||y>256) FAIL("peek <address> [<words, 1 to 100 hex>]");
        const u8*m=machine_peek(x,4*y); if(!m) FAIL("not in RAM or ROM");
        for(u32 k=0;k<y;k++) fprintf(f,"%s%02x%02x%02x%02x",k?" ":"",m[4*k],m[4*k+1],m[4*k+2],m[4*k+3]); }
    else if(!strcmp(cmd,"poke")){ u8 d[1024]; u32 n=0;
        if(!tok(&p,a,sizeof a)||!hexnum(a,&x)) FAIL("poke <address> <hex bytes>");
        for(;;){ while(*p==' ') p++; if(!*p) break; unsigned v; if(n>=sizeof d||!isxdigit((u8)p[0])||!isxdigit((u8)p[1])||sscanf(p,"%2x",&v)!=1) FAIL("hex bytes in pairs, at most 1024 of them"); d[n++]=(u8)v; p+=2; }
        if(!n) FAIL("poke <address> <hex bytes>");
        const u8*m=machine_peek(x,n); if(!m||!in_ram(x)) FAIL("not all of it is in RAM");
        memcpy(g_ram+(m-g_ram),d,n); cpu_flush_fetch(c); c->dirty=1; fprintf(f,"%u",n); }
    else if(strchr("replms",cmd[0])&&!rest_empty(p)) FAIL("this command takes no argument");       /* regs events ps places log mods modules svcs */
    else if(!strcmp(cmd,"regs")){ char nm[32]; u32 pid=os9_current(nm,sizeof nm);
        fprintf(f,"{\"pc\":%u,\"where\":\"",c->pc); describe_pc(f,c->pc); fprintf(f,"\",\"npc\":%u,\"r\":[",c->npc);
        for(i=0;i<32;i++) fprintf(f,"%s%u",i?",":"",c->r[i]);
        fprintf(f,"],\"hi\":%u,\"lo\":%u,\"sr\":%u,\"cause\":%u,\"epc\":%u,\"badva\":%u,\"insn\":%llu,\"pid\":%u,\"process\":\"%s\"}",c->hi,c->lo,c->cp0[C0_STATUS],
            (c->cp0[C0_CAUSE]&~0xFC00u)|c->irq_ip,c->cp0[C0_EPC],c->cp0[C0_BADVADDR],(unsigned long long)c->icount,pid,nm); }
    else if(!strcmp(cmd,"bt")){ x=0; if(tok(&p,a,sizeof a)){ x=(u32)strtoul(a,(char**)&e,10); if(*e||!x) FAIL("bt [<process id>]"); }
        if(!os9_bt(f,x,1)) FAIL("no such process"); }
    else if(!strcmp(cmd,"ps")) os9_ps(f,1);
    else if(!strcmp(cmd,"events")) os9_events(f,1);
    else if(!strcmp(cmd,"mods")||!strcmp(cmd,"modules")) os9_mods(f,1);
    else if(!strcmp(cmd,"svcs")) os9_svcs(f);
    else if(!strcmp(cmd,"break")||!strcmp(cmd,"hook")){ char told[40]; const char*r;
        if(!tok(&p,a,sizeof a)) FAIL("break|hook <address or MODULE+OFFSET> [<name>]");
        tok(&p,b,sizeof b); if(!rest_empty(p)) FAIL("the name is one word");
        if((r=place_set(cmd[0]=='b'?P_BREAK:P_HOOK,a,b,told,sizeof told))) FAIL(r);
        fputs(told,f); }
    else if(!strcmp(cmd,"unbreak")||!strcmp(cmd,"unhook")){ const char*r=place_remove(cmd[2]=='b'?P_BREAK:P_HOOK,tok(&p,a,sizeof a)); if(r) FAIL(r); }
    else if(!strcmp(cmd,"places")){ int first=1; fputc('[',f);
        for(i=0;i<NPLACE;i++) if(pl[i].kind){ place_text(&pl[i],a,sizeof a);
            fprintf(f,"%s[\"%s\",\"%s\",%u,\"%s\",%llu]",first?"":",",pl[i].kind==P_HOOK?"hook":pl[i].kind==P_BREAK?"break":"end",a,pl[i].addr,pl[i].name,(unsigned long long)pl[i].hits); first=0; }
        fputc(']',f); }
    else if(!strcmp(cmd,"watch")){
        if(!tok(&p,a,sizeof a)) FAIL("watch <first address> <end address> [stop] | watch off");
        if(!strcmp(a,"off")){ whi=0; arm(); goto done; }
        if(!hexnum(a,&x)||!tok(&p,b,sizeof b)||!hexnum(b,&y)||!in_ram(x)||!in_ram(y-1)||(y&0x1FFFFFFFu)<=(x&0x1FFFFFFFu)) FAIL("watch <first address> <end address> [stop]: a range in RAM");
        i=0; if(tok(&p,a,sizeof a)){ if(strcmp(a,"stop")||!rest_empty(p)) FAIL("watch <first address> <end address> [stop]"); i=1; }
        wlo=x&0x1FFFFFFFu; whi=((y-1)&0x1FFFFFFFu)+1; wstop=i; arm(); }
    else if(!strcmp(cmd,"calltrace")){ u32 size=0;
        if(!tok(&p,a,sizeof a)) FAIL("calltrace <first address> <end address> [<file>] | calltrace <module> [<file>] | calltrace off");
        if(ct.f){ fclose(ct.f); ct.f=0; } ct.on=ct.st=0;
        if(strcmp(a,"off")){
            if(*a>='0'&&*a<='9'){ if(!hexnum(a,&x)||!tok(&p,b,sizeof b)||!hexnum(b,&y)||(y&0x1FFFFFFFu)<=(x&0x1FFFFFFFu)){ arm(); FAIL("calltrace <first address> <end address> [<file>]"); } }
            else { if(!(x=os9_module(a,&size))){ arm(); FAIL("no such module in RAM"); } y=x+size; }
            if(tok(&p,b,sizeof b)&&!(ct.f=fopen(b,"w"))){ arm(); FAIL("cannot write the file"); }
            ct.lo=x&0x1FFFFFFFu; ct.hi=((y-1)&0x1FFFFFFFu)+1; ct.on=1; fprintf(f,"%08x %08x",x,y); }
        arm(); }
    else if(!strcmp(cmd,"log")){ if(lg_lost){ fprintf(f,"%llu lines are missing: the log was full\n",(unsigned long long)lg_lost); }
        fwrite(lg,1,lgn,f); lgn=0; lg_lost=0; kind=DBG_BYTES; }
    else if(!strcmp(cmd,"bus")){ u64 from=0,lo=frn>FRN?frn-FRN:0;
        if(tok(&p,a,sizeof a)){ from=strtoull(a,(char**)&e,10); if(*e||a[0]<'0'||a[0]>'9'||!rest_empty(p)) FAIL("bus [<number of the first frame>]"); }
        if(from<lo) from=lo;
        fputc('[',f);
        for(u64 k=from;k<frn;k++){ u64 j=k%FRN; fprintf(f,"%s[%llu,%.3f,%d,\"%c\",\"",k>from?",":"",(unsigned long long)k,(double)fr[j].at*1000/(double)g_cpu_hz,fr[j].line,fr[j].fw?'T':'R');
            for(int q=0;q<fr[j].n;q++){ fprintf(f,"%s%02x",q?" ":"",fr[j].b[q]); }
            fputs("\"]",f); }
        fputc(']',f); }
done:
    fclose(f); return kind; }
