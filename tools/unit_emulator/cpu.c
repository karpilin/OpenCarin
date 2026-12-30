/* CPU core: MIPS I integer core with the TX39 additions this firmware uses.
 * Part of mk4emu; home: the mk4-nav-re project of karpilin.
 * branch-likely, MULT/MULTU/MADD/MADDU with rd, SYNC, CACHE (nop), SDBBP/DERET, CP0 Config.
 * Loads are interlocked on TX39, so there is no architectural load delay slot.
 * There is no FPU: every COP1 instruction raises CpU(1). */
#include "cpu.h"
#include <string.h>

static inline u32 rd32(const u8 *p){ u32 v; memcpy(&v,p,4); return __builtin_bswap32(v); }
static inline u32 rd16(const u8 *p){ u16 v; memcpy(&v,p,2); return __builtin_bswap16(v); }
static inline void wr32(u8 *p,u32 v){ v=__builtin_bswap32(v); memcpy(p,&v,4); }
static inline void wr16(u8 *p,u32 v){ u16 w=__builtin_bswap16((u16)v); memcpy(p,&w,2); }

void cpu_flush_fetch(Cpu *c){ c->fvpage=1; c->fptr=0; }

void cpu_reset(Cpu *c,u32 prid,u32 config){
    memset(c->r,0,sizeof c->r); memset(c->cp0,0,sizeof c->cp0); memset(c->tlb,0,sizeof c->tlb);
    c->hi=c->lo=0; c->pc=0xBFC00000u; c->npc=c->pc+4; c->ds=c->nds=0;
    c->cp0[C0_STATUS]=ST_BEV; c->cp0[C0_PRID]=prid; c->cp0[C0_CONFIG]=config;
    c->trace_hi=0xFFFFFFFFu;
    cpu_flush_fetch(c);
}

void cpu_exception(Cpu *c,int code,u32 extra){
    u32 st=c->cp0[C0_STATUS];
    u32 cause=(c->cp0[C0_CAUSE]&0x300u)|c->irq_ip|((u32)code<<2)|extra;
    u32 epc=c->ipc;
    int refill = (extra&1); extra&=~1u; cause&=~1u;
    if(c->ds){ cause|=0x80000000u; epc-=4; }
    c->cp0[C0_EPC]=epc; c->cp0[C0_CAUSE]=cause;
    c->cp0[C0_STATUS]=(st&~0x3Fu)|((st&0xFu)<<2);
    u32 base=(st&ST_BEV)?0xBFC00100u:0x80000000u;
    u32 vec=refill?base:base+0x80;
    c->pc=vec; c->npc=vec+4; c->ds=c->nds=0;
    if(code==EXC_SYS){ boot_marker(c); if(c->sysc) log_syscall(c); }     /* the marker first: it says that the kernel's tables are valid */
    c->exc_count[code]++; c->dirty=1;
    c->hist[c->histn++&63]=vec;
    static u32 nlog; /* capped: an exception storm would fill the disk */
    if(c->exc_log && (code!=EXC_INT||c->exc_log>1) && nlog++<20000)
        fprintf(stderr,"[exc] code=%d epc=%08x bd=%d badva=%08x cause=%08x sr=%08x ra=%08x icount=%llu\n",
            code,epc,cause>>31,c->cp0[C0_BADVADDR],cause,st,c->r[31],(unsigned long long)c->icount);
}

