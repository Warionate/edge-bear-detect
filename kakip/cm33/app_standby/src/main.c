/* Kakip の CM33 だけを残し、ほかの PLL を順に止めて電力を見るためのプログラム。
 *
 * 安全策：起動直後に CM33 用のウォッチドッグ（WDT0、周期は約 0.2 s）を有効にし、
 * 動いている間だけ更新する。途中で CM33 が止まっても、最後まで進んでも、
 * WDT0 がシステム全体をリセットし、通常の起動（CA55 → U-Boot → Linux）に戻る。
 *
 * 段階（起動からの秒数は SCHED のとおり）：
 *   0 何もしない（U-Boot のプロンプト＋CM33）
 *   1 使っていない PLL を止める（PLLGPU、PLLDRP、PLLVDO、PLLDSI）
 *   2 PLLCA55 を止める（CA55 が止まる）
 *   3 PLLETH を止める
 *   4 PLLDDR0 を止める
 *   5 PLLDTY を止める
 *   6 PLLCLN を止める
 *   7 電源制御に OTHERS_OFF を指示する（CPG_LP_PWC_CTL1 の bit 1。基板がつながっていれば CA55 側の電源が切れる）
 *   8 更新をやめる → リセット
 * 待ち時間はカーネルのタイマーに頼らず、最初に数えた空ループで作る
 * （タイマーのクロックが止まっても進めるため）。
 * m[0] 印、m[1] 段階、m[2] 経過ミリ秒（空ループ換算）、m[3] 1 ms あたりのループ数、
 * m[4] 指示の前の PWC_CTL2、m[5] 指示の 1 s 後の PWC_CTL2、m[6] そのときの PWC_CTL1、m[7] 段の終わりの PWC_CTL2 */
#include <zephyr/kernel.h>
#include <stdint.h>

#define MAILBOX_ADDR 0x080F0000UL
#define MAGIC 0x4B414B53UL /* "KAKS" */

#define REG32(a) (*(volatile uint32_t *)(a))
#define REG16(a) (*(volatile uint16_t *)(a))
#define REG8(a) (*(volatile uint8_t *)(a))

#define CPG 0x40420000UL
#define PLL_STBY(off) REG32(CPG + (off))
#define PLL_STOP 0x00010000UL /* RESETB の書き込み許可つきで 0 を書く */
#define PLLCLN 0x020
#define PLLDTY 0x040
#define PLLCA55 0x060
#define PLLVDO 0x080
#define PLLETH 0x0A0
#define PLLDSI 0x0C0
#define PLLDDR0 0x0E0
#define PLLGPU 0x120
#define PLLDRP 0x140

#define WDT0 0x41C00400UL

#ifndef SCHED
#define SCHED {40, 70, 110, 140, 170, 200, 230, 260}
#endif
/* 段階 7 で CPG_LP_PWC_CTL1 に書く値：0x2 = OTHERS_OFF_TRG、0x8 = ALL_OFF_TRG（poweroff と同じ） */
#ifndef PWC_TRG
#define PWC_TRG 0x00000008UL
#endif
#ifndef LAST_STAGE
#define LAST_STAGE 7
#endif

static volatile uint32_t sink;
static uint32_t loops_per_ms;

static inline void wdt_refresh(void)
{
	REG8(WDT0 + 0) = 0x00;
	REG8(WDT0 + 0) = 0xFF;
}

static void spin(uint32_t n)
{
	for (uint32_t i = 0; i < n; i++) {
		sink = i;
	}
}

/* ms ミリ秒待つ。10 ms ごとにウォッチドッグを更新する */
static void wait_ms(uint32_t ms, volatile uint32_t *m)
{
	for (uint32_t t = 0; t < ms; t += 10) {
		spin(loops_per_ms * 10U);
		wdt_refresh();
		m[2] += 10;
	}
}

int main(void)
{
	volatile uint32_t *m = (volatile uint32_t *)MAILBOX_ADDR;
	static const uint32_t sched[] = SCHED;
	uint32_t t0, n = 0;

	m[0] = MAGIC;
	m[1] = 0;
	m[2] = 0;
	m[4] = m[5] = m[6] = m[7] = 0xDEADBEEFUL;

	/* 空ループの速さを数える（100 ms、カーネルの時計がまだ正しいうちに） */
	t0 = k_uptime_get_32();
	while (k_uptime_get_32() - t0 < 100U) {
		spin(1000);
		n += 1000;
	}
	loops_per_ms = n / 100U;
	m[3] = loops_per_ms;

	/* WDT0：クロックを入れ、リセットを解除し、Linux のドライバと同じ設定で数え始める */
	REG32(CPG + 0x610) = 0x18001800UL;
	REG32(CPG + 0x91C) = 0x00200020UL;
	spin(loops_per_ms);
	REG16(WDT0 + 2) = 0x3353;
	REG8(WDT0 + 6) = 0x00;
	wdt_refresh();

	wait_ms(sched[0] * 1000U - 100U, m);

	m[1] = 1;
	PLL_STBY(PLLGPU) = PLL_STOP;
	PLL_STBY(PLLDRP) = PLL_STOP;
	PLL_STBY(PLLVDO) = PLL_STOP;
	PLL_STBY(PLLDSI) = PLL_STOP;
	wait_ms((sched[1] - sched[0]) * 1000U, m);
	if (LAST_STAGE < 2) goto end;

	m[1] = 2;
	PLL_STBY(PLLCA55) = PLL_STOP;
	wait_ms((sched[2] - sched[1]) * 1000U, m);
	if (LAST_STAGE < 3) goto end;

	m[1] = 3;
	PLL_STBY(PLLETH) = PLL_STOP;
	wait_ms((sched[3] - sched[2]) * 1000U, m);
	if (LAST_STAGE < 4) goto end;

	m[1] = 4;
	PLL_STBY(PLLDDR0) = PLL_STOP;
	wait_ms((sched[4] - sched[3]) * 1000U, m);
	if (LAST_STAGE < 5) goto end;

	m[1] = 5;
	PLL_STBY(PLLDTY) = PLL_STOP;
	wait_ms((sched[5] - sched[4]) * 1000U, m);
	if (LAST_STAGE < 6) goto end;

	m[1] = 6;
	PLL_STBY(PLLCLN) = PLL_STOP;
	wait_ms((sched[6] - sched[5]) * 1000U, m);
	if (LAST_STAGE < 7) goto end;

	m[1] = 7;
	m[4] = REG32(CPG + 0xC7C);
	REG32(CPG + 0xC78) = PWC_TRG;
	wait_ms(1000U, m);
	m[5] = REG32(CPG + 0xC7C);
	m[6] = REG32(CPG + 0xC78);
	wait_ms((sched[7] - sched[6]) * 1000U - 1000U, m);
	m[7] = REG32(CPG + 0xC7C);
	/* リセット後は SRAM が消えるので、PWC_CTL2 が変わったかどうかを段の長さで知らせる：
	 * 指示の前後で下位 5 ビット（PWEN、QRESN_OUT）が変わっていたら、さらに 15 s 待つ */
	if (((m[4] ^ m[5]) & 0x1FU) != 0U) {
		wait_ms(15000U, m);
	}

end:
	m[1] = 8;
	for (;;) {
		/* 更新しない → WDT0 がシステムをリセットする */
	}
	return 0;
}
