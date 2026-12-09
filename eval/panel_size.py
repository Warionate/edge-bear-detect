#!/usr/bin/env python3
"""
待機の構成ごとに、1 日動かすのに必要な太陽光パネルの大きさ [W] を概算する。

前提（docs/field_power_second_opinion_20261120.md 6.3 節と同じ）
  - 2 W パネル（Voltaic P126 級）を八甲田の 10 月・開けた場所に置くと 4.56 Wh/日
    → パネル 1 W あたり 2.28 Wh/日。大きさに比例すると仮定
  - 電池 → 5 V の変換効率 85%、電池の充放電効率 90%
  - 1 日中待機し、反応は 2.97 回/日（Snapshot Japan 2023 の平均）
  - 林冠の下は、光の透過 10% と 2% の 2 通り
数値は 1 台の実測（回数は各行のコメント）。電力計は 5 V 側（負荷側）。

例: python3 -I panel_size.py
"""
import argparse

# (名前, 待機 [W], 反応 1 回のエネルギー [J], メモ)
CONFIGS = [
    ("UNO Q vmin+Shutdown（本体のみ）", 0.1436, 1.79, "待機 10 回、起床→結果 10 回"),
    ("UNO Q vmin+Shutdown（ハブ・カメラ込み）", 0.327, 1.79, "待機 5 回。反応は本体のみの値で代用"),
    ("UNO Q 常時待機", 0.520, 0.0, "アイドル 1 回。反応の分は小さいので 0"),
    ("Kakip 省電力（SoC 停止）", 0.49, 0.0, "反応から起こす方法がないので 0"),
    ("Kakip 常時待機", 2.623, 0.0, ""),
    ("Pi 5 電源断→反応で起動", 0.026, 125.8 + 12.0, "起動 5 回＋停止 5 回"),
    ("Pi 5 常時待機", 2.626, 0.0, "15 分×1 回"),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--wh-per-2w", type=float, default=4.56, help="2 W パネルの 1 日の発電 [Wh]")
    ap.add_argument("--dcdc", type=float, default=0.85)
    ap.add_argument("--batt", type=float, default=0.90)
    ap.add_argument("--events", type=float, default=2.97, help="反応 [回/日]")
    a = ap.parse_args()

    per_w = a.wh_per_2w / 2.0
    print(f"前提：パネル 1 W あたり {per_w:.2f} Wh/日、変換 {a.dcdc:.0%}、充放電 {a.batt:.0%}、反応 {a.events} 回/日")
    print(f"{'構成':<40}{'待機[W]':>8}{'負荷[Wh/日]':>12}{'必要[Wh/日]':>12}{'開けた所[W]':>12}{'林10%[W]':>10}{'林2%[W]':>10}")
    for name, p, ej, note in CONFIGS:
        load = p * 24 + ej * a.events / 3600
        need = load / a.dcdc / a.batt
        panel = need / per_w
        print(f"{name:<40}{p:>8.3f}{load:>12.2f}{need:>12.2f}{panel:>12.1f}{panel / 0.10:>10.0f}{panel / 0.02:>10.0f}  {note}")


if __name__ == "__main__":
    main()
