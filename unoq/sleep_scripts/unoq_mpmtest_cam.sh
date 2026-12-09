#!/bin/bash
# 条件 C（2026-11-18）：条件 I2（vmin＋STM32 Shutdown、0.1462 W）で待機し、RTC で起こして USB カメラで撮って推論する。
# unoq_mpmtest.sh の先頭から NAME が C* のときに呼ばれる。最後に必ず再起動して、既定の起動項目に戻る。
# Wi-Fi は使えない起動（module_blacklist=qcom_q6v5_pas）なので、結果はファイルに書き、通常の起動に戻ってから回収する。
NAME=$1; LOG=/home/arduino/mpmtest-$NAME.log; ST=/sys/kernel/debug/qcom_stats
KO=/home/arduino/rpmsleep_i.ko
EXTRA=; SLEEP=60; STM32_SHUTDOWN=1; N=1; WD=900
case "$NAME" in C2*|C3*|C4*) EXTRA=--fast;; esac  # C2 以降は v4l2-ctl で直接読む
# P*（2026-11-18）：PIR で起こす。STM32 は pir_wake スケッチのまま（Shutdown にしない）、RTC は保険で 600 s
case "$NAME" in P*) EXTRA=--fast; SLEEP=600; STM32_SHUTDOWN=0;; esac
# Q*（2026-11-20）：P3〜P5 と同じ（vmin＋STM32 Shutdown、PIR で起こす）を 1 回の起動で 10 回。毎回 rpmsleep を入れ直す。保険の再起動は 45 分
case "$NAME" in Q*) EXTRA=--fast; SLEEP=600; STM32_SHUTDOWN=1; N=10; WD=2700;; esac
# R*（2026-11-20）：device にしてから USB を外す手順の確認。PIR なし、RTC で 60 s ごとに 5 回
case "$NAME" in R*) EXTRA=--fast; SLEEP=60; STM32_SHUTDOWN=1; N=5; WD=1500;; esac
# S*（2026-11-20）：R に「眠る前に C270 のポートの電源を切る」を足したもの
case "$NAME" in S*) EXTRA=--fast; SLEEP=60; STM32_SHUTDOWN=1; N=5; WD=1500;; esac
( sleep $WD; echo "$(date +%s) watchdog-reboot" >> $LOG; sync; systemctl reboot -f ) &
m() { echo "$(date +%s.%N | cut -c1-14),$(cut -d' ' -f1 /proc/uptime),$1 $(grep -h Count $ST/vlow $ST/vmin 2>/dev/null | tr '\n' ' ')" >> $LOG; sync; }
: > $LOG
echo "cmdline: $(cat /proc/cmdline)" >> $LOG
m boot
sleep 45
ls -l /dev/v4l/by-id/ >> $LOG 2>&1
m base_start; sleep 25; m base_end
systemctl stop lightdm docker.socket docker containerd arduino-app-cli arduino-router arduino-router-serial ModemManager udisks2 accounts-daemon bluetooth 2>>$LOG
for l in /sys/class/leds/*; do echo none > $l/trigger 2>/dev/null; echo 0 > $l/brightness 2>/dev/null; done
# STM32 は Shutdown スケッチ。NRST パルスで再起動させ、3 s 後に Shutdown に入る（I2 と同じ）
[ "$STM32_SHUTDOWN" = 1 ] && gpioset -c gpiochip1 -t 200ms,0 38=0
ip link set wlan0 down 2>>$LOG
echo serial0-0 > /sys/bus/serial/drivers/hci_uart_qca/unbind 2>>$LOG || true
echo 4a8c000.serial > /sys/bus/platform/drivers/qcom_geni_serial/unbind 2>>$LOG || true
echo 4a88000.serial > /sys/bus/platform/drivers/qcom_geni_serial/unbind 2>>$LOG || true
echo 5a00000.video-codec > /sys/bus/platform/drivers/qcom-venus/unbind 2>>$LOG || true
echo 1b3a000.crypto > /sys/bus/platform/drivers/qcrypto/unbind 2>>$LOG || true
# 2026-11-20：host のまま外すと C270 が休止に入らず約 0.15 W 使い続けるため、先に device にする
# 2026-11-20：眠るとハブが C270 を起こして約 0.15 W 使うので、C270 のいるポートの電源を先に切る（試験 R で確認）
for d in /sys/bus/usb/devices/1-1.*; do [ "$(cat $d/idProduct 2>/dev/null)" = 0825 ] && echo 1 > /sys/bus/usb/devices/1-1:1.0/1-1-port${d##*.}/disable && echo "port${d##*.} off" >> $LOG; done
echo device > /sys/kernel/debug/usb/4e00000.usb/mode 2>>$LOG; sleep 1
echo 4e00000.usb > /sys/bus/platform/drivers/dwc3/unbind 2>>$LOG
sleep 10
m teardown_idle
# Python がアラーム（+60 s）→ insmod → s2idle → 起床 → dwc3 を付け直して host → 撮影・推論 → 閉じる → 20 s 待つ
cd /home/arduino/bear
/home/arduino/bear-venv/bin/python unoq_cam_wake.py --dev /dev/v4l/by-id/usb-046d_C270_HD_WEBCAM_70110E50-video-index0 \
	--n $N --sleep $SLEEP --gap 20 --devwait 30 --usb-child $EXTRA \
	--insmod "rmmod rpmsleep 2>/dev/null; insmod $KO xo=1 icc=1 mpm_timer=0 gpucc=1" >> $LOG 2>&1
m cam_done
cat /sys/power/suspend_stats/success /sys/power/suspend_stats/fail | tr '\n' ' ' >> $LOG; echo >> $LOG
grep -h -E "Count|Accumulated" $ST/vlow $ST/vmin >> $LOG
grep -E "Volume Up|rtc_alarm" /proc/interrupts >> $LOG
dmesg | grep -E "PM: |dwc3|xhci|usb 1-|uvc|rpmsleep: (perf0|vdd)" | tail -40 >> $LOG
cp -r $(ls -td /home/arduino/bear/wake_* | head -1) /home/arduino/mpmtest-$NAME-wake 2>>$LOG
# 2026-11-18：再起動の前に USB を device に戻す（試しの起動のあと、ハブが UNO Q への給電を 25 s ごとに切るループの対策の試し）
echo device > /sys/kernel/debug/usb/4e00000.usb/mode 2>>$LOG
m done; sync; sleep 2; systemctl reboot
