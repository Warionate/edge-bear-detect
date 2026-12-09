#!/usr/bin/env python3
"""
「起動したまま待つ／止めて必要なときだけ起こす」のエネルギーと遅れを、実測値から試算する。

方針: 処理のあと tau 秒だけ起動したまま待ち、次のイベントが来なければ halt する（タイムアウト方式）。
  tau=0   : 毎回すぐ止める
  tau=inf : ずっと起動したまま

入力（実測）: pi_power.py の phases.csv / inference.csv（--runs に複数指定して平均）、アイドル電力（--p-idle）
入力（仮定）: イベントの来方。--per-day（1日のイベント数）、塊の平均の大きさ、塊の中の平均間隔
含まないもの: カメラ、赤外線照明、LoRa、PIR やマイコン、電源変換の損失

イベントの生成: 塊の開始は一様ランダム（ポアソン過程）、塊の大きさは平均 m の幾何分布、
塊の中の間隔は平均 g 秒の指数分布。

例: python3 policy_sim.py --p-idle 2.65 --runs results/20261102-031636 results/20261102-032838
"""
import argparse
import csv
import math
import os
import random
import statistics as st

DAY = 86400.0
# 起動直後の電力。5回の idle_after の 30 秒ごとの値の平均（analyze_settling.py）
POST_BOOT_W = [3.74, 3.25, 3.12]
POST_BOOT_BIN = 30.0
TAUS = [0, 30, 60, 120, 300, 600, 1800, 3600, math.inf]
# パネルの換算（発電量の試算 §7：10月、2.95 kWh/m²/日、総合設計係数 0.81、
# 夜 13 h 分は電池の往復効率 0.92 を通す）
PANEL_W_PER_WH_DAY = (11 / 24 + (13 / 24) / 0.92) / (2.95 * 0.81)


def load_measured(runs):
    rows = {"t_sd": [], "e_sd": [], "t_boot": [], "e_boot": [], "p_off": [], "e_inf": [], "l_on": []}
    for d in runs:
        with open(os.path.join(d, "phases.csv")) as f:
            ph = {r["phase"]: r for r in csv.DictReader(f)}
        with open(os.path.join(d, "inference.csv")) as f:
            inf = {r["what"]: r for r in csv.DictReader(f)}
        rows["t_sd"].append(float(ph["shutdown"]["duration_s"]))
        rows["e_sd"].append(float(ph["shutdown"]["energy_j"]))
        rows["t_boot"].append(float(ph["boot_ready"]["duration_s"]))
        rows["e_boot"].append(float(ph["boot_ready"]["energy_j"]))
        rows["p_off"].append(float(ph["off"]["mean_w"]))
        rows["e_inf"].append(float(inf["full"]["marginal_per_inf_mj"]) / 1000)
        rows["l_on"].append(float(inf["full"]["median_ms"]) / 1000)
    return {k: st.mean(v) for k, v in rows.items()}


def energy_on(duration, p_idle):
    """起動完了から duration 秒、起動したままでいるときのエネルギー"""
    e = 0.0
    left = duration
    for w in POST_BOOT_W:
        d = min(left, POST_BOOT_BIN)
        e += w * d
        left -= d
        if left <= 0:
            return e
    return e + p_idle * left


def gen_events(per_day, bout_mean, gap_mean, days, rng):
    total = days * DAY
    bouts_per_s = per_day / bout_mean / DAY
    out = []
    t = rng.expovariate(bouts_per_s)
    while t < total:
        size = 1
        while rng.random() > 1.0 / bout_mean:
            size += 1
        x = t
        for k in range(size):
            if k:
                x += rng.expovariate(1.0 / gap_mean)
            if x < total:
                out.append(x)
        t += rng.expovariate(bouts_per_s)
    out.sort()
    return out, total


