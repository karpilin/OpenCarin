/* The modules of the car on the I-Bus (--car): instrument cluster, board monitor, radio, CD changer, body, light, park
 * distance, rain/light sensor, TV module and telephone. They answer requests from anybody on the bus, announce themselves after the
 * unit's first frame, and send by themselves what a car sends, all on emulated time. car.c passes every I-Bus frame
 * (mods_frame) and polls (mods_poll). A module never looks at a frame with its own source address: its own frames come by
 * there too. State: one table of names (par[]), changed with the side command J and shown as "car" in the status.
 * What rests on the unit's software and what is invented: NOTES.md, "The car on the bus".
 * Part of mk4emu; home: the mk4-nav-re project of karpilin. */
#include "machine.h"
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <time.h>

enum { BMBT=1, GM=2, CDC=4, PDC=8, RAD=16, LCM=32, RLS=64, TV=128, IKE=256, TEL=512, FULL=1023, NMOD=10 };     /* bit = place in mod[], which is the order of the announcements: the software picks its palette about 0.1 s after its first frame, so the monitor comes first */
static const struct { const char*name; u8 addr; } mod[NMOD]={{"bmbt",0xF0},{"gm",0x00},{"cdc",0x18},{"pdc",0x60},{"rad",0x68},{"lcm",0xD0},{"rls",0xE8},{"tv",0xED},{"ike",0x80},{"tel",0xC8}};
enum { GT=0x3B, DIA=0x3F, MFL=0x50, NAV=0x7F, GLO=0xBF, DISP=0xE7, LOC=0xFF };
static int have,given;                                      /* modules on the bus; --car was used */
static int started,ign_seen;                                /* the unit has sent a frame since power-on; the ignition the modules know of */

/* Values that no run and no reading of the firmware stands behind: guesses */
#define RAD_CLAIM   0x01                                    /* 46: a source was chosen */
#define RAD_ANSWER  0x02                                    /* 46: answer to a 45 whose bit 0 has come on */
#define RAD_OFF     0x0E                                    /* 46: radio switched off */
#define TITLE_TUNER 0x40                                    /* first byte of a tuner title: layout 2, no station number, no flags */
#define BAND_FM     1                                       /* band in the 21 frame, from the unit's label: 0 FMA, 1 FM1, 2 FM2, 3 MW */
#define BAND_AM     3
#define TITLE_CD    0x62                                    /* the drive in the radio: general text */
#define CDC_NEXT    0                                       /* 38 05 and 38 0A: this second byte steps forward, the other one back. Descriptions differ */
#define TEL_ANSWER  4                                       /* seconds until the other side takes a call from the car */
#define TEL_PIN     "1234"

/* ---- state ---- */
static const u8 gear_code[11]={0xB0,0x10,0x70,0x80,0x20,0x60,0xD0,0xC0,0xE0,0xF0,0x00};      /* in the order of the words of "gear" */
static struct { int gear,rpm,handbrake,coolant,language,cluster,range,distance,limit; double temp,cons1,cons2,avg; u8 units[3]; }
    ike={0,0,1,20,1,10,312,0,0,12.5,8.4,9.1,54.3,{0,0,0}};
static struct { s64 base; u64 at; s64 day; } clk={1230115320,0,0};     /* seconds since 1970 at the emulated time `at` (24.12.2008 10:42); day: of the date sent last */
static struct { int km; double part,kmh; u64 at; } odo={123456,0,0,0};          /* km and metres at the time `at`, the speed since then */
enum { S_FM, S_AM, S_TAPE, S_CD, S_CDC };                   /* the order in which MODE goes through them */
enum { D_STOP, D_PLAY, D_BACK, D_WIND, D_REWIND, D_DIRTY, D_FAULT };
static struct { int power,src,band,fm,am,fmset[6],amset[6],volume,drive,track,tape,side,deck; }
    rd={0,S_FM,S_FM,883,603,{883,915,947,979,1011,1043},{603,756,909,1053,1197,1341},8,0,1,0,1,D_PLAY};
#define MAX_VOLUME 40
#define CD_TRACKS 14                                        /* on the disc in the radio's own drive */
static int rd_on,rd_src=-1,rd_band=-1,rd_claim,rd_force,rd_gt,rd_pend=-1,rd_held=-1; static u8 rd_last[64]; static int rd_lastn; static char rd_text[40];
static struct { int seen,known,st,fn,er,mag,disc,track; } ch;    /* what the radio knows of the changer */
enum { C_STOP, C_PAUSE, C_PLAY, C_FF, C_REW };              /* also the first byte of its answer */
static struct { int play,disc,track,random,scan,length,tracks[6]; s64 pos; u64 at; u32 seed; } cd={C_STOP,1,1,0,0,225,{11,16,8,13,19,10},0,0,0x4D6B34};
static struct { int door[4],window[4],roof,boot,bonnet,lock,cabin,type,released; } gm;    /* doors and windows: fl fr rr rl */
static struct { int lamp[8],fault,dimmer,service; double volts; char chassis[8]; } lc={{0},0,0xFE,0,13.6,"GH27364"};
static struct { int on,always,cm[8]; } pd={0,0,{255,255,255,255,255,255,255,255}};    /* fl fcl fcr fr rl rcl rcr rr */
static struct { int daylight,headlights,cause,fault; } rl={4,0,0,0};
enum { P_FREE, P_DIAL, P_RING, P_TALK };
static struct { int power,lock,signal,handsfree,sms,call; char number[21],name[17]; } tl={1,0,5,1,0,P_FREE,"",""};      /* number and name: typed, chosen or of the call; _ in a name is a blank */

/* ---- sending ---- */
static u64 sec(double s){ return (u64)(s*(double)g_cpu_hz); }
static void send(int src,int dst,const u8*d,int n){
    if(!started) return;
    u8 b[64]={(u8)src,(u8)(n+2),(u8)dst},x=0; memcpy(b+3,d,(size_t)n); for(int i=0;i<n+3;i++) x^=b[i];
    b[n+3]=x; car_send(b,n+4); }
#define SEND(src,dst,...) do{ const u8 d_[]={__VA_ARGS__}; send(src,dst,d_,(int)sizeof d_); }while(0)
/* what a change makes the modules send is collected in fx, by command, and in txt, one bit per text of the cluster; flush() sends it */
enum { F_11=1, F_15=2, F_18=4, F_19=8, F_13=16, F_17=32, F_7A=64, F_5B=128, F_5C=256, F_07=512, F_59=1024, F_39=2048, F_02=4096 };
static u32 fx,txt;
enum { T_SPEED, T_IGN, T_TEMPS, T_SENSORS, T_LIGHTS, T_MINUTE, T_TRACK, T_TEL, T_N };
static u64 due[T_N]={~0ull,~0ull,~0ull,~0ull,~0ull,~0ull,~0ull,~0ull}, next=~0ull;

