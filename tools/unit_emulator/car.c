/* The car around the unit: stand-in for instrument cluster and board monitor on the I-Bus, ignition and power
 * line, and the one-letter side commands. Shared by the live page (live.c) and the lockstep mode (control.c);
 * batch runs have no car except the modules of --car (carmods.c), what --bus-script injects and the power line of --power-off-at, whose switch-off is
 * watched here too (car_poll). Everything here runs on emulated time.
 * Part of mk4emu; home: the mk4-nav-re project of karpilin. */
#include "machine.h"
#include <stdlib.h>
#include <string.h>

int g_car, g_answers=1, g_ign=3, g_wide;                    /* g_wide: the board monitor calls itself a 16:9 one (--monitor) */
char g_monitor[24]="", g_disc_name[512]="";
int g_monitor_on=1;                                         /* 3B->F0 4F, bit 4 of the first byte; not every configuration sends it, so on until told otherwise */
int g_power;                                                /* PW_ON .. PW_OFF */
const char *const g_power_names[4]={"on","closing","saving","off"};
const char *g_off_by="";                                   /* what ended the switch-off: "hold", "console", "limit" */
u64 g_power_on_at=~0ull;                                    /* --power-on-at: emulated time at which the power line goes low again */
static u64 power_at, next_poll; static int off_seen;
#define OFF_LIMIT_S 120                                     /* fallback: so long after the power line went high the unit counts as off */
/* --auto-power: the power line follows the car by itself: low while the ignition is on or a frame from the car came in
 * the last AUTO_QUIET_MS, else high. Rule and time are invented (not from the firmware or a car; which wire drives the line in the
 * car is not known). The unit's own frames and the answers of the stand-in below do not count: the unit goes on asking
 * after ignition off. The rule starts to work when the ignition has been on once, so that a script may start with
 * ignition 0; lowboot would give up at once on a line that is high. P 0 is a request to switch off and starts it too. */
int g_auto_power;
#define AUTO_QUIET_MS 2000
static u64 last_car=~0ull; static int auto_on;
/* every I-Bus frame this file queues is noted in order, with a mark: 1 for the answers of the stand-in and all frames of the
 * modules, 2 for the ignition switch when there are modules, 0 for the rest; --bus-script frames are not in the list and
 * count as the car's */
static struct { u8 own,n,b[6]; } sent[128]; static unsigned sent_h,sent_t;
static int inject(int l,const u8*b,int n,int own){
    if(bus_inject(l,b,n)) return -1;
    if(l==1){ sent[sent_h%128].own=(u8)own; sent[sent_h%128].n=(u8)n; memcpy(sent[sent_h%128].b,b,n<6?(size_t)n:6); sent_h++; }
    return 0; }

int json_escape(char*o,int cap,const char*s){ int n=0; for(;*s&&n<cap-3;s++){ if(*s=='"'||*s=='\\') o[n++]='\\'; if((u8)*s>=32) o[n++]=*s; } o[n]=0; return n; }
int car_send(const u8*b,int n){ return inject(1,b,n,1); }
static int send5(const u8*b,int own){ u8 f[6]={b[0],b[1],b[2],b[3],b[4],(u8)(b[0]^b[1]^b[2]^b[3]^b[4])}; return inject(1,f,6,own); }

/* I-Bus: length of the complete frame at b (source, length 3..255 of what follows it, destination, data, checksum that
 * makes the XOR of all bytes 0); 0 if there is none */
int ibus_frame(const u8*b,int n){ if(n<5||b[1]<3||b[1]+2>n) return 0; u8 x=0; for(int i=0;i<b[1]+2;i++) x^=b[i]; return x?0:b[1]+2; }

/* the board monitor there was at the first frame of the unit since its start: the software looks at the type only then (live status) */
static int seen_wide; static u64 seen_at;                   /* seen_at: g_kernel_at of that start */
int car_monitor_wide(void){ return seen_at==g_kernel_at?seen_wide:g_wide; }
/* called for every frame on a DUART line: injected frame starts, or firmware frame complete. The frames the firmware
 * sent on the I-Bus (line 1) arrive one by one, each with a good checksum: du_burst() in devices.c splits them. */