/* Address translation. Returns 0 ok, otherwise an exception code; *refill set for a UTLB miss. */
static int xlate(Cpu *c,u32 va,int wr,u32 *pa,int *refill){
    *refill=0;
    if(va>=0x80000000u){
        if(c->cp0[C0_STATUS]&ST_KUC) return wr?EXC_ADES:EXC_ADEL;
        if(va<0xC0000000u){ *pa=va&0x1FFFFFFFu; return 0; }
        if(va>=0xFF000000u||!c->tlb_on){ *pa=va; return 0; }     /* fixed I/O segment */
    }
    if(!c->tlb_on){
        /* R3900 without MMU: kuseg -> phys + 0x40000000 (nothing is decoded there on this board) */
        *pa=va+0x40000000u; return 0;
    }
    u32 asid=c->cp0[C0_ENTRYHI]&0xFC0u;
    for(int i=0;i<TLB_N;i++){
        TlbEnt *t=&c->tlb[i]; u32 m=t->mask|0xFFFu;
        if(((va^t->hi)&~m)==0 && ((t->lo&0x100)||(t->hi&0xFC0u)==asid)){
            if(!(t->lo&0x200)) return wr?EXC_TLBS:EXC_TLBL;
            if(wr&&!(t->lo&0x400)) return EXC_MOD;
            *pa=(t->lo&~m)|(va&m); return 0;
        }
    }
    *refill=va<0x80000000u;
    return wr?EXC_TLBS:EXC_TLBL;
}
int cpu_translate(Cpu *c,u32 va,int wr,u32 *pa){ int r; return xlate(c,va,wr,pa,&r); }

static void mem_fault(Cpu *c,int code,u32 va,int refill){
    if(code==EXC_ADEL||code==EXC_ADES||code<=EXC_TLBS) c->cp0[C0_BADVADDR]=va;
    if(code<=EXC_TLBS) c->cp0[C0_ENTRYHI]=(va&~0xFFFu)|(c->cp0[C0_ENTRYHI]&0xFC0u);
    cpu_exception(c,code,refill);
}

static inline int load(Cpu *c,u32 va,int size,u32 *v){
    if(__builtin_expect(!(va&(size-1)) && va-0x80000000u<0x40000000u && !(c->cp0[C0_STATUS]&(ST_KUC|ST_ISC)),1)){
        u32 pa=va&0x1FFFFFFFu;
        if(pa<g_ram_size){ const u8*p=g_ram+pa; *v=size==4?rd32(p):size==2?rd16(p):*p; return 0; }
        if(pa-ROM_PHYS<g_rom_size){ const u8*p=g_rom+(pa-ROM_PHYS); *v=size==4?rd32(p):size==2?rd16(p):*p; return 0; }
    }
    u32 pa; int ref,e;
    if(va&(size-1)){ mem_fault(c,EXC_ADEL,va,0); return 1; }
    if((e=xlate(c,va,0,&pa,&ref))){ mem_fault(c,e,va,ref); return 1; }
    if((c->cp0[C0_STATUS]&ST_ISC) && !(va>=0xA0000000u&&va<0xC0000000u) && va<0xFF000000u){ *v=0; return 0; }
    if(pa<=g_ram_size-4){ const u8*p=g_ram+pa; *v=size==4?rd32(p):size==2?rd16(p):*p; return 0; }
    if(pa-ROM_PHYS<g_rom_size){ const u8*p=g_rom+(pa-ROM_PHYS); *v=size==4?rd32(p):size==2?rd16(p):*p; return 0; }
    c->dirty=1;
    if(bus_read(c,pa,size,v)){ mem_fault(c,EXC_DBE,va,0); return 1; }
    return 0;
}
static inline int store(Cpu *c,u32 va,int size,u32 v){
    if(__builtin_expect(!(va&(size-1)) && va-0x80000000u<0x40000000u && !(c->cp0[C0_STATUS]&(ST_KUC|ST_ISC)),1)){
        u32 pa=va&0x1FFFFFFFu;
        if(pa<g_ram_size){ u8*p=g_ram+pa;
            if(__builtin_expect(c->probe,0)){ u32 o=size==4?rd32(p):size==2?rd16(p):*p; if(o!=(size==4?v:size==2?(v&0xFFFF):(v&0xFF))) c->dirty=1; }
            if(size==4)wr32(p,v); else if(size==2)wr16(p,v); else *p=(u8)v; return 0; }
    }
    u32 pa; int ref,e;
    if(va&(size-1)){ mem_fault(c,EXC_ADES,va,0); return 1; }
    if((e=xlate(c,va,1,&pa,&ref))){ mem_fault(c,e,va,ref); return 1; }
    if((c->cp0[C0_STATUS]&ST_ISC) && !(va>=0xA0000000u&&va<0xC0000000u) && va<0xFF000000u) return 0; /* cache isolated */
    c->dirty=1;
    if(pa<=g_ram_size-4){ u8*p=g_ram+pa; if(size==4)wr32(p,v); else if(size==2)wr16(p,v); else *p=(u8)v; return 0; }
    if(bus_write(c,pa,size,size==4?v:size==2?(v&0xFFFF):(v&0xFF))){ mem_fault(c,EXC_DBE,va,0); return 1; }
    return 0;
}