/* ---- instrument cluster ---- */
static s64 clock_now(void){ return clk.base+(s64)((g_cpu.icount-clk.at)/g_cpu_hz); }
static void clock_set(s64 t){ clk.base=t; clk.at=g_cpu.icount; if(due[T_MINUTE]!=~0ull) due[T_MINUTE]=0; }
static double odo_metres(void){ return odo.part+fabs(odo.kmh)/3.6*(double)(g_cpu.icount-odo.at)/(double)g_cpu_hz; }
static int odo_now(void){ return (odo.km+(int)(odo_metres()/1000))&0xFFFFFF; }
static void odo_note(void){ double m=odo_metres(); int k=(int)(m/1000); odo.km=(odo.km+k)&0xFFFFFF; odo.part=m-k*1000.0; odo.at=g_cpu.icount; odo.kmh=vehicle_kmh(); }   /* the speed has changed */
static int clip(double v,int lo,int hi){ int i=(int)lround(v); return i<lo?lo:i>hi?hi:i; }
static void consumption(char*o,double v,int unit){ if(!(v>0)) strcpy(o,"---"); else snprintf(o,16,"%.1f",unit==0?v:unit==1?282.48/v:100/v); }   /* l/100 km; miles per imperial gallon; km/l */
/* the texts follow the three setting bytes the unit writes with its 15 frame (u0 u1 u2 in NOTES.md) */
static void text(int prop){
    char s[40]="---"; int u0=ike.units[0],u1=ike.units[1]; time_t t=(time_t)clock_now(); struct tm m; gmtime_r(&t,&m);
    switch(prop){
    case 1: if(u0&1) snprintf(s,sizeof s,"%2d:%02d%s",m.tm_hour%12?m.tm_hour%12:12,m.tm_min,m.tm_hour<12?"AM":"PM"); else snprintf(s,sizeof s,"%02d:%02d  ",m.tm_hour,m.tm_min); break;
    case 2: if(u0&1) snprintf(s,sizeof s,"%02d/%02d/%04d",m.tm_mon+1,m.tm_mday,m.tm_year+1900); else snprintf(s,sizeof s,"%02d.%02d.%04d",m.tm_mday,m.tm_mon+1,m.tm_year+1900); clk.day=clock_now()/86400; break;
    case 3: snprintf(s,sizeof s,"%+.1f",u0&2?ike.temp*1.8+32:ike.temp); break;
    case 4: consumption(s,ike.cons1,u1&3); break;
    case 5: consumption(s,ike.cons2,u1>>2&3); break;
    case 6: snprintf(s,sizeof s,"%.0f",u1&0x10?ike.range*0.621371:ike.range); break;
    case 7: if(ike.distance) snprintf(s,sizeof s,"%d",ike.distance); break;
    case 9: if(ike.limit) snprintf(s,sizeof s,"%d",ike.limit); break;
    case 10: snprintf(s,sizeof s,"%.1f",u0&0x10?ike.avg*0.621371:ike.avg); break; }
    u8 d[48]={0x24,(u8)prop,0}; int n=(int)strlen(s); memcpy(d+3,s,(size_t)n); send(0x80,LOC,d,n+3); }
static void ike_frame(int cmd,const u8*d,int n){
    switch(cmd){
    case 0x10: fx|=F_11; break;
    case 0x12: fx|=F_13; break;
    case 0x14: fx|=F_15; break;
    case 0x16: fx|=F_17; break;
    case 0x1D: fx|=F_19; break;
    case 0x15: if(n>=4){ if((d[0]&15)<9) ike.language=d[0]&15; memcpy(ike.units,d+1,3); fx|=F_15; txt|=0x47E; } break;   /* language or units changed in the unit */
    case 0x40: if(n<3||d[0]>31) break;
        txt|=1u<<d[0];
        if(d[0]==1){ int h=d[1]&0x7F; if(ike.units[0]&1) h=h%12+(d[1]&0x80?12:0);     /* 12 h: 1 to 12, bit 7 = PM */
            if(h<24&&d[2]<60) clock_set(clock_now()/86400*86400+h*3600+d[2]*60); }
        else if(d[0]==2&&n>=4){ int mo=d[2]&0x7F; struct tm m={.tm_mday=d[1],.tm_mon=mo-1,.tm_year=100+d[3]}; time_t t=timegm(&m);
            if(d[3]<100&&m.tm_mday==d[1]&&m.tm_mon==mo-1) clock_set((s64)t+clock_now()%86400); }
        else if(d[0]==7) ike.distance=d[1]<<8|d[2];
        else if(d[0]==9) ike.limit=d[1]<<8|d[2];
        break;
    case 0x41: if(n<2) break;
        if((d[1]&1)&&d[0]<32) txt|=1u<<d[0];
        if(d[1]&2) SEND(0x80,LOC,0x2A,0,0);                 /* no limit, code, timer or auxiliary heating is active */
        break; } }

/* ---- CD changer: its place on the disc is counted in instructions, so that asking for it changes nothing ---- */
#define CD_FAST  10                                         /* times normal speed, forward and back */
#define CD_SCAN  8                                          /* seconds of each track */
#define CD_AGAIN 2                                          /* so many seconds into a track, a step back goes to its start */
static int cd_rate(void){ return cd.play==C_PLAY?1:cd.play==C_FF?CD_FAST:cd.play==C_REW?-CD_FAST:0; }
static s64 cd_pos(void){ s64 p=cd.pos+cd_rate()*(s64)(g_cpu.icount-cd.at); return p<0?0:p; }
static void cd_note(void){ cd.pos=cd_pos(); cd.at=g_cpu.icount; }        /* before anything that changes the rate */
static void cd_due(void){ s64 r=cd_rate(),len=(s64)(cd.scan&&cd.length>CD_SCAN?CD_SCAN:cd.length)*(s64)g_cpu_hz; due[T_TRACK]=r>0?cd.at+(u64)((len>cd.pos?len-cd.pos:0)/r):~0ull; }
static void cd_disc(int n){ cd.disc=n; cd.track=1; cd.pos=0; }
static u32 cd_shuffle(void){ cd.seed^=cd.seed<<13; cd.seed^=cd.seed>>17; cd.seed^=cd.seed<<5; return cd.seed; }     /* the same order in every run */
static void cd_step(int way){
    int n=cd.tracks[cd.disc-1]; if(!n) return;
    if(way<0){ if(cd.pos<(s64)(CD_AGAIN*g_cpu_hz)&&cd.track>1) cd.track--; cd.pos=0; return; }      /* back to the start of the track first */
    if(cd.random&&n>1) cd.track=(cd.track+(int)(cd_shuffle()%(u32)(n-1)))%n+1;      /* any track but this one */
    else if(cd.track<n) cd.track++;
    else { int k=cd.disc; do k=k%6+1; while(!cd.tracks[k-1]); cd_disc(k); }
    cd.pos=0; }
static void cd_play(int how){                               /* everything but stop and pause needs a disc: the next one there is */
    if(how>=C_PLAY) for(int i=0;i<5&&!cd.tracks[cd.disc-1];i++) cd_disc(cd.disc%6+1);
    cd.play=how>=C_PLAY&&!cd.tracks[cd.disc-1]?C_STOP:how; }
static void cd_status(void){
    int mag=0; for(int i=0;i<6;i++) if(cd.tracks[i]) mag|=1<<i;
    int fn=cd.play==C_STOP?0x02:cd.play==C_PAUSE?0x0C:cd.scan?0x19:cd.random?0x29:0x09;
    SEND(0x18,0x68,0x39,(u8)(mag?cd.play:0x0A),(u8)fn,(u8)(!mag?0x10:cd.tracks[cd.disc-1]?0:8),(u8)mag,0,(u8)cd.disc,(u8)(cd.track/10<<4|cd.track%10)); }
static void cdc_frame(int cmd,const u8*d,int n){
    if(cmd!=0x38||n<1) return;
    int p=n>1?d[1]:0; cd_note();
    switch(d[0]){
    case 1: cd_play(C_STOP); break;
    case 2: if(cd.play) cd_play(C_PAUSE); break;
    case 3: cd_play(C_PLAY); break;
    case 4: cd_play(p?C_FF:C_REW); break;
    case 5: case 0x0A: cd_step((p!=0)==CDC_NEXT?1:-1); break;
    case 6: if(p>=1&&p<=6&&cd.tracks[p-1]) cd_disc(p); break;
    case 7: cd.scan=p!=0; break;
    case 8: cd.random=p!=0; break; }
    cd_due(); fx|=F_39; }                                   /* 00 = status; every request is answered */

/* ---- radio ---- */
static int rd_can(int s){ return s==S_CD?rd.drive>0:s==S_CDC?ch.seen||(have&CDC):s==S_TAPE?rd.tape:1; }
static void rd_select(int s){ rd.src=s; if(s<=S_AM) rd.band=s; rd_claim=1; }
static void rd_mode(void){                                  /* tuner, tape, drive in the radio, changer, tuner; what is not there is left out */
    for(int s=rd.src<=S_AM?S_TAPE:rd.src+1;s<=S_CDC;s++) if(rd_can(s)){ rd_select(s); return; }
    rd_select(rd.band); }
static int *rd_freq(void){ return rd.src==S_AM?&rd.am:&rd.fm; }
static int *rd_set(void){ return rd.src==S_AM?rd.amset:rd.fmset; }
static void rd_seek(int way){                               /* the stations there are: the presets of the band */
    int f=*rd_freq(),best=0,wrap=0; const int*s=rd_set();
    for(int i=0;i<6;i++){ int v=s[i]; if((v-f)*way>0&&(!best||(v-best)*way<0)) best=v; if(!wrap||(v-wrap)*way<0) wrap=v; }
    *rd_freq()=best?best:wrap; }
