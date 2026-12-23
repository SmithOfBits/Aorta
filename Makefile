SHELL := /bin/bash
.DEFAULT_GOAL := image

ifndef MODE
MODE_DEFAULTED := 1
endif
MODE ?= release
MEMORY ?= 256
TIMEOUT ?= 35
ifneq ($(MODE),dev)
ifneq ($(MODE),release)
$(error MODE must be release or dev)
endif
endif

BUILD_DIR := build/$(MODE)
BLOOD_SHARED := $(shell find shared -type f -name '*.blood' ! -name '*_tests.blood' 2>/dev/null)
BLOOD_BOOT := $(shell find boot -type f -name '*.blood' ! -name '*_tests.blood' 2>/dev/null)
BLOOD_KERNEL := $(shell find kernel -type f -name '*.blood' ! -name '*_tests.blood' 2>/dev/null)
BOOT_OBJ := $(BUILD_DIR)/boot.obj
EFI_IO_OBJ := $(BUILD_DIR)/io.obj
HANDOFF_OBJ := $(BUILD_DIR)/handoff.obj
KERNEL_OBJ := $(BUILD_DIR)/kernel.o
KERNEL_IO_OBJ := $(BUILD_DIR)/io.o
SCREEN_OBJ := $(BUILD_DIR)/screen.o
KERNEL_EXTRA_OBJ := $(BUILD_DIR)/kernel-extras.o
EXCEPTIONS_OBJ := $(BUILD_DIR)/exceptions.o
KERNEL_OBJS := $(KERNEL_OBJ) $(KERNEL_IO_OBJ) $(SCREEN_OBJ) $(KERNEL_EXTRA_OBJ) $(EXCEPTIONS_OBJ)
EFI := $(BUILD_DIR)/BOOTX64.EFI
MAP := $(BUILD_DIR)/BOOTX64.map
KERNEL := $(BUILD_DIR)/aorta.elf
IMAGE := $(BUILD_DIR)/aorta.img
EXCEPTIONS_IMAGE_DIR := $(BUILD_DIR)/exceptions
EXCEPTION_IMAGES := $(addprefix $(EXCEPTIONS_IMAGE_DIR)/,bp/aorta.img ud/aorta.img gp/aorta.img)
EXCEPTION_ELFS := $(EXCEPTION_IMAGES:.img=.elf)
HOST_ENV := source tools/host-env.sh &&

.DELETE_ON_ERROR:
.PHONY: setup doctor host bootloader kernel image default smoke test test-qemu check check-artifacts run run-headless debug clean exception-images test-exceptions

setup:
	tools/setup-blood.sh
	tools/setup-host.sh

doctor:
	tools/doctor.sh

$(BUILD_DIR):
	mkdir -p $@

$(BOOT_OBJ): package.blood $(BLOOD_SHARED) $(BLOOD_BOOT) tools/codegen.py tools/host-env.sh Makefile | $(BUILD_DIR)
	$(HOST_ENV) python3 tools/codegen.py boot $(BUILD_DIR) $(MODE)

$(KERNEL_OBJ): package.blood $(BLOOD_SHARED) $(BLOOD_KERNEL) tools/codegen.py tools/host-env.sh Makefile | $(BUILD_DIR)
	$(HOST_ENV) python3 tools/codegen.py kernel $(BUILD_DIR) $(MODE)

$(EFI_IO_OBJ) $(HANDOFF_OBJ): $(BUILD_DIR)/%.obj: arch/x86_64/%.asm tools/host-env.sh Makefile | $(BUILD_DIR)
	$(HOST_ENV) nasm -f win64 $< -o $@

$(KERNEL_IO_OBJ) $(SCREEN_OBJ) $(EXCEPTIONS_OBJ): $(BUILD_DIR)/%.o: arch/x86_64/%.asm tools/host-env.sh Makefile | $(BUILD_DIR)
	$(HOST_ENV) nasm -f elf64 $< -o $@

$(KERNEL_EXTRA_OBJ): arch/x86_64/kernel.asm tools/host-env.sh Makefile | $(BUILD_DIR)
	$(HOST_ENV) nasm -f elf64 $< -o $@

$(EFI) $(MAP) &: $(BOOT_OBJ) $(EFI_IO_OBJ) $(HANDOFF_OBJ) tools/host-env.sh Makefile | $(BUILD_DIR)
	$(HOST_ENV) lld-link /entry:efi_main /subsystem:efi_application /machine:x64 /nodefaultlib /timestamp:0 /out:$(EFI) /map:$(MAP) /dynamicbase $(BOOT_OBJ) $(EFI_IO_OBJ) $(HANDOFF_OBJ)

