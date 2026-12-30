/* The OS-9000 kernel of the guest, looked at from outside: its process table, event table, module directory, memory
 * lists and service tables are read from guest RAM and turned into a process list with what each process waits for,
 * a module map (address -> module+offset), backtraces and a readable system call log. Reading only, through RAM
 * and never through a device, so asking changes nothing in a run. The offsets are those of the OS-9000 kernel for
 * MIPS as they were found in one kernel (NOTES.md, "The kernel's tables"); nothing here belongs to one application
 * software. Other firmware, and a kernel that has not started or is in the middle of an update, must not hurt:
 * every pointer is checked before use and every loop has a limit.
 * Part of mk4emu; home: the mk4-nav-re project of karpilin. */
#define _GNU_SOURCE
#include "machine.h"
#include <stdlib.h>
#include <string.h>
#include <strings.h>

static u32 be(const u8*p){ return (u32)p[0]<<24|(u32)p[1]<<16|(u32)p[2]<<8|p[3]; }
static u32 w32(u32 va){ const u8*p=machine_peek(va,4); return p?be(p):0; }
static u32 w16(u32 va){ const u8*p=machine_peek(va,2); return p?(u32)p[0]<<8|p[1]:0; }
static u32 ph(u32 va){ return va&0x1FFFFFFFu; }
static double ms_now(void){ return (double)g_cpu.icount*1000/(double)g_cpu_hz; }

/* system globals G: the kernel keeps their address in the word at physical 7C and loads its own gp from there */
enum { G_NSVC=0x30, G_MEMTOTAL=0x34, G_TICKRATE=0x4A, G_SECONDS=0x54, G_TICKS=0x58, G_EVENTS=0x70, G_MODDIR=0x74, G_PROCS=0x7C,
       G_CURRENT=0x80, G_AREA_END=0xBC, G_AREAS=0xC4, G_SVC_SYS=0x8F8, G_SVC_USR=0x8FC, G_SIZE=0xB10 };
/* process descriptor */
enum { PD_ID=4, PD_PARENT=8, PD_OWNER=0xC, PD_MODULE=0x20, PD_PRIO=0x28, PD_AGE=0x2C, PD_STATE=0x30, PD_QUEUE=0x34, PD_NEXT=0x58,
       PD_FRAME=0x68, PD_LASTCALL=0xD8, PD_FCALLS=0xDC, PD_ICALLS=0xE0, PD_DATA=0xE4, PD_MEMSIZE=0xE8, PD_CHILDREN=0x200, PD_SIZE=0x204 };
/* saved registers: a frame of 88h bytes; PD_FRAME points to the newest, F_BELOW to the one before it */
enum { F_PD_USER=8, F_A0=0x4C, F_SP_BEFORE=0x60, F_BELOW=0x64, F_SP=0x78, F_RA=0x7C, F_SR=0x80, F_PC=0x84, F_SIZE=0x88 };

static u32 globals(void){
    if(!g_ram||g_ram_size<0x80) return 0;
    if(g_resets&&g_kernel_at==~0ull) return 0;               /* a reset keeps RAM: until the new kernel serves its first call these are the tables of the old one */
    u32 g=be(g_ram+0x7C),t,pt,n;
    if((g&3)||g<0x80000000u||g>=0xA0000000u||!machine_peek(g,G_SIZE)||w16(g)!=0x4DAD) return 0;
    t=w16(g+G_TICKRATE); if(!t||t>10000) return 0;
    pt=w32(g+G_PROCS); n=w32(pt); if(!machine_peek(pt,8)||!n||n>4096) return 0;
    return g; }

/* a name of printable characters, at most cap-1 of them; returns its length, 0 = there is none. Quote and backslash
 * are refused: they do not occur in names of the system and would break the JSON answers. */
static int name_at(u32 va,char*o,int cap){
    int n=0; *o=0; if(!va) return 0;
    for(;n<cap-1;n++){ const u8*p=machine_peek(va+(u32)n,1); if(!p) break; if(!*p){ o[n]=0; return n; }
        if(*p<33||*p>126||*p=='"'||*p=='\\'){ break; }
        o[n]=(char)*p; }
    if(n==cap-1){ o[n]=0; return n; }                       /* longer than we keep */
    *o=0; return 0; }

