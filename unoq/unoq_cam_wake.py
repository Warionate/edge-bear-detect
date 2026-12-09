#!/usr/bin/env python3
"""E3：s2idle から RTC で起こし、カメラ → 落ち着いた 1 枚 → 推論 の遅れを測る（UNO Q の ~/bear/ で root として動かす）。
1 回の流れ: rtc0/wakealarm に +sleep 秒をセット → echo mem（s2idle）→ 戻った時刻を記録 → デバイスが出るまで待つ
→ 開く → 明るさが落ち着いた 1 枚を推論 → 閉じる → 待つ。
「アラームが鳴った時刻」は RTC が実時刻に合っていないため、電力計の記録（電力が上がった時刻）から後で読む。
例: sudo ~/bear-venv/bin/python unoq_cam_wake.py --dev /dev/video2 --n 5 --sleep 40 --gap 20
出力: wake_日時/trials.csv、frames.csv、tN_stable.jpg"""
import argparse
import csv
import glob
import os
import subprocess
import time

import cv2
import numpy as np
from ai_edge_litert.interpreter import Interpreter

ap = argparse.ArgumentParser()
ap.add_argument("--dev", default="/dev/video2")
ap.add_argument("--w", type=int, default=640)
ap.add_argument("--h", type=int, default=480)
ap.add_argument("--n", type=int, default=5)
ap.add_argument("--sleep", type=int, default=40, help="s2idle に入れておく秒数（RTC アラーム）")
ap.add_argument("--gap", type=float, default=20, help="閉じてから次に寝るまでの待ち")
ap.add_argument("--k", type=int, default=5)
ap.add_argument("--tol", type=float, default=2.0)
ap.add_argument("--maxf", type=int, default=150)
ap.add_argument("--devwait", type=float, default=20, help="復帰後、デバイスが読めるまで待つ上限")
ap.add_argument("--threads", type=int, default=4)
ap.add_argument("--usb-unbind", action="store_true", help="寝る前に 4ef8800.usb を外し、起きたら付け直して host にする")
ap.add_argument("--no-suspend", action="store_true", help="s2idle に入らず sleep 秒待つだけ（USB の付け直し以降を測る）")
ap.add_argument("--usb-child", action="store_true",
                help="USB の子（4e00000.usb、dwc3）は寝る前にシェル側で外してある前提。起きたら付け直して host にする（条件 I2 用）")
ap.add_argument("--fast", action="store_true", help="OpenCV で開かず、v4l2-ctl の MJPEG 出力を直接読む")
ap.add_argument("--insmod", default="", help="アラームをセットした直後、寝る直前に実行するコマンド（例：rpmsleep_i.ko の insmod）")
a = ap.parse_args()

RTC = "/sys/class/rtc/rtc0/wakealarm"
QDRV, QDEV = "/sys/bus/platform/drivers/dwc3-qcom-legacy", "4ef8800.usb"
MODE = "/sys/kernel/debug/usb/4e00000.usb/mode"
out = time.strftime("wake_%Y%m%d_%H%M%S")
os.makedirs(out, exist_ok=True)
f_t = open(f"{out}/trials.csv", "w", newline=""); tw = csv.writer(f_t)
tw.writerow(["trial", "t_suspend", "t_resume", "slept_s", "dev_s", "open_s", "first_s", "stable_s", "stable_idx",
             "result_s", "t_result", "close_s", "infer_ms", "top", "score", "bright_first", "bright_stable", "open_tries"])
f_f = open(f"{out}/frames.csv", "w", newline=""); fw = csv.writer(f_f)
fw.writerow(["trial", "i", "t_from_resume", "bright"])

labels = [x.strip() for x in open("coco_labels.txt")]
it = Interpreter("ssd_mobilenet_v2_coco_quant_postprocess.tflite", num_threads=a.threads)
it.allocate_tensors()
inp = it.get_input_details()[0]; H, W = inp["shape"][1:3]; od = it.get_output_details()
it.set_tensor(inp["index"], np.zeros((1, H, W, 3), np.uint8)); it.invoke()

