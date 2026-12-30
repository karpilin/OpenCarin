/* ATAPI drive at 0xFFC00000 as dr_atapi uses it: one register per word, 16-bit data port, interrupt source 11.
 * Host glue seen in the driver: +38 alternate status / device control, +4C bit 0 reset (0 = asserted),
 * +50 DMA address, +58 bit 0 DMA start, +5C storage, +68 bit 0 interrupt enable, +6C bit 0 interrupt acknowledge, +70 bit 0 interrupt pending.
 * Invented: drive name, firmware revision, temperature, latencies, seek and transfer times, loader movement.
 * Part of mk4emu; home: the mk4-nav-re project of karpilin. */
#define _GNU_SOURCE
#define _FILE_OFFSET_BITS 64
#include "machine.h"
#include <stdlib.h>
#include <string.h>
#define SRC_IDE 11
enum { BSY=0x80, DRDY=0x40, DSC=0x10, DRQ=8, CHK=1 };

u32 g_drive_latency=3000;                    /* us from the packet to the answer of a command without disc access */
u32 g_drive_seek, g_drive_rate, g_drive_eject;   /* options, 0 = off: ms for a READ that does not follow the last one, KB/s, ms of loader movement */
int g_drive_attention;                           /* option: the disc present at power-on counts as just put in */
static FILE *logf_;
static DiscRead *rd_; static size_t nrd_,crd_;   /* every READ that delivered data */
static u32 st[0x80/4];                       /* glue registers */
static u8 status, error, feat, irc_, sec, bcl=0x14, bch=0xEB, drv, ctl;
static u8 cdb[12]; static int cdbn=-1;       /* >=0: waiting for packet bytes */
static u8 *buf; static u32 blen,bpos,bcap,pend,plim;   /* pend: end of the PIO block on offer, plim: the host's byte count limit */
static int use_dma, intrq, latch;            /* see irq_eval */
static u8 key, asc, ascq;                       /* sense of the last packet; ATA commands in between leave it alone */
static int pkt;                                 /* the command in progress is a packet: only that ends with an error from the sense key */
static u64 ev_at=~0ull; static enum { E_NONE, E_RESET, E_READY, E_DONE, E_DMA, E_MORE } ev;
static int ejected; static u64 moving;   /* moving: loader busy until this time */
static u64 hand_at=~0ull, key_at; static int want_out;   /* the person at the drive, see atapi_media; key_at: the eject key was pressed */
static int attention, new_media;               /* a disc was put in: sense 6/28/00 is due, event for GET EVENT STATUS is due */
static u32 read_end=~0u;                       /* the LBA after the last READ */
static u64 ncmd, nrdsec, nerr, nbad;   /* nbad: READ commands that failed */
static u64 neject, nown, own_at;       /* discs ejected by the software; nown: without the eject key, own_at: the last of these */
static u32 unknown[256];               /* packets refused because of their operation code */

/* ---- disc image: 2048-byte sectors, or a raw CD image of 2352-byte sectors (found by the 12-byte sync pattern; user
 * data at +16 in Mode 1, at +24 in Mode 2 Form 1) ---- */
typedef struct { FILE*f; u32 nsect; int raw; u8 mode; int iso; char label[33]; } Image;   /* label: ISO 9660 volume identifier */
#define CD_MAX (100*60*75-1-150)      /* sectors of the longest CD that MSF addresses (99:59:74) can describe; more = a DVD */
static Image img, next; static char next_name[512];   /* next: waits to be put in */
static const u8 cd_sync[12]={0,255,255,255,255,255,255,255,255,255,255,0};
/* replacement bytes for the user data (--disc-patch); they apply to every image that is inserted */
typedef struct { u64 off; size_t n; u8*b; } Patch;
static Patch *patches; static size_t npatch;