void car_frame(int line,int from_fw,const u8*b,int k){
    if(!g_car) return;
    int mine=0;                                             /* with modules: a frame that only repeats the g_ign of its time */
    if(!from_fw&&line==1){ int own=0;                       /* whose is it? the oldest note that fits; older ones never came by */
        if(sent_h-sent_t>128) sent_t=sent_h-128;
        for(unsigned i=sent_t;i!=sent_h;i++) if(sent[i%128].n==(u8)k&&!memcmp(sent[i%128].b,b,k<6?(size_t)k:6)){ own=sent[i%128].own; sent_t=i+1; break; }
        mine=own&&mods_on(); if(own!=1) last_car=g_cpu.icount; }
    live_frame(line,from_fw,b,k); debug_frame(line,from_fw,b,k);
    if(line==1&&k>=5){
        if(from_fw&&seen_at!=g_kernel_at){ seen_at=g_kernel_at; seen_wide=g_wide; }
        if(from_fw&&b[0]==0x3B&&b[3]==0x4F) snprintf(g_monitor,sizeof g_monitor,"%02x:%02x",b[2],b[4]);
        if(from_fw&&k>5&&b[0]==0x3B&&b[2]==0xF0&&b[3]==0x4F) g_monitor_on=b[4]>>4&1;   /* the 4F to BB is for the TV module */
        if(!from_fw&&b[0]==0x80&&b[3]==0x11&&!mine&&!live_sim_starting()) g_ign=b[4]&7;
        mods_frame(from_fw,b,k); }
    /* stand-in cluster and board monitor, only while no other program is attached to the bus port */
    if(from_fw&&line==1&&k==5&&g_answers&&!mods_on()&&!live_bus_clients()){
        const u8 bm[]={0xF0,4,0xFF,2,(u8)(g_wide?0x31:1)}, ike[]={0x80,4,0xFF,2,1};
        if(b[2]==0x80&&b[3]==0x10){ u8 r[]={0x80,4,0xBF,0x11,(u8)g_ign}; send5(r,1); }
        else if(b[3]==1&&b[2]==0xF0) send5(bm,1); else if(b[3]==1&&b[2]==0x80) send5(ike,1); }
}
/* bytes of the firmware on the I-Bus that are no frame: counted, and shown on the page's console */
u64 g_bus_bad;
void car_bad(int line,const u8*b,int n){ g_bus_bad+=(u64)n; if(!g_car) return;
    char s[300]; int p=snprintf(s,sizeof s,"[emulator] line %d: %d bytes from the unit that are no frame:",line,n);
    for(int i=0;i<n&&i<64;i++) p+=sprintf(s+p," %02x",b[i]);
    strcpy(s+p,n>64?" ...":""); live_console(s); }

/* console characters of the firmware, collected to lines; the last CONSOLE_KEEP lines are kept with the time of their end */
static struct { u64 ms; char*s; } con[CONSOLE_KEEP]; static u64 con_n; static char con_l[400]; static int con_ln;
u64 car_console_lines(const char**open){ con_l[con_ln]=0; if(open) *open=con_l; return con_n; }
const char *car_console_line(u64 i,u64*ms){ if(i>=con_n||con_n-i>CONSOLE_KEEP) return 0; *ms=con[i%CONSOLE_KEEP].ms; return con[i%CONSOLE_KEEP].s; }
void car_console(int ch){ char*l=con_l;
    if(ch=='\n'||con_ln>=390){ l[con_ln]=0; if(g_power==PW_SAVING&&!off_seen&&strstr(l,"checkdisk complete")) off_seen=1;
        if(con_ln){ live_console(l); char**k=&con[con_n%CONSOLE_KEEP].s; free(*k); if((*k=strdup(l))){ con[con_n%CONSOLE_KEEP].ms=machine_ticks(1000); con_n++; } }
        con_ln=0; if(ch=='\n') return; }
    if(ch>=32&&ch<127) l[con_ln++]=(char)ch; }