static const u8 deck_code[7]={0x82,0x86,0x87,0x83,0x84,0x88,0x80};     /* in the order of D_STOP .. D_FAULT */
/* The title. For the unit's software: layout in bits 7-5 of the first byte; 07 .. 08 is hidden, 03 .. 04 highlighted; "CD d-tt" is read as disc and
 * track; tape titles are cut to 7 characters. The state numbers of tape and changer are only stored there. */
static int rd_title(u8*o){
    char s[40]; int a,b=0x20;
    if(rd.src<=S_AM){ int f=*rd_freq(),am=rd.src==S_AM; char n[16],k[8]="    "; for(int i=5;i>=0;i--) if(rd_set()[i]==f) snprintf(k,sizeof k,"-%d- ",i+1);
        if(am) snprintf(n,sizeof n,"%d",f); else snprintf(n,sizeof n,"%d.%d",f/10,f%10);
        a=TITLE_TUNER; snprintf(s,sizeof s,"\a%s\b%s \003%5s\004",k,am?"AM":"FM",n); }
    else if(rd.src==S_CD){ a=TITLE_CD; b=0x10; if(rd.drive==2) snprintf(s,sizeof s,"TRACK %d",rd.track); else strcpy(s,"NO DISK"); }
    else if(rd.src==S_TAPE){ a=deck_code[rd.deck]|(rd.side==2?0x10:0); if(rd.deck==D_DIRTY) strcpy(s,"CLEAN"); else if(rd.deck==D_FAULT) strcpy(s,"TAPE ER"); else snprintf(s,sizeof s,"TAPE %d",rd.side); }
    else { int fn=ch.fn&0x7F; const char*w=0;
        if((ch.er&0x10)||ch.st==0x0A){ a=0xC1; w="NO MAGAZINE"; } else if(ch.st==9){ a=0xC3; w="CD CHECK"; }
        else if(!ch.mag||(ch.er&8)){ a=0xC2; w="NO DISK"; }
        else a=ch.st==3?0xC5:ch.st==4?0xC6:fn==0x19?0xC7:fn==0x29?0xC8:0xC4;
        if(w) strcpy(s,w); else snprintf(s,sizeof s,"CD %d-%02d",ch.disc%10,ch.track%100); }
    int n=(int)strlen(s),k=0; o[0]=0x23; o[1]=(u8)a; o[2]=(u8)b; memcpy(o+3,s,(size_t)n);
    for(int i=0;i<n;i++) if((u8)s[i]>=32) rd_text[k++]=s[i];
    rd_text[k]=0; return n+3; }
/* compare what the radio is to do with what it has told the others, and say the difference. Without ignition it is off and comes back later */
static void rd_sync(void){
    if(!(have&RAD)) return;
    if(!rd_can(rd.src)) rd.src=rd.band;
    int on=rd.power&&g_ign,src=rd.src; u8 t[64];
    if(on!=rd_on||(on&&(src!=rd_src||rd_claim))){           /* after MENU the unit shows a title only when a 46 01 came before it */
        if(rd_on&&rd_src==S_CDC&&!(on&&src==S_CDC)) SEND(0x68,0x18,0x38,1,0);  /* the changer stops when the source is left */
        SEND(0x68,GT,0x46,on?RAD_CLAIM:RAD_OFF);
        if(on&&src==S_CDC){ ch.known=0; SEND(0x68,0x18,0x38,0,0); SEND(0x68,0x18,0x38,3,0); }
        rd_on=on; rd_src=src; rd_force=on; rd_band=-1; }
    rd_claim=0;
    if(!on){ rd_text[0]=0; return; }
    if(src==S_CDC&&!ch.known) return;                       /* the changer's answer brings the title */
    int n=rd_title(t); if(!rd_force&&n==rd_lastn&&!memcmp(t,rd_last,(size_t)n)) return;
    rd_force=0; rd_lastn=n; memcpy(rd_last,t,(size_t)n);
    if(src<=S_AM&&rd_band!=src){ rd_band=src; SEND(0x68,GT,0x21,0x43,(src==S_AM?BAND_AM:BAND_FM)<<5,0); }      /* an FM title alone does not take the unit back from MW */
    send(0x68,GT,t,n); }
static void rd_changer(int cmd,int p){ SEND(0x68,0x18,0x38,(u8)cmd,(u8)p); }
/* Keys of the board monitor: bits 7-6 press, held (sent after a second), released. A short press of a preset or an arrow
 * acts at the release, a long one when it is held. */
static void rd_key(int code){
    static const u8 pre[6]={0x11,0x01,0x12,0x02,0x13,0x03}; int k=code&0x3F,p=0,arrow=k==0x00?1:k==0x10?-1:0;
    for(int i=0;i<6;i++) if(pre[i]==k) p=i+1;
    if(!(code&0xC0)){
        rd_held=rd_pend=-1;
        if(k==0x06){ if(g_ign) rd.power=!rd.power; return; }
        if(!rd_on) return;
        if(p||arrow) rd_pend=k;
        else if(k==0x31) rd_select(S_FM); else if(k==0x21) rd_select(S_AM); else if(k==0x23||k==0x33) rd_mode();
        else if(k==0x14&&rd.src==S_TAPE){ rd.side=3-rd.side; rd.deck=D_PLAY; }
        else if(k==0x24){ if(rd.src==S_TAPE) rd.tape=0; else if(rd.src==S_CD&&rd.drive==2) rd.drive=1; }
        return; }
    if(!rd_on) return;
    if(!(code&0x80)){ if(k!=rd_pend) return;
        rd_pend=-1; rd_held=k;
        if(p&&rd.src<=S_AM){ rd_set()[p-1]=*rd_freq(); rd_force=1; }
        else if(arrow&&rd.src==S_CDC) rd_changer(4,arrow>0); else if(arrow&&rd.src==S_TAPE) rd.deck=arrow>0?D_WIND:D_REWIND;
        return; }
    if(k==rd_held){ rd_held=-1; if(arrow&&rd.src==S_CDC) rd_changer(3,0); else if(arrow&&rd.src==S_TAPE) rd.deck=D_PLAY; return; }
    if(k!=rd_pend) return;
    rd_pend=-1;
    if(rd.src<=S_AM){ if(p){ *rd_freq()=rd_set()[p-1]; rd_force=1; } else rd_seek(arrow); }
    else if(rd.src==S_CDC){ if(p) rd_changer(6,p); else rd_changer(0x0A,arrow>0?CDC_NEXT:!CDC_NEXT); }
    else if(rd.src==S_CD){ if(arrow&&rd.drive==2) rd.track=(rd.track-1+arrow+CD_TRACKS)%CD_TRACKS+1; }
    else if(arrow) rd.deck=rd.deck==D_PLAY?(arrow>0?D_WIND:D_REWIND):D_PLAY; }
static void rad_frame(int src,int cmd,const u8*d,int n){
    if(cmd==0x48&&n>=1) rd_key(d[0]);
    else if(cmd==0x32&&n>=1) rd.volume=clip(rd.volume+(d[0]&1?1:-1)*(d[0]>>4),0,MAX_VOLUME);
    else if(cmd==0x39&&src==0x18&&n>=7){ ch.known=1; ch.st=d[0]; ch.fn=d[1]; ch.er=d[2]; ch.mag=d[3]; ch.disc=d[5]; ch.track=(d[6]>>4)*10+(d[6]&15); }
    else if(cmd==0x45&&src==GT&&n>=1){ if((d[0]&1)&&!(rd_gt&1)) SEND(0x68,GT,0x46,RAD_ANSWER); rd_gt=d[0]; } }