static int hexval(int c){ return c>='0'&&c<='9'?c-'0':c>='a'&&c<='f'?c-'a'+10:c>='A'&&c<='F'?c-'A'+10:-1; }
int atapi_patch(const char*path){                 /* lines "<byte offset> <hex bytes>", '#' starts a comment */
    FILE*f=fopen(path,"r"); if(!f){ perror(path); return -1; }
    char*l=0; size_t c=0; int no=0,bad=0;
    while(!bad&&getline(&l,&c,f)>=0){ no++; l[strcspn(l,"#\r\n")]=0; char*p=l+strspn(l," \t"),*e; if(!*p) continue;
        int hex=p[0]=='0'&&(p[1]=='x'||p[1]=='X'); if(*p<'0'||*p>'9'){ bad=1; break; }
        u64 off=strtoull(p,&e,hex?16:10); if(*e!=' '&&*e!='\t'){ bad=1; break; }
        u8*b=malloc(strlen(e)/2+1); size_t n=0; int hi=-1; if(!b) abort();
        for(;*e&&!bad;e++){ if(*e==' '||*e=='\t'){ if(hi>=0) bad=1; continue; }
            int v=hexval(*e); if(v<0) bad=1; else if(hi<0) hi=v; else { b[n++]=(u8)(hi<<4|v); hi=-1; } }
        if(bad||hi>=0||!n){ bad=1; free(b); break; }
        patches=realloc(patches,(npatch+1)*sizeof *patches); if(!patches) abort();
        patches[npatch++]=(Patch){off,n,b}; }
    free(l); fclose(f); if(bad) fprintf(stderr,"%s: line %d: expected <byte offset> <hex bytes>\n",path,no);
    return bad?-1:0; }
static void image_patch(u64 at,u8*o,size_t n){
    for(size_t i=0;i<npatch;i++){ u64 a=patches[i].off,z=a+patches[i].n; if(a<at) a=at; if(z>at+n) z=at+n;
        if(a<z) memcpy(o+(a-at),patches[i].b+(a-patches[i].off),(size_t)(z-a)); } }
static int image_read(Image*m,u32 l,u32 n,u8*o){
    if(!m->raw){ if(fseeko(m->f,(off_t)l*2048,SEEK_SET)||fread(o,2048,n,m->f)!=n) return -1; }
    else { if(fseeko(m->f,(off_t)l*2352,SEEK_SET)) return -1;
        for(u32 i=0;i<n;i++){ u8 r[2352]; if(fread(r,1,sizeof r,m->f)!=sizeof r) return -1;
            /* a sector without sync, of another mode or of Form 2 holds no 2048 user bytes: a drive reports a read error */
            if(memcmp(r,cd_sync,12)||r[15]!=m->mode||(m->mode==2&&(r[18]&0x20))) return -1;
            memcpy(o+(size_t)i*2048,r+(m->mode==1?16:24),2048); } }
    image_patch((u64)l*2048,o,(size_t)n*2048); return 0; }
/* volume identifier of the primary volume descriptor, sector 16; other images are accepted too, the software judges them */
static void image_label(const char*p,Image*m){
    u8 s[2048]; if(m->nsect<17||image_read(m,16,1,s)||s[0]!=1||memcmp(s+1,"CD001",5)){ fprintf(stderr,"%s: warning: no ISO 9660 volume in this image\n",p); return; }
    int n=32; while(n&&(s[39+n]==' '||!s[39+n])) n--;
    for(int i=0;i<n;i++) m->label[i]=s[40+i]>=32&&s[40+i]<127?(char)s[40+i]:'?';
    m->iso=1; }
static int image_open(const char*p,Image*m){
    memset(m,0,sizeof *m); m->f=fopen(p,"rbe"); if(!m->f){ perror(p); return -1; }
    u8 h[16]={0}; size_t k=fread(h,1,sizeof h,m->f); m->raw=k==sizeof h&&!memcmp(h,cd_sync,12); m->mode=h[15];
    int unit=m->raw?2352:2048; off_t n=fseeko(m->f,0,SEEK_END)?-1:ftello(m->f);
    const char*why=0;
    if(m->raw&&m->mode!=1&&m->mode!=2) why="raw CD image with an unsupported sector mode";
    else if(n<=0||n%unit) why=m->raw?"size is not a multiple of 2352":"not an image with 2048-byte or raw 2352-byte sectors";
    else { m->nsect=(u32)(n/unit); for(size_t i=0;i<npatch;i++) if(patches[i].off+patches[i].n>(u64)m->nsect*2048||patches[i].off+patches[i].n<patches[i].off) why="a disc patch lies outside the image"; }
    if(why){ fprintf(stderr,"%s: %s\n",p,why); fclose(m->f); m->f=0; return -1; }
    image_label(p,m); return 0; }