/* the car moves at this speed from now on; tell: the cluster says so on the bus */
void car_drive(double v,int tell){ double a=v<0?-v:v; vehicle_speed(v); mods_speed(v,tell);
    if(tell&&!mods_on()&&!live_sim_speed(v)){ u8 r[]={0x80,5,0xBF,0x18,(u8)(a/2>254?254:a/2),(u8)(a>0?7+a*0.35:0),0}; for(int i=0;i<6;i++) r[6]^=r[i]; inject(1,r,7,0); } }
void car_ignition(int v){ if(!live_sim_ignition(v)){ u8 r[]={0x80,4,0xBF,0x11,(u8)v}; send5(r,mods_on()?2:0); } g_ign=v; mods_ignition(); }
static const char *power_on(void){
    if(g_power==PW_OFF){ if(!g_live) return "switched off: start a new emulator"; g_ign=3; g_restart=1; g_cpu.halt=HALT_RESTART; }
    else if(g_power!=PW_ON||(auto_on&&!g_ign)){ g_power=PW_ON; power_line(0); car_ignition(3); }   /* the software decides: it carries on, or finishes and resets */
    return 0; }
/* Switching off as in the car: ignition off, applications close and write their settings, power line goes high, the unit
 * saves and stops. Called in every mode, batch runs included (there --power-off-at raises the line). Returns 1 once,
 * when the unit is off: the software has released the power hold while the line is high. That covers lowboot too, which
 * gives up at once when it finds the line high at start. Fallbacks for software that never releases the hold: a console
 * text of the stock software plus 3 s, or OFF_LIMIT_S after the line went high. g_off_by says which one it was. */
int car_poll(void){
    track_poll(); mods_poll();
    u64 now=g_cpu.icount; if(g_power==PW_OFF||now<next_poll) return 0;
    next_poll=now+g_cpu_hz/500;
    if(g_ign) auto_on=g_auto_power;
    if(auto_on){ int awake=g_ign||(last_car!=~0ull&&now-last_car<AUTO_QUIET_MS*g_cpu_hz/1000);
        if(!awake) power_line(1); else if(g_power_pin){ power_line(0); if(g_power==PW_SAVING) g_power=PW_ON; } }
    if((g_power==PW_CLOSING&&now>=power_at)||now>=g_power_off_at){ g_power_off_at=~0ull; power_line(1); }
    if(now>=g_power_on_at){ g_power_on_at=~0ull; power_line(0); if(g_power!=PW_OFF) g_power=PW_ON; }   /* --power-on-at: the car changed its mind */
    if(g_power_pin&&g_power!=PW_SAVING){ g_power=PW_SAVING; off_seen=0; power_at=now+OFF_LIMIT_S*g_cpu_hz; }
    const char*by=0;
    if(g_power_pin&&power_hold_released()) by="hold";
    else if(g_power==PW_SAVING&&off_seen==1){ off_seen=2; power_at=now+3*g_cpu_hz; }
    else if(g_power==PW_SAVING&&now>=power_at) by=off_seen?"console":"limit";
    if(!by) return 0;
    g_power=PW_OFF; g_off_by=by; power_log("switched off: %s",car_off_reason());
    fprintf(stderr,"power: switched off at %llu ms: %s\n",(unsigned long long)machine_ticks(1000),car_off_reason());
    return 1; }
const char *car_off_reason(void){
    return !strcmp(g_off_by,"hold")?"the software released the power hold (FF905110 bit 1)":
           !strcmp(g_off_by,"console")?"fallback, console text \"checkdisk complete\" and 3 s; the power hold was not released":
           !strcmp(g_off_by,"limit")?"fallback, time limit after the power line went high; the power hold was not released":""; }