/* ================= service codes ================= */
static const char *const svc[0xA6]={
    [0x01]="F_ALARM","F_ALLPRC","F_ALLTSK","F_APROC","F_CACHE","F_CHKMEM","F_CLRSIGS","F_CMPNAM","F_CPYMEM","F_CRC","F_DATMOD","F_DEXEC","F_DEXIT",
    "F_DELTSK","F_DFORK","F_EVENT","F_EXIT","F_FINDPD","F_FMOD","F_GBLKMP","F_GMODDR","F_GPRDSC","F_GPRDBT",
    [0x19]="F_GREGOR","F_ID","F_ICPT","F_INITDATA","F_IRQ","F_JULIAN","F_MEM","F_LINK","F_LOAD","F_MOVE","F_TIME","F_UNLINK","F_UNLOAD","F_NPROC",
    "F_CHAIN","F_FORK","F_GETSYS","F_PERR","F_PERMIT","F_PROTECT","F_PRSNAM","F_RETPD","F_RTE","F_SEND","F_SETCRC","F_STIME","F_SPRIOR","F_SUSER",
    "F_SIGMASK","F_SLEEP","F_SRQMEM","F_SRTMEM","F_SSVC","F_STRAP","F_SSPD","F_SYSDBG","F_SYSID","F_TLINK","F_TEXIT","F_UACCT","F_VMODUL","F_WAIT",
    "F_MKMDIR","F_CHMDIR","F_DELMDIR","F_CMDPERM","F_ALTMDIR","F_SLINK","F_GETMDP","F_FORKM","F_CHAINM","F_DFORKM","F_LINKM","F_SLINKM","F_TLINKM",
    "F_MODADDR","F_SETSYS",
    [0x60]="F_SEMA",
    [0x80]="I_ALLPD","I_GETPD","I_IODEL","I_RETPD","I_IOFORK","I_IOEXIT","I_CRLK","I_ACQLK","I_CAQLK","I_RELLK","I_DELLK","I_DDLK","I_GIOPROC",
    "I_CIOPROC","I_TRANPN","I_WAITLK","I_ALIAS","I_SGETSTAT","I_RDALST",
    [0x96]="I_ATTACH","I_CHGDIR","I_CLOSE","I_CREATE","I_DELETE","I_DETACH","I_DUP","I_GETSTAT","I_MAKDIR","I_OPEN","I_READ","I_READLN","I_SEEK",
    "I_SETSTAT","I_WRITE","I_WRITLN" };
/* what the kernel does for each operation of F_EVENT; 12 to 17 wait on bits of the value under a mask */
static const char *const evop[21]={"link","unlink","create","delete","wait","wait-relative","read","info","signal","pulse","set","set-relative",
    "wait-any-bit-set","wait-all-bits-set","wait-not-all-set","wait-all-clear","wait-clear-then-set","wait-masked-not-equal","or","and","xor"};
/* codes without a public name are printed by their number; `svcs` shows which module serves them */
static const char *svc_name(u32 code,char*tmp){ if(code<0xA6&&svc[code]) return svc[code]; sprintf(tmp,"svc_%02x",code&0xFFFFu); return tmp; }
static int svc_code(const char*s){
    for(int i=0;i<0xA6;i++) if(svc[i]&&(!strcasecmp(s,svc[i])||!strcasecmp(s,svc[i]+2))) return i;
    char*e; unsigned long v=strtoul(!strncasecmp(s,"svc_",4)?s+4:s,&e,16); return e!=s&&!*e&&v<256?(int)v:-1; }

/* ================= modules ================= */
typedef struct { u32 base,size,links,users; char name[32]; } Mod;
#define NMOD 1024
static Mod dir[NMOD],scn[NMOD]; static int ndir,nscn; static u64 dir_at=~0ull,scn_at=~0ull;

/* a module header at h. parity: also demand the header check word (a search of RAM finds stale copies and plain data) */
static int head_ok(u32 h,u32*size,char*name,int cap,int parity){
    const u8*p=machine_peek(h,0x58); if(!p||(h&3)||p[0]!=0x4D||p[1]!=0xAD) return 0;
    u32 sz=be(p+4),nm=be(p+12); if(sz<0x58||nm>=sz||!machine_peek(h,sz)) return 0;
    if(parity){ u32 x=0; for(int i=0;i<0x58;i+=2) x^=(u32)p[i]<<8|p[i+1]; if(x!=0xFFFF) return 0; }
    if(!name_at(h+nm,name,cap)) return 0;
    *size=sz; return 1; }
static int by_base(const void*a,const void*b){ u32 x=ph(((const Mod*)a)->base),y=ph(((const Mod*)b)->base); return x<y?-1:x>y; }

/* The module directory is one tree of entries (root at +3C of the directory, children at +40 and +44, in the order of
 * the names). Entry: +0 name, +0A links, +0C header, +1A number of processes using it. Returns the entries in order. */
static int dir_entries(u32 g,u32*out,int cap){
    u32 d=w32(g+G_MODDIR),st[64]; int n=0,visits=0; if(!machine_peek(d,0x48)) return 0;
    for(int r=0;r<2;r++){ u32 e=w32(d+(r?0x38:0x3C)); int sp=0;      /* +38 was empty in every state seen; it costs nothing to look */
        while((e||sp)&&visits++<8192){
            if(e){ if(!machine_peek(e,0x48)||sp>=64){ e=0; continue; } st[sp++]=e; e=w32(e+0x40); }
            else { e=st[--sp]; if(n<cap) out[n++]=e; e=w32(e+0x44); } } }
    return n; }
static void dir_build(u32 g){
    u32 e[NMOD]; int n=dir_entries(g,e,NMOD); ndir=0;
    for(int i=0;i<n;i++){ Mod*m=&dir[ndir]; m->base=w32(e[i]+0x0C); if(!head_ok(m->base,&m->size,m->name,sizeof m->name,0)) continue;
        m->links=w16(e[i]+0x0A); m->users=w16(e[i]+0x1A); ndir++; }
    qsort(dir,(size_t)ndir,sizeof *dir,by_base); dir_at=g_cpu.icount; }