static void arrived(void){ attention=new_media=1; read_end=~0u; }
int atapi_open(const char*p){ if(g_drive_attention) arrived(); return image_open(p,&img); }
static int loader(void){ return g_cpu.icount<moving?5:!img.f?2:ejected?1:3; }
static u64 at_rest(void){ return g_cpu.icount<moving?moving:g_cpu.icount; }
/* Changing the disc while the unit runs. The software looks for a new disc only while it knows of none, and a loaded
 * disc leaves the drive only through the unit's eject key: an edge on GPIO pin 5, which dr_atapi answers with START STOP
 * UNIT (eject). So a loaded disc is changed as by a person: press the key, wait until the software has ejected the disc,
 * take it out of the slot 1 s later, put the next one in after 3 s more, 2.5 s of loader movement (times invented).
 * When the software does not answer the key, the disc stays until the unit is switched off or restarted. The driver answers
 * within milliseconds; an eject more than KEY_S seconds after the key is the software's own and nobody takes the disc.
 * p=0: only take the disc out. */
#define KEY_S 5
static void hand(void){
    hand_at=~0ull;
    if(img.f){ fclose(img.f); memset(&img,0,sizeof img); ejected=want_out=0; if(next.f) hand_at=g_cpu.icount+3*g_cpu_hz; }
    else if(next.f){ img=next; memset(&next,0,sizeof next); snprintf(g_disc_name,sizeof g_disc_name,"%s",next_name); ejected=0; moving=g_cpu.icount+g_cpu_hz*5/2; arrived(); } }
int atapi_media(const char*p,const char*name){
    Image m={0}; if(p&&image_open(p,&m)) return -1;
    if(next.f) fclose(next.f);
    next=m; if(p) snprintf(next_name,sizeof next_name,"%s",name);
    if(img.f){ want_out=1; key_at=g_cpu.icount; if(ejected) hand_at=at_rest()+g_cpu_hz; else gpio_edge(5); }
    else if(hand_at==~0ull) hand();              /* empty drive */
    return 0; }
/* finish a change at once: for a unit that is switched off or about to start again; for its next start the disc is one that is
 * present at power-on, whether it was changed or not */
void atapi_settle(void){ if(img.f&&want_out) hand(); if(!img.f&&next.f) hand(); hand_at=~0ull; moving=0; attention=new_media=g_drive_attention; }
int atapi_state(u64*sectors){ *sectors=nrdsec; return loader(); }
const DiscRead *atapi_reads(size_t*n){ *n=nrd_; return rd_; }
void atapi_counts(u64*p,u64*e,u64*b,u32*n){ *p=ncmd; *e=nerr; *b=nbad; *n=img.nsect; }
void atapi_info(DriveInfo*d){ *d=(DriveInfo){img.f&&img.iso?img.label:0,neject,nown,own_at,0}; for(int i=0;i<256;i++) d->unknown+=unknown[i]; }
/* log: one line per packet, and after it for a READ that delivered data the line "READ <emulated ms> <LBA> <sectors>" */
int atapi_log(const char*p){ logf_=fopen(p,"w"); if(!logf_){ perror(p); return -1; } setvbuf(logf_,0,_IOLBF,0); return 0; }

/* Two states: the drive's request (intrq), which goes away when the status at +1C is read or a new command is written, and
 * the glue's latch, +70 bit 0, which takes the request while nIEN is clear and stays until +6C bit 0 is written. The boot
 * loader of the update disc shows the difference: about 2 ms after the packet it reads +1C and only then polls +70. The
 * driver reads +1C and pulses +6C each time. +68 bit 0 gates the latch to the CPU; with it clear the driver polls +70. */
