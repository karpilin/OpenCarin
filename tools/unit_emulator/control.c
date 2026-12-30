/* Lockstep mode: a script steers the emulator over a socket and emulated time advances only while a "run" command
 * is being carried out. No thread, no host clock, no host date, no standard input: the same sequence of commands
 * gives the same machine state. Protocol: control_run() below. One client; when it disconnects
 * the emulator ends. Part of mk4emu; home: the mk4-nav-re project of karpilin. */
#define _GNU_SOURCE
#include "machine.h"
#include <errno.h>
#include <stdarg.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <poll.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/un.h>

int g_control;
static int fd=-1; static char in[8192]; static size_t have; static u8 rgb[PICTURE_MAXW*PICTURE_MAXH*3];

/* where: "fd:N" = a connected socket inherited from the parent, anything else = path of a socket to create */
int control_open(const char*where){
    signal(SIGPIPE,SIG_IGN);
    if(!strncmp(where,"fd:",3)){ char*e; fd=(int)strtol(where+3,&e,10); int t; socklen_t n=sizeof t;
        if(e==where+3||*e||getsockopt(fd,SOL_SOCKET,SO_TYPE,&t,&n)){ fprintf(stderr,"--control %s: not a socket\n",where); return -1; }
        return 0; }
    struct sockaddr_un a={.sun_family=AF_UNIX}; if(strlen(where)>=sizeof a.sun_path){ fprintf(stderr,"--control: path too long\n"); return -1; }
    strcpy(a.sun_path,where);
    int s=socket(AF_UNIX,SOCK_STREAM|SOCK_CLOEXEC,0);
    if(s<0||bind(s,(void*)&a,sizeof a)||listen(s,1)){ perror(where); return -1; }
    fprintf(stderr,"control: waiting on %s\n",where);
    fd=accept(s,0,0); close(s); unlink(where);
    if(fd<0){ perror("accept"); return -1; }
    return 0; }

static int put(const void*b,size_t n){ const char*p=b; while(n){ ssize_t r=write(fd,p,n); if(r<0&&errno==EINTR&&!g_cpu.halt) continue; if(r<=0) return -1; p+=r; n-=(size_t)r; } return 0; }
static int say(const char*fmt,...){ char s[8192]; va_list ap; va_start(ap,fmt); int n=vsnprintf(s,sizeof s-1,fmt,ap); va_end(ap);
    if(n>(int)sizeof s-2) n=(int)sizeof s-2;
    s[n++]='\n'; return put(s,(size_t)n); }
/* next command line without its line end; -1 = client gone, 1 = the line was longer than a command may be (it is dropped) */
static int line(char*o,size_t cap){
    for(;;){ char*e=memchr(in,'\n',have);
        if(e){ size_t k=(size_t)(e-in),m=k; int big; if(m&&in[m-1]=='\r') m--; big=m>=cap; if(big) m=0; memcpy(o,in,m); o[m]=0; have-=k+1; memmove(in,e+1,have); return big; }
        if(have==sizeof in) return -1;
        ssize_t r=read(fd,in+have,sizeof in-have); if(r<0&&errno==EINTR&&g_cpu.halt!=HALT_SIGNAL) continue;
        if(r<=0) return -1;
        have+=(size_t)r; } }

static const char *state(void){ switch(g_cpu.halt){ case 0: return "running"; case HALT_OFF: return "switched-off"; case HALT_RESET: return "firmware-reset"; case HALT_LOOP: return "reset-loop"; case HALT_BREAK: return "breakpoint";
    case HALT_STOP: return strcmp(debug_stop(),"frame")?"stopped":"frame"; } return "interrupted"; }
static unsigned long long now_ms(void){ return (unsigned long long)machine_ticks(1000); }

