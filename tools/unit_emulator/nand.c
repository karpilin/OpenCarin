/* NAND controller (txx9ndfmc layout, 0xFFFE6000), 528-byte-page NAND chip, and the DMA channel
 * llffs uses to drain it (0xFFFEB020..3B). Register meanings derived from lowboot's llffs.
 * Part of mk4emu; home: the mk4-nav-re project of karpilin. */
#include "machine.h"
#include <stdlib.h>
#include <string.h>

static u8 *img; static u32 npages; static int dirty; static u64 nchg,chg_at;
static u32 mcr,imr,spr,isr;
static u8 cmd,ptr50,ptr01,status=0xC0; static u32 col,page,acyc; static u8 idx;   /* ptr50: spare area selected by 50, stays; ptr01: second half selected by 01, for one operation */
static u8 cmd1,cmd2,uid;                        /* the two commands before this one; uid: reads deliver the unique id */
static u8 prog[528]; static u8 progset[528];
static u32 era;
static u8 eccbuf[512]; static u32 eccn,eccrd;
u64 g_nand_reads,g_nand_progs,g_nand_erases; static u64 cpu_ecc,dma_ecc; static int in_dma;   /* data bytes read with ECC on */

/* ---- --nand-log and --nand-fail-after ---- */
u64 g_nand_fail=~0ull; static u64 dropped; static FILE*logf_; static int rdnew; static u32 rdpage;     /* rdnew: read command not logged yet; rdpage: page logged last */
int nand_log(const char*path){ logf_=fopen(path,getenv("MK4_MS")?"a":"w"); if(!logf_){ perror(path); return -1; } return 0; }   /* MK4_MS: live mode has started itself again */
static void note(const char*op,u32 pg,int c,const char*end){ if(!logf_) return;
    fprintf(logf_,"%.3f %s block %u page %u",(double)g_cpu.icount*1000/(double)g_cpu_hz,op,pg/32,pg%32); if(c>=0) fprintf(logf_," col %d",c);
    fprintf(logf_," pc="); describe_pc(logf_,g_cpu.ipc); fprintf(logf_,"%s\n",end); }
/* 1 = carry out this program or erase, 0 = the supply is gone by now (--nand-fail-after) */
static int powered(const char*op,u32 pg){ int on=g_nand_progs+g_nand_erases<g_nand_fail; note(op,pg,-1,on?"":" DROPPED");
    if(!on&&!dropped++) fprintf(stderr,"nand: %.3f ms: %llu programs and erases done, all further ones are dropped\n",(double)g_cpu.icount*1000/(double)g_cpu_hz,(unsigned long long)g_nand_fail);
    return on; }

int nand_open(const char *path){
    FILE*f=fopen(path,"rb"); if(!f) return -1;
    fseek(f,0,SEEK_END); long n=ftell(f); rewind(f);
    npages=(u32)(n/528); img=malloc((size_t)npages*528);
    int ok=npages && fread(img,528,npages,f)==npages; fclose(f);
    fprintf(stderr,"nand: %u pages (%u MB)%s\n",npages,npages/2048,n%528?" WARNING: size is not a multiple of 528":"");
    return ok?0:-1;
}
int nand_save(const char*path){ FILE*f=fopen(path,"wb"); if(!f) return -1; size_t n=fwrite(img,528,npages,f); fclose(f); return n==npages?0:-1; }

const u8 *nand_image(size_t*n){ *n=(size_t)npages*528; return img; }
u64 nand_changes(u64*at){ *at=chg_at; return nchg; }

/* SmartMedia ECC: LP07-00, LP15-08, CP5-0<<2|3, inverted */
/* reset of the unit: no command under way. Contents, counters and --nand-fail-after stay */
void nand_reset(void){ mcr=0; cmd=ptr50=ptr01=cmd1=cmd2=uid=0; status=0xC0; }