/* ---- body, lights, park distance ---- */
/* 0C, carry out: the codes depend on the version. Whether a further byte switches off is a guess: a 00 there does nothing */
static void gm_frame(int cmd,const u8*d,int n){
    if(cmd==0x79){ fx|=F_7A; return; }
    if(cmd!=0x0C||n<1) return;
    int c=d[0]; if(gm.type){ if(c||n<2||(n>2&&!d[2])) return; c=d[1]; } else if(n>1&&!d[1]) return;
    static const struct { u8 type,code; char act; } t[]={{0,0x03,'t'},{0,0x06,'b'},{0,0x37,'u'},{0,0x45,'u'},{0,0x4F,'l'},{1,0x0B,'t'},{1,0x88,'l'},
        {2,0x14,'t'},{2,0x40,'l'},{2,0x41,'l'},{2,0x42,'u'},{2,0x43,'u'},{2,0x90,'l'}};
    for(size_t i=0;i<sizeof t/sizeof*t;i++) if(t[i].type==gm.type&&t[i].code==c){
        if(t[i].act=='b') gm.boot=gm.released=1; else gm.lock=t[i].act=='l'||(t[i].act=='t'&&!gm.lock);
        fx|=F_7A; } }
static void lcm_frame(int src,int cmd){
    if(cmd==0x5A) fx|=F_5B;
    else if(cmd==0x0B&&src==DIA){ u8 r[27]={0xA0}; r[10]=(u8)clip(lc.volts*255/18,0,255); send(0xD0,src,r,27); }
    else if(cmd==0x53){ const char*v=lc.chassis; int k=clip(odo_now()/100.0,0,0xFFFF);
        u8 r[14]={0x54,(u8)v[0],(u8)v[1],(u8)((v[2]-'0')<<4|(v[3]-'0')),(u8)((v[4]-'0')<<4|(v[5]-'0')),(u8)((v[6]-'0')<<4),(u8)(k>>8),(u8)k,0x40,0,0,0,(u8)(lc.service>>8),(u8)lc.service};
        send(0xD0,src,r,14); } }
static void pdc_frame(int src,int cmd){
    static const u8 order[8]={4,7,5,6,0,3,1,2};             /* rear left, right, centre left, centre right, then the front in the same way */
    if(cmd!=0x1B||!(pd.on||pd.always)) return;
    u8 r[11]={0xA0,0}; for(int i=0;i<8;i++) r[2+i]=(u8)pd.cm[order[i]];
    r[10]=(u8)pd.on; send(0x60,src,r,11); }

/* ---- telephone: it draws its own screens on the unit, which tells with 31 frames what the driver chose there ---- */
static const struct { const char*name,*number; } book[]={{"Ann Example","01632960101"},{"Ben Nobody","01632960114"},{"Carla Sample","01632960127"},{"Dan Testcase","01632960133"},{"Eve Madeup","01632960142"},
    {"Fred Fiction","01632960158"},{"Gwen Mockup","01632960166"},{"Hugo Dummy","01632960175"},{"Iris Invented","01632960189"},{"Jack Pretend","01632960190"}};     /* 01632 960 is kept free for fiction. The unit takes 14 characters of a name */
#define NBOOK ((int)(sizeof book/sizeof*book))
static const u8 top8[]={5,0,8,2};
static const struct { int from; const char*line[2]; } mail[]={{6,{"The lighthouse opens at eight.","Bring the blue umbrella."}},{1,{"This message is only a test.",""}}};
#define NMAIL ((int)(sizeof mail/sizeof*mail))
enum { V_NONE, V_DIAL, V_DIR, V_TOP, V_INFO, V_PIN, V_LIST, V_MSG, V_SOS };
static const char*const view_name[]={"none","dial","directory","top8","info","pin","messages","message","emergency"};
static char tl_last[5][21]={"01632960175","01632960133"};       /* numbers called, the newest first */
static int tl_view,tl_page,tl_msg,tl_pos,tl_quick,tl_wrong,tl_len; static char tl_pin[9];     /* screen drawn last, page of the directory, message, places in tl_last and top8 from 1 on, a wrong PIN, seconds of the last call */
static int tl_was,tl_st=-1,tl_mail,tl_sig,tl_sec; static char tl_title[24],tl_win[24]; static u64 tl_at;   /* what the unit was told: state of the call, 2C, message, signal, second, texts; when that state began */
static void tl_text(const u8*h,int k,const char*s){ u8 d[48]; memcpy(d,h,(size_t)k); for(;*s&&k<40;s++) d[k++]=(u8)(*s=='_'?' ':*s); send(0xC8,GT,d,k); }
#define TEXT(s,...) do{ const u8 h_[]={__VA_ARGS__}; tl_text(h_,(int)sizeof h_,s); }while(0)
static void tl_choose(const char*number){                   /* with the name the directory has for it */
    if(number!=tl.number) snprintf(tl.number,sizeof tl.number,"%s",number);
    tl.name[0]=0; for(int i=0;i<NBOOK;i++) if(!strcmp(book[i].number,tl.number)) snprintf(tl.name,sizeof tl.name,"%s",book[i].name);
    for(char*c=tl.name;*c;c++) if(*c==' ') *c='_'; }
static void tl_names(int layout,const u8*at,int n){         /* two in a frame. Third byte: bit 5 clears, bit 6 = more to come */
    static const u8 place[4]={0x00,0x04,0x10,0x14}; char s[40];
    for(int i=0;i<n;i+=2){ snprintf(s,sizeof s,"\006%s%s%s",book[at[i]].name,i+1<n?"\006":"",i+1<n?book[at[i+1]].name:"");
        TEXT(s,0x21,(u8)layout,1,(u8)(place[i/2]|(i?0:0x20)|(i+2<n?0x40:0))); } }
static void tl_page_text(const char*title,const char*from,const char*a,const char*b,const char*button){
    TEXT(from,0x21,0xF1,0,0x60); if(*a) TEXT(a,0x21,0xF1,0,0x41); if(*b) TEXT(b,0x21,0xF1,0,0x42);
    TEXT("\001",0x21,0xF1,0,0x50); if(*button) TEXT(button,0x21,0xF1,0,0x51); TEXT(title,0xA5,0xF1,1,0); }      /* 50: the return arrow; the A5 with the title shows the page */
static void tl_show(int view){
    tl_view=view; tl_title[0]=0; tl_pos=0; u8 at[8]; int n=0;
    switch(view){
    case V_DIAL: SEND(0xC8,GT,0x21,0x42,2,0x20); if(!tl.number[0]) TEXT("",0x23,0x61,0x20); break;
    case V_DIR: while(n<8&&tl_page*8+n<NBOOK){ at[n]=(u8)(tl_page*8+n); n++; } tl_names(0x43,at,n); break;
    case V_TOP: tl_names(0x80,top8,(int)sizeof top8); break;
    case V_INFO: tl_sig=tl_sec=-1; break;                   /* tl_sync() writes the fields, and the PIN */
    case V_PIN: tl_pin[0]=0; tl_wrong=0; break;
    case V_LIST: tl.sms=0; for(int i=0;i<NMAIL;i++) TEXT(book[mail[i].from].name,0x21,0xF0,0,(u8)(0x40|(i?0:0x20)|i)); TEXT("\001",0x21,0xF0,0,0x50); TEXT("SMS",0xA5,0xF0,1,0); break;
    case V_MSG: tl_page_text("SMS",book[mail[tl_msg].from].name,mail[tl_msg].line[0],mail[tl_msg].line[1],"Call"); break;
    case V_SOS: tl_page_text("EMERGENCY","No emergency call is made:","this telephone is simulated.","",""); break; } }
