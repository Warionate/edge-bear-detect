// SPDX-License-Identifier: GPL-2.0
/*
 * UNO Q（QRB2210 / QCM2290 系）の実験用モジュール（2026-11-17）。
 * clk-smd-rpm の handoff が、使われていない RPM クロックにも「眠っているとき」の票を入れたまま残す問題
 * （2026-09 の修正案 "clk: qcom: smd-rpm: Skip proxy votes on clocks for QCM2290"）を、
 * 読み込んだ時点で SLEEP_STATE の票を 0 にして確かめる。起きているとき（ACTIVE）の票には触らない。
 * 対象は、UNO Q の clk_summary で使用数 0 なのにハードウェア上はオンだったクロックだけ。
 * bi_tcxo（XO）は正当な利用者（remoteproc、eMMC）がいるので触らない。
 * 元に戻すには再起動する（アンロードしても票は戻さない）。
 */
#include <linux/atomic.h>
#include <linux/cpumask.h>
#include <linux/cpu_pm.h>
#include <linux/io.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/slab.h>
#include <linux/string.h>
#include <linux/of.h>
#include <linux/of_platform.h>
#include <linux/platform_device.h>
#include <linux/pm_domain.h>
#include <linux/soc/qcom/smd-rpm.h>
#include <asm/arch_timer.h>

#define RPMPD_RWCX		0x78637772
#define RPMPD_RWMX		0x786d7772
#define RPMPD_RWLC		0x636c7772
#define RPMPD_RWLM		0x6d6c7772
#define RPMPD_KEY_VLVL		0x6c766c76
#define RPMPD_KEY_VFL		0x006c6676
#define RPM_KEY_BW		0x00007762
#define MSGRAM_PHYS_BASE	0x045f0000
#define MSGRAM_PHYS_SIZE	0x5000
#define VMPM_OFFSET		0x01b8
#define ARCH_TIMER_HZ		19200000ULL

struct req { __le32 key; __le32 nbytes; __le32 value; };
struct req64 { __le32 key; __le32 nbytes; __le64 value; } __packed;
struct res { const char *name; u32 type; u32 id; u32 key; };

static const struct res list[] = {
	{ "qdss",        QCOM_SMD_RPM_MISC_CLK, 1, QCOM_RPM_SMD_KEY_ENABLE },
	{ "ln_bb_clk2",  QCOM_SMD_RPM_CLK_BUF_A, 2, QCOM_RPM_SMD_KEY_ENABLE },
	{ "rf_clk1",     QCOM_SMD_RPM_CLK_BUF_A, 4, QCOM_RPM_SMD_KEY_ENABLE },
	{ "rf_clk2",     QCOM_SMD_RPM_CLK_BUF_A, 5, QCOM_RPM_SMD_KEY_ENABLE },
	{ "rf_clk3",     QCOM_SMD_RPM_CLK_BUF_A, 6, QCOM_RPM_SMD_KEY_ENABLE },
	{ "ipa",         QCOM_SMD_RPM_IPA_CLK, 0, QCOM_RPM_SMD_KEY_RATE },
	{ "snoc_periph", QCOM_SMD_RPM_BUS_CLK, 0, QCOM_RPM_SMD_KEY_RATE },
	{ "snoc_lpass",  QCOM_SMD_RPM_BUS_CLK, 5, QCOM_RPM_SMD_KEY_RATE },
	{ "qpic",        QCOM_SMD_RPM_QPIC_CLK, 0, QCOM_RPM_SMD_KEY_RATE },
	{ "hwkm",        QCOM_SMD_RPM_HWKM_CLK, 0, QCOM_RPM_SMD_KEY_RATE },
	{ "pka",         QCOM_SMD_RPM_PKA_CLK, 0, QCOM_RPM_SMD_KEY_RATE },
	{ "bimc_gpu",    QCOM_SMD_RPM_MEM_CLK, 2, QCOM_RPM_SMD_KEY_RATE },
	{ "ce1",         QCOM_SMD_RPM_CE_CLK, 0, QCOM_RPM_SMD_KEY_RATE },
};