def simulate(events, total, tau, m, p_idle):
    """1日あたりのエネルギー [Wh]、遅れの一覧、起動回数を返す"""
    if math.isinf(tau):
        e = p_idle * total + len(events) * m["e_inf"]
        return e, [m["l_on"]] * len(events), 0

    e = len(events) * m["e_inf"]
    lat = []
    boots = 0
    off_since = 0.0
    tr = None  # 今の起動で推論できるようになる時刻（None は停止中）
    s = None   # 停止処理を始める予定の時刻

    def close():
        nonlocal e
        e += energy_on(max(0.0, s - tr), p_idle) + m["e_sd"]

    for t in events:
        if tr is not None and t <= s:
            serve = max(t, tr) + m["l_on"]
        else:
            if tr is None:
                start = t
                e += (start - off_since) * m["p_off"]
            else:
                close()
                sd_end = s + m["t_sd"]
                start = max(t, sd_end)
                e += (start - sd_end) * m["p_off"]
            boots += 1
            e += m["e_boot"]
            tr = start + m["t_boot"]
            serve = tr + m["l_on"]
            s = serve
        lat.append(serve - t)
        s = max(s, serve + tau)

    if tr is None:
        e += total * m["p_off"]
    else:
        s = min(s, total)
        close()
        e += max(0.0, total - (s + m["t_sd"])) * m["p_off"]
    return e, lat, boots


def break_even(m, p_idle):
    return (m["e_sd"] + m["e_boot"] - m["p_off"] * (m["t_sd"] + m["t_boot"])) / (p_idle - m["p_off"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--p-idle", type=float, required=True, help="落ち着いたアイドル電力 [W]")
    ap.add_argument("--runs", nargs="+", required=True)
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--seeds", type=int, default=20)
    ap.add_argument("--per-day", type=float, nargs="+", default=[10, 50, 200])
    ap.add_argument("--bout", type=float, nargs="+", default=[1, 5])
    ap.add_argument("--gap", type=float, default=60, help="塊の中の平均間隔 [s]（仮定）")
    ap.add_argument("--out", help="結果を書き出す CSV")
    args = ap.parse_args()

    m = load_measured(args.runs)
    tstar = break_even(m, args.p_idle)
    print("実測の平均（n={}）: ".format(len(args.runs)) + ", ".join(f"{k}={v:.4g}" for k, v in m.items()))
    print(f"P_idle={args.p_idle:.3f} W  損益分岐の間隔 T*={tstar:.1f} s")
    print(f"起動したまま: {args.p_idle * 24:.1f} Wh/日、止めたまま: {m['p_off'] * 24:.2f} Wh/日\n")

    table = []
    for per_day in args.per_day:
        for bout in args.bout:
            print(f"== {per_day:g} 件/日、塊の平均 {bout:g} 件、塊の中の間隔 {args.gap:g} s（イベントは仮定）")
            print(f"{'tau[s]':>8}{'Wh/日':>9}{'SD':>7}{'平均遅れ[s]':>12}{'起動/日':>9}{'待たされる割合':>12}{'10月パネル[W]':>13}")
            for tau in TAUS:
                wh, mean_lat, boots, slow = [], [], [], []
                for seed in range(args.seeds):
                    rng = random.Random(seed)
                    ev, total = gen_events(per_day, bout, args.gap, args.days, rng)
                    e, lat, b = simulate(ev, total, tau, m, args.p_idle)
                    wh.append(e / 3600 / args.days)
                    mean_lat.append(st.mean(lat) if lat else 0.0)
                    boots.append(b / args.days)
                    slow.append(sum(1 for x in lat if x > 1.0) / len(lat) if lat else 0.0)
                row = dict(per_day=per_day, bout=bout, tau=tau, wh_day=st.mean(wh), wh_sd=st.pstdev(wh),
                           mean_latency_s=st.mean(mean_lat), boots_day=st.mean(boots),
                           slow_frac=st.mean(slow), panel_w=st.mean(wh) * PANEL_W_PER_WH_DAY)
                table.append(row)
                print(f"{tau:>8g}{row['wh_day']:9.2f}{row['wh_sd']:7.2f}{row['mean_latency_s']:12.2f}"
                      f"{row['boots_day']:9.1f}{row['slow_frac']:12.2f}{row['panel_w']:13.1f}")
            print()

    if args.out:
        with open(args.out, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(table[0].keys()))
            w.writeheader()
            w.writerows(table)


if __name__ == "__main__":
    main()