/* without a kernel: every header in RAM that passes the check word */
static void scn_build(void){
    nscn=0; for(u32 a=0;a+0x58<=g_ram_size&&nscn<NMOD;a+=4){ if(g_ram[a]!=0x4D||g_ram[a+1]!=0xAD) continue;
        Mod*m=&scn[nscn]; m->base=a|0x80000000u; m->links=m->users=0; if(head_ok(m->base,&m->size,m->name,sizeof m->name,1)) nscn++; }
    scn_at=g_cpu.icount; }
/* the nearest header at or below pa whose size covers it: stale copies of headers lie in RAM, some inside other modules */
static const Mod *covering(const Mod*t,int n,u32 pa){
    int lo=0,hi=n; while(lo<hi){ int m=(lo+hi)/2; if(ph(t[m].base)<=pa) lo=m+1; else hi=m; }
    for(int i=lo-1;i>=0;i--) if(pa-ph(t[i].base)<t[i].size) return &t[i];
    return 0; }
static int still_there(const Mod*m){ const u8*p=machine_peek(m->base,8); return p&&p[0]==0x4D&&p[1]==0xAD&&be(p+4)==m->size; }

int os9_where(u32 addr,u32*base,char*name,int cap){
    const u8*p=machine_peek(addr,1); if(!p||p<g_ram||p>=g_ram+g_ram_size) return 0;
    u32 pa=(u32)(p-g_ram),g=globals(); const Mod*m=0;
    if(g){ m=covering(dir,ndir,pa); if(m&&!still_there(m)) m=0;
        /* the list is renewed when it does not answer, but not more often than every 10 ms of emulated time: a log may
         * ask for many addresses that lie in no module */
        if(!m&&(dir_at==~0ull||g_cpu.icount<dir_at||g_cpu.icount-dir_at>=g_cpu_hz/100)){ dir_build(g); m=covering(dir,ndir,pa); if(m&&!still_there(m)) m=0; } }
    if(!m){                                                 /* no kernel yet, or a module that is not in its directory: search RAM, at most once a second */
        if(scn_at==~0ull||g_cpu.icount<scn_at||g_cpu.icount-scn_at>=g_cpu_hz) scn_build();
        m=covering(scn,nscn,pa); if(m&&!still_there(m)) m=0;
        if(m&&g&&covering(dir,ndir,ph(m->base))) m=0; }     /* a header inside a module of the directory is data of that module or a stale copy */
    if(!m) return 0;
    *base=m->base; snprintf(name,(size_t)cap,"%s",m->name); return 1; }
/* before a list or a backtrace is made for a person: the directory as it is now */
static void fresh(u32 g){ if(g&&dir_at!=g_cpu.icount) dir_build(g); }

u32 os9_module(const char*name,u32*size){
    u32 g=globals(),e[NMOD],sz; char nm[32]; if(!g) return 0;
    int n=dir_entries(g,e,NMOD);
    for(int i=0;i<n;i++){ const u8*p=machine_peek(w32(e[i]),1); if(!p||(*p|32)!=(*name|32)) continue;
        u32 h=w32(e[i]+0x0C); if(head_ok(h,&sz,nm,sizeof nm,0)&&!strcasecmp(nm,name)){ if(size) *size=sz; return h; } }
    return 0; }
static void where_text(char*o,size_t cap,u32 a){ char nm[32]; u32 b; if(os9_where(a,&b,nm,sizeof nm)) snprintf(o,cap,"%s+0x%x",nm,ph(a)-ph(b)); else *o=0; }

void os9_mods(FILE*f,int json){
    u32 g=globals(); if(g) dir_build(g); else ndir=0;
    if(json) fputc('[',f);
    for(int i=0;i<ndir;i++){ const Mod*m=&dir[i];
        if(json) fprintf(f,"%s[\"%s\",%u,%u,%u,%u]",i?",":"",m->name,m->base,m->size,m->links,m->users);
        else fprintf(f,"   %08x %7x %-24s links %3u users %3u\n",m->base,m->size,m->name,m->links,m->users); }
    if(json) fputc(']',f); }

/* ================= events ================= */
typedef struct { u32 at,id,owner,value,idx; int links,perm,winc,sinc; char name[32]; } Ev;
/* event table: u16 capacity at +2, the pointer of the event with index i at +4+4i; index 0 is never used */
static u32 ev_cap(u32 g,u32*et){ *et=w32(g+G_EVENTS); u32 n=w16(*et+2); return machine_peek(*et,8)&&n<=4096?n:0; }
static int ev_read(u32 g,u32 i,Ev*e){
    u32 et,n=ev_cap(g,&et),a; if(i<1||i>=n) return 0;
    a=w32(et+4+4*i); if(!a||!machine_peek(a,0x34)||(w32(a)&0xFFFF)!=i) return 0;      /* the low half of an id is the index */
    e->at=a; e->idx=i; e->id=w32(a); e->links=(int)w16(a+0x0C); e->perm=(int)w16(a+0x0E); e->owner=w32(a+0x10);
    e->winc=(int16_t)w16(a+0x14); e->sinc=(int16_t)w16(a+0x16); e->value=w32(a+0x18);
    if(!name_at(w32(a+8),e->name,sizeof e->name)) strcpy(e->name,"?");
    return 1; }
