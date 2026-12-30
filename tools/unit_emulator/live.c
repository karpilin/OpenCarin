/* Live front end: real-time pacing, web page (HTTP + WebSocket), bus port, state files, vehicle simulator process.
 * Part of mk4emu; home: the mk4-nav-re project of karpilin. The picture is in picture.c, the car in car.c.
 * Two threads. The emulator thread calls live_poll(); it owns all machine state. The network thread only touches
 * the data under 'mu': the latest frame, the pending text lines and the command queue. Commands: car_command() in car.c and command() below. */
#define _GNU_SOURCE
#include "machine.h"
#include <stdlib.h>
#include <string.h>
#include <stdarg.h>
#include <unistd.h>
#include <errno.h>
#include <fcntl.h>
#include <time.h>
#include <poll.h>
#include <signal.h>
#include <dirent.h>
#include <pthread.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/mman.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <arpa/inet.h>
#include <sys/wait.h>

int g_live, g_realtime, g_restart;
static int web_port, bus_port; static const char *web_bind="127.0.0.1", *state_dir, *disc_dir; static char www[600];
static pthread_mutex_t mu=PTHREAD_MUTEX_INITIALIZER; static int wake_fd[2];
#define LOCK pthread_mutex_lock(&mu)
#define UNLOCK pthread_mutex_unlock(&mu)
static double wall(void){ struct timespec t; clock_gettime(CLOCK_MONOTONIC,&t); return t.tv_sec+t.tv_nsec*1e-9; }

#define MAXW PICTURE_MAXW
#define MAXH PICTURE_MAXH
static u16 tmp[MAXW*MAXH];

/* ================= shared data ================= */
static u16 *frame; static int fw,fh; static u32 fseq;       /* latest changed picture */
enum { K_T=1, K_R=2, K_C=8 };                              /* firmware frame, injected frame, console line */
typedef struct { int kind; char s[700]; } Line;
#define NL 4096
static Line ring[NL]; static u64 lhead;                     /* lines ever written; readers keep their own position */
/* Speech clips as they go to the pages that asked for sound (line "A 1"): complete binary messages. Unlike pictures none is left
 * out: a page that needs one no longer kept (the last NSND, at most OUTMAX bytes together, a longer one alone) loses its connection. */
#define NSND 256
#define OUTMAX (8u<<20)                                    /* bytes waiting for one client */
static struct { u8*b; size_t n; } snd[NSND]; static u64 shead,stail; static size_t snd_held;   /* clips stail to shead-1 are kept */
#define NQ 256
#define CMDLEN 800                                         /* room for B with 256 bytes */
static char cmdq[NQ][CMDLEN]; static int cqh,cqt;
#define NSTATUS 9216
static char status_js[NSTATUS]="{}"; static u32 sseq; static int sock_clients;
/* GET /nand.img, /nvram.bin: slot = client. The network thread enters the number of its request (0 = nobody waits any more), the
 * emulator thread copies the bytes between two slices and puts them there */
#define NCL 32                                              /* clients at a time */
static struct { u32 id; int done; u8*b; size_t n; } dl[NCL];
static int clocks;                                          /* bus port clients that want the time (N) */
static void wake(void){ char c=0; if(write(wake_fd[1],&c,1)<0){} }
static void emit(int kind,const char*fmt,...){ va_list ap; va_start(ap,fmt); LOCK; Line*l=&ring[lhead%NL]; l->kind=kind; vsnprintf(l->s,sizeof l->s,fmt,ap); lhead++; UNLOCK; va_end(ap); wake(); }
static int push_cmd(const char*s){ int ok=0; LOCK; int n=(cqh+1)%NQ; if(n!=cqt&&strlen(s)<sizeof cmdq[0]){ strcpy(cmdq[cqh],s); cqh=n; ok=1; } UNLOCK; return ok; }

/* ================= emulator side ================= */
static u64 next_poll,next_pic,ms_base; static double t_base; static u64 i_base;
static double t_stat,slept,t_save; static u64 i_stat; static double speed=0,load=0,lost=0;
static u8 nvr_saved[0x2000]; static u64 nand_saved; static volatile int writing;
static char **g_argv; static int paused, fast; static long long saved_at; static int save_bad;   /* saved_at: seconds since 1970; save_bad: the last write failed, 1 nvram.bin, 2 nand.img */
/* optional vehicle simulator (vehicle_sim.py), a client of the bus port; its commands go to its standard input */
static const char *sim_path; static pid_t sim_pid; static int sim_fd=-1, sim_sync;
static void sim_say(const char*fmt,...){ if(!sim_pid) return; char s[200]; va_list ap; va_start(ap,fmt); int n=vsnprintf(s,sizeof s,fmt,ap); va_end(ap); if(write(sim_fd,s,(size_t)n)<0){} }
static void sim_stop(void){ if(!sim_pid) return; kill(sim_pid,SIGTERM); waitpid(sim_pid,0,0); close(sim_fd); sim_pid=0; sim_fd=-1; }
static int sim_ign(int v){ return v==7?3:v>=2?2:v; }         /* the simulator's word for it */
static void sim_start(void){
    if(sim_pid||!sim_path||!bus_port) return;
    int p[2]; char port[16]; snprintf(port,sizeof port,"%d",bus_port); char ign[2]={(char)('0'+sim_ign(g_ign)),0}; if(pipe2(p,O_CLOEXEC)) return;
    pid_t k=fork(); if(k<0){ close(p[0]); close(p[1]); return; }
    if(!k){ sigset_t s; sigemptyset(&s); sigprocmask(SIG_SETMASK,&s,0); signal(SIGINT,SIG_DFL); signal(SIGTERM,SIG_DFL); signal(SIGPIPE,SIG_DFL);
        dup2(p[0],0); execlp("python3","python3","-I",sim_path,"--port",port,"--scenario","idle","--interactive","--quiet","--monitor",g_wide?"16:9":"4:3","--ignition",ign,(char*)0); _exit(127); }
    close(p[0]); sim_fd=p[1]; fcntl(sim_fd,F_SETFL,O_NONBLOCK); sim_pid=k; sim_sync=1; }
