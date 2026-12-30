/* Machine model for the main board of the RoadRunner (RR) unit, BMWC01S: bus decode, device table, access log.
 * Part of mk4emu; home: the mk4-nav-re project of karpilin. */
#ifndef MACHINE_H
#define MACHINE_H
#include "cpu.h"

typedef struct Dev Dev;
struct Dev {
    const char *name;
    u32 base, size;                                  /* physical address (0xFFxxxxxx = identity) */
    u32  (*rd)(Dev *d, u32 off, int size);           /* NULL: storage-only stub (reads back writes) */
    void (*wr)(Dev *d, u32 off, int size, u32 v);
    u32 fill;                                        /* value of never-written stub registers */
    int modelled;                                    /* 0 = everything here goes to the access log */
    int idx;
    u32 *store;                                      /* stub storage, one word per 4 bytes */
};
extern Cpu g_cpu;
extern int g_mmio_trace;
extern u64 g_cpu_hz;                                 /* emulated instructions per emulated second */

void machine_init(void);
void machine_run(u64 max_insn);
Dev *machine_find(u32 pa);
void machine_override(u32 pa, u32 val);              /* force reads of a register */
void machine_report(FILE *f);
int  machine_wants_reset(void);                      /* stopped because the software asked for a reset of the unit */
void machine_request_reset(void);                    /* called by the GPIO model: stop before the next instruction */
int  machine_reset(void);                            /* reset in place, the run can go on; -1: refused, halt is now HALT_LOOP */
extern const char *g_loop_why;                       /* why the machine is in HALT_LOOP */
void debug_reset(void); void os9_reset(void);        /* called by machine_reset(): what they know of the old start is void */
extern u64 g_resets;                                 /* resets in place so far */
extern u64 g_kernel_at, g_led_at; long long mark_ms(u64 at);   /* marks of the start (machine.c); -1: not reached since the last reset */
void machine_builtin_rom(void);                      /* no --rom: the stand-in for the boot ROM */
int  machine_boot_load(const char *path, u32 pa); int machine_boot_poke(u32 pa, u32 val); void machine_boot_entry(u32 va);
void machine_boot_nand(const char *fallback);        /* --boot-nand, --boot-fallback */
int  machine_boot(void);                             /* play the boot stages before lowboot: --boot-nand, --load, --poke, --entry; -1: nothing to start */
enum { HALT_SIGNAL=1, HALT_BREAK, HALT_RESTART, HALT_OFF, HALT_RESET, HALT_LOOP, HALT_STOP };  /* values of g_cpu.halt; HALT_STOP: the debugger paused the run, it can go on */
void mmio_note(u32 pa, int size, int wr, u32 val);   /* add to the access log */
void describe_pc(FILE *f, u32 pc);                   /* pc -> OS-9000 module + offset */
const u8 *machine_peek(u32 va, u32 n);               /* n bytes of RAM or ROM for looking, 0 = not there; no device is touched */
u64  machine_ticks(u32 hz);                          /* emulated time in units of 1/hz */
double machine_cpu_load(void);                       /* 0..1 over the last emulated second; -1 = not known */

/* interrupt controller */
void irq_set(int source, int level);
void irc_pulse(void);                                /* one-pulse-per-second line of the GPS receiver, source 29 */