static int status(void){
    DriveInfo v; atapi_info(&v); char lb[80]="null",own[32]="null"; if(v.label){ lb[0]='"'; int n=1+json_escape(lb+1,70,v.label); strcpy(lb+n,"\""); }
    if(v.own_ejects) snprintf(own,sizeof own,"%llu",(unsigned long long)((unsigned __int128)v.own_at*1000/g_cpu_hz));
    char d[1100],m[800]="",w[500],tr[240],gs[220]="",car[3000]; mods_json(car,sizeof car); track_json(tr,sizeof tr); if(g_gps_present) gps_settings(gs,sizeof gs); json_escape(d,sizeof d,g_disc_name); const u32*r=gdc_regs(); u64 sec,pk,err,bad; u32 ns,mt,mf,mp,ml; size_t nr; int ds=atapi_state(&sec); atapi_reads(&nr); atapi_counts(&pk,&err,&bad,&ns);
    int k=snprintf(m,sizeof m,",\"frames\":%llu,\"clips\":%llu",debug_frames(),(unsigned long long)speech_clips(0));
    if(os9_mem(&mt,&mf,&mp,&ml)) snprintf(m+k,sizeof m-(size_t)k,",\"mem_total\":%u,\"mem_free\":%u,\"mem_fragments\":%u,\"mem_largest\":%u",mt,mf,mp,ml);     /* only with a kernel in RAM */
    if(g_cpu.halt==HALT_STOP||g_cpu.halt==HALT_BREAK||g_cpu.halt==HALT_LOOP){ size_t k=strlen(m); json_escape(w,sizeof w,debug_stop()); snprintf(m+k,sizeof m-k,",\"stop\":\"%s\"",w); }
    return say("ok {\"emu_ms\":%llu,\"insn\":%llu,\"state\":\"%s\",\"resets\":%llu,\"kernel_ms\":%lld,\"led_ms\":%lld,\"power\":\"%s\",\"power_line\":%d,\"off_by\":\"%s\",\"on\":%u,\"ign\":%d,\"monitor\":\"%s\",\"monitor_on\":%d,\"drive\":%d,\"disc\":\"%s\",\"disc_sectors\":%u,\"disc_label\":%s,"
        "\"sectors\":%llu,\"reads\":%zu,\"packets\":%llu,\"check_conditions\":%llu,\"read_errors\":%llu,\"unknown_packets\":%llu,\"ejects\":%llu,\"software_ejects\":%llu,\"software_eject_ms\":%s,\"kmh\":%.1f,\"heading\":%.2f,\"gps\":%d,\"lat\":%.6f,\"lon\":%.6f,\"alt\":%.1f,\"sats\":%d,\"fix\":%d,\"turn\":%.1f,\"gps_settings\":\"%s\",\"track\":%s,"
        "\"crosshair\":%u,\"overlay\":%u,\"menu_presents\":%llu,\"map_presents\":%llu,\"cpu_load\":%.3f,\"console_lines\":%llu,\"bus_bad\":%llu,\"car\":%s%s}",
        now_ms(),(unsigned long long)g_cpu.icount,state(),(unsigned long long)g_resets,mark_ms(g_kernel_at),mark_ms(g_led_at),g_power_names[g_power],g_power_pin,g_off_by,r[0x738/4]&1,g_ign,g_monitor,g_monitor_on,ds,ds==2?"":d,ns,lb,
        (unsigned long long)sec,nr,(unsigned long long)pk,(unsigned long long)err,(unsigned long long)bad,
        (unsigned long long)v.unknown,(unsigned long long)v.ejects,(unsigned long long)v.own_ejects,own,vehicle_kmh(),g_heading,g_gps_present?g_gps_on:-1,g_lat,g_lon,g_alt,gps_satellites(),gps_fix(),vehicle_turn_rate(),gs,tr,
        r[0x60C/4],r[4]&1,(unsigned long long)g_gdc_presents[1],(unsigned long long)g_gdc_presents[0],machine_cpu_load(),(unsigned long long)car_console_lines(0),(unsigned long long)g_bus_bad,car,m); }
static int reads(const char*s){
    size_t n,from=strtoul(s,0,10); const DiscRead*r=atapi_reads(&n); if(put("ok [",4)) return -1;
    for(size_t i=from;i<n;i++){ char b[80]; int k=snprintf(b,sizeof b,"%s[%.3f,%u,%u]",i>from?",":"",(double)r[i].at*1000/(double)g_cpu_hz,r[i].lba,r[i].count); if(put(b,(size_t)k)) return -1; }
    return put("]\n",2); }
/* clips of the speech output from number N on, as far as they are kept, and the bytes of one */
static int speech(const char*s){
    u64 first,n=speech_clips(&first),from=strtoull(s,0,10); if(from<first) from=first;
    if(put("ok [",4)) return -1;
    for(u64 i=from;i<n;i++){ const SpeechClip*c=speech_clip(i); char b[90]; int k=snprintf(b,sizeof b,"%s[%llu,%.3f,%u,%u]",i>from?",":"",(unsigned long long)i,(double)c->at*1000/(double)g_cpu_hz,c->len,c->crc); if(put(b,(size_t)k)) return -1; }
    return put("]\n",2); }
static int clip(const char*s){
    char*e; u64 k=strtoull(s,&e,10); const SpeechClip*c=*s<'0'||*s>'9'||*e?0:speech_clip(k);
    return c?say("ok %u",c->len)||put(c->data,c->len):say("err no such clip, or not kept any more"); }
static int track(void){                                     /* the points, in the form "T add" takes */
    char*b=0; size_t n=0; FILE*f=open_memstream(&b,&n); if(!f) return say("err no memory"); track_points(f,' '); fclose(f);
    int r=put("ok ",3)||put(b,n)||put("\n",1); free(b); return r; }