static int fetch_page(Cpu *c,u32 pc){
    u32 pa; int ref,e;
    if(pc&3){ mem_fault(c,EXC_ADEL,pc,0); return 1; }
    if((e=xlate(c,pc,0,&pa,&ref))){ mem_fault(c,e,pc,ref); return 1; }
    u32 pg=pa&~0xFFFu;
    if(pg<g_ram_size) c->fptr=g_ram+pg;
    else if(pg-ROM_PHYS<g_rom_size) c->fptr=g_rom+(pg-ROM_PHYS);
    else { cpu_flush_fetch(c); mem_fault(c,EXC_IBE,pc,0); return 1; }
    c->fvpage=pc&~0xFFFu;
    return 0;
}

static void write_cp0(Cpu *c,int n,u32 v){
    switch(n){
    case C0_STATUS: c->cp0[n]=v; cpu_flush_fetch(c); break;
    case C0_CAUSE: c->cp0[n]=(c->cp0[n]&~0x300u)|(v&0x300u); break;
    case C0_PRID: case C0_BADVADDR: break;
    case C0_EPC: c->cp0[n]=v; break;
    default: c->cp0[n]=v; if(n==C0_ENTRYHI) cpu_flush_fetch(c);
    }
}

#define RS ((w>>21)&31)
#define RT ((w>>16)&31)
#define RD ((w>>11)&31)
#define SA ((w>>6)&31)
#define IMM ((u32)(s32)(int16_t)w)
#define UIMM (w&0xFFFFu)
#define R(i) c->r[i]
#define SETR(i,v) do{ u32 v_=(v); c->r[i]=v_; c->r[0]=0; }while(0)
#define EXC(code,x) do{ cpu_exception(c,code,x); goto next; }while(0)
#define JUMPTO(t) do{ c->npc=(t); c->nds=1; c->hist[c->histn++&63]=c->npc; }while(0)
#define BR(cond) do{ if(cond) JUMPTO(c->ipc+4+(IMM<<2)); else c->nds=1; }while(0)
#define BRL(cond) do{ if(cond) JUMPTO(c->ipc+4+(IMM<<2)); else { c->pc=c->npc; c->npc=c->pc+4; } }while(0)

/* in front of the instruction at pc while c->dbg is set: 1 = stop here (c->halt is set), 2 = the fetch raised an exception, 0 = go on */
static int dbg_look(Cpu *c,u32 pc){
    if(c->dbg&1) for(int i=0;i<c->nbrk;i++) if(c->brk[i]==pc){ c->halt=2; return 1; }
    if(c->dbg&2){
        if(((pc&~0xFFFu)!=c->fvpage || (pc&3)) && fetch_page(c,pc)) return 2;
        if(debug_insn(c,pc,rd32(c->fptr+(pc&0xFFFu)))) return 1; }
    return 0; }