static u8 par(u32 v){ return (u8)__builtin_parity(v); }
static void ecc256(const u8*d,u8*o){
    u8 cp=0,odd=0,even=0;
    for(int i=0;i<256;i++){ u8 b=d[i]; cp^=b; if(par(b)){ odd^=(u8)i; even^=(u8)~i; } }
    u32 lp=0; for(int i=0;i<8;i++) lp|=(u32)(even>>i&1)<<(2*i)|(u32)(odd>>i&1)<<(2*i+1);
    static const u8 m[6]={0x55,0xAA,0x33,0xCC,0x0F,0xF0}; u32 c=0; for(int i=0;i<6;i++) c|=(u32)par(cp&m[i])<<i;
    o[0]=(u8)~lp; o[1]=(u8)(~lp>>8); o[2]=(u8)((~c&0x3F)<<2|3);
}

static u8 nand_data_in(void){
    static const u8 ids[]={0x98,0,0xA5,0xC0}; u8 v=0xFF;
    if(!img) return 0xFF;
    switch(cmd){
    case 0x90: if(idx==1) v=npages>=262144?0x79:npages>=131072?0x76:npages>=65536?0x75:0x73; else if(idx<4) v=ids[idx]; idx++; return v;
    case 0x70: return status;
    case 0x00: case 0x01: case 0x50:
        if(uid){ if(col<128) v=(u8)((0xA1^(col&15)*0x1D)^(col&16?0xFF:0)); else if(col>=512&&col<528) v=col&1?0xAA:0x55; if(++col>=528) col=0; return v; }   /* 16 made-up bytes and their complement, four times; 55 AA in the spare area */
        if(rdnew){ note("read",page,(int)col,""); rdnew=0; rdpage=page; }
        else if(page!=rdpage&&col==(ptr50?513u:1u)){ note("read-on",page,ptr50?512:0,""); rdpage=page; }   /* the latch always fetches one byte too many: only the second one shows that the read goes on */
        if(page<npages&&col<528) v=img[(size_t)page*528+col];      /* col is 528 when a whole page has been loaded and no address followed */
        if(++col>=528){ col=ptr50?512:0; page++; }
        return v;
    }
    return v;
}
/* DTR reads are pipelined: a read returns the latch and, while CE is active, strobes the next byte
 * into it. Seen in llffs: one dummy read precedes every ID/data/status read, and the status byte is
 * collected after CE has been released. */