static void tl_home(void){ tl_show(tl.lock?V_PIN:V_DIAL); }
/* the same as rd_sync(). The unit opens its call window by itself when bit 2 of 2C comes on, and takes texts 81 and 82 into it as long as it is on */
static void tl_sync(void){
    if(!(have&TEL)) return;
    int on=tl.power&&g_ign; char s[24];
    if(!on) tl_view=V_NONE;
    if(!on||tl.lock||!tl.signal||(tl.call==P_DIAL&&!tl.number[0])) tl.call=P_FREE;
    if(on&&tl.lock&&tl_view!=V_NONE&&tl_view!=V_PIN&&tl_view!=V_SOS) tl_show(V_PIN);
    if(tl_quick&&(!on||tl.lock||tl.call)){ tl_quick=0; SEND(0xC8,0x80,0x23,0x40,0x20); }
    if(tl.call!=tl_was){
        if(tl_was==P_TALK) tl_len=(int)((g_cpu.icount-tl_at)/g_cpu_hz);
        if(tl.call==P_DIAL&&strcmp(tl_last[0],tl.number)){ memmove(tl_last[1],tl_last[0],sizeof tl_last-sizeof*tl_last); strcpy(tl_last[0],tl.number); }
        if(tl.call==P_FREE) tl_choose("");
        tl_was=tl.call; tl_at=g_cpu.icount; tl_win[0]=0; }
    int busy=tl.call==P_DIAL||tl.call==P_TALK,opening=tl.call==P_DIAL||tl.call==P_RING;
    int st=!on?0:0x10|(tl.call&&tl.handsfree?1:0)|(opening?4:0)|(busy?0x20:0)|(tl.signal?0:0x80);
    if(st!=tl_st){ tl_st=st; SEND(0xC8,DISP,0x2C,(u8)st); }
    if((on&&tl.sms)!=tl_mail){ tl_mail=on&&tl.sms; SEND(0xC8,DISP,0xA6,0,(u8)tl_mail); }
    if(opening){ const char*w=tl.name[0]?tl.name:tl.number[0]?tl.number:"No number"; if(strcmp(w,tl_win)){ strcpy(tl_win,w); TEXT(w,0x23,(u8)(tl.name[0]?0x81:0x82),0x20); } }
    if(tl_view==V_PIN){ int i=0; for(;tl_pin[i];i++) s[i]='*'; s[i]=0; if(!i) strcpy(s,tl_wrong?"WRONG PIN":"ENTER PIN"); }
    else strcpy(s,tl_view==V_DIAL&&!tl.call?tl.number:tl.name[0]?tl.name:tl.number);
    int a=tl_view==V_PIN?0x05:tl_view==V_DIAL?0x63:tl_view==V_DIR?0x52:tl_view==V_TOP&&!opening?0x81:0;
    if(a&&strcmp(s,tl_title)){ strcpy(tl_title,s); if(s[0]) TEXT(s,0x23,(u8)a,0); else TEXT("",0x23,(u8)(a==0x63?0x61:a==0x81?0x80:a),0x20); }
    due[T_TEL]=tl.call==P_DIAL?tl_at+sec(TEL_ANSWER):~0ull;
    if(tl_view==V_INFO){                                    /* six boxes; how many are full is one character: b8 none, 5f one, b7 two ... b3 six */
        static const u8 bar[7]={0xB8,0x5F,0xB7,0xB6,0xB5,0xB4,0xB3}; int k=tl.call==P_TALK?(int)((g_cpu.icount-tl_at)/g_cpu_hz):tl_len;
        if(tl.signal!=tl_sig){ tl_sig=tl.signal; SEND(0xC8,GT,0x24,0x91,0,bar[tl_sig],'Z','Z','Z','Z','Z'); }
        if(k!=tl_sec){ snprintf(s,sizeof s,"%3d",k/60%1000); if(tl_sec<0||k/60!=tl_sec/60) TEXT(s,0x24,0x96,0); snprintf(s,sizeof s,"%2d",k%60); TEXT(s,0x24,0x97,0); tl_sec=k; }
        if(tl.call==P_TALK) due[T_TEL]=tl_at+(u64)(k+1)*g_cpu_hz; } }
static void tl_key(void){                                   /* the TEL key, and the telephone symbol of the unit's screens */
    if(!tl.power||!g_ign) return;
    if(tl.call==P_RING) tl.call=P_TALK; else if(tl.call) tl.call=P_FREE;
    else if(!tl.lock&&tl.number[0]&&(tl_view!=V_NONE||tl_quick)) tl.call=P_DIAL; else if(tl_view!=V_DIAL) tl_home(); }
static void tl_choice(int layout,int kind,int c){           /* 31: bits 5 and 6 of the last byte: held, released */
    if(c==0x2A&&kind==2){ if(tl_view==V_PIN) tl_pin[0]=0; else if(!tl.call) tl_choose(""); }     /* the arrow that deletes, held: all */
    if((c&0x60)||!tl.power||!g_ign) return;
    if(layout==0xF0){ if(c==0x10) tl_home(); else if(c<NMAIL){ tl_msg=c; tl_show(V_MSG); } return; }
    if(layout==0xF1){ if(c==0x10){ if(tl_view==V_MSG) tl_show(V_LIST); else tl_home(); } else if(c==0x11&&!tl.call){ tl_choose(book[mail[tl_msg].from].number); tl.call=P_DIAL; } return; }
    switch(kind){
    case 0: if(tl_view==V_DIR){ int last=(NBOOK-1)/8; tl_page+=c==0x0D?1:-1; if(tl_page<0) tl_page=last; else if(tl_page>last) tl_page=0; tl_show(V_DIR); return; }
        if(tl.call) return;                                 /* last numbers: 0D opens them and goes to an older one */
        tl_pos+=c==0x0D?1:-1; if(tl_pos<1) tl_pos=1; if(tl_pos>5||!tl_last[tl_pos-1][0]) tl_pos--;
        if(tl_pos) tl_choose(tl_last[tl_pos-1]);
        return;
    case 1: { int i=(c>>4)*4+(c&15)/2; if(tl.call) return;  /* 00 02 04 06 left, 10 12 14 16 right */
        if(layout==0x80){ if(i<(int)sizeof top8) tl_choose(book[top8[i]].number); } else if((i+=tl_page*8)<NBOOK) tl_choose(book[i].number);
        return; }
    case 2: { char*t=tl_view==V_PIN?tl_pin:tl.number; size_t n=strlen(t),max=tl_view==V_PIN?8:20; if(tl.call) return;
        if(tl_view==V_PIN&&c==0x1B){ tl_wrong=strcmp(tl_pin,TEL_PIN)!=0; tl_pin[0]=0; if(!tl_wrong){ tl.lock=0; tl_home(); } return; }
        if(c==0x0A){ if(n) t[n-1]=0; } else if(n<max){ t[n]=c==0x1A?'*':c==0x1B?'#':(char)('0'+c%10); t[n+1]=0; }
        if(t==tl.number) tl_choose(t);
        return; }
    case 5: tl_show(V_SOS); return;
    case 7: if(c==0x1E) tl_home(); else if(c==0x1F){ tl_page=0; tl_show(V_DIR); } else if(c==0x1D) tl_show(V_LIST); return;
    case 8: tl_show(V_INFO); return; } }
static void tel_frame(int src,int cmd,const u8*d,int n){
    if(cmd==0x48&&n>=1){ if(d[0]==0x08) tl_key(); else if(d[0]==0x34) tl_view=V_NONE,tl_quick=0; }          /* MENU takes its screens away */
    else if(cmd==0x20&&src==GT&&n>=2&&d[0]==2){             /* "Telephone" in the main menu and "TOP-8" in the telephone's own send the same */
        if(!tl.power) TEXT("TELEPHONE OFF",0x23,0,0); else if(tl_view==V_DIAL&&!tl.lock) tl_show(V_TOP); else tl_home(); }
    else if(cmd==0x31&&src==GT&&n>=3) tl_choice(d[0],d[1],d[2]);
    else if(cmd==0x3B&&src==MFL&&n>=1&&tl.power&&g_ign&&!tl.lock){      /* wheel: 80 telephone, 01 and 08 next and previous number of TOP-8, 40 and 00 it works the telephone or the radio */
        int c=d[0],m=(int)sizeof top8; if(c==0x80) tl_key();
        else if((c==1||c==8)&&!tl.call){                    /* written for the cluster; the unit reads along and opens its page "SPEED DIAL" */
            char s[32]; tl_quick=(c==1?tl_quick:tl_quick?tl_quick-2+m:m-1)%m+1; tl_choose(book[top8[tl_quick-1]].number);
            int k=snprintf(s,sizeof s,"\x23\x42 TEL%d-%s",tl_quick,book[top8[tl_quick-1]].name); send(0xC8,0x80,(const u8*)s,k); }
        else if(c==0&&tl_quick){ tl_quick=0; SEND(0xC8,0x80,0x23,0x40,0x20); } }
    else if(cmd==0x2D&&src==GT&&n>=3&&!tl.call&&n<23){ char s[24]={0}; memcpy(s,d+2,(size_t)(n-2)); if(strspn(s,"0123456789*#+")==(size_t)(n-2)){ tl_choose(s); tl.call=P_DIAL; } }
    else if(cmd==0xA9&&src==NAV&&n>=1&&tl.power){           /* asked every 10 s until answered. 04: country and network, those of a test network */
        if(d[0]==3) SEND(0xC8,NAV,0xA9,4,'0','0','0','0','1','0','1'); else if(d[0]==0x0A) SEND(0xC8,NAV,0xA9,0x0B,'0','0',0); } }