static u64 seen_ms;                                         /* ems() of the last poll, for the network thread */
static u64 ems(void){ return ms_base+(u64)((unsigned __int128)g_cpu.icount*1000/g_cpu_hz); }
static long long mark(u64 at){ long long m=mark_ms(at); return m<0?m:m+(long long)ms_base; }

/* called by car.c for every frame; back-to-back I-Bus frames arrive here one by one */
void live_frame(int line,int from_fw,const u8*b,int k){
    if(!g_live) return;
    char s[700]; int p=0; for(int i=0;i<k&&p<650;i++) p+=sprintf(s+p," %02x",b[i]);
    emit(from_fw?K_T:K_R,"%c %llu %d%s",from_fw?'T':'R',(unsigned long long)ems(),line,s);
    if(from_fw&&line==1&&sim_sync==1) sim_sync=2; }            /* the simulator takes commands only after it has seen a frame */
void live_console(const char*l){ if(g_live) emit(K_C,"C %llu %s",(unsigned long long)ems(),l); }
void live_speech(u64 number,const u8*b,u32 n){
    if(!web_port) return;
    u32 h[4]={1u<<16,(u32)number,16000,(u32)ems()}; u8*m=malloc(sizeof h+n); if(!m) abort();     /* width 0 (no picture has it) and kind 1, clip, rate, start */
    for(int i=0;i<16;i++) m[i]=(u8)(h[i/4]>>(8*(i%4)));
    size_t all=16+(size_t)n; memcpy(m+16,b,n);
    LOCK; while(stail<shead&&(shead-stail==NSND||snd_held+all>OUTMAX)){ int o=(int)(stail++%NSND); snd_held-=snd[o].n; free(snd[o].b); snd[o].b=0; }
    int k=(int)(shead++%NSND); snd[k].b=m; snd[k].n=all; snd_held+=all; UNLOCK; wake(); }
int live_bus_clients(void){ return sock_clients; }
int live_sim_starting(void){ return sim_sync; }
int live_sim_ignition(int v){ if(!sim_pid||sim_sync) return 0; sim_say("ign %d\n",sim_ign(v)); return 1; }
int live_sim_speed(double v){ if(!sim_pid) return 0; sim_say("speed %.0f\n",v<0?-v:v); sim_say("gear %s\n",v<0?"r":v>0?"d":"n"); return 1; }

static int insert(const char*name){
    char p[900]; if(strchr(name,'/')||name[0]=='.'||!disc_dir) return -1; snprintf(p,sizeof p,"%s/%s",disc_dir,name);
    if(!*name||atapi_media(p,name)) return -1;
    if(g_power==PW_OFF) atapi_settle();
    return 0; }
/* GET /os9: the kernel's tables are in the machine's RAM, which only the emulator thread may read. The network thread
 * queues the command "o" (no client can send it: user_line() lets only capitals through) and answers its client when
 * the number of the text has moved on. */
static char*os9_js; static size_t os9_len; static u32 os9_seq;
static void os9_text(void){ char*b=0; size_t n=0; FILE*f=open_memstream(&b,&n); if(!f) return; os9_json(f); fclose(f);
    LOCK; char*old=os9_js; os9_js=b; os9_len=n; os9_seq++; UNLOCK; free(old); wake(); }
static void snapshot(int nvram,const char*a){              /* queued by the network thread like "o" */
    unsigned i,id; if(sscanf(a,"%u %u",&i,&id)!=2||i>=NCL) return;
    size_t n=0; u8*b=0; const u8*img=nvram?0:nand_image(&n);
    if(nvram){ n=0x2000; if((b=malloc(n))) nvram_bytes(b); } else if(img&&(b=malloc(n))) memcpy(b,img,n);
    LOCK; if(dl[i].id==id){ dl[i].b=b; dl[i].n=n; dl[i].done=1; b=0; } UNLOCK; free(b); wake(); }
static void command(char*s){                               /* what needs this file; the rest is in car.c */
    const char*why=0; char c=s[0],*a=s+(s[0]!=0); while(*a==' ') a++;
    if(c=='o'){ os9_text(); return; }
    if(c=='n'||c=='v'){ snapshot(c=='v',a); return; }
    if(c=='P'||c=='X') paused=0;                            /* switching off or on takes emulated time */
    if(c=='S'){ if(*a=='0') sim_stop(); else if(*a!='1') why="S 0|1"; else if(!sim_path) why="started without --vehicle-sim"; else sim_start(); }
    else if(c=='D'){ if(insert(*a?a:g_disc_name)) why="cannot insert this image"; }
    else if(c=='Z'){ if((*a!='0'&&*a!='1')||a[1]) why="Z 0|1"; else if(g_power==PW_OFF) why="the unit is off"; else paused=*a=='1'; }
    else if(c=='F'){ if((*a!='0'&&*a!='1')||a[1]) why="F 0|1"; else if(!g_realtime) why="without --realtime it always runs as fast as it can"; else if((fast=*a=='1')) gps_own_clock(); }
    else if(c=='X'){ g_restart=1; g_cpu.halt=HALT_RESTART; }
    else why=car_command(s);
    if(why) emit(K_C,"C %llu [emulator] refused: %.200s (%s)",(unsigned long long)ems(),s,why); }

