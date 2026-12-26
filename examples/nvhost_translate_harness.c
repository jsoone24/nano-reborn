// SPDX-License-Identifier: GPL-2.0-only
/*
 * Harness, run on a PC, for drivers/gpu/drm/tegra/nvhost_translate.c (kernel patch
 * kernel/patches/bsp-7.2/0011, multi-syncpoint cases with 0119, per-gather
 * class cases with 0121 and -DHARNESS_CLASS_GATHERS, host1x-class wait cases with
 * 0130 and -DHARNESS_HOST1X_WAITS). Prints one line per case:
 *   CASE <name> ret=<errno or 0> syncpt=<id> incrs=<n> timeout=<ms> fd=<0|1> arr=<0|1> refusal=<text>
 *   MULTI <name> ret=<errno or 0> syncpt=<id> n=<count> syncpts=<id:incrs,...> refusal=<text>
 *   CLASS <name> ret=<errno or 0> switch=<0|1> classes=<hex,...> refusal=<text>
 *   WAITPLAN <name> ret=<errno or 0> switch=<0|1> waitg=<0|1,...> refusal=<text>
 *   PARSE <name> ret=<errno or 0> n=<count> waits=<id:thresh,...> bad=<word index>
 */
#include <stdio.h>
#include <string.h>
#include <stddef.h>
#include "nvhost_translate.h"

#define VIC 0x5d

static struct nvhost_r32_submit_args args;
static struct nvhost_r32_cmdbuf cmdbufs[4];
static struct nvhost_r32_reloc relocs[4];
static struct nvhost_r32_syncpt_incr incrs[12];
static struct nvhost_r32_waitchk waitchks[2];
static unsigned int class_ids[4];
static struct nvhost_r32_fd_state fd;

static void reset(void)
{
	memset(&args, 0, sizeof(args));
	memset(&fd, 0, sizeof(fd));
	fd.engine_class = VIC;
	fd.fd_timeout_ms = 10000;
	fd.reserved_syncpts[0] = 18;
	args.num_syncpt_incrs = 1;
	args.num_cmdbufs = 1;
	cmdbufs[0] = (struct nvhost_r32_cmdbuf){ .mem = 1030, .offset = 0, .words = 64 };
	incrs[0] = (struct nvhost_r32_syncpt_incr){ .syncpt_id = 18, .syncpt_incrs = 1 };
	class_ids[0] = 0;
	relocs[0] = (struct nvhost_r32_reloc){ .cmdbuf_mem = 1030, .cmdbuf_offset = 16, .target = 1031 };
}

static void run(const char *name, int with_class, int with_waitchk)
{
	struct nvhost_r32_submit_in in = {
		.args = &args, .cmdbufs = cmdbufs, .class_ids = with_class ? class_ids : NULL,
		.relocs = relocs, .syncpt_incrs = incrs, .waitchks = with_waitchk ? waitchks : NULL,
	};
	struct nvhost_plan plan;
	int ret = nvhost_r32_translate_submit(&in, &fd, &plan);

	printf("CASE %s ret=%d syncpt=%u incrs=%u timeout=%u fd=%d arr=%d gathers=%u class=0x%x refusal=%s\n",
	       name, ret, plan.syncpt_id, plan.syncpt_incrs, plan.timeout_ms, plan.fence_fd,
	       plan.fences_array, plan.num_gathers, plan.num_gathers ? plan.gathers[0].class_id : 0,
	       plan.refusal ? plan.refusal : "-");
}

#ifdef NVHOST_PLAN_MAX_SYNCPTS
/* BSP 0119: camera channels translate every syncpoint increment. */
static void run_multi(const char *name)
{
	struct nvhost_r32_submit_in in = {
		.args = &args, .cmdbufs = cmdbufs, .relocs = relocs, .syncpt_incrs = incrs,
	};
	struct nvhost_plan plan;
	int ret = nvhost_r32_translate_submit(&in, &fd, &plan);
	unsigned int i;

	printf("MULTI %s ret=%d syncpt=%u n=%u syncpts=", name, ret, plan.syncpt_id, plan.num_syncpts);
	for (i = 0; i < plan.num_syncpts; i++)
		printf("%s%u:%u", i ? "," : "", plan.syncpts[i].id, plan.syncpts[i].incrs);
	printf("%s refusal=%s\n", plan.num_syncpts ? "" : "-", plan.refusal ? plan.refusal : "-");
}