/* one side command; returns 0 or the reason why it was refused */
const char *car_command(const char*s){
    char*e; char c=s[0]; if(c) s++;
    if(c=='K'){ u8 b[202]; int n=0; if(*s==' ') s++;       /* the text as it stands, leading blanks included, then Enter */
        for(;*s;s++){ if(*s<32||*s>126||n>=200) return "K <text of at most 200 printable ASCII characters>"; b[n++]=(u8)*s; }
        b[n++]='\r'; return console_input(b,n)?"console input queue full, nothing typed":0; }
    while(*s==' ') s++;
    switch(c){
    case 'B': { u8 b[256]; int n=0;
        for(;;){ unsigned long v=strtoul(s,&e,16); if(e==s) break; if(v>255||n>=256) return "B <at most 256 hex bytes>"; b[n++]=(u8)v; s=e; }
        while(*s==' ') s++;
        if(*s||!n) return "B <at most 256 hex bytes>";
        return console_input(b,n)?"console input queue full, nothing typed":0; }
    case 'R': { int l=(int)strtol(s,&e,10); if(e==s||l<0||l>3) return "R <line 0-3> <hex bytes>"; s=e; u8 b[260]; int n=0;
        for(;;){ unsigned long v=strtoul(s,&e,16); if(e==s) break; if(v>255||n>=257) return "bad byte"; b[n++]=(u8)v; s=e; }
        while(*s==' ') s++;
        if(*s||!n) return "bad byte";
        if(l==1){ if(n<4||(b[1]+1!=n&&b[1]+2!=n)) return "length byte does not fit"; if(b[1]+1==n){ u8 x=0; for(int i=0;i<n;i++) x^=b[i]; b[n++]=x; } }
        return inject(l,b,n,0)?"bus queue full, frame dropped":0; }
    case 'I': { int v=(int)strtol(s,&e,16); if(e==s||v<0||v>7) return "I 0|1|3|7"; if(g_power!=PW_ON) return v?power_on():0; car_ignition(v); return 0; }
    case 'P': if(*s=='1') return power_on();
        if(*s!='0') return "P 0|1";
        if(g_power==PW_ON){ car_ignition(0);
            if(g_auto_power){ auto_on=1; last_car=g_cpu.icount; }   /* the line follows by itself, AUTO_QUIET_MS after the car's last frame */
            else { g_power=PW_CLOSING; power_at=g_cpu.icount+13*g_cpu_hz; } }
        return 0;
    case 'V': { double v=strtod(s,&e); if(e==s||!(v>=-60&&v<=300)) return "V <km/h, -60 to 300>"; track_let_go(); car_drive(v,1); return 0; }
    case 'W': { double v=strtod(s,&e); if(e==s||!(v>=-90&&v<=90)) return "W <degrees/s, -90 to 90>"; track_let_go(); vehicle_turn(v); return 0; }
    case 'H': { double v=strtod(s,&e); if(e==s||!(v>=-360&&v<=360)) return "H <degrees, 0 = north, 90 = east>"; vehicle_heading(v); return 0; }
    case 'G': { if(!strncmp(s,"on",2)){ g_gps_on=1; return 0; } if(!strncmp(s,"off",3)){ g_gps_on=0; return 0; }
        if(strchr(s,'=')) return gps_set(s);
        static const char why[]="G <lat>,<lon>[,<altitude>] | on | off | KEY=VALUE";
        double a=strtod(s,&e),b,h=g_alt; if(e==s||(*e!=','&&*e!=' ')) return why; s=e+1; b=strtod(s,&e); if(e==s) return why;
        while(*e==' ') e++;
        if(*e){ if(*e==',') e++; else if(e[-1]!=' ') return why; s=e; h=strtod(s,&e); if(e==s) return why; while(*e==' ') e++; if(*e) return why; }
        if(!(a>=-85&&a<=85&&b>=-180&&b<=180&&h>=-1000&&h<=20000)) return why;
        vehicle_place(a,b); g_alt=h; return 0; }
    case 'T': return track_command(s);
    case 'J': return mods_set(s);
    case 'E': atapi_media(0,0); if(g_power==PW_OFF) atapi_settle(); return 0;
    case 'D': return !*s||atapi_media(s,s)?"cannot insert this image":0;
    }
    return "unknown command";
}
