/* Stand-in for boot stages 1 (ROM at BFC00000) and 2 (raw NAND block), of which we have no copy (--boot-nand).
 * It does only what the third stage needs: find /compunit/boot/code/lowboot in the FAT volume of the flash, or the reserve
 * lowboo1 when lowboot is missing or damaged, put it into RAM and leave its size and address where it looks for them.
 * ASSUMED: that the real stages look for the files in this order and test them, and how; the address 80020000 is our choice.
 * Not done: the ECC in the spare area is ignored, and a block counts as bad when its status byte is not exactly FF. One flipped bit makes a
 * file DAMAGED or missing here; whether the real stages would correct it is unknown.
 * Seen in runs: which of two copies of a block counts. Known: the names and that the second is a reserve of the first (from the updater), the parameter words, the flash format.
 * Part of mk4emu; home: the mk4-nav-re project of karpilin. */
#include "machine.h"
#include <stdlib.h>
#include <string.h>
#include <strings.h>

#define LOAD 0x20000u               /* physical; the program must end below its own data at 80080000 */
#define LIMIT 0x60000u
#define CHAIN 0x200000u              /* longest cluster chain that is read: no directory can be longer. A damaged FAT may contain loops */
#define MODULES 0x4308u             /* reset code first, then OS-9000 modules one after the other to the end of the file */

/* ---- SmartMedia blocks: zones of 1024 physical blocks hold 1000 logical ones ---- */
static const u8 *im; static u32 *l2p,nl;
static u32 le(const u8*p,int n){ u32 v=0; while(n--) v=v<<8|p[n]; return v; }
static u32 be(const u8*p,int n){ u32 v=0; while(n--) v=v<<8|*p++; return v; }
/* A power cut while a block is being replaced leaves two copies of it. As the software does when it mounts the flash (seen in runs with
 * --nand-fail-after: it erases the other one): the copy whose last page is written counts, the first one when both are whole. */
static int complete(u32 b){ return be(im+((size_t)b*32+31)*528+518,2)==be(im+(size_t)b*32*528+518,2); }
static void map_blocks(void){
    size_t n; im=nand_image(&n); u32 nb=(u32)(n/(528*32)); nl=(nb+1023)/1024*1000; l2p=malloc(nl*sizeof *l2p); memset(l2p,0xFF,nl*sizeof *l2p);
    for(u32 b=0;b<nb;b++){
        const u8*s=im+(size_t)b*528*32+512; u32 a=be(s+6,2),l=b/1024*1000+(a>>1&0x3FF);
        if(s[5]!=0xFF||a>>11!=2||__builtin_parity(a)||(a>>1&0x3FF)>=1000) continue;       /* bad, free or the card information block */
        u32 use=l2p[l]==~0u||(complete(b)&&!complete(l2p[l]))?b:l2p[l];
        if(l2p[l]!=~0u) fprintf(stderr,"boot: logical block %u is in the flash twice, blocks %u and %u; using %u\n",l,l2p[l],b,use);
        l2p[l]=use; } }
static const u8 *sector(u32 l){ static u8 none[512]; if(l/32>=nl||l2p[l/32]==~0u) return memset(none,0xFF,sizeof none); return im+((size_t)l2p[l/32]*32+l%32)*528; }

/* ---- FAT12/16 volume ---- */
static u32 spc,rootsec,fat0,root,data,ncl; static int fat12;
static int volume(void){
    const u8*m=sector(0); if(m[510]!=0x55||m[511]!=0xAA) return -1;
    u32 part=le(m+454,4); if(part>=nl*32) return -1;
    const u8*b=sector(part); u32 fs=le(b+22,2),t=le(b+19,2); if(!t) t=le(b+32,4);
    spc=b[13]; rootsec=le(b+17,2)/16; if(b[510]!=0x55||b[511]!=0xAA||!spc||!rootsec||!fs) return -1;
    fat0=part+le(b+14,2); root=fat0+b[16]*fs; data=root+rootsec; if(t<=data-part||t>nl*32-part) return -1;
    ncl=(t-(data-part))/spc; if(ncl>65524) return -1;
    fat12=ncl<4086; return 0; }                                    /* the limit of the software, not 4085 */
static u32 follow(u32 c){ u32 o=fat12?c*3/2:c*2,v=sector(fat0+o/512)[o%512]; v|=(u32)sector(fat0+(o+1)/512)[(o+1)%512]<<8;
    if(fat12){ v=c&1?v>>4:v&0xFFF; return v<0xFF0?v:0; } return v<0xFFF0?v:0; }