static void reset_multi(void)
{
	unsigned int i;

	reset();
	fd.multi_syncpt = true;
	for (i = 0; i < 10; i++) {
		fd.reserved_syncpts[i] = 18 + i;
		incrs[i] = (struct nvhost_r32_syncpt_incr){ .syncpt_id = 18 + i, .syncpt_incrs = i + 1 };
	}
}

static void multi_cases(void)
{
	reset_multi(); args.num_syncpt_incrs = 1; run_multi("one");
	reset_multi(); args.num_syncpt_incrs = 2; run_multi("two");
	reset_multi(); args.num_syncpt_incrs = 10; run_multi("ten");
	reset_multi(); args.num_syncpt_incrs = 11; run_multi("eleven");
	reset_multi(); args.num_syncpt_incrs = 2; incrs[1].syncpt_id = 18; run_multi("repeated");
	reset_multi(); args.num_syncpt_incrs = 2; incrs[1].syncpt_id = 40; run_multi("foreign");
	reset_multi(); args.num_syncpt_incrs = 2; incrs[1].syncpt_id = 0; run_multi("zero_id");
	reset_multi(); args.num_syncpt_incrs = 2; fd.multi_syncpt = false; run_multi("not_camera");
}
#endif

#ifdef HARNESS_CLASS_GATHERS
#define ISPB 0x34

/* BSP 0121: camera channels accept R32 host1x-class gathers. */
static void run_class(const char *name)
{
	struct nvhost_r32_submit_in in = {
		.args = &args, .cmdbufs = cmdbufs, .class_ids = class_ids,
		.relocs = relocs, .syncpt_incrs = incrs,
	};
	struct nvhost_plan plan;
	int ret = nvhost_r32_translate_submit(&in, &fd, &plan);
	unsigned int i;

	printf("CLASS %s ret=%d switch=%d classes=", name, ret, plan.class_switch);
	for (i = 0; i < plan.num_gathers; i++)
		printf("%s%x", i ? "," : "", plan.gathers[i].class_id);
	printf("%s refusal=%s\n", plan.num_gathers ? "" : "-", plan.refusal ? plan.refusal : "-");
}

static void reset_class(void)
{
	unsigned int i;

	reset();
	fd.engine_class = ISPB;
	fd.multi_syncpt = true;
	fd.class_gathers = true;
	args.num_cmdbufs = 3;
	for (i = 0; i < 3; i++)
		cmdbufs[i] = (struct nvhost_r32_cmdbuf){ .mem = 1030, .offset = 64 * i, .words = 8 };
	class_ids[0] = 0;
	class_ids[1] = 0x01;
	class_ids[2] = ISPB;
}

static void class_cases(void)
{
	reset_class(); run_class("engine_host1x_engine");
	reset_class(); class_ids[1] = 0; run_class("engine_only");
	reset_class(); args.num_cmdbufs = 1; class_ids[0] = 0x01; run_class("host1x_only");
	reset_class(); class_ids[1] = 0xf0; run_class("wrong_class");
	reset_class(); class_ids[1] = 0x30; run_class("other_engine");
	reset_class(); fd.class_gathers = false; run_class("not_camera");
}
#endif

#ifdef HARNESS_HOST1X_WAITS
/* BSP 0130: host1x-class gathers of syncpoint waits on every channel. */
static void run_waitplan(const char *name)
{
	struct nvhost_r32_submit_in in = {
		.args = &args, .cmdbufs = cmdbufs, .class_ids = class_ids,
		.relocs = relocs, .syncpt_incrs = incrs,
	};
	struct nvhost_plan plan;
	int ret = nvhost_r32_translate_submit(&in, &fd, &plan);
	unsigned int i;

	printf("WAITPLAN %s ret=%d switch=%d waitg=", name, ret, plan.class_switch);
	for (i = 0; i < plan.num_gathers; i++)
		printf("%s%d", i ? "," : "", plan.gathers[i].host1x_wait);
	printf("%s refusal=%s\n", plan.num_gathers ? "" : "-", plan.refusal ? plan.refusal : "-");
}