/* ---- all together ---- */
static void present(int i,int announce){ int a=mod[i].addr; SEND(a,a==0x80&&announce?GLO:LOC,0x02,(u8)(announce|(a==0xF0&&g_wide?0x30:0))); }
static void flush(void){
    u32 f=fx,t=txt; fx=txt=0;
    if(have&IKE){ int k=odo_now(),u=ike.cluster<<4|ike.language;
        if(f&F_11) SEND(0x80,GLO,0x11,(u8)g_ign);
        if(f&F_15) SEND(0x80,GLO,0x15,(u8)u,ike.units[0],ike.units[1],ike.units[2]);
        if(f&F_13) SEND(0x80,GLO,0x13,(u8)ike.handbrake,(u8)(gear_code[ike.gear]|(ike.rpm>0)),0);
        if(f&F_18) SEND(0x80,GLO,0x18,(u8)clip(fabs(vehicle_kmh())/2,0,254),(u8)clip(ike.rpm/100.0,0,255));
        if(f&F_19) SEND(0x80,GLO,0x19,(u8)clip(ike.temp,-128,127),(u8)ike.coolant,0);
        if(f&F_17) SEND(0x80,GLO,0x17,(u8)k,(u8)(k>>8),(u8)(k>>16),0,0,0,0);
        for(int i=0;i<32;i++) if(t>>i&1) text(i); }
    if((f&F_02)&&(have&BMBT)) present(0,1);
    if((f&F_7A)&&(have&GM)){ int a=(1+gm.lock)<<4|(gm.cabin?0x40:0),b=(gm.roof?0x10:0)|(gm.boot?0x20:0)|(gm.bonnet?0x40:0)|(gm.released?0x80:0);
        for(int i=0;i<4;i++){ if(gm.door[i]) a|=1<<i; if(gm.window[i]) b|=1<<i; }
        SEND(0x00,GLO,0x7A,(u8)a,(u8)b); }
    if(have&LCM){
        if(f&F_5B){ int v=0; for(int i=0;i<8;i++) if(lc.lamp[i]) v|=1<<i; SEND(0xD0,GLO,0x5B,(u8)v,(u8)lc.fault,0,0); }
        if(f&F_5C) SEND(0xD0,GLO,0x5C,(u8)(lc.lamp[0]?lc.dimmer:0xFF),0); }
    if((f&F_07)&&(have&PDC)) SEND(0x60,GLO,0x07,(u8)pd.on);
    if((f&F_59)&&(have&RLS)) SEND(0xE8,0xD0,0x59,(u8)(rl.daylight<<4|(rl.fault?2:0)|(rl.headlights?1:0)),(u8)rl.cause);
    if((f&F_39)&&(have&CDC)) cd_status(); }
static void sync(void){                                     /* after everything that may have changed something */
    if(!started){ fx=txt=0; return; }
    if(g_ign!=ign_seen){
        if(g_ign){ fx|=F_15; if(!ign_seen) for(int i=0;i<=T_MINUTE;i++) due[i]=0;
            due[T_SPEED]=0; due[T_IGN]=g_cpu.icount+sec(10); }     /* the switch itself has sent the 11 */
        else for(int i=0;i<=T_MINUTE;i++) due[i]=~0ull;
        if(g_ign<3) ike.rpm=0;
        ign_seen=g_ign; }
    flush(); rd_sync(); tl_sync();
    next=~0ull; for(int i=0;i<T_N;i++) if(due[i]<next) next=due[i]; }
u64 mods_next(void){ return next; }
void mods_poll(void){
    u64 now=g_cpu.icount; if(now<next) return;
    #define DUE(t,s) (now>=due[t]&&(due[t]=now+sec(s),1))
    if(DUE(T_SPEED,ike.rpm||vehicle_kmh()!=0?1:5)) fx|=F_18;
    if(DUE(T_IGN,10)) fx|=F_11;
    if(DUE(T_TEMPS,15)) fx|=F_19;
    if(DUE(T_SENSORS,10)) fx|=F_13;
    if(DUE(T_LIGHTS,10)) fx|=F_5B;
    if(DUE(T_MINUTE,60)){ s64 t=clock_now(); txt|=1<<1|1<<3; if(t/86400!=clk.day) txt|=1<<2;       /* time and temperature every minute, the date once a day */
        due[T_MINUTE]=clk.at+(u64)((t/60+1)*60-clk.base)*g_cpu_hz; }
    #undef DUE
    if(now>=due[T_TEL]&&tl.call==P_DIAL) tl.call=P_TALK;
    if(now>=due[T_TRACK]){ cd_note(); cd_step(1); cd_due(); fx|=F_39; }
    sync(); }
/* every frame on the I-Bus: complete ones of the unit, and at their start those of the modules, of scripts and of other programs */
void mods_frame(int from_fw,const u8*b,int k){
    if(!given||ibus_frame(b,k)!=k) return;                  /* a damaged frame of a script: nobody takes it */
    int src=b[0],dst=b[2],cmd=b[3],n=k-5; const u8*d=b+4;
    if(from_fw&&!started){ started=1; for(int i=0;i<NMOD;i++) if(have>>i&1) present(i,1); if(g_ign) fx|=F_11; }
    if(src==GT&&cmd==0x02){ rd_gt=0; rd_force=1; rd_band=-1; }       /* the unit has started (again): it knows no title */
    if(src==GT&&cmd==0x02&&n&&(d[0]&1)){ tl_st=-1; tl_mail=0; tl_view=V_NONE; tl_quick=0; tl_win[0]=0; }
    if(src==0x18&&cmd==0x02) ch.seen=1;
    for(int i=0;i<NMOD;i++) if((have>>i&1)&&(dst==mod[i].addr||(1<<i==TEL&&dst==LOC&&(cmd==0x20||cmd==0x48)))&&src!=mod[i].addr){
        if(cmd==0x01){ present(i,0); continue; }
        switch(1<<i){
        case IKE: ike_frame(cmd,d,n); break; case RAD: rad_frame(src,cmd,d,n); break; case CDC: cdc_frame(cmd,d,n); break;
        case GM: gm_frame(cmd,d,n); break; case LCM: lcm_frame(src,cmd); break; case PDC: pdc_frame(src,cmd); break;
        case RLS: if(cmd==0x56) fx|=F_59; break; case TEL: tel_frame(src,cmd,d,n); break; } }
    sync(); }
void mods_speed(double kmh,int tell){                       /* V and the track player: the engine runs, and the gear fits the direction */
    odo_note(); if(!given) return;
    double a=fabs(kmh); ike.rpm=g_ign<3?0:clip(a*35,700,8000); ike.handbrake=0;
    if(kmh<0) ike.gear=1; else if(kmh>0&&(ike.gear<3||ike.gear==10)) ike.gear=3;
    if(!tell) return;                                       /* between two frames of the track player only odometer, engine and gear follow */
    if(g_ign) due[T_SPEED]=g_cpu.icount+sec(1);
    fx|=F_13|F_18; sync(); }
void mods_ignition(void){ if(given) sync(); }
int mods_on(void){ return given; }

