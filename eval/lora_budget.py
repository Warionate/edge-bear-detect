#!/usr/bin/env python3
"""
「画像を LoRa で送る」と「ノードで推論して結果だけ送る」の時間とエネルギーを計算する（実測ではない）。

エアタイムは Semtech の式（AN1200.13）。CR 4/5、プリアンブル 8、明示ヘッダ、CRC あり。
SF11, SF12 は 125 kHz で LowDataRateOptimize を有効にする。
ARIB STD-T108 Part 2（5 ms 以上のキャリアセンス）: 1 回の送信は 4 秒未満、次の送信まで 50 ms 以上休止。
ここでは「パケットごとに 50 ms 休止」として数え、キャリアセンスと再送は含めない。
送信電力: 13 dBm（20 mW 以下の制限に対応する値）のときの消費は Pham 2016 の 14 dBm 約 68 mA × 3.3 V ≒ 0.22 W を流用。
ペイロードの上限: 1 パケット 200 バイトとして分割（SF ごとの規定の上限は別途確認）。4 秒を超える設定は使えないので除く。

例: python3 lora_budget.py --cycle-j 117.5 137.9
"""
import argparse
import math

TX_W = 0.22
PACKET_B = 200
HEADER_B = 8  # 分割のための番号など（仮定）
PAUSE_S = 0.05
ARIB_MAX_S = 4.0


def airtime(payload, sf, bw=125e3, cr=1, preamble=8):
    tsym = 2 ** sf / bw
    de = 1 if (sf >= 11 and bw <= 125e3) else 0
    n = 8 + max(math.ceil((8 * payload - 4 * sf + 28 + 16 - 0) / (4 * (sf - 2 * de))) * (cr + 4), 0)
    return (preamble + 4.25) * tsym + n * tsym


def send(total_bytes, sf):
    """(パケット数, 送信時間合計, 全体の時間, 送信エネルギー) もしくは None"""
    p = PACKET_B
    t1 = airtime(p + HEADER_B, sf)
    if t1 >= ARIB_MAX_S:
        # 4 秒に収まる大きさまで下げる
        while p > 10 and airtime(p + HEADER_B, sf) >= ARIB_MAX_S:
            p -= 1
        t1 = airtime(p + HEADER_B, sf)
    n = math.ceil(total_bytes / p)
    last = total_bytes - (n - 1) * p
    tx = (n - 1) * t1 + airtime(last + HEADER_B, sf)
    return n, p, tx, tx + (n - 1) * PAUSE_S, tx * TX_W


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cycle-j", type=float, nargs="+", default=[117.5, 137.9],
                    help="Pi 5 の停止＋起動 1 サイクル [J]（実測）")
    ap.add_argument("--result-bytes", type=int, default=20)
    args = ap.parse_args()

    sizes = [("サムネイル 2 KB", 2000), ("低画質 JPEG 10 KB", 10000), ("VGA JPEG 28 KB（Saito の twoboard）", 28000),
             ("VGA JPEG 159 KB（Saito の oneboard）", 159000)]
    print("画像を LoRa で送る（計算）。全体の時間はパケット間の休止込み")
    print(f"{'画像':<32}{'SF':>3}{'pkt':>6}{'1pktB':>6}{'送信[s]':>10}{'全体[s]':>10}{'全体[分]':>9}{'送信[J]':>9}")
    for name, b in sizes:
        for sf in (7, 9, 10, 12):
            n, p, tx, tot, e = send(b, sf)
            print(f"{name:<32}{sf:>3}{n:>6}{p:>6}{tx:>10.1f}{tot:>10.1f}{tot / 60:>9.1f}{e:>9.1f}")
    print("\n結果だけ送る（1 パケット）")
    for sf in (7, 9, 10, 12):
        t = airtime(args.result_bytes, sf)
        print(f"  SF{sf}: {args.result_bytes} B → {t * 1000:.0f} ms、{t * TX_W * 1000:.0f} mJ")
    print("\nノードで推論する場合（Pi 5 の停止＋起動 1 サイクルと結果の送信、実測のサイクルを使用）")
    for c in args.cycle_j:
        t = airtime(args.result_bytes, 10)
        print(f"  1 サイクル {c:.1f} J ＋ 結果の送信（SF10）{t * TX_W:.2f} J ＝ {c + t * TX_W:.1f} J")


if __name__ == "__main__":
    main()