$(KERNEL): $(KERNEL_OBJS) linker/kernel.ld tools/host-env.sh Makefile | $(BUILD_DIR)
	$(HOST_ENV) ld.lld -nostdlib -static -z max-page-size=4096 --no-undefined --build-id=none -T linker/kernel.ld $(KERNEL_OBJS) -o $@

bootloader: $(EFI)
kernel: $(KERNEL)

$(IMAGE): $(EFI) $(KERNEL) tools/image.sh tools/host-env.sh Makefile | $(BUILD_DIR)
	$(HOST_ENV) bash tools/image.sh $(IMAGE) $(EFI) $(KERNEL)

image: $(IMAGE)
default: image

$(EXCEPTIONS_IMAGE_DIR)/bp/probe.o: tests/probe.asm tools/host-env.sh Makefile | $(BUILD_DIR)
	mkdir -p $(dir $@)
	$(HOST_ENV) nasm -f elf64 -DPROBE_BP tests/probe.asm -o $@

$(EXCEPTIONS_IMAGE_DIR)/ud/probe.o: tests/probe.asm tools/host-env.sh Makefile | $(BUILD_DIR)
	mkdir -p $(dir $@)
	$(HOST_ENV) nasm -f elf64 -DPROBE_UD tests/probe.asm -o $@

$(EXCEPTIONS_IMAGE_DIR)/gp/probe.o: tests/probe.asm tools/host-env.sh Makefile | $(BUILD_DIR)
	mkdir -p $(dir $@)
	$(HOST_ENV) nasm -f elf64 -DPROBE_GP tests/probe.asm -o $@

$(EXCEPTION_ELFS): $(EXCEPTIONS_IMAGE_DIR)/%/aorta.elf: $(KERNEL_OBJS) $(EXCEPTIONS_IMAGE_DIR)/%/probe.o linker/kernel.ld tools/host-env.sh Makefile | $(BUILD_DIR)
	mkdir -p $(dir $@)
	$(HOST_ENV) ld.lld -nostdlib -static -z max-page-size=4096 --no-undefined --build-id=none --wrap=aorta_load_tables --wrap=exception_dispatch -T linker/kernel.ld $(KERNEL_OBJS) $(EXCEPTIONS_IMAGE_DIR)/$*/probe.o -o $@

$(EXCEPTION_IMAGES): $(EXCEPTIONS_IMAGE_DIR)/%/aorta.img: $(EXCEPTIONS_IMAGE_DIR)/%/aorta.elf $(EFI) tools/image.sh tools/host-env.sh Makefile | $(BUILD_DIR)
	mkdir -p $(dir $@)
	$(HOST_ENV) bash tools/image.sh $@ $(EFI) $(EXCEPTIONS_IMAGE_DIR)/$*/aorta.elf

exception-images: $(IMAGE) $(EXCEPTION_IMAGES)

host:
	$(HOST_ENV) blood check
	$(HOST_ENV) blood lint
	$(HOST_ENV) blood test --release --engine native

check: check-artifacts
	$(HOST_ENV) blood check
	$(HOST_ENV) blood lint

check-artifacts: $(IMAGE) $(MAP)
	$(HOST_ENV) python3 tools/check.py $(BUILD_DIR)

test-qemu: $(IMAGE)
	$(HOST_ENV) python3 tests/qemu.py $(BUILD_DIR) --timeout $(TIMEOUT)

smoke: $(IMAGE)
	$(HOST_ENV) python3 tools/qemu.py test $(IMAGE) --memory $(MEMORY) --timeout $(TIMEOUT) --log-dir $(BUILD_DIR)/smoke

test: host
	$(MAKE) MODE=dev check-artifacts
	$(MAKE) MODE=dev test-qemu
	$(MAKE) MODE=release check-artifacts
	$(MAKE) MODE=release test-qemu

ifeq ($(MODE_DEFAULTED),1)
test-exceptions:
	$(MAKE) MODE=dev test-exceptions
	$(MAKE) MODE=release test-exceptions
else
test-exceptions:
	$(MAKE) MODE=$(MODE) check-artifacts
	$(MAKE) MODE=$(MODE) exception-images
	$(HOST_ENV) python3 tests/exceptions.py $(BUILD_DIR) --timeout $(TIMEOUT)
endif

run: $(IMAGE)
	$(HOST_ENV) python3 tools/qemu.py run $(IMAGE) --memory $(MEMORY)

run-headless: $(IMAGE)
	$(HOST_ENV) python3 tools/qemu.py headless $(IMAGE) --memory $(MEMORY)

debug: $(IMAGE)
	$(HOST_ENV) python3 tools/qemu.py debug $(IMAGE) --memory $(MEMORY)

clean:
	rm -rf build