/* ---- state files ---- */
typedef struct { u8*nand; size_t n; u8 nvr[0x2000]; int do_nvr; } Snap;
static int write_file(const char*name,const u8*b,size_t n){ char a[700],t[710]; snprintf(a,sizeof a,"%s/%s",state_dir,name); snprintf(t,sizeof t,"%s.tmp",a);
    FILE*f=fopen(t,"wb"); if(!f){ perror(t); return -1; } int ok=fwrite(b,1,n,f)==n; ok&=!fclose(f); if(!ok||rename(t,a)){ perror(a); return -1; } return 0; }
static void*saver(void*p){ Snap*s=p; int bad=save_bad; if(s->do_nvr) bad=(bad&~1)|(write_file("nvram.bin",s->nvr,sizeof s->nvr)?1:0); if(s->nand){ bad=(bad&~2)|(write_file("nand.img",s->nand,s->n)?2:0); free(s->nand); } free(s);
    __atomic_store_n(&save_bad,bad,__ATOMIC_RELAXED); if(!bad) __atomic_store_n(&saved_at,(long long)time(0),__ATOMIC_RELAXED); __atomic_store_n(&writing,0,__ATOMIC_RELEASE); return 0; }
static void save_state(int final){
    if(!state_dir) return;
    if(final) while(__atomic_load_n(&writing,__ATOMIC_ACQUIRE)) usleep(2000);
    else if(__atomic_load_n(&writing,__ATOMIC_ACQUIRE)) return;
    u64 at; u64 ch=nand_changes(&at); int quiet=final||g_cpu.icount>at+3*g_cpu_hz;     /* not in the middle of a burst of writes */
    Snap*s=calloc(1,sizeof *s); nvram_bytes(s->nvr); s->do_nvr=memcmp(s->nvr,nvr_saved,sizeof nvr_saved)!=0;
    if(ch!=nand_saved&&quiet){ const u8*img=nand_image(&s->n); s->nand=malloc(s->n); memcpy(s->nand,img,s->n); nand_saved=ch; }
    if(!s->do_nvr&&!s->nand){ free(s); return; }
    memcpy(nvr_saved,s->nvr,sizeof nvr_saved); writing=1;
    pthread_t t; if(final||pthread_create(&t,0,saver,s)) saver(s); else pthread_detach(t);
}

static int unsaved(void){                                  /* 1: flash or NVSRAM hold something that is not in the state files */
    u64 at; u8 b[0x2000]; if(!state_dir) return 0;
    nvram_bytes(b); return __atomic_load_n(&writing,__ATOMIC_ACQUIRE)||__atomic_load_n(&save_bad,__ATOMIC_RELAXED)||nand_changes(&at)!=nand_saved||memcmp(b,nvr_saved,sizeof b); }
static void status(void){
    char d[1100],l[2600]=""; int n=0; json_escape(d,sizeof d,g_disc_name);
    DIR*dd=disc_dir?opendir(disc_dir):0; struct dirent*de;
    if(dd){ while((de=readdir(dd))){ size_t k=strlen(de->d_name); if(k<5||(strcasecmp(de->d_name+k-4,".iso")&&strcasecmp(de->d_name+k-4,".img"))||n>2000) continue; char q[600]; json_escape(q,sizeof q,de->d_name); n+=sprintf(l+n,"%s\"%s\"",n?",":"",q); } closedir(dd); }
    const u32*r=gdc_regs(); char s[NSTATUS],m[160]="",car[3000]; mods_json(car,sizeof car); u64 rd; int ds=atapi_state(&rd); u32 mt,mf,mp,ml;
    if(os9_mem(&mt,&mf,&mp,&ml)) snprintf(m,sizeof m,",\"mem_total\":%u,\"mem_free\":%u,\"mem_fragments\":%u,\"mem_largest\":%u",mt,mf,mp,ml);   /* from the kernel's own lists, once it runs */
    DriveInfo v; atapi_info(&v); char lb[80]="null"; if(v.label){ lb[0]='"'; int k=1+json_escape(lb+1,70,v.label); strcpy(lb+k,"\""); }
    char tr[240],sv[32]="null"; track_json(tr,sizeof tr); long long sa=__atomic_load_n(&saved_at,__ATOMIC_RELAXED); if(sa) snprintf(sv,sizeof sv,"%lld",sa);
    static u64 own; if(own!=v.own_ejects){ own=v.own_ejects; emit(K_C,"C %llu [emulator] the software has ejected the disc by itself",(unsigned long long)ems()); }   /* end of an update */
    snprintf(s,sizeof s,"{\"emu_ms\":%llu,\"speed\":%.3f,\"load\":%.3f,\"lost_s\":%.2f,\"on\":%u,\"ign\":%d,\"monitor\":\"%s\",\"monitor_on\":%d,\"monitor_type\":\"%s\",\"paused\":%d,\"fast\":%d,\"saved_at\":%s,\"unsaved\":%d,\"drive\":%d,\"sectors\":%llu,\"disc\":\"%s\",\"disc_label\":%s,\"ejects\":%llu,\"software_ejects\":%llu,\"discs\":[%s],"
        "\"power\":\"%s\",\"power_line\":%d,\"off_by\":\"%s\",\"resets\":%llu,\"kernel_ms\":%lld,\"led_ms\":%lld,\"kmh\":%.0f,\"heading\":%.0f,\"gps\":%d,\"lat\":%.5f,\"lon\":%.5f,\"alt\":%.1f,\"sats\":%d,\"fix\":%d,\"turn\":%.1f,\"sim\":%d,\"bus_clients\":%d,\"crosshair\":%u,\"overlay\":%u,\"menu_presents\":%llu,\"map_presents\":%llu,"
        "\"cpu_load\":%.3f,\"bus_bad\":%llu,\"track\":%s,\"car\":%s%s}",
        (unsigned long long)ems(),speed,load,lost,r[0x738/4]&1,g_ign,g_monitor,g_monitor_on,car_monitor_wide()?"16:9":"4:3",paused,fast,sv,unsaved(),ds,(unsigned long long)rd,d,lb,(unsigned long long)v.ejects,(unsigned long long)v.own_ejects,l,
        g_power_names[g_power],g_power_pin,g_off_by,(unsigned long long)g_resets,mark(g_kernel_at),mark(g_led_at),vehicle_kmh(),g_heading,g_gps_present?g_gps_on:-1,g_lat,g_lon,g_alt,gps_satellites(),gps_fix(),vehicle_turn_rate(),sim_pid!=0,sock_clients,r[0x60C/4],r[4]&1,(unsigned long long)g_gdc_presents[1],(unsigned long long)g_gdc_presents[0],
        g_power==PW_OFF?0:machine_cpu_load(),(unsigned long long)g_bus_bad,tr,car,m);
    LOCK; strcpy(status_js,s); sseq++; UNLOCK; wake();
}
static void run_commands(void){ for(;;){ char s[CMDLEN]; int have=0; LOCK; if(cqt!=cqh){ strcpy(s,cmdq[cqt]); cqt=(cqt+1)%NQ; have=1; } UNLOCK; if(!have) return; command(s); } }
static void switched_off(void){                            /* the processor stands still until someone switches on */
    int ok=strcmp(g_off_by,"limit")!=0; fprintf(stderr,"live: switched off, state saved\n");
    emit(K_C,"C %llu [emulator] switched off%s (%s)",(unsigned long long)ems(),ok?", settings are saved":"",car_off_reason());
    save_state(1); speed=load=0; if(web_port){ LOCK; memset(frame,0,(size_t)fw*fh*2); fseq++; UNLOCK; }
    for(double t=0;!g_cpu.halt;usleep(20000)){ run_commands(); if(wall()-t>0.5){ t=wall(); status(); } } }
