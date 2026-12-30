/* Vehicle inputs of the unit that do not come over the bus: power line, wheel pulses, gyro and the GPS receiver.
 * GPS: Trimble TSIP on SPIL channel 0, 38400 baud.
 * Known: packet formats and which packets the firmware needs, the gyro scale. Invented: pulses per metre, satellite data.
 * Part of mk4emu; home: the mk4-nav-re project of karpilin. */
#include "machine.h"
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <time.h>
#define BYTE_TIME (g_cpu_hz*10/38400)
#define PULSES_PER_M 24.6                                   /* 48 pulses per wheel turn, guess */
/* ADC steps per degree/s. The positioning module of the firmware starts with a sensitivity of 25.0 mV per degree/s and takes the
 * converter for 12 bits over 5 V: 25.0 * 4096 / 5000 = 20.48. Rest is 100 degrees/s above zero, 2.5 V, mid-scale. It then learns its own
 * value between 12.5 and 50 mV, so another history may shift it. A measurement with the car symbol on the map had given about 20. */
#define GYRO_PER_DEG 20.48
#define RAD (M_PI/180)

double g_lat=51.4778, g_lon=-0.0015, g_heading=0; int g_gps_on, g_gps_present;
static double speed, turn; static int reverse;              /* metres/s, degrees/s */
static u64 motion_at; static double pulses;
int g_power_pin;                                            /* 1: GPIO FF908000 bit 1 high = switch the unit off */
u64 g_power_off_at=~0ull;                                   /* batch runs: emulated time at which the pin goes high */

static void motion(void){                                   /* bring position, heading and pulse count up to date */
    double t=(double)(g_cpu.icount-motion_at)/(double)g_cpu_hz; motion_at=g_cpu.icount; if(t<=0) return;
    double d=speed*t; pulses+=d*PULSES_PER_M; if(reverse) d=-d;
    if(speed>0){ g_heading=fmod(g_heading+turn*t+360,360); }
    g_lat+=d*cos(g_heading*RAD)/111320; g_lon+=d*sin(g_heading*RAD)/(111320*cos(g_lat*RAD));
}
void vehicle_now(void){ motion(); }
void vehicle_speed(double kmh){ motion(); reverse=kmh<0; speed=fabs(kmh)/3.6; }
void vehicle_turn(double deg_s){ motion(); turn=deg_s; int v=0x800+(int)(deg_s*GYRO_PER_DEG); adc_set(ADC_GYRO,(u32)(v<0?0:v>0xFFF?0xFFF:v)); }
void vehicle_place(double lat,double lon){ motion(); g_lat=lat; g_lon=lon; }
void vehicle_heading(double deg){ motion(); g_heading=fmod(deg+360,360); }
double vehicle_kmh(void){ return (reverse?-speed:speed)*3.6; }
double vehicle_turn_rate(void){ return turn; }

/* FF905000: bit 1 invert direction, bit 2 count, bit 3 clear the count. The driver sets bit 3, then bit 2, leaves both set and takes
 * differences, so bit 3 is a command and not a level (as a level it kept the count at 0: without GPS the car stood still on the map).
 * FF905008: bits 15:0 pulses, bit 16 direction, 1 = forward: that is how the page "Sensor check" of the software shows it. */