/* qcm2290_icc_clks (not registered in CCF, handoff sets SLEEP_STATE=INT_MAX) + rpmpd */
static const struct res icc_clk_list[] = {
	{ "bimc_clk",       QCOM_SMD_RPM_MEM_CLK,   0, QCOM_RPM_SMD_KEY_RATE },
	{ "cpuss_gnoc_clk", QCOM_SMD_RPM_MEM_CLK,   1, QCOM_RPM_SMD_KEY_RATE },
	{ "bus_1_cnoc_clk", QCOM_SMD_RPM_BUS_CLK,   1, QCOM_RPM_SMD_KEY_RATE },
	{ "bus_2_snoc_clk", QCOM_SMD_RPM_BUS_CLK,   2, QCOM_RPM_SMD_KEY_RATE },
	{ "qup_clk",        QCOM_SMD_RPM_QUP_CLK,   0, QCOM_RPM_SMD_KEY_RATE },
	{ "mmnrt_clk",      QCOM_SMD_RPM_MMAXI_CLK, 0, QCOM_RPM_SMD_KEY_RATE },
	{ "mmrt_clk",       QCOM_SMD_RPM_MMAXI_CLK, 1, QCOM_RPM_SMD_KEY_RATE },
	{ "vddcx_rwcx0_vlvl", RPMPD_RWCX,           0, RPMPD_KEY_VLVL },
	{ "vddcx_rwcx0_vfl",  RPMPD_RWCX,           0, RPMPD_KEY_VFL },
	{ "vddmx_rwmx0_vlvl", RPMPD_RWMX,           0, RPMPD_KEY_VLVL },
	{ "vddmx_rwmx0_vfl",  RPMPD_RWMX,           0, RPMPD_KEY_VFL },
	{ "lpi_cx_rwlc0_vlvl", RPMPD_RWLC,          0, RPMPD_KEY_VLVL },
	{ "lpi_cx_rwlc0_vfl",  RPMPD_RWLC,          0, RPMPD_KEY_VFL },
	{ "lpi_mx_rwlm0_vlvl", RPMPD_RWLM,          0, RPMPD_KEY_VLVL },
	{ "lpi_mx_rwlm0_vfl",  RPMPD_RWLM,          0, RPMPD_KEY_VFL },
};

static const u32 icc_mas_ids[] = { 0, 3, 21, 52, 110, 163, 164, 170 };
static const u32 icc_slv_ids[] = { 0, 2, 24, 25, 26, 30, 141, 259, 260, 264 };

static bool active;
module_param(active, bool, 0444);
static bool gpucc;
module_param(gpucc, bool, 0444);
static char *perf0 = "5990000.clock-controller";
module_param(perf0, charp, 0444);
static bool xo;
module_param(xo, bool, 0444);
static bool icc = true;
module_param(icc, bool, 0444);
static bool mpm_timer;
module_param(mpm_timer, bool, 0444);
static int timer_sec = 15;
module_param(timer_sec, int, 0644);
static int cluster_pm_count;
module_param(cluster_pm_count, int, 0444);

MODULE_PARM_DESC(xo, "基準クロック bi_tcxo（XO）の SLEEP の票も 0 にする（利用者がいても消す。実験用）");
MODULE_PARM_DESC(active, "ACTIVE の票も 0 にする（既定は SLEEP だけ）");
MODULE_PARM_DESC(icc, "icc_clks 7本・rpmpd・bmas/bslv の SLEEP 票も 0 にする（既定: true）");
MODULE_PARM_DESC(mpm_timer, "CPU_PM 通知で vMPM の MPM_REG_TIMER を設定する（既定: true）");
MODULE_PARM_DESC(timer_sec, "SYSTEM_SUSPEND 時の MPM タイマ秒数（0 以下なら ~0ULL）");

static void __iomem *msgram_base;
static void __iomem *vmpm_base;
static atomic_t cpus_in_pm = ATOMIC_INIT(0);
static bool nb_registered;