static void hold(void){                                    /* Z 1: emulated time stands still; commands are taken and the network goes on */
    speed=load=0; status();
    for(double t=wall();paused&&!g_cpu.halt;usleep(20000)){ run_commands(); if(wall()-t>0.5){ t=wall(); status(); } }
    t_base=t_stat=wall(); i_base=i_stat=g_cpu.icount; slept=0; }     /* nothing to catch up with */
void live_poll(void){
    if(g_cpu.icount<next_poll) return;
    next_poll=g_cpu.icount+g_cpu_hz/500; __atomic_store_n(&seen_ms,ems(),__ATOMIC_RELAXED);
    run_commands(); if(car_poll()) switched_off();
    if(paused) hold();
    if(__atomic_load_n(&clocks,__ATOMIC_RELAXED)){ static u64 t; if(g_cpu.icount>=t){ t=g_cpu.icount+g_cpu_hz/50; wake(); } }
    if(sim_sync==2&&sock_clients){ static u64 t; if(!t) t=g_cpu.icount+g_cpu_hz/10; else if(g_cpu.icount>=t){ t=0; sim_sync=0; car_ignition(g_ign); } }
    if(g_cpu.icount>=next_pic&&web_port){ next_pic=g_cpu.icount+g_cpu_hz/30; int w,h,on; const u16*cur=picture_compose(&w,&h,&on);
        if(w!=fw||h!=fh||memcmp(cur,frame,(size_t)w*h*2)){ LOCK; fw=w; fh=h; memcpy(frame,cur,(size_t)w*h*2); fseq++; UNLOCK; wake(); } }
    double now=wall();
    if(g_realtime&&(g_power||fast)){ t_base=now; i_base=g_cpu.icount; }          /* F 1, and do not make anybody wait for the shutdown */
    else if(g_realtime){ double ahead=(double)(g_cpu.icount-i_base)/(double)g_cpu_hz-(now-t_base);
        if(ahead>0.001){ struct timespec t={(time_t)ahead,(long)((ahead-(time_t)ahead)*1e9)}; nanosleep(&t,0); double n2=wall(); slept+=n2-now; now=n2; }
        else if(ahead<-0.25){ lost-=ahead; t_base=now; i_base=g_cpu.icount; } }      /* too slow: continue from here, do not race to catch up */
    if(now-t_stat>=0.5){ double d=now-t_stat; speed=(double)(g_cpu.icount-i_stat)/(double)g_cpu_hz/d; load=1-slept/d; slept=0; t_stat=now; i_stat=g_cpu.icount; status(); }
    if(now-t_save>=2){ t_save=now; save_state(0); }
}

/* ================= network side ================= */
typedef struct { int fd,type; char in[8192]; int n; u8*out; size_t on,oc; u64 pos,spos; u32 seq,sseq,oseq; int mon,closing,os9,sound; int dl,clock; u64 told; u8*file; size_t flen,foff; } Cl;
/* type 0 HTTP, 1 WebSocket, 2 bus port; os9: waits for the tables; sound: wants the clips; dl: waits for dl[], 1 flash, 2 NVSRAM; clock: wants the time, told = the last one sent;
 * file: goes out behind `out` */