/* the processes waiting for an event: a ring of PDs through PD_NEXT that ends at the event itself */
static int ev_waiters(const Ev*e,u32*pid,int cap){
    int n=0; u32 p=w32(e->at+0x1C);
    for(int k=0;k<64&&p&&ph(p)!=ph(e->at-0x3C)&&machine_peek(p,PD_SIZE);k++){ if(n<cap) pid[n++]=w32(p+PD_ID); p=w32(p+PD_NEXT); }
    return n; }
void os9_events(FILE*f,int json){
    u32 g=globals(),et,n=g?ev_cap(g,&et):0,pid[64]; Ev e; int first=1;
    if(json) fputc('[',f);
    for(u32 i=1;i<n;i++){ if(!ev_read(g,i,&e)) continue; int k=ev_waiters(&e,pid,64);
        if(json){ fprintf(f,"%s{\"id\":%u,\"name\":\"%s\",\"value\":%u,\"wait_inc\":%d,\"signal_inc\":%d,\"links\":%d,\"perm\":%d,\"owner\":%u,\"waiting\":[",
                first?"":",",e.id,e.name,e.value,e.winc,e.sinc,e.links,e.perm,e.owner);
            for(int j=0;j<k;j++){ fprintf(f,"%s%u",j?",":"",pid[j]); }
            fputs("]}",f); }
        else { fprintf(f,"   %08x %-20s value %08x  wait %+d signal %+d  links %d",e.id,e.name,e.value,e.winc,e.sinc,e.links);
            if(k){ fputs("  waiting:",f); for(int j=0;j<k;j++) fprintf(f," %u",pid[j]); } fputc(10,f); }
        first=0; }
    if(json) fputc(']',f); }
static int ev_count(u32 g){ u32 et,n=ev_cap(g,&et); Ev e; int k=0; for(u32 i=1;i<n;i++) k+=ev_read(g,i,&e); return k; }

/* ================= memory ================= */
/* The kernel's memory areas: a ring from G_AREAS that ends at the address G_AREA_END. Area: +8 next, +10 first free
 * block, +1C free bytes, +24 u16 flags (bit 0: memory for allocation). Free block: +0 next, +8 size; the list ends at
 * the address of the area's +10. The blocks are counted here; that their sum equals +1C was checked in runs. */
int os9_mem(u32*total,u32*free_bytes,u32*pieces,u32*largest){
    u32 g=globals(),a; *total=*free_bytes=*pieces=*largest=0; if(!g) return 0;
    *total=w32(g+G_MEMTOTAL); a=w32(g+G_AREAS);
    for(int n=0;n<64&&a&&ph(a)!=ph(g+G_AREA_END)&&machine_peek(a,0x30);n++,a=w32(a+8)){
        if(!(w16(a+0x24)&1)) continue;
        u32 b=w32(a+0x10);
        for(int k=0;k<65536&&b&&ph(b)!=ph(a+0x10)&&machine_peek(b,12);k++,b=w32(b)){ u32 s=w32(b+8); *free_bytes+=s; ++*pieces; if(s>*largest) *largest=s; } }
    return 1; }

/* ================= processes ================= */
typedef struct { u32 pd,pid,parent,owner,mod,prio,age,state,q,last,nf,ni,data,mem,kids,kf,kblk,uf,ublk,upc,ura,usp; int cur,incall; char name[32]; } Proc;
static int in_data(const Proc*p,u32 a){ return p->mem&&ph(a)-ph(p->data)<p->mem; }
/* A frame the exception entry made when it came from user state: the PD stands in its third word, the saved status
 * says "user state before" and the stack pointer lies in the memory of the process (or, for a program that moved
 * its stack, the first word is the kernel's gp as in every such frame seen). */
static int user_frame(u32 g,const Proc*p,u32 f){
    return machine_peek(f,F_SIZE)&&w32(f+F_PD_USER)==p->pd&&(w32(f+F_SR)&8)&&(in_data(p,w32(f+F_SP))||w32(f)==g)&&machine_peek(w32(f+F_PC)-4,8); }
