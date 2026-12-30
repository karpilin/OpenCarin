/* Track player: drives the car along a list of points on emulated time, side command T. The steering is that of Track
 * and Driver in nav.py: every 200 ms a speed and a turn rate, so that wheel pulses, gyro, GPS and heading belong together. The
 * heading is never set: the firmware learns of a turn from the gyro.
 * Shared by the live page and the lockstep mode. Part of mk4emu; home: the mk4-nav-re project of karpilin. */
#include "machine.h"
#include <stdlib.h>
#include <string.h>
#include <math.h>
#define RAD (M_PI/180)
#define EARTH 6371000.0
#define STEP_MS 200
#define STEP (STEP_MS/1000.0)
#define TELL_STEPS 5                                        /* the speed goes out on the bus once a second */
#define MAX_POINTS 100000
#define JITTER 3.0                                          /* metres; a point closer to the last one is left out: such a leg points anywhere */
#define MAX_TURN 45.0                                       /* degrees/s */
#define ACCELERATION 3.0                                    /* metres/s per second */
#define NEAR 30.0                                           /* metres; farther off the car drives to the track and makes no progress on it */
#define ARRIVED 2.0                                         /* metres before the end */

typedef struct { double lat,lon,alt,at; } Point;            /* alt NAN = not given; at: metres from the start */
static Point *pt; static int npt,cap,no_alt;                /* no_alt: points without altitude; the altitude counts only if all have one */
static double at,off,speed,last,top;                        /* metres along the track and off it; metres/s; metres of the last step; metres/s asked for */
static u64 next=~0ull; static int steps;                    /* next step; ~0 = not driving */

static double wrap(double a){ a=fmod(a+180,360); return (a<0?a+360:a)-180; }
static double distance(double la,double lo,double lb,double mo){
    double a=sin((lb-la)*RAD/2),b=sin(wrap(mo-lo)*RAD/2),h=a*a+cos(la*RAD)*cos(lb*RAD)*b*b; return 2*EARTH*asin(h<1?sqrt(h):1); }
static double bearing(double la,double lo,double lb,double mo){
    double d=(mo-lo)*RAD; return atan2(sin(d)*cos(lb*RAD),cos(la*RAD)*sin(lb*RAD)-sin(la*RAD)*cos(lb*RAD)*cos(d))/RAD; }
static double length(void){ return npt?pt[npt-1].at:0; }
static double on_track(double s){ return s<0?0:s>length()?length():s; }
static int leg(double s){ int a=0,b=npt-2; while(a<b){ int m=(a+b+1)/2; if(pt[m].at<=s) a=m; else b=m-1; } return a; }   /* the leg from point a to a+1 that holds s */
static Point place(double s){                               /* the place s metres from the start; before it and behind the end: the end points */
    s=on_track(s); const Point*a=&pt[leg(s)],*b=a+1; double t=(s-a->at)/(b->at-a->at);
    return (Point){a->lat+(b->lat-a->lat)*t,wrap(a->lon+wrap(b->lon-a->lon)*t),a->alt+(b->alt-a->alt)*t,s}; }
static double heading(double s){ const Point*a=&pt[leg(on_track(s))]; return bearing(a->lat,a->lon,a[1].lat,a[1].lon); }
/* the place on the track nearest to the car, from here to `reach` metres ahead; *away: metres between the two */
static double nearest(double reach,double*away){
    double best=INFINITY,s=at,scale=cos(g_lat*RAD);
    for(int i=leg(at);i<npt-1&&pt[i].at<=at+reach;i++){ const Point*a=&pt[i],*b=a+1; double lo=fmax(a->at,at),hi=fmin(b->at,at+reach);
        double ax=wrap(a->lon-g_lon)*scale,ay=a->lat-g_lat,dx=wrap(b->lon-a->lon)*scale,dy=b->lat-a->lat;
        double x=fmin(fmax(a->at-(ax*dx+ay*dy)/(dx*dx+dy*dy)*(b->at-a->at),lo),hi); Point p=place(x);
        double d=distance(g_lat,g_lon,p.lat,p.lon); if(d<best){ best=d; s=x; } }
    *away=best; return s; }