/* a VIC submit with a leading host1x wait: cmdbuf 0 host1x (3 words), 1 and 2 VIC, 1 mem. */
static void reset_vic_wait(void)
{
	reset();
	fd.host1x_waits = true;
	args.num_cmdbufs = 3;
	cmdbufs[0] = (struct nvhost_r32_cmdbuf){ .mem = 2000, .offset = 0, .words = 3 };
	cmdbufs[1] = (struct nvhost_r32_cmdbuf){ .mem = 2000, .offset = 0xc, .words = 8 };
	cmdbufs[2] = (struct nvhost_r32_cmdbuf){ .mem = 2000, .offset = 0x2c, .words = 2 };
	class_ids[0] = 0x01;
	class_ids[1] = VIC;
	class_ids[2] = VIC;
	args.num_relocs = 2;
	relocs[0] = (struct nvhost_r32_reloc){ .cmdbuf_mem = 2000, .cmdbuf_offset = 0x10, .target = 2010 };
	relocs[1] = (struct nvhost_r32_reloc){ .cmdbuf_mem = 2000, .cmdbuf_offset = 0x20, .target = 2011 };
}

static void parse(const char *name, const u32 *w, u32 n, u32 max)
{
	struct nvhost_plan_wait waits[NVHOST_SHIM_MAX_WAITS];
	unsigned int num = 0, i;
	u32 bad = 0xffffffff;
	int ret = nvhost_r32_parse_host1x_waits(w, n, NVHOST_R32_T210_SYNCPTS, waits, max,
						&num, &bad);

	printf("PARSE %s ret=%d n=%u waits=", name, ret, num);
	for (i = 0; i < num; i++)
		printf("%s%u:%u", i ? "," : "", waits[i].id, waits[i].thresh);
	printf("%s bad=%d\n", num ? "" : "-", ret ? (int)bad : -1);
}

static void wait_cases(void)
{
	static u32 many[66 * 3];
	unsigned int i;
#define P(name, ...) do { static const u32 w[] = { __VA_ARGS__ }; \
	parse(name, w, sizeof(w) / 4, NVHOST_SHIM_MAX_WAITS); } while (0)

	reset_vic_wait(); run_waitplan("vic");
	reset_vic_wait(); fd.host1x_waits = false; run_waitplan("vic_off");
	reset_vic_wait(); relocs[1].cmdbuf_offset = 0x8; run_waitplan("vic_reloc_in_wait");
	reset_vic_wait(); relocs[1].cmdbuf_offset = 0x8; relocs[1].cmdbuf_mem = 2001;
	run_waitplan("vic_reloc_other_mem");
	reset_vic_wait(); class_ids[0] = 0x30; run_waitplan("vic_other_engine_class");
	reset_vic_wait(); fd.engine_class = ISPB; fd.multi_syncpt = true; fd.class_gathers = true;
	class_ids[1] = class_ids[2] = ISPB; run_waitplan("camera");
	reset_vic_wait(); fd.engine_class = ISPB; fd.multi_syncpt = true; fd.class_gathers = true;
	class_ids[1] = class_ids[2] = ISPB; relocs[1].cmdbuf_offset = 0x4; run_waitplan("camera_reloc_in_wait");
	reset_vic_wait(); fd.engine_class = ISPB; fd.multi_syncpt = true; fd.class_gathers = true;
	fd.host1x_waits = false; class_ids[1] = class_ids[2] = ISPB; run_waitplan("camera_off");

	/*
	 * The 32-bit syncpoint wait of drivers/gpu/host1x/hw/channel_hw.c: MASK opcode
	 * (hw/opcodes.h) on LOAD_SYNCPT_PAYLOAD_32 with mask 5, payload, then WAIT_SYNCPT_32
	 * (syncpoint id). The ids and thresholds are made-up test values.
	 */
	P("wait_a", 0x304e0005, 1000, 40);
	P("wait_b", 0x304e0005, 2, 41);
	P("wait_c", 0x304e0005, 0xfffffff0, 42);
	P("two_waits", 0x304e0005, 70, 43, 0x304e0005, 71, 44);
	P("nop_padded", 0x20000000, 0x304e0005, 7, 0x20, 0x20000000);
	P("nop_only", 0x20000000);
	parse("empty", NULL, 0, NVHOST_SHIM_MAX_WAITS);
	P("pt0_thresh0", 0x304e0005, 0, 0);
	/* Programming methods are refused at the word that starts them. */
	P("incr_syncpt", 0x20000001, 0x00000128);
	P("incr_syncpt_mask", 0x304e0005, 3, 40, 0x30000001, 0x00000128);
	P("wait_syncpt_legacy", 0x20080001, 0x12000003);
	P("wait_syncpt_base", 0x20090001, 0x00000012);
	P("load_syncpt_base", 0x200b0001, 0x00000000);
	P("incr_syncpt_base", 0x200c0001, 0x00000001);
	P("indoff", 0x202d0001, 0x12345678);
	P("payload_only", 0x204e0001, 0x00000003);
	P("payload_mask1", 0x304e0001, 0x00000003);
	P("wait32_only", 0x20500001, 0x00000012);
	P("setclass", 0x00001740);
	P("gather_opcode", 0x6000000a, 0x00001000);
	P("restart", 0x50000000);
	P("truncated", 0x304e0005, 0x00000003);
	P("id_192", 0x304e0005, 3, 192);
	P("id_high_bits", 0x304e0005, 3, 0x100028);
	for (i = 0; i < 65; i++) {
		many[3 * i] = NVHOST_H1X_WAIT_MASK_WORD;
		many[3 * i + 1] = i;
		many[3 * i + 2] = 18;
	}
	parse("waits_64", many, 64 * 3, NVHOST_SHIM_MAX_WAITS);
	parse("waits_65", many, 65 * 3, NVHOST_SHIM_MAX_WAITS);