static u32 wheel_ctl; static double wheel_zero;
u32 wheel_read(void){ motion(); u32 n=(wheel_ctl&4)?(u32)(u64)(pulses-wheel_zero)&0xFFFF:0; return n|(u32)(!reverse^(int)(wheel_ctl>>1&1))<<16; }
void wheel_control(u32 v){ motion(); if(v&~wheel_ctl&8) wheel_zero=pulses; wheel_ctl=v; }
/* ---- GPS ---- */
static u8 q[4096]; static int qh,qt; static u64 rx_at,tx_due,next_s=~0ull; static u8 have,txdone; static u32 tow=297720; static int week=1511,configured,running;
static void put(u8 b){ int n=(qh+1)&4095; if(n!=qt){ q[qh]=b; qh=n; } }
static FILE*logf_; void gps_log(const char*p){ if(!(logf_=fopen(p,"w"))) perror(p); }
/* log line: <ms> IN|OUT <id and data in hex, doubled 10 removed>; OUT = sent by the firmware */
static void note(const char*w,const u8*b,int n){ if(!logf_) return; fprintf(logf_,"%.1f ms %s",(double)g_cpu.icount*1000/(double)g_cpu_hz,w); for(int i=0;i<n;i++) fprintf(logf_," %02x",b[i]); fputc(10,logf_); fflush(logf_); }
static void packet(const u8*b,int n){ note("IN ",b,n); put(0x10); for(int i=0;i<n;i++){ put(b[i]); if(b[i]==0x10) put(0x10); } put(0x10); put(3); }
static void w16(u8*p,int v){ p[0]=(u8)(v>>8); p[1]=(u8)v; }
static void w32(u8*p,u32 v){ w16(p,(int)(v>>16)); w16(p+2,(int)(v&0xFFFF)); }
static void wf(u8*p,float f){ u32 v; memcpy(&v,&f,4); w32(p,v); }
static int vel(double v){ v/=0.02; return v>32767?32767:v<-32767?-32767:(int)v; }
/* settings, see gps_set(). The satellites, their numbers, levels and DOPs are invented. */
double g_alt=45;                                            /* metres above mean sea level */
static int sats=6, antenna, cold, rolled, dated;            /* antenna 1 open, 2 shorted; cold: seconds until the receiver knows the time */
static int pps, own_clock, host_dated;                      /* host_dated: the date has come from the host once; own_clock counts on from there */
void gps_own_clock(void){ own_clock=1; }
static int in_use(void){ return g_gps_on&&!antenna&&!cold?sats:0; }
int gps_satellites(void){ return g_gps_present?in_use():0; }
int gps_fix(void){ int n=gps_satellites(); return n<3?0:n==3?2:3; }   /* 0, 2 or 3 dimensions, by the firmware's rule: fewer than 3 satellites are no fix */
static int prn(int i){ return i<8?3+4*i:4*i-30; }
/* status 01 = no GPS time yet, 08 = no usable satellite, 09 and 0A = only one, two; 10 in the last byte = antenna fault, with 20 = short circuit */
static void health(void){ int n=in_use(); u8 h[3]={0x46,(u8)(cold?1:n<3?8+n:0),(u8)(antenna==2?0x30:antenna?0x10:0)}; packet(h,3); }
static void second(void){
    motion(); int nsat=in_use(), fix=gps_fix();
    if(g_realtime&&!dated&&!(own_clock&&host_dated)){ host_dated=1; time_t t=time(0)-315964800+14; week=(int)(t/604800); tow=(u32)(t%604800); }     /* live: date and time of the host; the firmware accepts week 2451 */
    /* An old receiver counts 1024 weeks only. The firmware adds 1024 to a week below 900 in packet 41 but takes the week of 8F-20
     * as it is, so "weeks=rolled" sends the bare 10 bits in 41 and the week from 1024 on in 8F-20. Without the time both are week 0 and the
     * time of week counts from the start of the receiver. */
    static u32 age; u32 now=cold?age:tow; age++; int w41=cold?0:rolled?week%1024:week, w8f=cold?0:rolled?1024+week%1024:week, utc=cold?0:14;
    u8 t[11]={0x41}; wf(t+1,(float)now); w16(t+5,w41); wf(t+7,(float)utc); packet(t,11);
    health();
    u8 m[4]={0x4B,0x5A,0,2}; packet(m,4);
    /* dimension code 4 = 3D, 3 = 2D, 0 = none: the firmware takes 1 and 2 for a 2D fix too */
    u8 s[30]={0x6D,(u8)(nsat<<4|(fix==3?4:fix==2?3:0))}; for(int i=0;i<4;i++) wf(s+2+4*i,1.5f); for(int i=0;i<nsat;i++) s[18+i]=(u8)prn(i); packet(s,18+nsat);
    u8 l[62]={0x47,(u8)nsat}; for(int i=0;i<nsat;i++){ l[2+5*i]=(u8)prn(i); wf(l+3+5*i,12.f); } packet(l,2+5*nsat);
    /* 4A: latitude and longitude in radians, altitude in metres, clock bias, time of week. The only packet from which the firmware takes the altitude */
    if(fix){ u8 a[21]={0x4A}; wf(a+1,(float)(g_lat*RAD)); wf(a+5,(float)(g_lon*RAD)); wf(a+9,(float)g_alt); wf(a+13,0.f); wf(a+17,(float)tow); packet(a,21); }
    double v=reverse?-speed:speed;                          /* 8F-20 goes out without a fix too: until the first one the firmware repeats its setting 71 every 42 s */
    u8 p[56]={0x8F,0x20,0x0B}; w16(p+3,vel(v*sin(g_heading*RAD))); w16(p+5,vel(v*cos(g_heading*RAD))); w32(p+9,now*1000);
    w32(p+13,(u32)(s32)(g_lat/180*2147483648.0)); w32(p+17,(u32)(s32)(g_lon/180*2147483648.0)); w32(p+21,(u32)(s32)(g_alt*1000)); p[25]=1;   /* velocity unit 0.02 m/s */
    p[28]=(u8)(fix==3?0:fix==2?4:1); p[29]=(u8)nsat; p[30]=(u8)utc; w16(p+31,w8f); for(int i=0;i<nsat;i++) p[33+2*i]=(u8)prn(i); packet(p,56);
    if(cold) cold--;
    if(++tow==604800){ tow=0; week++; }
}
static s64 utc_now(void){ return (s64)week*604800+tow+315964800-14; }
/* one setting KEY=VALUE of the receiver; returns 0 or the reason why it was refused */
const char *gps_set(const char*s){
    const char*v=strchr(s,'='); if(!v) return "KEY=VALUE"; size_t k=(size_t)(v++-s); char*e; double x=strtod(v,&e); int isnum=e!=v&&!*e;
    #define KEY(name) (k==sizeof name-1&&!memcmp(s,name,k))
    #define WORD(name) (!strcmp(v,name))
    if(KEY("alt")){ if(!isnum||!(x>=-1000&&x<=20000)) return "alt=<metres, -1000 to 20000>"; g_alt=x; return 0; }
    if(KEY("sats")){ if(!isnum||!(x>=0&&x<=12)||x!=(int)x) return "sats=<0 to 12>"; sats=(int)x; return 0; }
    if(KEY("cold")){ if(!isnum||!(x>=0&&x<=1e6)||x!=(int)x) return "cold=<seconds>"; cold=(int)x; return 0; }
    if(KEY("antenna")){ if(WORD("ok")) antenna=0; else if(WORD("open")) antenna=1; else if(WORD("short")) antenna=2; else return "antenna=ok|open|short"; return 0; }
    if(KEY("weeks")){ if(WORD("full")) rolled=0; else if(WORD("rolled")) rolled=1; else return "weeks=full|rolled"; return 0; }
    if(KEY("pps")){ if(WORD("on")) pps=1; else if(WORD("off")) pps=0; else return "pps=on|off"; return 0; }
    if(KEY("date")){ int y,mo,d,h=0,mi=0,sec=0,n=0,m=0; const char*why="date=<YYYY-MM-DD>[T<hh:mm:ss>], UTC, 1981 to 2099";
        if(sscanf(v,"%4d-%2d-%2d%n",&y,&mo,&d,&n)!=3) return why;
        if(v[n]){ if(sscanf(v+n,"T%2d:%2d:%2d%n",&h,&mi,&sec,&m)!=3||v[n+m]) return why; }
        if(y<1981||y>2099||h<0||h>23||mi<0||mi>59||sec<0||sec>59) return why;
        struct tm tm={.tm_year=y-1900,.tm_mon=mo-1,.tm_mday=d,.tm_hour=h,.tm_min=mi,.tm_sec=sec}; time_t u=timegm(&tm); if(tm.tm_mon!=mo-1||tm.tm_mday!=d) return why;
        u+=14-315964800; week=(int)(u/604800); tow=(u32)(u%604800); dated=1; return 0; }
    return "alt= sats= cold= antenna= weeks= pps= date=";
    #undef KEY
    #undef WORD
}
/* the settings as words for gps_set(), for a restart in place */
void gps_settings(char*o,size_t cap){
    static const char*const ant[3]={"ok","open","short"};
    int n=snprintf(o,cap,"alt=%.3f sats=%d cold=%d antenna=%s weeks=%s pps=%s",g_alt,sats,cold,ant[antenna],rolled?"rolled":"full",pps?"on":"off");
    if(dated&&n<(int)cap){ time_t u=(time_t)utc_now(); strftime(o+n,cap-(size_t)n," date=%Y-%m-%dT%H:%M:%S",gmtime(&u)); } }