static void irq_eval(void){ if(intrq&&!(ctl&2)) latch=1; irq_set(SRC_IDE,latch&&(st[0x68/4]&1)); }
static void irq(int on){ intrq=on; irq_eval(); }
static void at(int e,u64 us){ ev=e; ev_at=g_cpu.icount+us*g_cpu_hz/1000000+1; }
u64 atapi_next(void){ return hand_at<ev_at?hand_at:ev_at; }
static void need(u32 n){ if(n>bcap){ buf=realloc(buf,n); if(!buf) abort(); bcap=n; } memset(buf,0,n); blen=n; bpos=0; }
static void signature(void){ key=asc=ascq=0; bcl=0x14; bch=0xEB; irc_=1; sec=1; error=1; status=0; }
static void finish(void){ u8 k=pkt?key:0; irc_=3; status=(u8)(DRDY|DSC|(k?CHK:0)); error=(u8)(k<<4); irq(1); }
static void fail(int k,int a,int q){ key=(u8)k; asc=(u8)a; ascq=(u8)q; nerr++; blen=0; }
static u32 be32(const u8*p){ return (u32)p[0]<<24|(u32)p[1]<<16|(u32)p[2]<<8|p[3]; }
static void pb32(u8*p,u32 v){ p[0]=(u8)(v>>24); p[1]=(u8)(v>>16); p[2]=(u8)(v>>8); p[3]=(u8)v; }
static void cap(u32 n){ if(blen>n) blen=n; }
/* commands that need the disc; the first one after a disc was put in is refused with UNIT ATTENTION, "medium may have changed" */
static int media(void){ if(loader()!=3){ fail(2,0x3A,0); return 0; } if(attention){ attention=0; fail(6,0x28,0); return 0; } return 1; }