static Cl cl[NCL];
static void out(Cl*c,const void*b,size_t n){ if(c->on+n>OUTMAX){ c->closing=2; return; } if(c->on+n>c->oc){ c->oc=(c->on+n)*2; c->out=realloc(c->out,c->oc); } memcpy(c->out+c->on,b,n); c->on+=n; }
static void ws_out(Cl*c,int op,const void*b,size_t n){ u8 h[10]={(u8)(0x80|op)}; int k=2; if(n<126) h[1]=(u8)n; else if(n<65536){ h[1]=126; h[2]=(u8)(n>>8); h[3]=(u8)n; k=4; } else { h[1]=127; for(int i=0;i<8;i++) h[2+i]=(u8)((u64)n>>(56-8*i)); k=10; } out(c,h,k); out(c,b,n); }
static void sha1(const u8*m,size_t n,u8*o){
    u32 h[5]={0x67452301,0xEFCDAB89,0x98BADCFE,0x10325476,0xC3D2E1F0}; size_t tot=(n+8)/64*64+64; u8 b[512]={0}; if(tot>sizeof b) return;
    memcpy(b,m,n); b[n]=0x80; for(int i=0;i<8;i++) b[tot-1-i]=(u8)((u64)n*8>>(8*i));
    #define ROL(x,k) ((x)<<(k)|(x)>>(32-(k)))
    for(size_t p=0;p<tot;p+=64){ u32 w[80]; for(int i=0;i<16;i++) w[i]=(u32)b[p+4*i]<<24|b[p+4*i+1]<<16|b[p+4*i+2]<<8|b[p+4*i+3];
        for(int i=16;i<80;i++) w[i]=ROL(w[i-3]^w[i-8]^w[i-14]^w[i-16],1);
        u32 a=h[0],bb=h[1],c=h[2],d=h[3],e=h[4];
        for(int i=0;i<80;i++){ u32 f,k; if(i<20){ f=(bb&c)|(~bb&d); k=0x5A827999; } else if(i<40){ f=bb^c^d; k=0x6ED9EBA1; } else if(i<60){ f=(bb&c)|(bb&d)|(c&d); k=0x8F1BBCDC; } else { f=bb^c^d; k=0xCA62C1D6; }
            u32 t=ROL(a,5)+f+e+k+w[i]; e=d; d=c; c=ROL(bb,30); bb=a; a=t; }
        h[0]+=a; h[1]+=bb; h[2]+=c; h[3]+=d; h[4]+=e; }
    for(int i=0;i<20;i++) o[i]=(u8)(h[i/4]>>(24-8*(i%4)));
}
static void b64(const u8*s,int n,char*o){ static const char t[]="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"; for(int i=0;i<n;i+=3){ u32 v=(u32)s[i]<<16|(i+1<n?s[i+1]<<8:0)|(i+2<n?s[i+2]:0); *o++=t[v>>18]; *o++=t[v>>12&63]; *o++=i+1<n?t[v>>6&63]:'='; *o++=i+2<n?t[v&63]:'='; } *o=0; }
static void http(Cl*c,int code,const char*type,const void*b,size_t n){ char h[300]; int k=snprintf(h,sizeof h,"HTTP/1.1 %d %s\r\nContent-Type: %s\r\nContent-Length: %zu\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",code,code==200?"OK":"Error",type,n); out(c,h,k); out(c,b,n); c->closing=1; }
static void httpf(Cl*c,int code,const char*s){ http(c,code,"text/plain",s,strlen(s)); }
static void download(Cl*c,int what){                       /* the answer comes in feed() */
    static u32 id; char s[40]; int i=(int)(c-cl); if(c->dl) return;
    LOCK; free(dl[i].b); dl[i].b=0; dl[i].done=0; if(!++id) id=1; dl[i].id=id; UNLOCK;
    snprintf(s,sizeof s,"%c %d %u",what==2?'v':'n',i,id); if(push_cmd(s)) c->dl=what; else httpf(c,503,"busy"); }
static void png(Cl*c){
    LOCK; int w=fw,h=fh; memcpy(tmp,frame,(size_t)w*h*2); UNLOCK; if(!w){ httpf(c,503,"no picture yet"); return; }
    u8*o; size_t n=picture_png(tmp,w,h,&o); http(c,200,"image/png",o,n); free(o);
}
static int header(const char*req,const char*name,char*o,size_t cap){ size_t n=strlen(name); for(const char*p=strstr(req,"\r\n");p;p=strstr(p,"\r\n")){ p+=2; if(!strncasecmp(p,name,n)&&p[n]==':'){ p+=n+1; while(*p==' ') p++; size_t k=strcspn(p,"\r\n"); if(k>=cap) k=cap-1; memcpy(o,p,k); o[k]=0; return 1; } } *o=0; return 0; }
static int local_host(const char*h){ const char*n[]={"127.0.0.1","localhost","[::1]"}; for(int i=0;i<3;i++){ size_t k=strlen(n[i]); if(!strncmp(h,n[i],k)&&(!h[k]||h[k]==':')) return 1; } return 0; }
/* One line of a client; 0 if it was thrown away. The bus port is told so at once, POST /cmd by its answer, and for these and
 * the WebSocket there is a line on the console, without the text itself, which may be anything. */
static int user_line(char*s,Cl*c){ s[strcspn(s,"\r\n")]=0; if(!*s) return 1; if(*s=='M'){ c->mon=1; return 1; }
    if(c->type==1&&(!strcmp(s,"A 1")||!strcmp(s,"A 0"))){ int on=s[2]=='1'; if(on&&!c->sound){ LOCK; c->spos=shead; UNLOCK; } c->sound=on; return 1; }   /* from the next clip on */
    if(c->type==2&&!strcmp(s,"N")){ if(!c->clock){ c->clock=1; __atomic_add_fetch(&clocks,1,__ATOMIC_RELAXED); } return 1; }
    const char*why=!strchr("RIEDXPVWHGSKBTZFJ",*s)||(s[1]&&s[1]!=' ')?"not a command":strlen(s)>=CMDLEN?"too long":push_cmd(s)?0:"too many commands waiting"; if(!why) return 1;
    if(c->type==2) out(c,"? rejected\n",11); else emit(K_C,"C %llu [emulator] refused: a line of %zu characters (%s)",(unsigned long long)__atomic_load_n(&seen_ms,__ATOMIC_RELAXED),strlen(s),why);
    return 0; }