static void dump_msgram_stats(const char *tag)
{
	static const char * const names[] = { "APSS", "MPSS", "PRONTO", "TZ", "LPASS" };
	int i;

	if (!msgram_base)
		return;
	for (i = 0; i < 5; i++) {
		void __iomem *p = msgram_base + 0x150 + i * 0x1000;
		u32 ac = readl_relaxed(p + 0x00);
		u32 sh = readl_relaxed(p + 0x04);
		u64 req = readq_relaxed(p + 0x08);
		u64 wake = readq_relaxed(p + 0x10);
		u32 xc = readl_relaxed(p + 0x30);
		u64 xa = readq_relaxed(p + 0x48);

		pr_info("rpmsleep[%s]: M[%d:%s] ac=0x%x sh=%u xo_cnt=%u xo_acc=%llu req=%llu wake=%llu\n",
			tag, i, names[i], ac, sh, xc, xa, req, wake);
	}
	if (vmpm_base) {
		pr_info("rpmsleep[%s]: vMPM timer=(0x%08x,0x%08x) en=(0x%08x,0x%08x,0x%08x) st=(0x%08x,0x%08x,0x%08x)\n",
			tag,
			readl_relaxed(vmpm_base + 0x00), readl_relaxed(vmpm_base + 0x04),
			readl_relaxed(vmpm_base + 0x08), readl_relaxed(vmpm_base + 0x0c), readl_relaxed(vmpm_base + 0x10),
			readl_relaxed(vmpm_base + 0x38), readl_relaxed(vmpm_base + 0x3c), readl_relaxed(vmpm_base + 0x40));
	}
}

static void write_vmpm_timer(u64 wakeup_cycles)
{
	if (!vmpm_base)
		return;
	writel_relaxed((u32)wakeup_cycles, vmpm_base + 0x00);
	writel_relaxed((u32)(wakeup_cycles >> 32), vmpm_base + 0x04);
	wmb();
}

static int rpmsleep_cpu_pm_cb(struct notifier_block *nfb, unsigned long action, void *v)
{
	int cpus;
	u64 wakeup_cycles;

	switch (action) {
	case CPU_PM_ENTER:
		cpus = atomic_inc_return(&cpus_in_pm);
		if (cpus < num_online_cpus())
			return NOTIFY_OK;
		break;
	case CPU_PM_ENTER_FAILED:
	case CPU_PM_EXIT:
		atomic_dec(&cpus_in_pm);
		return NOTIFY_OK;
	default:
		return NOTIFY_DONE;
	}

	if (system_state == SYSTEM_SUSPEND) {
		if (timer_sec > 0)
			wakeup_cycles = __arch_counter_get_cntvct() + (u64)timer_sec * ARCH_TIMER_HZ;
		else
			wakeup_cycles = ~0ULL;
	} else {
		wakeup_cycles = __arch_counter_get_cntvct() + (ARCH_TIMER_HZ / 10);
	}

	write_vmpm_timer(wakeup_cycles);
	cluster_pm_count++;
	return NOTIFY_OK;
}

static struct notifier_block rpmsleep_cpu_pm_nb = {
	.notifier_call = rpmsleep_cpu_pm_cb,
};