/* ---- the names: one table for J, for the status and for a restart ---- */
enum { K_INT, K_WORD, K_REAL, K_TENTH, K_KM, K_CLOCK, K_DATE, K_TIME, K_UNITS, K_CHASSIS, K_TEXT };        /* from K_CLOCK on, and K_WORD: text in the status; K_TIME is a number */
typedef struct { const char*name; int kind; void*p; double lo,hi; const char*words; int m; u32 fx,txt; } Par;
#define ON(name,v,m,f) {name,K_INT,&v,0,1,0,m,f,0}
#define NUM(name,v,lo,hi,m,f,t) {name,K_INT,&v,lo,hi,0,m,f,t}
#define REAL(name,v,lo,hi,m,f,t) {name,K_REAL,&v,lo,hi,0,m,f,t}
#define WORD(name,v,w,m,f) {name,K_WORD,&v,0,0,w,m,f,0}
#define FMP(n) {"radio.fm" #n,K_TENTH,&rd.fmset[n-1],87.5,108,0,RAD,0,0}
#define AMP(n) {"radio.am" #n,K_INT,&rd.amset[n-1],531,1602,0,RAD,0,0}
#define SLOT(n) {"cdc.tracks" #n,K_INT,&cd.tracks[n-1],0,99,0,CDC,F_39,0}
static const Par par[]={                                    /* what a later line depends on comes first */
    WORD("gear",ike.gear,"p r n d 1 2 3 4 5 6 none",IKE,F_13), ON("ike.handbrake",ike.handbrake,IKE,F_13), NUM("ike.rpm",ike.rpm,0,8000,IKE,F_13|F_18,0),
    REAL("ike.temp",ike.temp,-50,80,IKE,F_19,1<<3), NUM("ike.coolant",ike.coolant,0,127,IKE,F_19,0), {"ike.km",K_KM,0,0,0xFFFFFF,0,IKE,F_17,0},
    {"ike.date",K_DATE,0,0,0,0,IKE,0,1<<2}, {"ike.clock",K_CLOCK,0,0,0,0,IKE,0,1<<1},
    REAL("ike.cons1",ike.cons1,0,99.9,IKE,0,1<<4), REAL("ike.cons2",ike.cons2,0,99.9,IKE,0,1<<5), NUM("ike.range",ike.range,0,9999,IKE,0,1<<6), REAL("ike.avg",ike.avg,0,300,IKE,0,1<<10),
    NUM("ike.distance",ike.distance,0,65535,IKE,0,1<<7), NUM("ike.limit",ike.limit,0,65535,IKE,0,1<<9),
    WORD("ike.language",ike.language,"de gb us it es jp fr ca au",IKE,F_15), {"ike.units",K_UNITS,0,0,0,0,IKE,F_15,0x47E}, NUM("ike.cluster",ike.cluster,0,15,IKE,F_15,0),
    WORD("bmbt.monitor",g_wide,"4:3 16:9",BMBT,F_02),
    ON("radio.power",rd.power,RAD,0), WORD("radio.band",rd.band,"fm am",RAD,0), {"radio.fm",K_TENTH,&rd.fm,87.5,108,0,RAD,0,0}, NUM("radio.am",rd.am,531,1602,RAD,0,0),
    FMP(1),FMP(2),FMP(3),FMP(4),FMP(5),FMP(6), AMP(1),AMP(2),AMP(3),AMP(4),AMP(5),AMP(6), NUM("radio.volume",rd.volume,0,MAX_VOLUME,RAD,0,0),
    WORD("radio.drive",rd.drive,"none empty disc",RAD,0), NUM("radio.track",rd.track,1,CD_TRACKS,RAD,0,0),
    ON("radio.tape",rd.tape,RAD,0), NUM("radio.side",rd.side,1,2,RAD,0,0), WORD("radio.deck",rd.deck,"stop play back wind rewind dirty fault",RAD,0),
    WORD("radio.source",rd.src,"fm am tape cd cdc",RAD,0),
    SLOT(1),SLOT(2),SLOT(3),SLOT(4),SLOT(5),SLOT(6), NUM("cdc.length",cd.length,1,5999,CDC,0,0), NUM("cdc.disc",cd.disc,1,6,CDC,F_39,0), NUM("cdc.track",cd.track,1,99,CDC,F_39,0),
    {"cdc.time",K_TIME,0,0,5999,0,CDC,0,0}, ON("cdc.random",cd.random,CDC,F_39), ON("cdc.scan",cd.scan,CDC,F_39), WORD("cdc.state",cd.play,"stop pause play ff rew",CDC,F_39),
    ON("door.fl",gm.door[0],GM,F_7A), ON("door.fr",gm.door[1],GM,F_7A), ON("door.rl",gm.door[3],GM,F_7A), ON("door.rr",gm.door[2],GM,F_7A),
    ON("window.fl",gm.window[0],GM,F_7A), ON("window.fr",gm.window[1],GM,F_7A), ON("window.rl",gm.window[3],GM,F_7A), ON("window.rr",gm.window[2],GM,F_7A),
    ON("gm.sunroof",gm.roof,GM,F_7A), ON("gm.boot",gm.boot,GM,F_7A), ON("gm.bonnet",gm.bonnet,GM,F_7A), ON("gm.lamp",gm.cabin,GM,F_7A),
    WORD("gm.lock",gm.lock,"open locked double",GM,F_7A), WORD("gm.type",gm.type,"zke5 zke3gm1 zke3gm5",GM,0),
    ON("lamp.park",lc.lamp[0],LCM,F_5B|F_5C), ON("lamp.low",lc.lamp[1],LCM,F_5B), ON("lamp.high",lc.lamp[2],LCM,F_5B), ON("lamp.fog",lc.lamp[3],LCM,F_5B), ON("lamp.rearfog",lc.lamp[4],LCM,F_5B),
    ON("lamp.left",lc.lamp[5],LCM,F_5B), ON("lamp.right",lc.lamp[6],LCM,F_5B), ON("lamp.hazard",lc.lamp[7],LCM,F_5B), NUM("lamp.fault",lc.fault,0,255,LCM,F_5B,0), NUM("lamp.dimmer",lc.dimmer,0,255,LCM,F_5C,0),
    REAL("lcm.volts",lc.volts,0,18,LCM,0,0), {"lcm.chassis",K_CHASSIS,0,0,0,0,LCM,0,0}, NUM("lcm.service",lc.service,0,65535,LCM,0,0),
    ON("pdc.on",pd.on,PDC,F_07), ON("pdc.always",pd.always,PDC,0),
    NUM("pdc.fl",pd.cm[0],0,255,PDC,0,0), NUM("pdc.fcl",pd.cm[1],0,255,PDC,0,0), NUM("pdc.fcr",pd.cm[2],0,255,PDC,0,0), NUM("pdc.fr",pd.cm[3],0,255,PDC,0,0),
    NUM("pdc.rl",pd.cm[4],0,255,PDC,0,0), NUM("pdc.rcl",pd.cm[5],0,255,PDC,0,0), NUM("pdc.rcr",pd.cm[6],0,255,PDC,0,0), NUM("pdc.rr",pd.cm[7],0,255,PDC,0,0),
    NUM("rls.daylight",rl.daylight,1,5,RLS,F_59,0), ON("rls.headlights",rl.headlights,RLS,F_59), NUM("rls.cause",rl.cause,0,255,RLS,F_59,0), ON("rls.fault",rl.fault,RLS,F_59),
    ON("tel.power",tl.power,TEL,0), ON("tel.lock",tl.lock,TEL,0), NUM("tel.signal",tl.signal,0,6,TEL,0,0), ON("tel.handsfree",tl.handsfree,TEL,0), ON("tel.sms",tl.sms,TEL,0),
    {"tel.number",K_TEXT,tl.number,0,20,"0123456789*#+",TEL,0,0}, {"tel.name",K_TEXT,tl.name,0,16,0,TEL,0,0}, WORD("tel.call",tl.call,"none dialling ringing active",TEL,0) };
#define NPAR (sizeof par/sizeof*par)
static int word_at(const char*w,int i,int*n){ int at=0; for(;;){ *n=(int)strcspn(w+at," "); if(!i--) return at; if(!w[at+*n]) return -1; at+=*n+1; } }
static int word_of(const char*w,const char*v){ int n,at; for(int i=0;(at=word_at(w,i,&n))>=0;i++) if((int)strlen(v)==n&&!memcmp(w+at,v,(size_t)n)) return i; return -1; }
static void value(const Par*p,char*o,size_t cap){           /* as J takes it */
    time_t t=(time_t)clock_now(); struct tm m; gmtime_r(&t,&m);
    switch(p->kind){
    case K_INT: snprintf(o,cap,"%d",*(int*)p->p); break;
    case K_WORD: { int n,at=word_at(p->words,*(int*)p->p,&n); snprintf(o,cap,"%.*s",n,p->words+at); break; }
    case K_REAL: snprintf(o,cap,"%.6g",*(double*)p->p); break;
    case K_TENTH: snprintf(o,cap,"%d.%d",*(int*)p->p/10,*(int*)p->p%10); break;
    case K_KM: snprintf(o,cap,"%d",odo_now()); break;
    case K_CLOCK: strftime(o,cap,"%H:%M:%S",&m); break;
    case K_DATE: strftime(o,cap,"%Y-%m-%d",&m); break;
    case K_TIME: snprintf(o,cap,"%lld",(long long)(cd_pos()/(s64)g_cpu_hz)); break;
    case K_UNITS: snprintf(o,cap,"%02x%02x%02x",ike.units[0],ike.units[1],ike.units[2]); break;
    case K_CHASSIS: snprintf(o,cap,"%s",lc.chassis); break;
    case K_TEXT: snprintf(o,cap,"%s",(char*)p->p); break; } }