with open("/sys/power/mem_sleep", "w") as f:
    f.write("s2idle")


def open_cam():
    c = cv2.VideoCapture(a.dev, cv2.CAP_V4L2)
    if not c.isOpened():
        c.release(); return None
    c.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    c.set(cv2.CAP_PROP_FRAME_WIDTH, a.w); c.set(cv2.CAP_PROP_FRAME_HEIGHT, a.h)
    return c


def find_c270():
    """sysfs から C270 の映像のデバイス（index 0）を探す。udev の by-id より早く見つかる"""
    for d in glob.glob("/sys/class/video4linux/video*"):
        try:
            if "C270" in open(d + "/name").read() and open(d + "/index").read().strip() == "0":
                return "/dev/" + os.path.basename(d)
        except OSError:
            pass
    return None


def fast_capture(t0, n):
    """--fast：v4l2-ctl の MJPEG を標準出力で受けて、明るさが落ち着いた 1 枚を返す（OpenCV の開く処理の約 0.24 s を省く）。
    戻り値：(画像, 最初の 1 枚の時刻, 落ち着いた時刻, 番号, 明るさのリスト, 試した回数)"""
    tries = 0
    while time.perf_counter() - t0 < a.devwait:
        dev = find_c270()
        if dev is None:
            time.sleep(0.01); continue
        tries += 1
        p = subprocess.Popen(["v4l2-ctl", "-d", dev, f"--set-fmt-video=width={a.w},height={a.h},pixelformat=MJPG",
                              "--stream-mmap", f"--stream-count={a.maxf}", "--stream-to=-"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        buf = b""; br = []; t_first = None; last = None
        while True:
            chunk = p.stdout.read(65536)
            if not chunk:
                break
            buf += chunk
            while True:
                s = buf.find(b"\xff\xd8"); e = buf.find(b"\xff\xd9", s + 2)
                if s < 0 or e < 0:
                    break
                jpg = buf[s:e + 2]; buf = buf[e + 2:]
                t = time.perf_counter() - t0
                g = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_REDUCED_GRAYSCALE_4)
                if g is None:
                    continue
                b = float(g.mean()); br.append(b); i = len(br) - 1
                fw.writerow([n, i, f"{t:.4f}", f"{b:.2f}"])
                if t_first is None:
                    t_first = t
                last = jpg
                if len(br) >= a.k and max(br[-a.k:]) - min(br[-a.k:]) <= a.tol:
                    p.kill(); p.wait()
                    return cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR), t_first, t, i, br, tries
        p.wait()
        if last is not None:  # 落ち着かないまま終わった：最後の 1 枚で代用
            return cv2.imdecode(np.frombuffer(last, np.uint8), cv2.IMREAD_COLOR), t_first, time.perf_counter() - t0, -1, br, tries
        time.sleep(0.02)  # まだ開けなかった：やり直す
    return None, None, None, -1, [], tries