static int proc_read(u32 g,u32 slot,Proc*p){
    u32 pt=w32(g+G_PROCS),pd,sz,f; memset(p,0,sizeof *p);
    if(slot<1||slot>w32(pt)) return 0;
    pd=w32(pt+4*slot); if(!pd||!machine_peek(pd,PD_SIZE)||w32(pd+PD_ID)!=slot) return 0;     /* a PD knows its own number */
    p->pd=pd; p->pid=slot; p->parent=w32(pd+PD_PARENT); p->owner=w32(pd+PD_OWNER); p->mod=w32(pd+PD_MODULE); p->prio=w16(pd+PD_PRIO);
    p->age=w32(pd+PD_AGE); p->state=w32(pd+PD_STATE); p->q=w32(pd+PD_QUEUE)&0xFF; p->last=w32(pd+PD_LASTCALL); p->nf=w32(pd+PD_FCALLS);
    p->ni=w32(pd+PD_ICALLS); p->data=w32(pd+PD_DATA); p->mem=w32(pd+PD_MEMSIZE); p->kids=w32(pd+PD_CHILDREN);
    if(p->q<33||p->q>126||p->q=='"'||p->q=='\\') p->q=' ';
    if(!head_ok(p->mod,&sz,p->name,sizeof p->name,0)) strcpy(p->name,"?");
    p->cur=pd==w32(g+G_CURRENT)&&p->q=='*';
    f=w32(pd+PD_FRAME);
    if(p->cur){ if(!(g_cpu.cp0[C0_STATUS]&ST_KUC)&&user_frame(g,p,f)) p->uf=f;         /* while it runs in user state its frames are old: */
        else if(g_cpu.cp0[C0_STATUS]&ST_KUC){ p->upc=g_cpu.pc; p->ura=g_cpu.r[31]; p->usp=g_cpu.r[29]; } }        /* the CPU says where it is */
    else if(machine_peek(f,F_SIZE)){
        if(w32(f)==F_SIZE&&(w32(f+F_SR)&8)){ if(machine_peek(w32(f+F_PC)-4,8)) p->uf=f; }      /* lost the CPU in user state, or is about to go back to it (seen
                                                                                                with letter a): the frame holds the program's registers */
        else if(w32(f)==F_SIZE){ p->kf=f; p->kblk=w32(f+F_A0); if(user_frame(g,p,w32(f+F_BELOW))) p->uf=w32(f+F_BELOW); }   /* left the CPU inside the kernel */
        else if(user_frame(g,p,f)) p->uf=f; }
    if(p->uf){ p->upc=w32(p->uf+F_PC); p->ura=w32(p->uf+F_RA); p->usp=w32(p->uf+F_SP);
        p->incall=(w32(p->upc-4)&0xFC00003Fu)==0x0C; if(p->incall) p->ublk=w32(p->uf+F_A0); }
    if(p->kblk&&(!machine_peek(p->kblk,16)||w16(p->kblk)>=0x100)) p->kblk=0;
    if(p->ublk&&!machine_peek(p->ublk,16)) p->ublk=0;
    return 1; }
u32 os9_current(char*name,int cap){
    u32 g=globals(),pd,sz,pid; if(cap) *name=0; if(!g) return 0;
    pd=w32(g+G_CURRENT); if(!machine_peek(pd,PD_SIZE)) return 0;
    pid=w32(pd+PD_ID); if(w32(w32(g+G_PROCS)+4*pid)!=pd) return 0;
    if(cap&&!head_ok(w32(pd+PD_MODULE),&sz,name,cap,0)) snprintf(name,(size_t)cap,"?");
    return pid; }

#define ADD(...) do{ if((size_t)n<cap) n+=snprintf(o+n,cap-(size_t)n,__VA_ARGS__); }while(0)
/* What a service block asks for; offsets in a block are those of the kernel's handlers. held: the kernel holds the
 * caller in this call right now; a sleep block then carries the tick at which the sleep ends. */
static void block_text(char*o,size_t cap,u32 g,u32 blk,int held){
    char t[16],nm[48]; u32 code=w16(blk),a=w32(blk+12),b=w32(blk+16),c=w32(blk+20); int n=0,noff=0; Ev e;
    ADD("%s",svc_name(code,t));
    switch(code){
    case 0x36:
        if(!held){ if(!a) ADD(" until a signal"); else if(a&0x80000000u) ADD(" %u/256 s",a&0x7FFFFFFFu); else ADD(" %u ticks",a); }
        else if(!a){ ADD(" until woken"); }
        else { ADD(" until tick %u (%d to go)",a,(int)(a-w32(g+G_TICKS))); }
        break;
    case 0x42: ADD(" for a child"); break;
    case 0x10: { u32 op=a>>16; ADD(" %s",op<21?evop[op]:"?");
        if(op==0||op==2||op==3){ if(name_at(op==0?c:op==2?w32(blk+28):b,nm,sizeof nm)) ADD(" '%s'",nm); break; }
        if(ev_read(g,b&0xFFFF,&e)&&e.id==b) ADD(" '%s' (now 0x%x)",e.name,e.value); else ADD(" id %08x",b);
        if(op==4||op==5) ADD(" for %d..%d",(int)w32(blk+28),(int)w32(blk+32));
        else if(op>=9&&op<=11) ADD(" value 0x%x",c);
        else if(op>=12&&op<=17){ ADD(" mask %08x",w32(blk+28)); if(op==17) ADD(" compare %08x",w32(blk+32)); }
        else if(op>=18&&op<=20) ADD(" with %08x",w32(blk+24)); } break;
    case 0x60: ADD(" %s %08x",b==1?"acquire":b==2?"release":"?",a);
        if(w32(a+0x20)==0x204A6F6Eu){ ADD(" (value %u, %u waiting or holding)",w32(a),w32(a+4)); }
        break;
    case 0xA0: case 0xA1: case 0xA4: case 0xA5: ADD(" path %u, %u bytes",a,c); break;
    case 0x98: case 0x9C: ADD(" path %u",a); break;
    case 0xA2: ADD(" path %u to %u",a,b); break;
    case 0x9D: case 0xA3: ADD(" path %u code 0x%x",a,b>>16); break;
    case 0x11: ADD(" status %u",a); break;
    case 0x30: ADD(" signal %u to process %u",b,a); break;
    case 0x37: ADD(" %u bytes",b); break;
    case 0x38: ADD(" %08x, %u bytes",a,b); break;
    case 0x29: case 0x51: ADD(" globals+0x%x, %u bytes",a,b); break;
    case 0x0B: case 0x20: case 0x21: case 0x25: case 0x90: case 0x96: case 0x97: case 0x99: case 0x9A: case 0x9E: case 0x9F: noff=12; break;
    case 0x27: case 0x48: noff=16; break;
    case 0x28: noff=20; break;
    }
    if(noff&&name_at(w32(blk+(u32)noff),nm,sizeof nm)) ADD(" '%s'",nm); }
