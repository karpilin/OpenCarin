# mk4emu, emulator of the RoadRunner (RR) unit's main board. Needs Linux, GCC or Clang, a little-endian host.
# OUT= builds somewhere else, for a source tree that is mounted read-only.
CC ?= cc
CFLAGS ?= -O2 -g -Wall -Wextra
OUT ?= build
SRC = cpu.c machine.c devices.c nand.c bootnand.c atapi.c sensors.c track.c car.c carmods.c picture.c control.c live.c os9.c debug.c main.c

$(OUT)/mk4emu: $(SRC) cpu.h machine.h Makefile
	mkdir -p $(OUT)
	$(CC) $(CFLAGS) -o $@ $(SRC) -lpthread -lm
clean:
	rm -f $(OUT)/mk4emu
.PHONY: clean