time.sleep(a.gap)
for n in range(a.n):
    with open(RTC, "w") as f: f.write("0")
    with open(RTC, "w") as f: f.write(f"+{a.sleep}")  # 必ず寝る前にアラームをセットする
    if a.usb_child:  # 2026-11-20：2 回目以降も、寝る前に子（dwc3）を外す（1 回目は呼び出し側で外し済みなので失敗は無視）
        try:  # 2026-11-20：C270 のいるハブのポートの電源を切る（眠ると、ハブが C270 を起こして約 0.15 W 使う。試験 R で確認）
            for d in glob.glob("/sys/bus/usb/devices/1-1.*"):
                if os.path.exists(d + "/idProduct") and open(d + "/idProduct").read().strip() == "0825":
                    port = d.rsplit(".", 1)[1]
                    with open(f"/sys/bus/usb/devices/1-1:1.0/1-1-port{port}/disable", "w") as f: f.write("1")
                    print(f"port{port} off", flush=True)
        except OSError as e:
            print(f"port off failed: {e}", flush=True)
        try:  # 2026-11-20：先に device にしてから外す（host のまま外すと C270 が約 0.15 W 使い続ける）
            with open(MODE, "w") as f: f.write("device")
            time.sleep(1)
        except OSError:
            pass
        try:
            with open("/sys/bus/platform/drivers/dwc3/unbind", "w") as f: f.write("4e00000.usb")
        except OSError:
            pass
    if a.usb_unbind:  # s2idle をまたぐと xHCI が戻らないので、USB ごと外してから寝る（案 A）
        with open(f"{QDRV}/unbind", "w") as f: f.write(QDEV)
    if a.insmod:  # rtc の後・mem の直前（間に sleep を挟まない。vlow/vmin では arch_timer が止まるため）
        r = subprocess.run(a.insmod, shell=True, capture_output=True, text=True)
        print(f"insmod rc={r.returncode} {r.stderr.strip()}", flush=True)
    os.sync()
    t_s = time.time(); bt_s = time.clock_gettime(time.CLOCK_BOOTTIME)
    if a.no_suspend:  # 案 1：寝かせず、USB を外した状態で待つだけ（通常の起動では RTC で s2idle から起きられないため）
        time.sleep(a.sleep)
    else:
        with open("/sys/power/state", "w") as f:
            f.write("mem")  # 戻るまでここで止まる
    t_r = time.time(); t0 = time.perf_counter(); bt_r = time.clock_gettime(time.CLOCK_BOOTTIME)
    print(f"trial {n}: resumed, boottime {bt_s:.3f} -> {bt_r:.3f} (slept {bt_r - bt_s:.3f} s)", flush=True)
    if a.usb_child:  # 子だけ付け直す（親 4ef8800.usb の unbind/bind は 11/18 に 2 回落ちたので使わない）
        with open("/sys/bus/platform/drivers/dwc3/bind", "w") as f: f.write("4e00000.usb")
        for _ in range(200):
            try:
                with open(MODE, "w") as f: f.write("host")
                break
            except OSError:
                time.sleep(0.01)
    if a.usb_unbind:  # 付け直して、dwc3 をホストにする（typec からの通知が来ないため）
        with open(f"{QDRV}/bind", "w") as f: f.write(QDEV)
        for _ in range(200):
            try:
                with open(MODE, "w") as f: f.write("host")
                break
            except OSError:
                time.sleep(0.01)
    t_usb = time.perf_counter() - t0
    print(f"trial {n}: usb up {t_usb:.3f} s", flush=True)
    if a.fast:
        stable, t_first, t_st, idx, br, tries = fast_capture(t0, n)
        if stable is None:
            print(f"trial {n}: fast で {a.devwait} s 以内に撮れない", flush=True); time.sleep(a.gap); continue
        x = cv2.resize(cv2.cvtColor(stable, cv2.COLOR_BGR2RGB), (W, H), interpolation=cv2.INTER_AREA)[None]
        t1 = time.perf_counter(); it.set_tensor(inp["index"], x); it.invoke(); t2 = time.perf_counter()
        cls = it.get_tensor(od[1]["index"])[0]; s = it.get_tensor(od[2]["index"])[0]
        kk = int(np.argmax(s)); c = int(cls[kk]); top = labels[c] if c < len(labels) else str(c)
        t_res = t2 - t0
        cv2.imwrite(f"{out}/t{n}_stable.jpg", stable)
        tw.writerow([n, f"{t_s:.3f}", f"{t_r:.3f}", f"{t_r - t_s:.3f}", f"{t_first:.3f}", "fast", f"{t_first:.3f}",
                     f"{t_st:.3f}", idx, f"{t_res:.3f}", f"{time.time():.3f}", "0", f"{(t2 - t1) * 1000:.1f}", top,
                     f"{s[kk]:.3f}", f"{br[0]:.1f}", f"{br[-1]:.1f}", tries])
        f_t.flush(); f_f.flush()
        print(f"trial {n}: fast first {t_first:.2f}  stable {t_st:.2f} (#{idx})  result {t_res:.2f} s (from resume)  "
              f"top={top} {s[kk]:.2f}  tries={tries}", flush=True)
        time.sleep(a.gap); continue
    # デバイスが出て、開けるまで待つ（USB の再接続を含む）
    cap = None; tries = 0
    while time.perf_counter() - t0 < a.devwait:
        if os.path.exists(a.dev):
            tries += 1; cap = open_cam()
            if cap is not None:
                ok, f0 = cap.read()
                if ok:
                    break
                cap.release(); cap = None
        time.sleep(0.02)
    t_dev = time.perf_counter() - t0
    if cap is None:
        print(f"trial {n}: {a.dev} が {a.devwait} s 以内に読めない", flush=True)
        tw.writerow([n, f"{t_s:.3f}", f"{t_r:.3f}", f"{t_r - t_s:.3f}", "", "", "", "", "", "", "", "", "", "", "", "", "", tries])
        f_t.flush(); time.sleep(a.gap); continue
    t_first = t_dev  # 開けて 1 枚読めた時点
    br = [float(cv2.cvtColor(f0, cv2.COLOR_BGR2GRAY).mean())]; fw.writerow([n, 0, f"{t_first:.4f}", f"{br[0]:.2f}"])
    stable, t_st, idx, f = None, None, -1, f0
    for i in range(1, a.maxf):
        ok, f = cap.read()
        if not ok:
            continue
        t = time.perf_counter() - t0; b = float(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY).mean()); br.append(b)
        fw.writerow([n, i, f"{t:.4f}", f"{b:.2f}"])
        if len(br) >= a.k and max(br[-a.k:]) - min(br[-a.k:]) <= a.tol:
            stable, t_st, idx = f, t, i; break
    if stable is None:
        stable, t_st = f, time.perf_counter() - t0
    x = cv2.resize(cv2.cvtColor(stable, cv2.COLOR_BGR2RGB), (W, H), interpolation=cv2.INTER_AREA)[None]
    t1 = time.perf_counter(); it.set_tensor(inp["index"], x); it.invoke(); t2 = time.perf_counter()
    cls = it.get_tensor(od[1]["index"])[0]; s = it.get_tensor(od[2]["index"])[0]
    kk = int(np.argmax(s)); c = int(cls[kk]); top = labels[c] if c < len(labels) else str(c)
    t_res = t2 - t0; t_res_wall = time.time()
    tc = time.perf_counter(); cap.release(); t_close = time.perf_counter() - tc
    cv2.imwrite(f"{out}/t{n}_stable.jpg", stable)
    tw.writerow([n, f"{t_s:.3f}", f"{t_r:.3f}", f"{t_r - t_s:.3f}", f"{t_dev:.3f}", "", f"{t_first:.3f}", f"{t_st:.3f}",
                 idx, f"{t_res:.3f}", f"{t_res_wall:.3f}", f"{t_close:.3f}", f"{(t2 - t1) * 1000:.1f}", top,
                 f"{s[kk]:.3f}", f"{br[0]:.1f}", f"{br[-1]:.1f}", tries])
    f_t.flush(); f_f.flush()
    print(f"trial {n}: slept {t_r - t_s:.1f} s  dev+first {t_dev:.2f}  stable {t_st:.2f} (#{idx})  result {t_res:.2f} s "
          f"(from resume)  top={top} {s[kk]:.2f}  tries={tries}", flush=True)
    time.sleep(a.gap)
f_t.close(); f_f.close()
print("->", out)
