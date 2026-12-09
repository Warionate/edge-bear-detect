#!/usr/bin/env python3
"""
UNO Q の待ち方（vmin で眠る／起きたまま）、モデル、1 回の反応で撮る枚数を変えたとき、
Snapshot Japan 2023 の実際の反応列で「見つけられるクマ・動物」と「電池がもつか」を比べる（2026-11-20、計算）。

見つけられるか:
  反応の長さ L（最初の写真から最後の写真まで、Snapshot Japan の eventStart〜eventEnd）を、動物がいた時間の目安とする。
  こちらの i 枚目は t_i = T_FIRST + (i-1) * DT に撮る。t_i <= L + SLACK の枚数 n を「動物がいる間に撮れた枚数」とし、
  モデルごとに実測した「n 枚のどれかで当たる割合」（unoq_models_20261120 のシーケンス単位、しきい値 0.3）を当たる確率とする。
  空振り（blank）では、同じく実測の誤検知の割合で誤報を数える。

電力:
  待機の電力（実測）× 時間 ＋ 反応ごとのエネルギー（実測をもとに枚数とモデルで足す）。
  発電：2 W パネル、八甲田の 10 月、1 日 4.56 Wh を、6〜17 時の正弦の形で配る。
  電池（容量 B Wh）が空の間に来た反応は見逃し。電池の往復効率や変換の損失は入れない。

値（実測、1 台）:
  vmin＋STM32 Shutdown の待機 0.1436 W（UNO Q だけ、条件 Q）、ハブを入れると ＋0.18 W
  起きたまま 0.547 W（UNO Q だけ、E2）、ハブ ＋0.18 W
  最初の 1 枚：vmin から PIR で 2.24 s（条件 Q、10 回）、起きたままで PIR から 0.90 s（11-18、10 回）
  反応 1 回（SSD V2 で 1 枚）：vmin 3.63 J（全部、条件 Q）、起きたまま 1.0 J（待機との差、E2）
値（仮定）:
  2 枚目以降は DT=1 s ごと。1 枚増えるごとに、カメラを開いたままの分 (1.508 − 0.725) W × DT と推論の差
  寝直しに 1 J。SLACK = 0.5 s
"""
import argparse
import collections
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trace_snapshot_japan as tsj  # noqa: E402

DAY = 86400.0
# 実測：n 枚のどれかで当たる割合（シーケンス単位、n=1..5）。unoq_models_20261120 の数え直し
CURVE = {
    "ssd_v2": {"bear": [.40, .55, .65, .65, .65], "boar": [.60, .80, .85, .85, .90],
               "deer": [.70, .80, .80, .80, .80], "hare": [.00, .10, .10, .10, .10], "fp": .00},
    "lite0": {"bear": [.75, .90, .95, .95, .95], "boar": [.85, .95, .95, .95, .95],
              "deer": [.90, .95, .95, .95, .95], "hare": [.25, .35, .35, .40, .40], "fp": .05},
    "lite2": {"bear": [.90, .95, .95, .95, .95], "boar": [.85, .95, .95, .95, .95],
              "deer": [.95, .95, .95, .95, .95], "hare": [.30, .35, .45, .55, .55], "fp": .15},
}
E_INF = {"ssd_v2": 0.071, "lite0": 0.120, "lite2": 0.340}  # J、待機との差（11-20）
MODES = {
    # 待機 W（UNO Q だけ）、最初の 1 枚 s、反応 1 回（SSD V2・1 枚）の J
    "vmin": dict(p_wait=0.1436, t_first=2.24, e_event=3.63),
    "awake": dict(p_wait=0.547, t_first=0.90, e_event=1.0),
}
P_HUB = 0.18
P_CAM_EXTRA = 1.508 - 0.725  # カメラを開いたままの分（11-18）
DT, SLACK, E_RESLEEP = 1.0, 0.5, 1.0


def group(e):
    sp = " ".join(e["sp"])
    if tsj.BEAR in sp:
        return "bear"
    if "Sus scrofa" in sp:
        return "boar"
    if "Cervus" in sp or "Capricornis" in sp:
        return "deer"
    if "Lepus" in sp:
        return "hare"
    if e["types"] == {"blank"}:
        return "blank"
    if "animal" in e["types"]:
        return "other"  # その他の動物：4 種の平均の曲線を使う
    return "human"


def p_hit(model, g, n):
    if n <= 0:
        return 0.0
    c = CURVE[model]
    if g == "other":
        return sum(c[k][min(n, 5) - 1] for k in ("bear", "boar", "deer", "hare")) / 4
    if g in c:
        return c[g][min(n, 5) - 1]
    return 0.0