static void request(Cl*c){                                 /* complete header in c->in */
    char h[300],o[300],k[300]; char*body=strstr(c->in,"\r\n\r\n")+4;
    /* a page from elsewhere must not drive the emulator through the owner's browser */
    header(c->in,"Host",h,sizeof h); if(!local_host(h)){ httpf(c,403,"open this page as http://127.0.0.1:PORT/"); return; }
    if(header(c->in,"Origin",o,sizeof o)){ char*p=strstr(o,"://"); if(!p||strcmp(p+3,h)){ httpf(c,403,"foreign origin"); return; } }
    if(!strncmp(c->in,"POST /cmd ",10)){ header(c->in,"Content-Length",k,sizeof k); int n=atoi(k); if(n<0||n>4000){ httpf(c,413,"too long"); return; }
        if(c->n-(body-c->in)<n) return;                    /* wait for the rest */
        body[n]=0; int bad=0; for(char*s=strtok(body,"\n");s;s=strtok(0,"\n")) bad+=!user_line(s,c);
        if(bad) httpf(c,400,"? rejected\n"); else httpf(c,200,"ok\n"); return; }
    if(strncmp(c->in,"GET ",4)){ httpf(c,405,"GET or POST /cmd"); return; }
    char*path=c->in+4; path[strcspn(path," ?\r\n")]=0;
    if(!strcmp(path,"/ws")){ body[-4]=0; path[strlen(path)]=' '; if(!header(c->in,"Sec-WebSocket-Key",k,sizeof k)){ httpf(c,400,"WebSocket only"); return; }
        strncat(k,"258EAFA5-E914-47DA-95CA-C5AB0DC85B11",sizeof k-strlen(k)-1); u8 d[20]; sha1((u8*)k,strlen(k),d); char b[40]; b64(d,20,b);
        char r[300]; int n=snprintf(r,sizeof r,"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: %s\r\n\r\n",b); out(c,r,n);
        c->type=1; c->n=0; LOCK; c->pos=lhead>1500?lhead-1500:0; UNLOCK; c->seq=0; return; }
    if(!strcmp(path,"/frame.png")){ png(c); return; }
    if(!strcmp(path,"/status")){ char s[NSTATUS]; LOCK; strcpy(s,status_js); UNLOCK; http(c,200,"application/json",s,strlen(s)); return; }
    if(!strcmp(path,"/os9")){ if(c->os9) return; LOCK; c->oseq=os9_seq; UNLOCK; if(!push_cmd("o")){ httpf(c,503,"busy"); return; } c->os9=1; return; }   /* answered in feed() */
    if(!strcmp(path,"/nand.img")){ download(c,1); return; }
    if(!strcmp(path,"/nvram.bin")){ download(c,2); return; }
    if(!strcmp(path,"/")){ FILE*f=fopen(www,"rb"); if(!f){ httpf(c,500,"live.html is missing"); return; } static u8 b[200000]; size_t n=fread(b,1,sizeof b,f); fclose(f); http(c,200,"text/html; charset=utf-8",b,n); return; }
    httpf(c,404,"not found");
}
static void ws_in(Cl*c){
    for(;;){ u8*p=(u8*)c->in; if(c->n<6) return; int op=p[0]&15; u32 n=p[1]&127; int k=2; if(!(p[1]&128)||n==127){ c->closing=2; return; }
        if(n==126){ if(c->n<8) return; n=(u32)p[2]<<8|p[3]; k=4; } if(n>8000){ c->closing=2; return; } if((u32)c->n<k+4+n) return;
        u8*m=p+k,*d=m+4; char s[8001]; for(u32 i=0;i<n;i++) s[i]=(char)(d[i]^m[i&3]); s[n]=0;
        int used=k+4+(int)n; c->n-=used; memmove(c->in,c->in+used,c->n);
        if(op==8){ ws_out(c,8,s,n>2?2:n); c->closing=1; return; } if(op==9) ws_out(c,10,s,n);
        if(op==1) for(char*sv,*l=strtok_r(s,"\n",&sv);l;l=strtok_r(0,"\n",&sv)) user_line(l,c); }
}
static void readable(Cl*c){
    ssize_t r=recv(c->fd,c->in+c->n,sizeof c->in-1-c->n,0); if(r<=0){ if(r<0&&(errno==EAGAIN||errno==EINTR)) return; c->closing=2; return; }
    c->n+=(int)r; c->in[c->n]=0;
    if(c->type==0){ if(!c->closing&&strstr(c->in,"\r\n\r\n")) request(c); }
    else if(c->type==1) ws_in(c);
    else for(char*e;(e=memchr(c->in,'\n',c->n));){ *e=0; user_line(c->in,c); int k=(int)(e-c->in)+1; c->n-=k; memmove(c->in,c->in+k,c->n); }
    if(c->n>=(int)sizeof c->in-1) c->closing=2;
}
static void feed(Cl*c){                                    /* move new shared data into the client's buffer */
    if(c->type==0&&c->os9&&!c->closing){ LOCK; if(c->oseq!=os9_seq){ c->os9=0; http(c,200,"application/json",os9_js,os9_len); } UNLOCK; }
    if(c->dl&&!c->closing){ int i=(int)(c-cl),done; LOCK; done=dl[i].done; if(done){ c->file=dl[i].b; c->flen=dl[i].n; dl[i].b=0; dl[i].id=0; dl[i].done=0; } UNLOCK;
        if(done&&!c->file) httpf(c,404,"there is no flash image");
        else if(done){ char h[300]; int k=snprintf(h,sizeof h,"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nContent-Disposition: attachment; filename=\"%s\"\r\nContent-Length: %zu\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",c->dl==2?"nvram.bin":"nand.img",c->flen); out(c,h,(size_t)k); c->closing=1; } }
    if(c->type==0||c->closing) return;
    static u8 fb[4+MAXW*MAXH*2]; int sendf=0; size_t fn=0;
    int want=c->type==1?K_T|K_R|K_C:K_T|(c->mon?K_R:0);
    LOCK; if(lhead-c->pos>NL) c->pos=lhead-NL;
    while(c->pos<lhead&&!c->closing){ Line*l=&ring[c->pos%NL]; size_t n=strlen(l->s); if((l->kind&want)){ if(c->type==1) ws_out(c,1,l->s,n); else { out(c,l->s,n); out(c,"\n",1); } } c->pos++; }
    if(c->type==1&&c->sseq!=sseq){ char t[NSTATUS+4]; c->sseq=sseq; ws_out(c,1,t,(size_t)snprintf(t,sizeof t,"S %s",status_js)); }
    size_t queued=c->on;                                   /* the sound of this round does not hold the picture back */
    if(c->sound){ if(c->spos<stail) c->closing=2; for(;c->spos<shead&&!c->closing;c->spos++) ws_out(c,2,snd[c->spos%NSND].b,snd[c->spos%NSND].n); }
    if(c->type==1&&c->seq!=fseq&&queued<20000&&fw){ sendf=1; c->seq=fseq; fb[0]=(u8)fw; fb[1]=(u8)(fw>>8); fb[2]=(u8)fh; fb[3]=(u8)(fh>>8); fn=4+(size_t)fw*fh*2; memcpy(fb+4,frame,fn-4); }   /* a slow browser skips pictures */
    UNLOCK; if(sendf) ws_out(c,2,fb,fn);
    if(c->clock&&c->on<20000){ u64 t=__atomic_load_n(&seen_ms,__ATOMIC_RELAXED); if(t>=c->told+20){ char s[40]; out(c,s,(size_t)snprintf(s,sizeof s,"N %llu\n",(unsigned long long)t)); c->told=t; } }
}
static int listener(const char*addr,int port){ int s=socket(AF_INET,SOCK_STREAM|SOCK_CLOEXEC|SOCK_NONBLOCK,0),one=1; struct sockaddr_in a={.sin_family=AF_INET,.sin_port=htons((u16)port)};
    setsockopt(s,SOL_SOCKET,SO_REUSEADDR,&one,sizeof one); if(!inet_aton(addr,&a.sin_addr)||bind(s,(void*)&a,sizeof a)||listen(s,8)){ fprintf(stderr,"cannot listen on %s:%d: %s\n",addr,port,strerror(errno)); exit(1); } return s; }