#undef P
}
#endif

int main(void)
{
	printf("ABI size=%zu fence=%zu fences=%zu cmdbuf=%zu reloc=%zu waitchk=%zu incr=%zu\n",
	       sizeof(struct nvhost_r32_submit_args), offsetof(struct nvhost_r32_submit_args, fence),
	       offsetof(struct nvhost_r32_submit_args, fences), sizeof(struct nvhost_r32_cmdbuf),
	       sizeof(struct nvhost_r32_reloc), sizeof(struct nvhost_r32_waitchk),
	       sizeof(struct nvhost_r32_syncpt_incr));
	reset(); run("ok", 0, 0);
	reset(); args.timeout = 300; args.flags = 1; args.fences = 0x1000; run("timeout_fence_fd", 0, 0);
	reset(); args.timeout = 20000; run("timeout_fd_wins", 0, 0);
	reset(); args.num_syncpt_incrs = 0; run("zero_incrs", 0, 0);
	reset(); args.num_syncpt_incrs = 11; run("eleven_incrs", 0, 0);
	reset(); args.num_syncpt_incrs = 2; incrs[1] = incrs[0]; run("two_incrs", 0, 0);
	reset(); incrs[0].syncpt_id = 0; run("syncpt_zero", 0, 0);
	reset(); incrs[0].syncpt_id = 19; run("foreign_syncpt", 0, 0);
	reset(); class_ids[0] = 0xf0; run("wrong_class", 1, 0);
	reset(); class_ids[0] = 0x01; run("host1x_class", 1, 0);
	reset(); class_ids[0] = VIC; run("explicit_engine_class", 1, 0);
	reset(); args.num_relocs = 1; relocs[0].cmdbuf_offset = 18; run("unaligned_reloc", 0, 0);
	reset(); args.num_relocs = 1; run("aligned_reloc", 0, 0);
	reset(); args.num_waitchks = 1; run("waitchk", 0, 1);
	reset(); args.num_cmdbufs = 65; run("too_many_cmdbufs", 0, 0);
#ifdef NVHOST_PLAN_MAX_SYNCPTS
	multi_cases();
#endif
#ifdef HARNESS_CLASS_GATHERS
	class_cases();
#endif
#ifdef HARNESS_HOST1X_WAITS
	wait_cases();
#endif
	return 0;
}