void cpu_run(Cpu *c,u64 until){
    while(c->icount<until && !c->halt){
        u32 st=c->cp0[C0_STATUS];
        if(__builtin_expect((st&ST_IEC) && ((c->irq_req&&(st&0x8000u))||(c->cp0[C0_CAUSE]&st&0x300u)),0)){
            c->ipc=c->pc; c->ds=c->nds; c->nds=0;
            cpu_exception(c,EXC_INT,0);
        }
        u32 pc=c->pc;
        c->ipc=pc; c->ds=c->nds; c->nds=0;
        /* Debugging costs a run one test per instruction, of c->dbg. Bit 0 says that the page being executed holds an
         * address of brk[]: it is worked out when the page changes, so a breakpoint is compared only in its own page.
         * Bit 1 is set by debug.c while it wants to see every instruction. */
        if(__builtin_expect((pc&~0xFFFu)!=c->fvpage || (pc&3),0)){
            if(c->nbrk){ c->dbg&=(u8)~1u; for(int i=0;i<c->nbrk;i++) if(!((c->brk[i]^pc)&~0xFFFu)) c->dbg|=1; }
            if(c->dbg){ int k=dbg_look(c,pc); if(k==1){ c->nds=c->ds; return; } if(k==2){ c->icount++; continue; } }
            if(((pc&~0xFFFu)!=c->fvpage || (pc&3)) && fetch_page(c,pc)){ c->icount++; continue; }
        }
        else if(__builtin_expect(c->dbg,0)){ if(dbg_look(c,pc)==1){ c->nds=c->ds; return; } }
        u32 w=rd32(c->fptr+(pc&0xFFFu));
        c->pc=c->npc; c->npc=c->pc+4;
        c->icount++;
        u32 a,b,v; 
        switch(w>>26){
        case 0:
            a=R(RS); b=R(RT);
            switch(w&63){
            case 0: SETR(RD,b<<SA); break;
            case 2: SETR(RD,b>>SA); break;
            case 3: SETR(RD,(u32)((s32)b>>SA)); break;
            case 4: SETR(RD,b<<(a&31)); break;
            case 6: SETR(RD,b>>(a&31)); break;
            case 7: SETR(RD,(u32)((s32)b>>(a&31))); break;
            case 8: JUMPTO(a); break;
            case 9: SETR(RD,pc+8); JUMPTO(a); break;
            case 12: EXC(EXC_SYS,0);
            case 13: EXC(EXC_BP,0);
            case 14: EXC(EXC_BP,0);              /* SDBBP: debug exception not modelled */
            case 15: break;                      /* SYNC */
            case 16: SETR(RD,c->hi); break;
            case 17: c->hi=a; break;
            case 18: SETR(RD,c->lo); break;
            case 19: c->lo=a; break;
            case 24: { s64 p=(s64)(s32)a*(s32)b; c->hi=(u32)((u64)p>>32); c->lo=(u32)p; SETR(RD,c->lo);} break;
            case 25: { u64 p=(u64)a*b; c->hi=(u32)(p>>32); c->lo=(u32)p; SETR(RD,c->lo);} break;
            case 26: if(!b){ c->lo=(s32)a<0?1u:0xFFFFFFFFu; c->hi=a; }
                     else if(a==0x80000000u&&b==0xFFFFFFFFu){ c->lo=a; c->hi=0; }
                     else { c->lo=(u32)((s32)a/(s32)b); c->hi=(u32)((s32)a%(s32)b); } break;
            case 27: if(!b){ c->lo=0xFFFFFFFFu; c->hi=a; } else { c->lo=a/b; c->hi=a%b; } break;
            case 32: v=a+b; if(~(a^b)&(a^v)&0x80000000u) EXC(EXC_OV,0); SETR(RD,v); break;
            case 33: SETR(RD,a+b); break;
            case 34: v=a-b; if((a^b)&(a^v)&0x80000000u) EXC(EXC_OV,0); SETR(RD,v); break;
            case 35: SETR(RD,a-b); break;
            case 36: SETR(RD,a&b); break;
            case 37: SETR(RD,a|b); break;
            case 38: SETR(RD,a^b); break;
            case 39: SETR(RD,~(a|b)); break;
            case 42: SETR(RD,(s32)a<(s32)b); break;
            case 43: SETR(RD,a<b); break;
            default: EXC(EXC_RI,0);
            } break;
        case 1:
            a=R(RS);
            switch(RT){
            case 0: BR((s32)a<0); break;
            case 1: BR((s32)a>=0); break;
            case 2: BRL((s32)a<0); break;
            case 3: BRL((s32)a>=0); break;
            case 16: SETR(31,pc+8); BR((s32)a<0); break;
            case 17: SETR(31,pc+8); BR((s32)a>=0); break;
            case 18: SETR(31,pc+8); BRL((s32)a<0); break;
            case 19: SETR(31,pc+8); BRL((s32)a>=0); break;
            default: EXC(EXC_RI,0);
            } break;
        case 3: SETR(31,pc+8); /* fallthrough */
        case 2: JUMPTO(((pc+4)&0xF0000000u)|((w&0x03FFFFFFu)<<2)); break;
        case 4: BR(R(RS)==R(RT)); break;
        case 5: BR(R(RS)!=R(RT)); break;
        case 6: BR((s32)R(RS)<=0); break;
        case 7: BR((s32)R(RS)>0); break;
        case 20: BRL(R(RS)==R(RT)); break;
        case 21: BRL(R(RS)!=R(RT)); break;
        case 22: BRL((s32)R(RS)<=0); break;
        case 23: BRL((s32)R(RS)>0); break;
        case 8: a=R(RS); b=IMM; v=a+b; if(~(a^b)&(a^v)&0x80000000u) EXC(EXC_OV,0); SETR(RT,v); break;
        case 9: SETR(RT,R(RS)+IMM); break;
        case 10: SETR(RT,(s32)R(RS)<(s32)IMM); break;
        case 11: SETR(RT,R(RS)<IMM); break;
        case 12: SETR(RT,R(RS)&UIMM); break;
        case 13: SETR(RT,R(RS)|UIMM); break;
        case 14: SETR(RT,R(RS)^UIMM); break;
        case 15: SETR(RT,UIMM<<16); break;
        case 16:
            if((st&ST_KUC)&&!(st&0x10000000u)) EXC(EXC_CPU,0);
            if(w&0x02000000u){
                switch(w&63){
                case 16: c->cp0[C0_STATUS]=(st&~0xFu)|((st>>2)&0xFu); cpu_flush_fetch(c); /* RFE */
                    if(__builtin_expect(c->sysc!=0,0)){ log_sysret(c); }
                    break;
                case 2: case 6: { int i=(w&63)==2?(c->cp0[C0_INDEX]>>8)&63:(int)(c->icount&63);
                    if((w&63)==6&&i<8)i+=8;
                    c->tlb[i].hi=c->cp0[C0_ENTRYHI]; c->tlb[i].lo=c->cp0[C0_ENTRYLO];
                    c->tlb[i].mask=c->cp0[C0_PAGEMASK]; cpu_flush_fetch(c); } break;
                case 1: { int i=(c->cp0[C0_INDEX]>>8)&63; c->cp0[C0_ENTRYHI]=c->tlb[i].hi;
                    c->cp0[C0_ENTRYLO]=c->tlb[i].lo; c->cp0[C0_PAGEMASK]=c->tlb[i].mask; } break;
                case 8: { u32 h=c->cp0[C0_ENTRYHI]; c->cp0[C0_INDEX]=0x80000000u;
                    for(int i=0;i<TLB_N;i++){ u32 m=c->tlb[i].mask|0xFFFu;
                        if(((h^c->tlb[i].hi)&~m)==0&&((c->tlb[i].lo&0x100)||((h^c->tlb[i].hi)&0xFC0u)==0)){ c->cp0[C0_INDEX]=(u32)i<<8; break; } } } break;
                case 31: c->pc=c->cp0[C0_DEPC]; c->npc=c->pc+4; break; /* DERET (approx.) */
                default: EXC(EXC_RI,0);
                }
            } else switch(RS){
                case 0: v=c->cp0[RD]; if(RD==C0_CAUSE) v=(v&~0xFC00u)|c->irq_ip; SETR(RT,v); break;
                case 4: write_cp0(c,RD,R(RT)); break;
                case 8: /* BC0x: CpCond is 1 (write buffer empty) */
                    switch(RT&3){ case 0: BR(0); break; case 1: BR(1); break; case 2: BRL(0); break; case 3: BRL(1); break; } break;
                default: EXC(EXC_RI,0);
            } break;
        case 17: EXC(EXC_CPU,1u<<28);
        case 18: EXC(EXC_CPU,2u<<28);
        case 19: EXC(EXC_CPU,3u<<28);
        case 28: { a=R(RS); b=R(RT); u64 acc=((u64)c->hi<<32)|c->lo;
            if((w&63)==0) acc+=(u64)((s64)(s32)a*(s32)b); else if((w&63)==1) acc+=(u64)a*b; else EXC(EXC_RI,0);
            c->hi=(u32)(acc>>32); c->lo=(u32)acc; SETR(RD,c->lo); } break;
        case 32: if(!load(c,R(RS)+IMM,1,&v)) SETR(RT,(u32)(s32)(int8_t)v); break;
        case 33: if(!load(c,R(RS)+IMM,2,&v)) SETR(RT,(u32)(s32)(int16_t)v); break;
        case 35: if(!load(c,R(RS)+IMM,4,&v)) SETR(RT,v); break;
        case 36: if(!load(c,R(RS)+IMM,1,&v)) SETR(RT,v); break;
        case 37: if(!load(c,R(RS)+IMM,2,&v)) SETR(RT,v); break;
        case 34: a=R(RS)+IMM; if(!load(c,a&~3u,4,&v)){ int s=(a&3)*8; SETR(RT,s?(v<<s)|(R(RT)&((1u<<s)-1)):v);} break;
        case 38: a=R(RS)+IMM; if(!load(c,a&~3u,4,&v)){ int s=(3-(a&3))*8; SETR(RT,s?(v>>s)|(R(RT)&~(0xFFFFFFFFu>>s)):v);} break;
        case 40: store(c,R(RS)+IMM,1,R(RT)); break;
        case 41: store(c,R(RS)+IMM,2,R(RT)); break;
        case 43: store(c,R(RS)+IMM,4,R(RT)); break;
        case 42: a=R(RS)+IMM; for(u32 i=a&3,k=0;i<4;i++,k++) if(store(c,(a&~3u)+i,1,R(RT)>>(24-8*k))) break; break;
        case 46: a=R(RS)+IMM; { int n=a&3; for(int i=0;i<=n;i++) if(store(c,(a&~3u)+i,1,R(RT)>>(8*(n-i)))) break; } break;
        case 47: break;                          /* CACHE: caches are not modelled */
        case 48: EXC(EXC_CPU,0);
        case 49: case 57: EXC(EXC_CPU,1u<<28);
        case 50: case 58: EXC(EXC_CPU,2u<<28);
        case 51: case 59: EXC(EXC_CPU,3u<<28);
        default: EXC(EXC_RI,0);
        }
    next:
        if(__builtin_expect(c->trace!=0,0) && pc>=c->trace_lo && pc<c->trace_hi){
            int d=-1; u32 op=w>>26;
            if(op==0||op==28) d=RD; else if((op>=8&&op<=15)||(op>=32&&op<=38)||(op==16&&RS==0)) d=RT; else if(op==3) d=31;
            if(op==40||op==41||op==43) fprintf(c->trace,"%08x %08x [%08x]=%08x\n",pc,w,R(RS)+IMM,R(RT));
            else if(d>0) fprintf(c->trace,"%08x %08x r%d=%08x\n",pc,w,d,c->r[d]);
            else fprintf(c->trace,"%08x %08x\n",pc,w);
        }
    }
}