int track_driving(void){ return next!=~0ull; }
static void stand(int tell){ next=~0ull; vehicle_turn(0); car_drive(0,tell); speed=last=0; }
/* V and W: somebody else drives from now on. The car keeps its speed, and goes straight on until told otherwise */
void track_let_go(void){ if(track_driving()){ next=~0ull; vehicle_turn(0); } }
u64 track_next(void){ return next; }
void track_poll(void){
    if(g_cpu.icount<next) return;
    next+=STEP_MS*g_cpu_hz/1000;
    if(g_ign<2){ stand(0); return; }                        /* ignition off: the cluster is silent */
    vehicle_now(); double s=nearest(2*last,&off); if(off<=NEAR) at=s;     /* no more progress than the car can have made */
    double left=length()-at; if(left<ARRIVED){ stand(1); return; }
    double look=at+fmax(8,speed*1.2); Point p=place(look);
    double error=wrap((look>length()?heading(length()):bearing(g_lat,g_lon,p.lat,p.lon))-g_heading);   /* behind the end the last leg goes on */
    double ahead=fabs(wrap(heading(at+8+speed*speed/(2*ACCELERATION))-g_heading));   /* slow down in time for the bend */
    double wanted=top*fmax(0.35,1-fmax(fabs(error),ahead)/90),change=ACCELERATION*STEP;
    speed=fmin(fmax(wanted,speed-change),speed+change); if(speed*STEP>left) speed=left/STEP;
    last=speed*STEP;
    vehicle_turn(fmin(fmax(error/0.6,-MAX_TURN),MAX_TURN)); car_drive(speed*3.6,steps++%TELL_STEPS==0);
    if(!no_alt) g_alt=place(at).alt; }

/* the points as "T add" takes them, each followed by sep, with all their digits: for a new process */
void track_points(FILE*f,int sep){ for(int i=0;i<npt;i++){ fprintf(f,"%.17g,%.17g",pt[i].lat,pt[i].lon); if(!isnan(pt[i].alt)) fprintf(f,",%.17g",pt[i].alt); fputc(sep,f); } }
double track_at(void){ return at; }
void track_json(char*o,size_t n){
    double left=npt>1?length()-at:0; char t[32]="null"; if(top>0&&npt>1) snprintf(t,sizeof t,"%.1f",left<ARRIVED?0:left/top);
    snprintf(o,n,"{\"state\":\"%s\",\"points\":%d,\"length_m\":%.2f,\"at_m\":%.2f,\"off_m\":%.2f,\"kmh\":%.1f,\"left_s\":%s}",
        npt<2?"none":track_driving()?"driving":left<ARRIVED?"arrived":"ready",npt,length(),at,off,top*3.6,t); }

static const char *add(const char*s){                       /* all points of the line or none */
    static const char why[]="T add <lat>,<lon>[,<altitude>] ..."; int old=npt,old_alt=no_alt; char*e;
    while(*s==' ') s++;
    if(!*s) return why;
    while(*s){ double la,lo,h=NAN;
        la=strtod(s,&e); if(e==s||*e!=',') goto bad;
        s=e+1; lo=strtod(s,&e); if(e==s) goto bad;
        if(*e==','){ s=e+1; h=strtod(s,&e); if(e==s||!(h>=-1000&&h<=20000)) goto bad; }
        if((*e&&*e!=' ')||!(la>=-85&&la<=85&&lo>=-180&&lo<=180)) goto bad;
        for(s=e;*s==' ';) s++;
        double d=npt?distance(pt[npt-1].lat,pt[npt-1].lon,la,lo):0; if(npt&&d<JITTER) continue;
        if(npt==MAX_POINTS){ npt=old; no_alt=old_alt; return "the track has too many points"; }
        if(npt==cap){ int c=cap?2*cap:256; Point*q=realloc(pt,(size_t)c*sizeof *pt); if(!q){ npt=old; no_alt=old_alt; return "no memory"; } pt=q; cap=c; }
        pt[npt]=(Point){la,lo,h,npt?pt[npt-1].at+d:0}; npt++; no_alt+=isnan(h)!=0; }
    return 0;
bad: npt=old; no_alt=old_alt; return why; }

const char *track_command(const char*s){
    char*e; size_t k=strcspn(s," "); const char*a=s+k; while(*a==' ') a++;
    #define WORD(name) (k==sizeof name-1&&!memcmp(s,name,k))
    if(WORD("add")) return add(a);
    if(WORD("clear")&&!*a){ if(track_driving()) stand(1); npt=no_alt=0; at=off=top=0; return 0; }
    if(WORD("stop")&&!*a){ if(track_driving()) stand(1); return 0; }
    if(WORD("go")){ double v=strtod(a,&e); while(*e==' ') e++; if(e==a||*e||!(v>=1&&v<=250)) return "T go <km/h, 1 to 250>";
        if(npt<2) return "the track has fewer than two points";
        if(g_ign<2) return "the ignition is off";
        if(length()-at<ARRIVED) return "the car is at the end of the track: T seek 0";
        top=v/3.6; if(!track_driving()){ speed=fmax(vehicle_kmh(),0)/3.6; last=speed*STEP; steps=0; next=g_cpu.icount; }
        return 0; }
    if(WORD("seek")){ double v=strtod(a,&e); while(*e==' ') e++; if(e==a||*e||!(v>=0)) return "T seek <metres from the start>";
        if(npt<2) return "the track has fewer than two points";
        at=on_track(v); off=0; last=0; Point p=place(at); vehicle_place(p.lat,p.lon); if(!no_alt) g_alt=p.alt;
        return 0; }
    #undef WORD
    return "T clear | add LAT,LON[,ALT] ... | go KMH | stop | seek METRES"; }