#undef ADD

/* what a process does, in words: the call it made in user state, and the call the kernel holds it in when that is another one (a driver's sleep) */
static void proc_text(u32 g,const Proc*p,char*call,size_t ccap,char*in,size_t icap){
    int held=p->q=='s'||p->q=='w'||p->q=='e'||p->q=='p'; *call=*in=0;
    if(p->ublk) block_text(call,ccap,g,p->ublk,held&&(!p->kblk||ph(p->kblk)==ph(p->ublk)));
    if(p->kblk&&held&&ph(p->kblk)!=ph(p->ublk)) block_text(in,icap,g,p->kblk,1); }
static const char *queue_text(const Proc*p){ switch(p->q){ case '*': return "running"; case 'a': return "ready"; case 's': return "sleeps"; case 'w': return "waits for a child";
    case 'e': return "waits for an event"; case 'p': return "waits for a semaphore"; } return ""; }

void os9_ps(FILE*f,int json){
    u32 g=globals(),n=g?w32(w32(g+G_PROCS)):0; Proc p; char call[200],in[200],at[64]; int first=1;
    fresh(g); if(json) fputc('[',f);
    for(u32 i=1;i<=n;i++){ if(!proc_read(g,i,&p)) continue;
        proc_text(g,&p,call,sizeof call,in,sizeof in); where_text(at,sizeof at,p.upc);
        if(json){ fprintf(f,"%s{\"pid\":%u,\"name\":\"%s\",\"parent\":%u,\"children\":%u,\"priority\":%u,\"queue\":\"%c\",\"running\":%d,\"state\":%u,\"owner\":%u,"
                "\"pd\":%u,\"module\":%u,\"data\":%u,\"memory\":%u,\"f_calls\":%u,\"i_calls\":%u,\"last_call\":%u,\"call\":\"%s\",\"block\":%u,"
                "\"inside\":\"%s\",\"inside_block\":%u,\"pc\":%u,\"where\":\"%s\"}",first?"":",",p.pid,p.name,p.parent,p.kids,p.prio,(int)p.q,p.cur,p.state,p.owner,
                p.pd,p.mod,p.data,p.mem,p.nf,p.ni,p.last,call,p.ublk,in,in[0]?p.kblk:0,p.upc,at); }
        else { fprintf(f,"   %3u %3u %3u %c %-16s ",p.pid,p.parent,p.prio,(int)p.q,p.name);
            if(*call) fputs(call,f); else fputs(p.cur?"running":p.upc?"interrupted":queue_text(&p),f);
            if(*in) fprintf(f,"; inside: %s",in);
            if(p.upc){ u32 tr[6]; int k=os9_trail(p.usp,tr,6); fprintf(f,"\n         at %s",*at?at:"?"); if(!*at) fprintf(f," %08x",p.upc);
                where_text(at,sizeof at,p.ura); fprintf(f," ra %s",*at?at:"?");
                for(int j=0;j<k;j++){ where_text(at,sizeof at,tr[j]); if(*at) fprintf(f," < %s",at); else fprintf(f," < %08x",tr[j]); } }
            fputc(10,f); }
        first=0; }
    if(json) fputc(']',f); }
static int proc_count(u32 g){ u32 n=w32(w32(g+G_PROCS)); Proc p; int k=0; for(u32 i=1;i<=n;i++) k+=proc_read(g,i,&p); return k; }

/* the two service tables: 16 bytes for each code {handler, its gp, 0, u16 lowest and u16 highest block edition taken}; an empty entry has 0 / FFFF */
void os9_svcs(FILE*f){
    u32 g=globals(),n=g?w16(g+G_NSVC):0,ts=w32(g+G_SVC_SYS),tu=w32(g+G_SVC_USR); char t[16],a[64],b[64]; int first=1;
    fresh(g); fputc('[',f);
    for(u32 c=0;c<n&&c<4096;c++){ u32 es=ts+16*c,eu=tu+16*c; int is=machine_peek(es,16)&&w16(es+14)!=0xFFFF,iu=machine_peek(eu,16)&&w16(eu+14)!=0xFFFF;
        if(!is&&!iu) continue;
        where_text(a,sizeof a,w32(es)); where_text(b,sizeof b,w32(eu));
        fprintf(f,"%s[%u,\"%s\",%u,\"%s\",%u,\"%s\"]",first?"":",",c,svc_name(c,t),is?w32(es):0,is?a:"",iu?w32(eu):0,iu?b:""); first=0; }
    fputc(']',f); }

/* ================= backtrace ================= */
/* The compiler of this system's programs and of the kernel starts a function that calls another with: store ra at
 * 0(sp), lower sp, store the old sp at 4(sp). So the word at 4(sp) leads to the caller's frame, and the word at the
 * start of that frame is the address the function returns to. A function that calls nobody (the stub around SYSCALL
 * is one) makes the frame but leaves the ra slot as it was, so a slot counts only if a call instruction stands two
 * words before the address in it. Hand-written code can break the chain; stale entries are possible, a crash is not. */