static u8 latch;
static u8 dtr_read(void){
    if((mcr&0x60)==0x40){ u8 e[6]; ecc256(eccbuf,e); ecc256(eccbuf+256,e+3); return e[eccrd++%6]; }
    u8 ret=latch;
    if(mcr&0x10){ latch=nand_data_in(); if((mcr&0x60)==0x20&&eccn<512){ eccbuf[eccn++]=latch; if(in_dma) dma_ecc++; else cpu_ecc++; } }
    return ret;
}
static void dtr_write(u8 v){
    if(!img) return;
    if(mcr&1){
        uid=v==0x00&&((cmd2==0x30&&cmd1==0x65)||(cmd2==0x5A&&cmd1==0xB5)); cmd2=cmd1; cmd1=v;   /* unique id: 30 65 00 on Samsung chips, 5A B5 00 on others (dr_smnand) */
        if(v==0xFF){ cmd=0; ptr50=ptr01=cmd1=cmd2=0; status=0xC0; return; }
        if(v==0x10){ if(page<npages&&powered("program",page)){ u8*p=img+(size_t)page*528; for(int i=0;i<528;i++) if(progset[i]) p[i]&=prog[i]; dirty=1; nchg++; chg_at=g_cpu.icount; g_nand_progs++; } status=0xC0; cmd=0; return; }
        if(v==0xD0){ u32 b=era&~31u; if(b+32<=npages&&powered("erase",b)){ memset(img+(size_t)b*528,0xFF,32*528); dirty=1; nchg++; chg_at=g_cpu.icount; g_nand_erases++; } status=0xC0; cmd=0; return; }
        if(v==0x80){ memset(progset,0,sizeof progset); acyc=0; cmd=v; if(ptr50) col=512; return; }
        if(v==0x00||v==0x01||v==0x50){ ptr50=v==0x50; ptr01=v==0x01; }
        cmd=v; acyc=0; idx=0; era=0; if(v<=0x01||v==0x50){ g_nand_reads++; rdnew=1; }
        return;
    }
    if(mcr&2){
        if(cmd==0x60){ era|=(u32)v<<(8*acyc++); return; }
        if(cmd==0x90) return;
        if(acyc==0){ col=ptr50?512u+(v&15):ptr01?256u+v:v; page=0; ptr01=0; } else page|=(u32)v<<(8*(acyc-1));
        acyc++; return;
    }
    if((mcr&0x60)==0x20&&eccn<512) eccbuf[eccn++]=v;
    if(cmd==0x80&&col<528){ prog[col]=v; progset[col]=1; col++; }
}
u32 nand_rd(Dev*d,u32 o,int sz){ (void)sz;
    switch(o){ case 0: return dtr_read(); case 4: return mcr; case 8: return 0; /* never busy */
        case 0xC: return isr; case 0x10: return imr; case 0x14: return spr; case 0x18: return 0; }
    mmio_note(d->base+o,sz,0,0); return 0;
}
void nand_wr(Dev*d,u32 o,int sz,u32 v){
    switch(o){ case 0: dtr_write((u8)v); return;
        case 4: if((v&0x60)==0x60) eccn=0; if((v&0x60)==0x40) eccrd=0; mcr=v; return;
        case 0xC: isr&=~v; return; case 0x10: imr=v; return; case 0x14: spr=v; return; case 0x18: return; }
    mmio_note(d->base+o,sz,1,v);
}

/* DMA block at +0x20: 20 clear, 24 start (bit 31), 28 source, 2C destination, 30 byte count,
 * 34 mode, 38 status (bit 23 done, 22:19 errors). Transfers complete instantly. */
static u32 dma[16];
u32 dma_rd(Dev*d,u32 o,int sz){ if(o>=0x20&&o<0x3C) return dma[(o-0x20)>>2]; mmio_note(d->base+o,sz,0,0); return 0; }
void dma_wr(Dev*d,u32 o,int sz,u32 v){
    if(o<0x20||o>=0x3C||sz!=4){ mmio_note(d->base+o,sz,1,v); return; }
    u32 r=(o-0x20)>>2; dma[r]=v;
    if(r==0) dma[6]=0;
    if(r==1&&(v>>31)){
        u32 src=dma[2],dst=dma[3],n=dma[4]; int ok=1;
        if(src==0xFFFE6000u&&dst<g_ram_size&&n<=g_ram_size-dst){ in_dma=1; for(u32 i=0;i<n;i++) g_ram[dst+i]=dtr_read(); in_dma=0; }
        else if(dst==0xFFFE6000u&&src<g_ram_size&&n<=g_ram_size-src) for(u32 i=0;i<n;i++) dtr_write(g_ram[src+i]);
        else { ok=0; mmio_note(d->base+o,sz,1,v); fprintf(stderr,"[dma] unsupported %08x -> %08x n=%x\n",src,dst,n); }
        dma[6]=ok?0x00800000u:0x00400000u; dma[1]&=0x7FFFFFFFu;
    }
}
void nand_report(FILE*f){ if(dropped) fprintf(f,"== NAND: %llu programs and erases dropped by --nand-fail-after\n",(unsigned long long)dropped);
    fprintf(f,"== NAND: %llu read commands, %llu pages programmed, %llu blocks erased; bytes read with ECC on: %llu by CPU, %llu by DMA\n",(unsigned long long)g_nand_reads,(unsigned long long)g_nand_progs,(unsigned long long)g_nand_erases,(unsigned long long)cpu_ecc,(unsigned long long)dma_ecc); }