def e_event(mode, model, k):
    m = MODES[mode]
    return m["e_event"] + (k - 1) * P_CAM_EXTRA * DT + k * E_INF[model] - E_INF["ssd_v2"] + (E_RESLEEP if mode == "vmin" else 0)


def solar_w(t, wh_day):
    h = (t % DAY) / 3600
    if 6 <= h <= 17:
        return wh_day * math.pi / (2 * 11) * math.sin(math.pi * (h - 6) / 11)  # 6〜17 時の正弦、1 日の合計が wh_day
    return 0.0


def run(cams, mode, model, k, hub, wh_day, batt, adaptive=False):
    det = collections.Counter(); tot = collections.Counter(); fp = 0; dead_t = 0.0; wh_used = 0.0; days = 0
    for c in cams:
        evs = sorted(c["ev"], key=lambda e: e["t0"])
        if not evs:
            continue
        start = c["start"]; total = c["days"] * DAY; days += c["days"]
        soc = batt; t = 0.0; i = 0
        step = 600.0
        while t < total:
            md, mo, kk = mode, model, k
            if adaptive:  # 電池の残りで切り替える
                frac = soc / batt
                md = "awake" if frac > 0.8 else "vmin"
                kk = 2 if frac > 0.5 else 1
                mo = "lite0" if frac > 0.3 else "ssd_v2"
            p = MODES[md]["p_wait"] + (P_HUB if hub else 0)
            gain = solar_w(t, wh_day) * step / 3600
            use = p * step / 3600
            soc = min(batt, soc + gain - use); wh_used += use
            alive = soc > 0
            if not alive:
                soc = 0.0; dead_t += step
            while i < len(evs) and (evs[i]["t0"] - start).total_seconds() < t + step:
                e = evs[i]; i += 1
                if (e["t0"] - start).total_seconds() < 0:
                    continue
                g = group(e); tot[g] += 1
                if not alive:
                    continue
                L = (e["t1"] - e["t0"]).total_seconds()
                n = sum(1 for j in range(kk) if MODES[md]["t_first"] + j * DT <= L + SLACK)
                det[g] += p_hit(mo, g, n)
                if g == "blank":
                    fp += CURVE[mo]["fp"]
                ee = e_event(md, mo, kk) / 3600
                soc = max(0.0, soc - ee); wh_used += ee
            t += step
    return det, tot, fp, dead_t / (days * DAY), wh_used / days


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("zip")
    ap.add_argument("--wh-day", type=float, default=4.56)
    ap.add_argument("--batt", type=float, default=20.0, help="電池の容量 Wh")
    ap.add_argument("--min-days", type=float, default=30)
    a = ap.parse_args()
    deps, events = tsj.load(a.zip)
    by = collections.defaultdict(list)
    for e in events:
        by[e["dep"]].append(e)
    cams = []
    for d, v in by.items():
        s = tsj.parse(deps[d]["deploymentStart"]); t = tsj.parse(deps[d]["deploymentEnd"])
        days = (t - s).total_seconds() / DAY
        if days >= a.min_days:
            cams.append(dict(start=s, days=days, ev=v))
    print(f"カメラ {len(cams)} 台、{sum(c['days'] for c in cams):.0f} カメラ日、発電 {a.wh_day} Wh/日、電池 {a.batt} Wh")
    print(f"{'待ち方':6}{'ハブ':>4}{'モデル':>8}{'枚':>3}{'1回J':>6}{'Wh/日':>7}{'止まった時間':>10}"
          f"{'クマ':>7}{'イノシシ':>8}{'シカ':>6}{'他動物':>7}{'誤報/日':>8}")
    rows = []
    for hub in (False, True):
        for mode in ("vmin", "awake"):
            for model in ("ssd_v2", "lite0", "lite2"):
                for k in (1, 2, 3):
                    rows.append((mode, hub, model, k, False))
        rows.append(("adapt", hub, "adapt", 0, True))
    for mode, hub, model, k, ad in rows:
        det, tot, fp, dead, whd = run(cams, mode if not ad else "vmin", model if not ad else "lite0", max(k, 1),
                                      hub, a.wh_day, a.batt, adaptive=ad)
        r = lambda g: f"{100 * det[g] / tot[g]:.0f}%" if tot[g] else "-"
        days = sum(c["days"] for c in cams)
        ej = "-" if ad else f"{e_event(mode, model, k):.1f}"
        print(f"{mode:6}{'あり' if hub else 'なし':>4}{model:>8}{k if k else '-':>3}{ej:>6}{whd:7.2f}{100 * dead:9.0f}%"
              f"{r('bear'):>7}{r('boar'):>8}{r('deer'):>6}{r('other'):>7}{fp / days:8.2f}")
    print("件数:", dict(tot))


if __name__ == "__main__":
    main()