static int ls[2]={-1,-1};
static void*net(void*x){ (void)x;
    for(;;){ struct pollfd p[NCL+3]; int m[NCL+3],n=0; p[n]=(struct pollfd){wake_fd[0],POLLIN,0}; m[n++]=-3;
        for(int i=0;i<2;i++) if(ls[i]>=0){ p[n]=(struct pollfd){ls[i],POLLIN,0}; m[n++]=-1-i; }
        for(int i=0;i<NCL;i++) if(cl[i].fd>=0){ p[n]=(struct pollfd){cl[i].fd,(short)(POLLIN|(cl[i].on||cl[i].file?POLLOUT:0)),0}; m[n++]=i; }
        if(poll(p,n,-1)<0) continue;
        for(int j=0;j<n;j++){ if(!p[j].revents) continue;
            if(m[j]==-3){ char b[512]; while(read(wake_fd[0],b,sizeof b)>0){} }
            else if(m[j]<0){ int fd=accept4(p[j].fd,0,0,SOCK_NONBLOCK|SOCK_CLOEXEC),one=1,i; if(fd<0) continue; for(i=0;i<NCL&&cl[i].fd>=0;i++){} if(i==NCL){ close(fd); continue; }
                setsockopt(fd,IPPROTO_TCP,TCP_NODELAY,&one,sizeof one); memset(&cl[i],0,sizeof cl[i]); cl[i].fd=fd; if(m[j]==-2){ cl[i].type=2; LOCK; cl[i].pos=lhead; sock_clients++; UNLOCK; } }
            else if(p[j].revents&(POLLIN|POLLHUP|POLLERR)) readable(&cl[m[j]]); }
        for(int i=0;i<NCL;i++){ Cl*c=&cl[i]; if(c->fd<0) continue;
            feed(c);
            if(c->on&&c->closing<2){ ssize_t r=send(c->fd,c->out,c->on,MSG_NOSIGNAL); if(r>0){ c->on-=r; memmove(c->out,c->out+r,c->on); } else if(r<0&&errno!=EAGAIN&&errno!=EINTR) c->closing=2; }
            else if(c->file&&c->closing<2){ ssize_t r=send(c->fd,c->file+c->foff,c->flen-c->foff,MSG_NOSIGNAL); if(r>0) c->foff+=(size_t)r; else if(r<0&&errno!=EAGAIN&&errno!=EINTR) c->closing=2;
                if(c->foff==c->flen){ free(c->file); c->file=0; } }
            if(c->closing==2||(c->closing&&!c->on&&!c->file)){ LOCK; if(c->type==2) sock_clients--; free(dl[i].b); dl[i].b=0; dl[i].id=0; UNLOCK; if(c->clock) __atomic_sub_fetch(&clocks,1,__ATOMIC_RELAXED);
                close(c->fd); free(c->out); free(c->file); c->fd=-1; } }
    }
    return 0; }

/* ================= options, start, end ================= */
int live_option(const char*a,const char*v){                /* 1: option used, 2: option and value used */
    if(!strcmp(a,"--realtime")){ g_live=g_realtime=1; return 1; }
    if(!v) return 0;
    if(!strcmp(a,"--web")){ web_port=atoi(v); g_live=1; return 2; }
    if(!strcmp(a,"--web-bind")){ web_bind=v; return 2; }
    if(!strcmp(a,"--web-page")){ snprintf(www,sizeof www,"%s",v); return 2; }
    if(!strcmp(a,"--bus-sock")){ bus_port=atoi(v); g_live=1; return 2; }
    if(!strcmp(a,"--state")){ state_dir=v; g_live=1; return 2; }
    if(!strcmp(a,"--vehicle-sim")){ sim_path=v; return 2; }
    if(!strcmp(a,"--discs")){ disc_dir=v; return 2; }
    return 0; }