static u8 *chain(u32 c,u32*n){ u8*b=0; *n=0; if(c<2||c>=ncl+2||!(b=malloc(CHAIN))) return 0;
    for(;c>=2&&c<ncl+2&&*n+spc*512<=CHAIN;c=follow(c)){ for(u32 i=0;i<spc;i++,*n+=512) memcpy(b+*n,sector(data+(c-2)*spc+i),512); }
    return b; }
static int find(const u8*d,u32 n,const char*name,u32*cl,u32*size){
    static const u8 at[13]={1,3,5,7,9,14,16,18,20,22,24,28,30}; char l[262]; memset(l,0,sizeof l);
    for(u32 i=0;i+32<=n&&d[i];i+=32){ const u8*e=d+i;
        if(e[0]==0xE5){ memset(l,0,sizeof l); continue; }
        if(e[11]==0x0F){ int o=((e[0]&0x1F)-1)*13; if(o>=0&&o<247) for(int k=0;k<13;k++) l[o+k]=e[at[k]+1]?0:(char)e[at[k]]; continue; }
        char s[14]; int k=0; for(int j=0;j<8&&e[j]!=' ';j++) s[k++]=(char)e[j];
        if(e[8]!=' '){ s[k++]='.'; for(int j=8;j<11&&e[j]!=' ';j++) s[k++]=(char)e[j]; }
        s[k]=0; int hit=!(e[11]&8)&&!strcasecmp(l[0]?l:s,name); memset(l,0,sizeof l);
        if(hit){ *cl=le(e+26,2); *size=le(e+28,4); return 1; } }
    return 0; }
static u8 *load(const char*name,u32*size){                      /* 0 = no such file, or its clusters end too early */
    static const char*const dir[]={"compunit","boot","code"}; u32 n=rootsec*512,cl; u8*d=malloc(n);
    for(u32 i=0;i<rootsec;i++) memcpy(d+i*512,sector(root+i),512);
    for(int i=0;i<4;i++){ int ok=find(d,n,i<3?dir[i]:name,&cl,size); free(d); if(!ok||!(d=chain(cl,&n))) return 0; }
    if(!*size||n<*size){ free(d); return 0; }
    return d; }

/* every module has to be whole (CRC-24 over all of it gives 800FE3) and the last one must end with the file */
static int whole(const u8*b,u32 n){
    u32 o=MODULES; if(n<=o||n>LIMIT) return 0;
    while(o<n){ if(n-o<0x58||be(b+o,4)!=0x4DAD0002u) return 0;
        u32 z=be(b+o+4,4),c=0xFFFFFF; if(z<0x58||z>n-o) return 0;
        for(u32 i=0;i<z;i++){ c^=(u32)b[o+i]<<16; for(int j=0;j<8;j++) c=(c&0x800000?c<<1^0x800063:c<<1)&0xFFFFFF; }
        if(c!=0x800FE3) return 0;
        o+=z; }
    return 1; }
static void word(u32 pa,u32 v){ v=__builtin_bswap32(v); memcpy(g_ram+pa,&v,4); }
static u32 place(const u8*f,u32 n){ u32 e=LOAD|0x80000000u; memset(g_ram+LOAD,0,LIMIT); memcpy(g_ram+LOAD,f,n); word(0x4004,g_ram_size); word(0x4008,n); word(0x400C,e); return e; }

/* fallback: a file with a third stage for the case that the flash has none that can be used, 0 = there is none */
u32 boot_from_nand(const char*fallback){
    u8*own=0; u32 on=0;
    if(fallback){ FILE*f=fopen(fallback,"rb"); if(!f) perror(fallback); else { own=malloc(LIMIT+1); on=(u32)fread(own,1,LIMIT+1,f); fclose(f);
        if(!on||on>LIMIT){ fprintf(stderr,"boot: %s is empty or too large, not used\n",fallback); free(own); own=0; } } }
    static const char*const name[]={"lowboot","lowboo1"}; u32 entry=0; map_blocks();
    if(volume()) fprintf(stderr,"boot: no FAT volume in the flash\n");
    else for(int i=0;i<2&&!entry;i++){ u32 n=0; u8*f=load(name[i],&n); int ok=f&&whole(f,n);
        fprintf(stderr,"boot: /compunit/boot/code/%s in the flash: %s",name[i],f?ok?"good":"DAMAGED":"missing"); fprintf(stderr,f?", %u bytes\n":"\n",n);
        if(ok){ entry=place(f,n); if(own&&(on!=n||memcmp(own,f,n))) fprintf(stderr,"boot: NOTE: %s differs from it and is not used; it takes a new flash image to start it from there\n",fallback); }
        free(f); }
    if(!entry&&own){ entry=place(own,on); fprintf(stderr,"boot: NOT from the flash, starting %s\n",fallback); }
    free(own); free(l2p); return entry; }
