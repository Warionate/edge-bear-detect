// PIR を STM32 の WKUP ピン（D6 = PB1 = WKUP4、選択 1）で受け、STM32 は Shutdown で待つ。
// PIR で STM32 が起きる（リセットと同じ）→ D7 を 0.2 秒だけ LOW にして JCTL の VOL_UP を落とし Linux を起こす
// → 3 秒待つ（この間に書き込みできる）→ PIR が LOW に戻るのを待つ → また Shutdown。
// 2026-11-18。
//
// 安全のための決まり（pir_wake.ino と同じ）：
// - D7 は INPUT（何も出さない）か OUTPUT（LOW で始まる。Zephyr の GPIO_OUTPUT_LOW）だけ。digitalWrite(D7, …) は呼ばない。
// - Shutdown 中は GPIO が何も出さない状態になる（D7 も同じ）。VOL_UP は Linux 側のプルアップで HIGH のまま。
// 配線：PIR の OUT → D6（3.3 V、STM32 のピンなので直接でよい）。D7 → JCTL 5 番（VOL_UP）。
//
// レジスタ（STM32U585、stm32u585xx.h で確認）：PWR = 0x46020800
//   CR1 +0x00（LPMS[2:0]、1xx = Shutdown）、WUCR1 +0x14（WUPEN4 = bit3）、WUCR2 +0x18（WUPP4 = bit3、0 = 立ち上がり）、
//   WUCR3 +0x1C（WUSEL4 = bit[7:6]、1 = PB1）、SR +0x38（CSSF = bit0 で SBF などを消す）、WUSR +0x44（WUF4 = bit3）、
//   WUSCR +0x48（CWUF[7:0] で WUFx を消す）。RCC_AHB3ENR = 0x46020C94（PWREN = bit2）。

const int PIR_PIN = 6;    // PB1 = WKUP4
const int WAKE_PIN = 7;   // PB2 → JCTL VOL_UP
const int PULSE_MS = 200;

#define REG(a) (*(volatile uint32_t *)(a))
#define PWR_BASE_ADDR 0x46020800u
#define PWR_CR1   REG(PWR_BASE_ADDR + 0x00)
#define PWR_WUCR1 REG(PWR_BASE_ADDR + 0x14)
#define PWR_WUCR2 REG(PWR_BASE_ADDR + 0x18)
#define PWR_WUCR3 REG(PWR_BASE_ADDR + 0x1C)
#define PWR_SR    REG(PWR_BASE_ADDR + 0x38)
#define PWR_WUSR  REG(PWR_BASE_ADDR + 0x44)
#define PWR_WUSCR REG(PWR_BASE_ADDR + 0x48)
#define RCC_AHB3ENR REG(0x46020C94u)
#define SCB_SCR     REG(0xE000ED10u)

void setup() {
    pinMode(WAKE_PIN, INPUT);              // 最初に必ず「何も出さない」
    pinMode(PIR_PIN, INPUT);
    RCC_AHB3ENR |= (1u << 2);              // PWREN
    (void)RCC_AHB3ENR;

    // 2026-11-18 改：PIR（WKUP4）で起きたときだけ合図を出す。毎回出す版では、Linux が眠った拍子に
    // STM32 がリセットされると PIR に関係なく合図が出て、早く起きてしまう疑いがあったため
    // WUF4 は Shutdown から起きたあと残っていなかった（2026-11-18 に試して合図が出なかった）。
    // 代わりに「起動した時点で PIR がまだ HIGH か」で見分ける（PIR は反応すると約 1.2 s HIGH、STM32 の起動はそれより速い）
    bool by_pir = digitalRead(PIR_PIN) == HIGH;
    if (by_pir) {
        pinMode(WAKE_PIN, OUTPUT);         // LOW を出す → VOL_UP を GND に落とす
        delay(PULSE_MS);
        pinMode(WAKE_PIN, INPUT);          // 何も出さないに戻す
    }
    PWR_WUSCR = 0xFFu;                     // WUFx を消す
    PWR_SR = 1u;                           // CSSF：SBF などを消す

    delay(3000);                           // 書き込み用の時間（Shutdown 中は SWD が使えないため）

    for (int i = 0; i < 1000 && digitalRead(PIR_PIN) == HIGH; i++) delay(10);  // PIR が LOW に戻るまで（最大 10 s）

    // WKUP4 を PB1、立ち上がりで有効にする
    PWR_WUCR3 = (PWR_WUCR3 & ~(3u << 6)) | (1u << 6);  // WUSEL4 = 1（PB1）
    PWR_WUCR2 &= ~(1u << 3);                           // WUPP4 = 0（立ち上がり）
    PWR_WUCR1 |= (1u << 3);                            // WUPEN4
    PWR_WUSCR = 0xFFu;                                 // 有効にしたときに立った旗を消す

    PWR_CR1 = (PWR_CR1 & ~7u) | 4u;        // LPMS = Shutdown
    SCB_SCR |= (1u << 2);                  // SLEEPDEEP
    __asm volatile("cpsid i");
    for (;;) { __asm volatile("dsb"); __asm volatile("wfi"); }
}

void loop() {}