/* console lines from number N on: {"first":number of the first line given,"lines":[[ms,"text"],...],"open":"line not yet ended"} */
static int console(const char*s){
    const char*open; u64 n=car_console_lines(&open),from=strtoull(s,0,10),ms; char q[820],b[900]; if(from>n) from=n;
    while(from<n&&!car_console_line(from,&ms)) from++;
    if(put(b,(size_t)snprintf(b,sizeof b,"ok {\"first\":%llu,\"lines\":[",(unsigned long long)from))) return -1;
    for(u64 i=from;i<n;i++){ json_escape(q,sizeof q,car_console_line(i,&ms)); if(put(b,(size_t)snprintf(b,sizeof b,"%s[%llu,\"%s\"]",i>from?",":"",(unsigned long long)ms,q))) return -1; }
    json_escape(q,sizeof q,open); return put(b,(size_t)snprintf(b,sizeof b,"],\"open\":\"%s\"}\n",q)); }

/* serve commands until "quit" (returns 0) or until the client is gone or a signal came (returns -1) */
int control_run(void){
    char s[2048],*o; size_t olen; int bad=say("ok mk4emu lockstep 1"),k; u64 due=0;  /* due: end of the last run in ms */
    while(!bad){
        if((k=line(s,sizeof s))<0) return -1;
        if(k){ bad=say("err the line is too long: a command has at most %zu characters",sizeof s-1); continue; }
        if(!strncmp(s,"run ",4)){ char*e; unsigned long long ms=strtoull(s+4,&e,10); int fr=!strcmp(e," frame");
            if(s[4]<'0'||s[4]>'9'||(*e&&!fr)||ms>86400000ull){ bad=say("err run <milliseconds, at most 86400000> [frame]"); continue; }
            if(g_cpu.halt==HALT_STOP){ g_cpu.halt=0; due=now_ms(); }             /* paused by the debugger in the middle of a run: go on from here */
            due+=ms; if(!g_cpu.halt){ debug_run(fr); machine_run((u64)((unsigned __int128)due*g_cpu_hz/1000)); }
            fflush(stdout); if(g_cpu.halt==HALT_SIGNAL) return -1;
            /* a reset is carried out and answered once, with the run cut short; the next run goes on from here. A reset
             * that is refused (reset loop) is a state of its own and stays: this machine does not go on */
            const char*st=state(); if(machine_wants_reset()){ if(machine_reset()) st=state(); else due=now_ms(); }
            bad=say("ok %llu %s",now_ms(),st); }
        else if(!strcmp(s,"status")) bad=status();
        else if(!strcmp(s,"track")) bad=track();
        else if(!strcmp(s,"frame")){ int w,h,on; const u16*px=picture_compose(&w,&h,&on); size_t n=picture_rgb(px,w,h,rgb);
            bad=say("ok %d %d %d %zu",w,h,on,n)||put(rgb,n); }
        else if(!strncmp(s,"reads",5)&&(!s[5]||s[5]==' ')) bad=reads(s+5);
        else if(!strncmp(s,"speech",6)&&(!s[6]||s[6]==' ')) bad=speech(s+6);
        else if(!strncmp(s,"clip ",5)) bad=clip(s+5);
        else if(!strncmp(s,"save nand ",10)||!strncmp(s,"save nvram ",11)){ int nv=s[6]=='v'; const char*p=s+(nv?11:10); size_t n;
            bad=!*p?say("err save nand|nvram <path>"):(nv?nvram_save(p):!nand_image(&n)||nand_save(p))?say("err cannot write %s",p):say("ok"); }
        else if(!strncmp(s,"console",7)&&(!s[7]||s[7]==' ')) bad=console(s+7);
        else if(!strcmp(s,"quit")){ say("ok bye"); return 0; }
        else if(strchr("RIPEDVWHGKBTJ",s[0])&&s[0]&&(!s[1]||s[1]==' ')){ const char*r=g_cpu.halt&&g_cpu.halt!=HALT_STOP?"the machine has stopped":car_command(s); bad=r?say("err %s",r):say("ok"); }
        else if((k=debug_command(s,&o,&olen))!=DBG_NO){                          /* debug.c: memory, registers, kernel tables, breakpoints, bus frames */
            bad=k==DBG_ERR?say("err %.*s",(int)olen,o):k==DBG_BYTES?say("ok %zu",olen)||put(o,olen):put("ok ",3)||put(o,olen)||put("\n",1); free(o); }
        else bad=say("err unknown command");
    }
    return -1; }
void control_poll(void){
    static u64 look; if(car_poll()) g_cpu.halt=HALT_OFF;
    if(g_cpu.icount<look) return;
    look=g_cpu.icount+g_cpu_hz/10;                          /* a client that is gone ends the run too; no effect on the machine */
    struct pollfd p={fd,0,0}; if(poll(&p,1,0)>0&&(p.revents&(POLLHUP|POLLERR))) g_cpu.halt=HALT_SIGNAL; }