static u8 cmd[300]; static int ncmd,dle,inside; static u8 bb[41]={0xBB}; static int nbb;
static void command(void){                                  /* four settings are sent one after another, each waits for its answer */
    note("OUT",cmd,ncmd);
    static const u8 reply[4]={0xBB,0x55,0x72,0x70};
    if(cmd[0]==0x1F){ u8 r[11]={0x45,1,5,1,1,99,8,4,1,1,99}; packet(r,11); }
    else if(cmd[0]==0x26) health();
    else if(cmd[0]!=0x27&&cmd[0]!=0x24){
        int k=cmd[0]==0xBB?0:cmd[0]==0x35?1:cmd[0]==0x71?2:cmd[0]==0x70?3:-1; if(k<0) return;
        u8 r[41]={0}; int n=ncmd<41?ncmd:41; memcpy(r,cmd,(size_t)n); r[0]=reply[k];
        /* BB with nothing but the number of the block is a question, asked every 501 s: the answer is the setting in effect. The
         * firmware looks at a byte far behind the two of an echo, finds the rest of an older packet and sends all settings again. */
        if(k==0){ if(n>2){ memcpy(bb,r,(size_t)n); nbb=n; } else if(nbb){ memcpy(r,bb,(size_t)nbb); n=nbb; } }
        packet(r,n); configured|=1<<k;
        if(configured==15&&!running){ running=1; next_s=g_cpu.icount+g_cpu_hz; } }
}
void gps_write(u8 b){ tx_due=g_cpu.icount+BYTE_TIME; if(!g_gps_present) return;
    if(dle){ dle=0; if(b==3){ if(ncmd) command(); inside=ncmd=0; return; } if(b!=0x10){ inside=1; ncmd=0; cmd[ncmd++]=b; return; } }
    else if(b==0x10){ dle=1; return; }
    if(inside&&ncmd<300) cmd[ncmd++]=b; }
int gps_poll(void){                                         /* returns 1 once when a transmitted byte is out */
    u64 now=g_cpu.icount; if(now>=next_s){ next_s+=g_cpu_hz; if(pps&&!cold) irc_pulse(); second(); }
    if(!have&&qh!=qt&&now>=rx_at) have=1;
    if(tx_due&&now>=tx_due){ tx_due=0; txdone=1; }
    int r=txdone; txdone=0; return r; }
u64 gps_next(void){ u64 e=next_s; if(tx_due&&tx_due<e) e=tx_due; if(!have&&qh!=qt&&rx_at<e) e=rx_at; return e; }
int gps_ready(void){ return have; }
u8 gps_read(void){ if(!have) return 0; u8 b=q[qt]; qt=(qt+1)&4095; have=0; rx_at=g_cpu.icount+BYTE_TIME; return b; }