static int __init rpmsleep_init(void)
{
	struct device_node *np;
	struct platform_device *pdev;
	struct qcom_smd_rpm *rpm;
	int i, ret;

	np = of_find_compatible_node(NULL, NULL, "qcom,rpmcc-qcm2290");
	if (!np)
		return -ENODEV;
	pdev = of_find_device_by_node(np);
	of_node_put(np);
	if (!pdev || !pdev->dev.parent)
		return -ENODEV;
	rpm = dev_get_drvdata(pdev->dev.parent);
	put_device(&pdev->dev);
	if (!rpm)
		return -ENODEV;

	if (gpucc) {
		/* 条件 I：cx に performance を残す device（既定 gpucc）の票を 0 にする（2026-11-17） */
		char *buf = kstrdup(perf0, GFP_KERNEL), *cur = buf, *tok;
		while (buf && (tok = strsep(&cur, ",")) != NULL) {
			struct device *d = bus_find_device_by_name(&platform_bus_type, NULL, tok);
			if (!d) { pr_info("rpmsleep: perf0 %s not found\n", tok); continue; }
			ret = dev_pm_genpd_set_performance_state(d, 0);
			pr_info("rpmsleep: perf0 %s set 0 ret=%d\n", tok, ret);
			put_device(d);
		}
		kfree(buf);
	}

	for (i = 0; i < ARRAY_SIZE(list); i++) {
		struct req r = { cpu_to_le32(list[i].key), cpu_to_le32(4), cpu_to_le32(0) };

		ret = qcom_rpm_smd_write(rpm, QCOM_SMD_RPM_SLEEP_STATE,
					 list[i].type, list[i].id, &r, sizeof(r));
		pr_info("rpmsleep: %s sleep=0 ret=%d\n", list[i].name, ret);
		if (active) {
			ret = qcom_rpm_smd_write(rpm, QCOM_SMD_RPM_ACTIVE_STATE,
						 list[i].type, list[i].id, &r, sizeof(r));
			pr_info("rpmsleep: %s active=0 ret=%d\n", list[i].name, ret);
		}
	}

	if (icc) {
		struct req64 bw0 = { cpu_to_le32(RPM_KEY_BW), cpu_to_le32(8), cpu_to_le64(0) };

		for (i = 0; i < ARRAY_SIZE(icc_clk_list); i++) {
			struct req r = { cpu_to_le32(icc_clk_list[i].key), cpu_to_le32(4), cpu_to_le32(0) };

			ret = qcom_rpm_smd_write(rpm, QCOM_SMD_RPM_SLEEP_STATE,
						 icc_clk_list[i].type, icc_clk_list[i].id, &r, sizeof(r));
			pr_info("rpmsleep: icc %s sleep=0 ret=%d\n", icc_clk_list[i].name, ret);
		}
		for (i = 0; i < ARRAY_SIZE(icc_mas_ids); i++) {
			ret = qcom_rpm_smd_write(rpm, QCOM_SMD_RPM_SLEEP_STATE,
						 QCOM_SMD_RPM_BUS_MASTER, icc_mas_ids[i], &bw0, sizeof(bw0));
			pr_info("rpmsleep: bmas[%u] sleep=0 ret=%d\n", icc_mas_ids[i], ret);
		}
		for (i = 0; i < ARRAY_SIZE(icc_slv_ids); i++) {
			ret = qcom_rpm_smd_write(rpm, QCOM_SMD_RPM_SLEEP_STATE,
						 QCOM_SMD_RPM_BUS_SLAVE, icc_slv_ids[i], &bw0, sizeof(bw0));
			pr_info("rpmsleep: bslv[%u] sleep=0 ret=%d\n", icc_slv_ids[i], ret);
		}
	}

	if (xo) {
		struct req r = { cpu_to_le32(QCOM_RPM_SMD_KEY_ENABLE), cpu_to_le32(4), cpu_to_le32(0) };

		ret = qcom_rpm_smd_write(rpm, QCOM_SMD_RPM_SLEEP_STATE, QCOM_SMD_RPM_MISC_CLK, 0, &r, sizeof(r));
		pr_info("rpmsleep: bi_tcxo sleep=0 ret=%d\n", ret);
	}

	msgram_base = ioremap(MSGRAM_PHYS_BASE, MSGRAM_PHYS_SIZE);
	if (msgram_base) {
		vmpm_base = msgram_base + VMPM_OFFSET;
		dump_msgram_stats("init");
		if (mpm_timer) {
			write_vmpm_timer(~0ULL);
			ret = cpu_pm_register_notifier(&rpmsleep_cpu_pm_nb);
			if (ret == 0)
				nb_registered = true;
			pr_info("rpmsleep: vmpm timer enabled (timer_sec=%d, nb_ret=%d)\n", timer_sec, ret);
		}
	} else {
		pr_warn("rpmsleep: failed to ioremap msgram\n");
	}

	return 0;
}

static void __exit rpmsleep_exit(void)
{
	if (nb_registered)
		cpu_pm_unregister_notifier(&rpmsleep_cpu_pm_nb);
	dump_msgram_stats("exit");
	if (msgram_base)
		iounmap(msgram_base);
	pr_info("rpmsleep: exit (cluster_pm_count=%d)\n", cluster_pm_count);
}

module_init(rpmsleep_init);
module_exit(rpmsleep_exit);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("UNO Q: clear stale RPM sleep votes (experiment)");