static void identify(void){
    need(512); static const char fw[]="  V01.44",mod[]="MK4EMU DRIVE";   /* revision string from the driver's own list */
    #define W(i,v) (buf[2*(i)]=(u8)(v),buf[2*(i)+1]=(u8)((v)>>8))
    W(0,0x8580); W(49,0x0300); W(53,2); W(63,7); W(80,0x1E);
    for(int i=0;i<8;i++) buf[46+(i^1)]=(u8)fw[i];
    for(int i=0;i<40;i++) buf[54+(i^1)]=(u8)(i<(int)sizeof mod-1?mod[i]:' ');
}
static int dvd(void){ return img.nsect>CD_MAX; }
static int delivered;                           /* the packet was a READ that delivered data */
static u64 packet(void){                       /* execute the command block; returns the latency in us */
    u64 lat=g_drive_latency; u8 c=cdb[0]; ncmd++;
    if(c!=0x03) key=asc=ascq=0;
    blen=0; bpos=0; delivered=0;
    switch(c){
    case 0x00: media(); break;
    case 0x03: if(!key&&loader()==3&&attention){ attention=0; key=6; asc=0x28; }        /* reports what is due, also unasked */
        need(20); buf[0]=0x70; buf[2]=key; buf[7]=12; buf[12]=asc; buf[13]=ascq; cap(cdb[4]); key=asc=ascq=0; break;
    case 0x12: need(36); buf[0]=5; buf[1]=0x80; buf[3]=0x21; buf[4]=31; memcpy(buf+8,"MK4EMU  DRIVE           1.44",28); cap(cdb[4]); break;
    case 0x1B: if((cdb[4]&3)==2){ if(img.f&&!ejected){ ejected=1; neject++; if(g_drive_eject) moving=g_cpu.icount+(u64)g_drive_eject*g_cpu_hz/1000;
            if(want_out&&g_cpu.icount-key_at<=KEY_S*g_cpu_hz) hand_at=at_rest()+g_cpu_hz; else { nown++; own_at=g_cpu.icount; } } }
        else if((cdb[4]&3)==3&&ejected){ ejected=0; arrived(); }
        break;
    case 0x1E: case 0x2B: case 0xB6: case 0xBB: case 0xFB: break;                  /* B6: its parameter list is not fetched */
    case 0x25: if(media()){ need(8); pb32(buf,img.nsect-1); pb32(buf+4,2048); } break;
    case 0x28: case 0xA8: {
        u32 l=be32(cdb+2), n=c==0x28?(u32)cdb[7]<<8|cdb[8]:be32(cdb+6);
        if(!media()) break;
        if(l>=img.nsect||n>img.nsect-l||n>0x4000){ fail(5,0x21,0); nbad++; break; }
        if(!n) break;
        need(n*2048); if(image_read(&img,l,n,buf)){ fail(3,0x11,0); nbad++; break; }
        if(nrd_==crd_){ crd_=crd_?crd_*2:256; rd_=realloc(rd_,crd_*sizeof *rd_); if(!rd_) abort(); }
        rd_[nrd_++]=(DiscRead){g_cpu.icount,l,n}; delivered=1; nrdsec+=n;
        lat=2000+(g_drive_rate?(u64)n*2048*1000/g_drive_rate:(u64)n*400)+(l==read_end?0:(u64)g_drive_seek*1000); read_end=l+n; break; }
    case 0x43: if(media()){ need(20); buf[1]=18; buf[2]=buf[3]=1; buf[5]=0x14; buf[6]=1; buf[13]=0x14; buf[14]=0xAA;
        u32 e=img.nsect; if(cdb[1]&2){ u32 f=e+150; buf[10]=2; buf[17]=(u8)(f/4500); buf[18]=(u8)(f/75%60); buf[19]=(u8)(f%75); } else pb32(buf+16,e);
        cap((u32)cdb[7]<<8|cdb[8]); } break;
    case 0x46: need(8); buf[3]=4; buf[7]=!img.f?0:dvd()?0x10:8; cap((u32)cdb[7]<<8|cdb[8]); break;      /* profile 8: CD-ROM, 10: DVD-ROM */
    case 0x4A: if(!(cdb[1]&1)){ fail(5,0x24,0); break; }                               /* only polled */
        need(8); buf[1]=4; buf[2]=4; buf[3]=0x10; if(new_media&&loader()==3){ new_media=0; buf[4]=2; } buf[5]=(u8)((loader()==1)|(loader()==3)<<1);
        cap((u32)cdb[7]<<8|cdb[8]); break;                                             /* media class: 2 = new disc; tray open, disc present */
    case 0x5A: { u32 n=(u32)cdb[7]<<8|cdb[8]; if(!n) n=(u32)cdb[3]<<8|cdb[4];             /* dr_atapi puts the length there */
        need(8); buf[1]=6; cap(n); break; }                                            /* header without a mode page */
    case 0x51: if(media()){ need(34); buf[1]=32; buf[2]=0x0E; buf[3]=buf[4]=buf[5]=buf[6]=1; if(dvd()) buf[8]=0xFF; cap((u32)cdb[7]<<8|cdb[8]); } break;
    case 0xBD: need(8); cap((u32)cdb[8]<<8|cdb[9]); break;
        /* FF as disc type (51) and an answer to AD belong together: the boot loader of the update disc asks AD when it sees FF */
    case 0xAD: if(!media()) break;
        if(!dvd()){ fail(5,0x30,2); break; }                                           /* a CD has no DVD structure */
        if(cdb[7]){ fail(5,0x24,0); break; }
        need(2052); buf[0]=8; buf[1]=2; buf[4]=1; buf[5]=2; buf[6]=1; pb32(buf+8,0x30000); pb32(buf+12,0x30000+img.nsect-1);   /* DVD-ROM, 12 cm, one layer */
        cap((u32)cdb[8]<<8|cdb[9]); break;
    case 0xFC: need(4); if(cdb[3]==1) buf[1]=40; else if(cdb[3]==2) buf[1]=(u8)loader(); cap(cdb[5]); break;
        /* vendor: 1 = temperature; 2 = loader state: 3 loaded, 5 moving, 1 ejected in the slot, 2 empty (from how the driver uses them) */
    default: unknown[c]++; fail(5,0x20,0);
    }
    if(logf_){ fprintf(logf_,"%.1f ms ",(double)g_cpu.icount*1000/g_cpu_hz); for(int i=0;i<12;i++) fprintf(logf_,"%02x ",cdb[i]); fprintf(logf_,"-> %u bytes%s",blen,use_dma?" dma":""); if(key) fprintf(logf_," sense %x/%02x/%02x",key,asc,ascq); fputc('\n',logf_);
        if(delivered) fprintf(logf_,"READ %.3f %u %u\n",(double)rd_[nrd_-1].at*1000/(double)g_cpu_hz,rd_[nrd_-1].lba,rd_[nrd_-1].count); }
    return lat;
}
static void try_dma(void){ if(ev==E_NONE&&use_dma&&(status&DRQ)&&(st[0x58/4]&1)) at(E_DMA,10); }
/* data for the host: with DMA in one piece, else in blocks of at most the byte count it wrote before the packet, each with
 * its own interrupt */
static void offer(void){
    pend=!use_dma&&blen-bpos>plim?bpos+plim:blen; status=DRDY|DSC|DRQ; irc_=2; bcl=(u8)(pend-bpos); bch=(u8)((pend-bpos)>>8);
    if(use_dma) try_dma(); else irq(1); }