static int after_call(u32 ra){
    const u8*p=(ra&3)?0:machine_peek(ra-8,4); u32 w=p?be(p):0;
    return p&&((w&0xFC00003Fu)==9||(w&0xFC1E0000u)==0x04100000u||(w>>26)==3); }     /* jalr, bltzal/bgezal (bal), jal */
int os9_trail(u32 sp,u32*out,int max){
    int n=0; u32 s=sp;
    for(int k=0;k<64&&n<max;k++){ u32 p=w32(s+4),ra; if((p&3)||ph(p)<=ph(s)||ph(p)-ph(s)>0x100000||!machine_peek(p,8)) break;
        ra=w32(p); if(after_call(ra)) out[n++]=ra;
        s=p; }
    return n; }
/* the CPU is in the kernel for a process that came from user state: where the program stands */
int os9_user(u32*pc,u32*sp){
    u32 g=globals(),pid; Proc p; if(!g||(g_cpu.cp0[C0_STATUS]&ST_KUC)||!(pid=os9_current(0,0))||!proc_read(g,pid,&p)||!p.cur||!p.uf) return 0;
    *pc=p.upc; *sp=p.usp; return 1; }
static void bt_part(FILE*f,int json,const char*state,u32 pc,u32 ra,u32 sp,int first){
    u32 tr[32]; int n=os9_trail(sp,tr,32); char a[64];
    where_text(a,sizeof a,pc);
    if(json) fprintf(f,"%s{\"state\":\"%s\",\"pc\":[%u,\"%s\"],",first?"":",",state,pc,a); else fprintf(f,"   %-6s pc %08x %s",state,pc,a);
    where_text(a,sizeof a,ra);
    if(json) fprintf(f,"\"ra\":[%u,\"%s\"],\"sp\":%u,\"callers\":[",ra,a,sp); else fprintf(f,"  ra %08x %s  sp %08x\n          callers:",ra,a,sp);
    for(int i=0;i<n;i++){ where_text(a,sizeof a,tr[i]); if(json) fprintf(f,"%s[%u,\"%s\"]",i?",":"",tr[i],a); else fprintf(f," %08x %s%s",tr[i],a,i+1<n?" <":""); }
    fputs(json?"]}":"\n",f); }
int os9_bt(FILE*f,u32 pid,int json){
    u32 g=globals(); Proc p; int have=0,first=1; Cpu*c=&g_cpu;
    fresh(g);
    if(pid){ if(!g||!proc_read(g,pid,&p)) return 0; have=1; }
    else if(g&&(pid=os9_current(0,0))) have=proc_read(g,pid,&p)&&p.cur;
    if(json) fprintf(f,"{\"pid\":%u,\"name\":\"%s\",\"frames\":[",have?p.pid:0,have?p.name:"");
    else if(have) fprintf(f,"   process %u %s\n",p.pid,p.name);
    if(!have||p.cur){ bt_part(f,json,(c->cp0[C0_STATUS]&ST_KUC)?"user":"system",c->pc,c->r[31],c->r[29],1); first=0; }
    else if(p.kf){ bt_part(f,json,"system",w32(p.kf+F_PC),w32(p.kf+F_RA),w32(p.kf+F_SP_BEFORE),1); first=0; }
    if(have&&p.upc&&(p.uf||!p.cur)) bt_part(f,json,"user",p.upc,p.ura,p.usp,first);
    if(json) fputs("]}",f);
    return 1; }

void os9_json(FILE*f){
    u32 g=globals(),t,fr,pc,lg; os9_mem(&t,&fr,&pc,&lg);
    fprintf(f,"{\"up\":%d,\"emu_ms\":%.3f,\"tick\":%u,\"ticks_per_second\":%u,\"seconds\":%u,\"mem_total\":%u,\"mem_free\":%u,\"mem_fragments\":%u,\"mem_largest\":%u,\"ps\":",
        g!=0,ms_now(),g?w32(g+G_TICKS):0,g?w16(g+G_TICKRATE):0,g?w32(g+G_SECONDS):0,t,fr,pc,lg);
    os9_ps(f,1); fputs(",\"events\":",f); os9_events(f,1); fputs(",\"mods\":",f); os9_mods(f,1); fputc('}',f); }
void os9_report(FILE*f){
    u32 g=globals(),t,fr,pc,lg;
    fprintf(f,"== where the CPU stands:\n"); os9_bt(f,0,0);
    if(!g){ fprintf(f,"== no OS-9000 kernel in RAM (yet)\n"); return; }
    os9_mem(&t,&fr,&pc,&lg); dir_build(g);
    fprintf(f,"== OS-9000 at tick %u: %d processes, %d events, %d modules; %.1f of %.1f MB free in %u pieces, the largest %.1f MB\n",
        w32(g+G_TICKS),proc_count(g),ev_count(g),ndir,fr/1048576.0,t/1048576.0,pc,lg/1048576.0);
    fprintf(f,"   pid par pri q name             call, and where the program stands (pc, return address, callers)\n"); os9_ps(f,0); }

/* ================= system call log (--syscalls) ================= */
/* A line when a program executes SYSCALL (a0 = service block: u16 code, u16 edition, u32 error, u32 size, arguments)
 * and a line when the kernel goes back to the instruction after it. Calls that kernel code makes by a plain jump are
 * not seen. A call can stay open for a long time and some never return (exit, chain): the list of open calls is small
 * and the oldest entry gives way. */
