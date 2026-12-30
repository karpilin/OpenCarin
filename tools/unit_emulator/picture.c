/* The picture on the monitor, composed from the display controller registers and RAM, and a PNG writer without zlib.
 * Planes 140 over 100, colour keys, address latch; run-length mode and overlay tiles are written from the driver code
 * and were never exercised by the firmware so far. Not drawn: crosshair, effect of registers 404/444.
 * Part of mk4emu; home: the mk4-nav-re project of karpilin. */
#include "machine.h"
#include <stdlib.h>
#include <string.h>

#define MAXW PICTURE_MAXW
#define MAXH PICTURE_MAXH
static u16 cur[MAXW*MAXH]; static u8 done[MAXW*MAXH];
static u32 phys(const u32*r,u32 a){ a&=0x1FFFFFFF; if(a<0x1000000) a|=(r[0xA00/4]&0x1F)<<24; return a; }
static u8 b8(u32 a){ return a<g_ram_size?g_ram[a]:0; }
static u16 b16(u32 a){ return a<g_ram_size-1?(u16)(g_ram[a]<<8|g_ram[a+1]):0; }
static void put(int i,u32 c){ if(!done[i]){ cur[i]=(u16)c; done[i]=1; } }
static void plane(const u32*r,u32 shown,u32 off,int n){
    if(!(r[(off+4)/4]&1)) return;
    u32 a=phys(r,shown), key=r[(off+0x300)/4]; int mode=r[(off+0x10)/4]&3;
    if(mode==3){
        if(r[0xA04/4]&1) for(int i=0;i<n;){                /* run-length code; plain pictures pass through unchanged */
            u32 v=b16(a); a+=2;
            if(v&0x8000){ int k=b16(a); a+=2; if(k<1) k=1; v&=0x7FFF; if(k>n-i) k=n-i; if(v==key) i+=k; else while(k--) put(i++,v); }
            else { if(v!=key) put(i,v); i++; } }
        else for(int i=0;i<n;i++,a+=2){ u32 v=b16(a)&0x7FFF; if(v!=key) put(i,v); }
        return; }
    int bits=2<<mode, per=8/bits;
    for(int i=0;i<n;i++){ u32 p=(b8(a+i/per)>>(8-bits*(i%per+1)))&((1<<bits)-1), v=r[0xC00/4+p]&0x7FFF; if(v!=key) put(i,v); }
}
static void overlay(const u32*r,int w,int h){              /* 512x256 tiles, 4 bpp; position below both planes is inferred */
    if(!(r[4]&1)) return;
    u32 a=phys(r,r[0]), pool=a&~0xFFFFFu; int row=((a>>16)&15)+1, x0=(int)((a&0xFC)<<1)+(int)(r[1]&7), y=(a>>8)&0xFF;
    #define LINK(t,tab) ((t)>=1&&(t)<=15&&(r[(tab)/4+(t)-1]&15)?(int)(r[(tab)/4+(t)-1]&15):(t))
    for(int j=0;j<h;j++){ int t=row,x=x0;
        for(int i=0;i<w;i++){ u8 v=b8(pool+((u32)(t-1)<<16)+((u32)y<<8)+(x>>1)); put(j*w+i,r[0x300/4+((v>>(x&1?0:4))&15)]&0x7FFF);
            if(++x==512){ x=0; t=LINK(t,0x18); } }
        if(++y==256){ y=0; row=LINK(row,0x54); } }
}
const u16 *picture_compose(int*pw,int*ph,int*on){
    const u32*r=gdc_regs(); u32 w=r[0x70C/4],h=r[0x724/4];
    if(!w||!h||w>MAXW||h>MAXH){ w=400; h=234; memset(cur,0,w*h*2); *pw=(int)w; *ph=(int)h; *on=0; return cur; }
    int n=(int)(w*h); memset(cur,0,n*2); *pw=(int)w; *ph=(int)h;
    if(!(r[0x738/4]&1)){ *on=0; return cur; }
    memset(done,0,n); plane(r,g_gdc_shown[1],0x140,n); plane(r,g_gdc_shown[0],0x100,n); overlay(r,(int)w,(int)h);
    *on=1; return cur;
}

/* 5-bit components widened to 8 bits */
size_t picture_rgb(const u16*px,int w,int h,u8*q){
    u8*o=q; for(int i=0;i<w*h;i++){ u32 v=px[i]; for(int s=10;s>=0;s-=5){ u32 k=v>>s&31; *q++=(u8)(k<<3|k>>2); } }
    return (size_t)(q-o); }

/* PNG with uncompressed deflate blocks, so that no library is needed */
static u32 crc_t[256];
u32 crc32_of(const u8*b,size_t n){ u32 c=~0u; if(!crc_t[1]) for(u32 i=0;i<256;i++){ u32 v=i; for(int k=0;k<8;k++) v=v&1?0xEDB88320u^v>>1:v>>1; crc_t[i]=v; } while(n--) c=crc_t[(c^*b++)&255]^c>>8; return ~c; }
static void p32(u8*p,u32 v){ p[0]=(u8)(v>>24); p[1]=(u8)(v>>16); p[2]=(u8)(v>>8); p[3]=(u8)v; }
static u8*chunk(u8*p,const char*t,u32 n){ p32(p,n); memcpy(p+4,t,4); p32(p+8+n,crc32_of(p+4,n+4)); return p+12+n; }
size_t picture_png(const u16*px,int w,int h,u8**out){           /* *out is malloc'ed */
    size_t raw=(size_t)h*(1+3*(size_t)w); u8*d=malloc(raw),*o=malloc(raw+raw/65535*5+100),*p=o; if(!d||!o) abort();
    for(int y=0;y<h;y++){ u8*q=d+(size_t)y*(1+3*(size_t)w); *q=0; picture_rgb(px+(size_t)y*w,w,1,q+1); }
    memcpy(p,"\x89PNG\r\n\x1a\n",8); p+=8; p32(p+8,(u32)w); p32(p+12,(u32)h); memcpy(p+16,"\x08\x02\0\0\0",5); p=chunk(p,"IHDR",13);
    u8*z=p+8; *z++=0x78; *z++=1; for(size_t i=0;i<raw;){ size_t k=raw-i>65535?65535:raw-i; *z++=i+k==raw; *z++=(u8)k; *z++=(u8)(k>>8); *z++=(u8)~k; *z++=(u8)(~k>>8); memcpy(z,d+i,k); z+=k; i+=k; }
    u32 a=1,b=0; for(size_t i=0;i<raw;i++){ a=(a+d[i])%65521; b=(b+a)%65521; }
    p32(z,b<<16|a); z+=4;
    p=chunk(p,"IDAT",(u32)(z-p-8)); p=chunk(p,"IEND",0); free(d); *out=o; return (size_t)(p-o);
}
int picture_save(const char*path){ int w,h,on; const u16*px=picture_compose(&w,&h,&on); u8*o; size_t n=picture_png(px,w,h,&o);
    FILE*f=fopen(path,"wb"); int bad=!f||fwrite(o,1,n,f)!=n; if(f&&fclose(f)) bad=1;
    free(o); return bad?-1:0; }