void atapi_poll(void){
    if(g_cpu.icount>=hand_at) hand();
    if(g_cpu.icount<ev_at) return;
    int e=ev; ev=E_NONE; ev_at=~0ull;
    switch(e){
    case E_RESET: signature(); break;
    case E_READY: if(!blen){ finish(); break; }
        offer(); break;
    case E_MORE: offer(); break;
    case E_DONE: finish(); break;
    case E_DMA: { u32 a=st[0x50/4]&0x1FFFFFFF;
        if(a<g_ram_size&&blen<=g_ram_size-a) memcpy(g_ram+a,buf,blen); else fprintf(stderr,"[atapi] DMA outside RAM: %08x +%x\n",a,blen);
        finish(); break; }
    }
}
static void command(u8 c){
    irq(0); cdbn=-1; pkt=c==0xA0;                 /* the sense stays: cdboot sends two SET FEATURES before its REQUEST SENSE */
    switch(c){
    case 0xA0: use_dma=feat&1; plim=((u32)bch<<8|bcl)&~1u; if(!plim||plim>0xFFFE) plim=0xFFFE; irc_=1; cdbn=0; status=DRDY|DSC|DRQ; break;   /* at once: the driver stops waiting on BSY too and sends the packet ~2 us later */
    case 0xA1: identify(); use_dma=0; plim=512; status=BSY; at(E_READY,200); break;
    case 0xEF: blen=0; status=BSY; at(E_READY,50); break;
    case 0x08: status=BSY; at(E_RESET,1000); break;
    default: status=DRDY|CHK; error=4; irq(1);
    }
}
u32 atapi_rd(Dev*d,u32 o,int sz){ (void)d; (void)sz; o&=~3u;
    if((drv&0x10)&&o<=0x38&&o!=0x18) return 0;                    /* no second drive */
    switch(o){
    case 0x00: { if(!(status&DRQ)||cdbn>=0||use_dma) return 0; u32 v=buf[bpos]|(bpos+1<blen?(u32)buf[bpos+1]<<8:0); bpos+=2;
        if(bpos>=pend){ status=BSY; at(bpos>=blen?E_DONE:E_MORE,20); } return v; }
    case 0x04: return error; case 0x08: return irc_; case 0x0C: return sec; case 0x10: return bcl; case 0x14: return bch;
    case 0x18: return drv; case 0x1C: irq(0); return status; case 0x38: return status;
    case 0x70: return (st[0x70/4]&~1u)|(u32)latch;
    }
    if(o<0x80) return st[o>>2];
    mmio_note(d->base+o,sz,0,0); return 0;
}
void atapi_wr(Dev*d,u32 o,int sz,u32 v){ o&=~3u;
    if(o==0x18){ drv=(u8)v; return; }
    if((drv&0x10)&&o<=0x1C) return;
    switch(o){
    case 0x00: if(cdbn>=0){ cdb[cdbn++]=(u8)v; cdb[cdbn++]=(u8)(v>>8); if(cdbn>=12){ cdbn=-1; status=BSY; at(E_READY,packet()); } } return;
    case 0x04: feat=(u8)v; return; case 0x08: irc_=(u8)v; return; case 0x0C: sec=(u8)v; return;
    case 0x10: bcl=(u8)v; return; case 0x14: bch=(u8)v; return; case 0x1C: command((u8)v); return;
    case 0x38: ctl=(u8)v; if(v&4){ status=BSY; at(E_RESET,1000); } irq_eval(); return;
    }
    if(o>=0x80){ mmio_note(d->base+o,sz,1,v); return; }
    u32 old=st[o>>2]; st[o>>2]=v;
    if(o==0x4C){ if(!(v&1)){ irq(0); cdbn=-1; status=BSY; ev=E_NONE; ev_at=~0ull; } else if(!(old&1)) at(E_RESET,2000); }
    else if(o==0x58) try_dma();
    else if(o==0x6C&&(v&1)){ latch=0; irq_eval(); }       /* set again at once while the request is still up */
    else if(o==0x68) irq_eval();
}
void atapi_report(FILE*f){
    fprintf(f,"== ATAPI: %s, %llu packets, %llu sectors read, %llu check conditions\n",img.f?"disc present":"no disc",(unsigned long long)ncmd,(unsigned long long)nrdsec,(unsigned long long)nerr);
    for(int i=0;i<256;i++) if(unknown[i]) fprintf(f,"== ATAPI: unknown operation code %02x: %u packets\n",i,unknown[i]); }