/* devices (dev_*.c) */
extern Dev g_devs[]; extern int g_ndevs;
void spil_poll(void); void spil_log(const char *prefix); void spil_report(FILE *f);
extern int g_console_spil, g_console_16550;          /* channel wired to stdio, -1 = none */
extern int g_spil_fast;                              /* 1: no byte times on SPIL channels 1-3 and on console input */
int console_input(const u8*b,int n);                 /* type at the firmware's console; -1 = queue full, nothing taken */
#define ADC_GYRO 0x002                               /* selector of the gyro input */
void adc_set(int selector,u32 value);                /* 12-bit reading of one ADC input; selector -1 = all 512 */
void bus_log(const char*p); void speech_log(const char*prefix); int bus_script(const char*p);
typedef struct { int value,index; } SpeechState;     /* start with {0,0} at every clip */
void speech_decode(SpeechState*s,const u8*adpcm,size_t n,s16*out);       /* 2n samples, 16000 per second */
typedef struct { u64 at; u32 len,crc; u8*data; } SpeechClip;       /* one transfer to the speech output: when it started, its ADPCM bytes */
u64 speech_clips(u64*first); const SpeechClip *speech_clip(u64 number);      /* clips so far, *first = the oldest one kept; 0 = not kept */
extern int g_idle_skip, g_no_stdin; u64 devices_next_event(void);
void timer_poll(void); void gpio_edge(int pin); void devices_reset(void);
void nvram_bytes(u8 *out8192); int nvram_load(const char *path); int nvram_save(const char *path);   /* NVSRAM contents as a file */
int power_log_open(const char*path); void power_log(const char*fmt,...) __attribute__((format(printf,1,2)));
void power_line(int high);                           /* GPIO FF908000 bit 1; high = the car wants the unit off */
int power_hold_released(void);                       /* the software has let go of its power supply (FF905110 bit 1) */
void gdc_poll(void); void gdc_log(const char *path); int gdc_save_regs(const char *path); void gdc_report(FILE *f);
void nand_report(FILE *f); void nand_reset(void); int  nand_open(const char *path); int nand_save(const char *path); int nand_log(const char *path);
extern u64 g_nand_fail;                              /* programs and erases carried out before the supply "fails" */
u32 boot_from_nand(const char*fallback);             /* bootnand.c: entry address, 0 = nothing usable in the flash and no fallback file */
int atapi_open(const char*p); int atapi_patch(const char*p); int atapi_log(const char*p); void atapi_poll(void); u64 atapi_next(void); void atapi_report(FILE*f);
extern u32 g_drive_latency,g_drive_seek,g_drive_rate,g_drive_eject;   /* us; ms, KB/s and ms with 0 = off: see the usage text */
extern int g_drive_attention;
typedef struct { const char*label; u64 ejects,own_ejects,own_at,unknown; } DriveInfo;   /* label 0 = no ISO 9660 volume; own: without the eject key */
void atapi_info(DriveInfo*d);
int atapi_media(const char*path,const char*name); int atapi_state(u64*sectors_read); void atapi_settle(void);   /* path 0 = take the disc out */
typedef struct { u64 at; u32 lba,count; } DiscRead;  /* one READ command that delivered data */
const DiscRead *atapi_reads(size_t*n); void atapi_counts(u64*packets,u64*check_conditions,u64*failed_reads,u32*disc_sectors);
const u8 *nand_image(size_t*n); u64 nand_changes(u64*last_icount);
const u32 *gdc_regs(void); extern u32 g_gdc_shown[2]; extern u64 g_gdc_presents[2];
int bus_inject(int line,const u8*frame,int n);       /* complete frame, checksum included; waits for a free bus */
/* sensors.c */
extern double g_lat,g_lon,g_heading; extern int g_gps_on,g_gps_present,g_power_pin; extern u64 g_power_off_at;
void vehicle_speed(double kmh); void vehicle_turn(double deg_s); void vehicle_place(double lat,double lon); void vehicle_heading(double deg); double vehicle_kmh(void);
void vehicle_now(void);                              /* bring g_lat, g_lon and g_heading up to this moment */
u32 wheel_read(void); void wheel_control(u32 v);
extern double g_alt; int gps_satellites(void); int gps_fix(void); double vehicle_turn_rate(void);
const char *gps_set(const char*key_value); void gps_settings(char*o,size_t cap);
void gps_log(const char*path); void gps_write(u8 b); u8 gps_read(void); int gps_ready(void); int gps_poll(void); u64 gps_next(void);
void gps_own_clock(void);                            /* real time: from now on the receiver's clock goes with emulated time, not with the host's */
/* track.c: the car follows a list of points; command T */
const char *track_command(const char*s); void track_poll(void); u64 track_next(void); int track_driving(void); void track_let_go(void);
void track_json(char*o,size_t cap); void track_points(FILE*f,int separator); double track_at(void);
/* picture.c */
#define PICTURE_MAXW 1024
#define PICTURE_MAXH 512
const u16 *picture_compose(int*w,int*h,int*on);      /* 1555 pixels; on=0: display off, black picture */
size_t picture_rgb(const u16*px,int w,int h,u8*out); size_t picture_png(const u16*px,int w,int h,u8**out); int picture_save(const char*path);
u32 crc32_of(const u8*b,size_t n);                   /* the CRC-32 of PNG and zlib */
/* car.c */
enum { PW_ON, PW_CLOSING, PW_SAVING, PW_OFF };
extern int g_car, g_answers, g_ign, g_wide, g_power, g_monitor_on; extern char g_monitor[24], g_disc_name[512]; extern const char *const g_power_names[4];
extern const char *g_off_by; const char *car_off_reason(void);   /* why the unit counts as switched off: short word, sentence */
extern u64 g_power_on_at; extern int g_auto_power;
void car_frame(int line,int from_fw,const u8*b,int n); void car_console(int ch); int car_poll(void); int car_monitor_wide(void); void car_ignition(int v); void car_drive(double kmh,int tell);   /* the car's speed; tell: also on the bus */
int ibus_frame(const u8*b,int n);                    /* length of the good I-Bus frame at b, 0 = none */
void car_bad(int line,const u8*b,int n); extern u64 g_bus_bad;   /* bytes from the firmware that are no frame */
#define CONSOLE_KEEP 4096                           /* console lines kept for the lockstep command "console" */
u64 car_console_lines(const char**open);             /* lines so far; *open = what the line being written holds */
const char *car_console_line(u64 number,u64*ms);     /* 0 = not kept (any more) */
const char *car_command(const char*s); int json_escape(char*o,int cap,const char*s);
int car_send(const u8*frame,int n);                  /* a frame of the car's modules on the I-Bus */
/* carmods.c: the modules of the car, --car */
int mods_option(const char*list); void mods_start(void); int mods_on(void);
void mods_frame(int from_fw,const u8*b,int n); void mods_poll(void); u64 mods_next(void); void mods_speed(double kmh,int tell); void mods_ignition(void);
const char *mods_set(const char*s); void mods_text(char*o,size_t cap); void mods_json(char*o,size_t cap);     /* J NAME=VALUE ...; all as such a text; as JSON */
/* control.c */
extern int g_control; int control_open(const char*where); int control_run(void); void control_poll(void);
/* os9.c: the guest's OS-9000 kernel seen through its own tables in RAM. json=0: text for a report */
void os9_ps(FILE*f,int json); void os9_events(FILE*f,int json); void os9_mods(FILE*f,int json); void os9_svcs(FILE*f);
void os9_json(FILE*f); void os9_report(FILE*f);      /* all tables as one JSON object; the part of the end-of-run report */
int  os9_mem(u32*total,u32*free_bytes,u32*pieces,u32*largest);     /* 0 = no kernel */
int  os9_where(u32 addr,u32*base,char*name,int cap); /* the module whose header covers addr; 0 = none */
u32  os9_module(const char*name,u32*size);           /* header address of a module in the kernel's directory, 0 = not there */
u32  os9_current(char*name,int cap);                 /* process id of the running process and the name of its module; 0 = no kernel */
int  os9_user(u32*pc,u32*sp);                        /* in the kernel for a program: the program's pc and sp */
int  os9_trail(u32 sp,u32*out,int max);            /* return addresses of the callers, from the chain of saved stack pointers */
int  os9_bt(FILE*f,u32 pid,int json);                /* pid 0: where the CPU is; else where that process stands. 0 = no such process */
int  os9_syscall_filter(const char*calls,const char*procs);        /* --syscalls-only, --syscalls-pid; -1 = a name is not known */
/* debug.c: places to log or stop at, write watch, call trace, bus frame list, the lockstep commands for them (cpu.h: debug_insn) */
enum { DBG_NO=-1, DBG_TEXT, DBG_ERR, DBG_BYTES };
extern int g_debug_pending; void debug_resolve(void);
int  debug_command(const char*s,char**out,size_t*n); /* a lockstep command; DBG_NO = not one of them. *out is to be freed */
const char *debug_break(const char*where);           /* --break MODULE+OFFSET; returns 0 or what is wrong */
void debug_frame(int line,int from_fw,const u8*b,int n); void debug_run(int until_frame); unsigned long long debug_frames(void);
const char *debug_stop(void);                        /* why the last run was paused, "" = it was not */
/* live.c */
extern int g_live,g_realtime,g_restart; int live_option(const char*a,const char*v); int live_start(char**argv,const char*disc);
void live_poll(void); void live_end(void); void live_frame(int line,int from_fw,const u8*b,int n); void live_console(const char*line);
void live_speech(u64 number,const u8*adpcm,u32 n);   /* a clip starts: to the pages that asked for sound */
int live_bus_clients(void); int live_sim_starting(void); int live_sim_ignition(int v); int live_sim_speed(double kmh);   /* 1 = the vehicle simulator takes care of it */
u32 atapi_rd(Dev*,u32,int); void atapi_wr(Dev*,u32,int,u32);
#endif