int live_start(char**argv,const char*disc){
    if(!g_live) return 0;
    g_car=1; g_argv=argv; frame=calloc(MAXW*MAXH,2); signal(SIGPIPE,SIG_IGN); setvbuf(stderr,0,_IOLBF,0);
    if(!www[0]){ char d[560]; snprintf(d,sizeof d,"%s",argv[0]); char*sl=strrchr(d,'/'); if(sl) *sl=0; const char*q=sl?d:"."; snprintf(www,sizeof www,"%s/live.html",q); if(access(www,R_OK)) snprintf(www,sizeof www,"%s/../live.html",q); }   /* the binary may be in a build directory */
    char*e; if((e=getenv("MK4_IGN"))) g_ign=atoi(e)&7;     /* carried over a restart */
    if((e=getenv("MK4_MS"))) ms_base=strtoull(e,0,10);
    if((e=getenv("MK4_TRACK"))){ int fd=-1; double at=0; sscanf(e,"%d:%lf",&fd,&at); FILE*f=fd>2?fdopen(fd,"r"):0; char s[100]="add "; /* the points in a file without a name, then the car's place in MK4_GPS */
        if(f){ rewind(f); while(fgets(s+4,sizeof s-4,f)){ s[strcspn(s,"\n")]=0; track_command(s); } fclose(f); snprintf(s,sizeof s,"seek %.3f",at); track_command(s); }
        unsetenv("MK4_TRACK"); }
    if((e=getenv("MK4_GPS"))){ double a,b,h; int on,n=0; if(sscanf(e,"%lf,%lf,%d,%lf%n",&a,&b,&on,&h,&n)==4){ vehicle_place(a,b); vehicle_heading(h); g_gps_on=on;
        char w[200],*sv; snprintf(w,sizeof w,"%s",e+n); for(char*p=strtok_r(w," ",&sv);p;p=strtok_r(0," ",&sv)) gps_set(p); } }
    if(sim_path&&mods_on()){ fprintf(stderr,"--car and --vehicle-sim are two cars on one bus: give one of them\n"); return -1; }
    if((e=getenv("MK4_CAR"))){ const char*w=mods_set(e); if(w) fprintf(stderr,"live: the state of the car is lost: %s\n",w); }
    if(disc){ const char*b=strrchr(disc,'/'); snprintf(g_disc_name,sizeof g_disc_name,"%s",b?b+1:disc); }
    if((e=getenv("MK4_DISC"))){ if(!*e) atapi_media(0,0); else if(strcmp(e,g_disc_name)) insert(e); atapi_settle(); }
    if(state_dir){ mkdir(state_dir,0777); char p[700]; snprintf(p,sizeof p,"%s/nvram.bin",state_dir); nvram_load(p);   /* a missing or short file leaves it empty */
        nvram_bytes(nvr_saved);
        struct stat st; if(!stat(p,&st)) saved_at=st.st_mtime; snprintf(p,sizeof p,"%s/nand.img",state_dir); if(!stat(p,&st)&&st.st_mtime>saved_at) saved_at=st.st_mtime; }
    crc32_of(0,0);                                         /* makes its table, before two threads need it (/frame.png, speech clips) */
    if(pipe2(wake_fd,O_NONBLOCK|O_CLOEXEC)) return -1;
    for(int i=0;i<NCL;i++) cl[i].fd=-1;
    if(web_port) ls[0]=listener(web_bind,web_port);
    if(bus_port) ls[1]=listener("127.0.0.1",bus_port);
    if(web_port||bus_port){ sigset_t s,o; sigfillset(&s); pthread_sigmask(SIG_BLOCK,&s,&o); pthread_t t; int r=pthread_create(&t,0,net,0); pthread_sigmask(SIG_SETMASK,&o,0); if(r) return -1; }   /* signals go to the emulator thread */
    e=getenv("MK4_SIM"); if(!e||*e=='1') sim_start();
    t_base=t_stat=t_save=wall(); fprintf(stderr,"live: web port %d, bus port %d%s\n",web_port,bus_port,g_realtime?", real time":""); return 0; }
void live_end(void){
    if(!g_live) return;
    int sim=sim_pid!=0; sim_stop();
    if(g_power!=PW_OFF) save_state(1);
    if(g_restart){                                         /* cold start (X, or switching on after off): a new process, RAM is lost */ char b[32]; snprintf(b,sizeof b,"%d",g_ign); setenv("MK4_IGN",b,1); snprintf(b,sizeof b,"%llu",(unsigned long long)ems()); setenv("MK4_MS",b,1);
        char gps[300]; int n=snprintf(gps,sizeof gps,"%.7f,%.7f,%d,%.3f ",g_lat,g_lon,g_gps_on,g_heading); gps_settings(gps+n,sizeof gps-(size_t)n); setenv("MK4_GPS",gps,1); if(sim_path) setenv("MK4_SIM",sim?"1":"0",1);
        int fd=memfd_create("track",0); FILE*f=fd<0?0:fdopen(dup(fd),"w"); if(f){ track_points(f,'\n'); fclose(f); snprintf(b,sizeof b,"%d:%.3f",fd,track_at()); setenv("MK4_TRACK",b,1); }
        if(mods_on()){ if(vehicle_kmh()!=0&&g_power!=PW_OFF) car_drive(0,0); char car[2048]; mods_text(car,sizeof car); setenv("MK4_CAR",car,1); }   /* it stands in the new process */
        atapi_settle(); u64 x; int d=atapi_state(&x); setenv("MK4_DISC",d==2||d==1?"":g_disc_name,1);
        fprintf(stderr,"live: restarting\n"); fflush(0); execv("/proc/self/exe",g_argv); perror("execv"); }
}