static struct { u32 pd,ret,sp,blk,code,w[16]; u64 at; int used,user; } open_[64];
void os9_reset(void){ memset(open_,0,sizeof open_); if(g_cpu.sysc) fprintf(g_cpu.sysc,"%.3f reset of the unit, open calls are lost\n",ms_now()); }
static u8 want[256]; static int want_on; static char want_proc[256];
int os9_syscall_filter(const char*calls,const char*procs){
    if(calls){ char b[512],*sv; snprintf(b,sizeof b,"%s",calls); want_on=1;
        for(char*t=strtok_r(b,",",&sv);t;t=strtok_r(0,",",&sv)){ int c=svc_code(t); if(c<0) return -1; want[c]=1; } }
    if(procs) snprintf(want_proc,sizeof want_proc,",%s,",procs);
    return 0; }
static int proc_wanted(u32 pid,const char*name){
    char k[48]; if(!want_proc[0]) return 1;
    snprintf(k,sizeof k,",%u,",pid); if(strstr(want_proc,k)) return 1;
    snprintf(k,sizeof k,",%s,",name); return strcasestr(want_proc,k)!=0; }
void log_syscall(Cpu*c){
    FILE*f=c->sysc; u32 g=globals(),blk=c->r[4],code=w16(blk),ed=w16(blk+2),pid,pd=g?w32(g+G_CURRENT):0; char nm[32],t[200],at[64]; int user=(c->cp0[C0_STATUS]&8)!=0;
    pid=os9_current(nm,sizeof nm);
    /* a process that calls from the same place of its stack as an open call of its own, or from above it, has left
     * that call behind without a return (a signal ended it, or a jump out of an intercept routine) */
    for(int i=0;i<64;i++) if(open_[i].used&&open_[i].pd==pd&&open_[i].user==user&&open_[i].sp<=c->r[29]&&c->r[29]-open_[i].sp<0x10000) open_[i].used=0;
    if((want_on&&!want[code&0xFF])||!proc_wanted(pid,nm)) return;
    if(g) block_text(t,sizeof t,g,blk,0); else snprintf(t,sizeof t,"%s",svc_name(code,at));
    where_text(at,sizeof at,c->ipc);
    fprintf(f,"%.3f %2u %-12s %s%s  [",ms_now(),pid,nm,user?"":"(system state) ",t);
    for(int i=0;i<8;i++) if(machine_peek(blk+4u*(u32)i,4)) fprintf(f,"%s%08x",i?" ":"",w32(blk+4u*(u32)i));
    fprintf(f,"] at %08x %s",c->ipc,at); where_text(at,sizeof at,c->r[31]); fprintf(f," ra %08x %s",c->r[31],at);
    if(ed!=1) fprintf(f,"  !! block edition %u: the kernel takes only 1 and answers error 225",ed);
    if(g&&code>=w16(g+G_NSVC)) fprintf(f,"  !! no such service: error 208");
    fputc(10,f);
    if(!g||code==0x11||code==0x27||code==0x4B||code==0x2F) return;      /* exit, chain and the end of an intercept routine do not come back */
    int k=0; for(int i=0;i<64;i++){ if(!open_[i].used){ k=i; break; } if(open_[i].at<open_[k].at) k=i; }
    open_[k].used=1; open_[k].user=user; open_[k].pd=pd; open_[k].ret=c->ipc+4; open_[k].sp=c->r[29]; open_[k].blk=blk; open_[k].code=code; open_[k].at=c->icount;
    for(int i=0;i<16;i++) open_[k].w[i]=w32(blk+4u*(u32)i); }
/* RFE: the kernel leaves an exception. If the process that goes on has an open call and goes on behind that SYSCALL
 * with the stack pointer of the call, the call is over. (A program has one SYSCALL instruction for all its calls, in
 * its library, so the address alone does not tell which call ends.) */
void log_sysret(Cpu*c){
    u32 g=globals(),pd,size; char nm[32],t[16]; int i,k=-1; if(!g) return;
    pd=w32(g+G_CURRENT);
    for(i=0;i<64;i++) if(open_[i].used&&open_[i].pd==pd&&open_[i].ret==c->pc&&open_[i].sp==c->r[29]&&(k<0||open_[i].at>open_[k].at)) k=i;
    if(k<0) return;
    u32 blk=open_[k].blk,err=w32(blk+4),pid=os9_current(nm,sizeof nm); open_[k].used=0;
    fprintf(c->sysc,"%.3f %2u %-12s %s -> ",ms_now(),pid,nm,svc_name(open_[k].code,t));
    if(err) fprintf(c->sysc,"error %03u:%03u",err>>16,err&0xFFFF); else fputs("ok",c->sysc);
    size=open_[k].w[2]/4; if(size>16) size=16;              /* the words of the block the kernel changed are its results */
    for(u32 j=3;j<size;j++){ u32 v=w32(blk+4*j); if(v!=open_[k].w[j]) fprintf(c->sysc," +%u=%08x",4*j,v); }
    fprintf(c->sysc,"  (%.3f ms)\n",(double)(c->icount-open_[k].at)*1000/(double)g_cpu_hz); }