static int quoted(const Par*p){ return p->kind==K_WORD||p->kind==K_CLOCK||p->kind==K_DATE||p->kind==K_UNITS||p->kind==K_CHASSIS||p->kind==K_TEXT; }
/* one NAME=VALUE; with `check` only look whether it is good. Returns 0 or what is expected */
static const char *set(const char*s,int check){
    static char why[160]; const char*v=strchr(s,'='); const Par*p=0;
    for(size_t i=0;v&&i<NPAR;i++) if(strlen(par[i].name)==(size_t)(v-s)&&!memcmp(par[i].name,s,(size_t)(v-s))) p=par+i;
    if(!p){ snprintf(why,sizeof why,"%.40s: J NAME=VALUE ..., the names are in the status under \"car\"",s); return why; }
    v++; char*e; int n=0,y=0,mo=0,dd=0,hh=0,mi=0,ss=0,w=0; double x=strtod(v,&e); struct tm m={0}; s64 now=clock_now(),t=0; unsigned u=0;
    #define BAD(...) do{ snprintf(why,sizeof why,__VA_ARGS__); return why; }while(0)
    switch(p->kind){
    case K_WORD: if((w=word_of(p->words,v))<0) BAD("%s=%s, one of these",p->name,p->words); break;
    case K_CLOCK: if((sscanf(v,"%2d:%2d%n:%2d%n",&hh,&mi,&n,&ss,&n)<2)||v[n]||hh<0||hh>23||mi<0||mi>59||ss<0||ss>59) BAD("ike.clock=HH:MM[:SS]");
        t=now/86400*86400+hh*3600+mi*60+ss; break;
    case K_DATE: if(sscanf(v,"%4d-%2d-%2d%n",&y,&mo,&dd,&n)!=3||v[n]||y<2000||y>2099) BAD("ike.date=YYYY-MM-DD, 2000 to 2099");
        m.tm_year=y-1900; m.tm_mon=mo-1; m.tm_mday=dd; t=(s64)timegm(&m)+now%86400; if(m.tm_mon!=mo-1||m.tm_mday!=dd) BAD("ike.date=YYYY-MM-DD, 2000 to 2099"); break;
    case K_UNITS: if(strlen(v)!=6||strspn(v,"0123456789abcdefABCDEF")!=6) BAD("ike.units=<6 hex digits, bytes 2 to 4 of the 15 frame>"); u=(unsigned)strtoul(v,0,16); break;
    case K_CHASSIS: if(strlen(v)!=7||v[0]<'A'||v[0]>'Z'||v[1]<'A'||v[1]>'Z'||strspn(v+2,"0123456789")!=5) BAD("lcm.chassis=<2 capital letters and 5 digits>"); break;
    case K_TEXT: n=(int)strlen(v); for(int i=0;v[i];i++) if(p->words?!strchr(p->words,v[i]):v[i]<33||v[i]>126||v[i]=='"'||v[i]=='\\') n=99;
        if(n>p->hi) BAD("%s=<at most %d %s>",p->name,(int)p->hi,p->words?p->words:"characters, _ for a blank");
        break;
    default: if(e==v||*e||!(x>=p->lo&&x<=p->hi)||((p->kind==K_INT||p->kind==K_KM||p->kind==K_TIME)&&x!=(int)x)) BAD("%s=<%.9g to %.9g>",p->name,p->lo,p->hi); }
    #undef BAD
    if(check) return 0;
    if(p->m==CDC) cd_note();
    switch(p->kind){
    case K_INT: *(int*)p->p=(int)x; break;
    case K_WORD: *(int*)p->p=w; break;
    case K_REAL: *(double*)p->p=x; break;
    case K_TENTH: *(int*)p->p=(int)lround(x*10); break;
    case K_KM: odo_note(); odo.km=(int)x; odo.part=0; break;
    case K_CLOCK: case K_DATE: clock_set(t); break;
    case K_TIME: cd.pos=(s64)x*(s64)g_cpu_hz; break;
    case K_UNITS: ike.units[0]=(u8)(u>>16); ike.units[1]=(u8)(u>>8); ike.units[2]=(u8)u; break;
    case K_CHASSIS: strcpy(lc.chassis,v); break;
    case K_TEXT: strcpy(p->p,v); if(p->p==tl.number) tl_choose(tl.number); break; }
    fx|=p->fx; txt|=p->txt;                                 /* and what follows from it */
    if(p->p==&rd.band) rd.src=rd.band; else if(p->p==&rd.src&&rd.src<=S_AM) rd.band=rd.src;
    if(!gm.boot) gm.released=0;
    if(p->m==CDC){ if(p->p==&cd.disc) cd_disc(cd.disc); else if(p->p==&cd.track) cd.pos=0;
        if(p->p==&cd.play||!cd.tracks[cd.disc-1]) cd_play(cd.play);     /* from an empty slot to the next disc */
        if(cd.track>cd.tracks[cd.disc-1]){ cd.track=1; cd.pos=0; }
        cd_due(); }
    return 0; }
/* J: all of them or, if one is refused, none */
const char *mods_set(const char*s){
    if(!given) return "no car on the bus: start with --car";
    char b[2048],*sv; const char*why; if(strlen(s)>=sizeof b) return "J: too long";
    for(int check=1;check>=0;check--){ int n=0; strcpy(b,s);
        for(char*t=strtok_r(b," ",&sv);t;t=strtok_r(0," ",&sv),n++) if((why=set(t,check))) return why;
        if(!n) return "J NAME=VALUE ..., the names are in the status under \"car\""; }
    sync(); return 0; }
/* the state as text for mods_set(), for a cold start of the unit in the same car */
void mods_text(char*o,size_t cap){ size_t n=0; *o=0; char v[40]; for(size_t i=0;i<NPAR&&n<cap;i++){ value(par+i,v,sizeof v); n+=(size_t)snprintf(o+n,cap-n,"%s%s=%s",i?" ":"",par[i].name,v); } }
/* the same as a JSON object, with "modules", the title of the radio and the screen of the telephone, which cannot be set; "null" without --car */
void mods_json(char*o,size_t cap){
    if(!given){ snprintf(o,cap,"null"); return; }
    size_t n=(size_t)snprintf(o,cap,"{\"modules\":["); char v[40]; int c=0;
    for(int i=0;i<NMOD;i++) if(have>>i&1) n+=(size_t)snprintf(o+n,cap-n,"%s\"%s\"",c++?",":"",mod[i].name);
    n+=(size_t)snprintf(o+n,cap-n,"],\"radio.title\":\"%s\",\"tel.screen\":\"%s\"",rd_text,view_name[tl_view]);
    for(size_t i=0;i<NPAR&&n<cap-80;i++){ value(par+i,v,sizeof v); const char*q=quoted(par+i)?"\"":""; n+=(size_t)snprintf(o+n,cap-n,",\"%s\":%s%s%s",par[i].name,q,v,q); }
    snprintf(o+n,cap-n,"}"); }
int mods_option(const char*list){                           /* --car */
    given=1; have=0; if(!strcmp(list,"none")) return 0;
    if(!strcmp(list,"full")){ have=FULL; return 0; }
    while(*list){ size_t k=strcspn(list,","); int i; for(i=0;i<NMOD&&(strlen(mod[i].name)!=k||memcmp(mod[i].name,list,k));i++){}
        if(i==NMOD) return -1;
        have|=1<<i; list+=k+(list[k]!=0); }
    return have?0:-1; }
/* after the options: --no-answers silences these modules too. At the speed of the wall clock the cluster shows the time of the host */
void mods_start(void){
    if(!given) return;
    if(!g_answers) have=0;
    g_car=1; if(g_realtime){ time_t t=time(0); struct tm m; localtime_r(&t,&m); clock_set((s64)timegm(&m)); } }
