#!/bin/bash
# UNO Q：試しの起動（カーネルの起動オプションに unoqtest=）のときだけ動く自動測定（2026-11-17）。
# 起動オプションに unoqtest が無ければ何もしない。最後に必ず再起動して、既定の起動項目（元の設定）に戻る。
# ネットワークが使えなくても動くように、結果は /home/arduino/mpmtest-<名前>.log に書く。
grep -q unoqtest= /proc/cmdline || exit 0
NAME=$(sed -n 's/.*unoqtest=\([^ ]*\).*/\1/p' /proc/cmdline)
case "$NAME" in C*|P*|Q*|R*|S*) exec bash /home/arduino/unoq_mpmtest_cam.sh "$NAME";; esac
LOG=/home/arduino/mpmtest-$NAME.log
ST=/sys/kernel/debug/qcom_stats
# 保険：何があっても 15 分後には再起動する
( sleep 900; echo "$(date +%s) watchdog-reboot" >> $LOG; sync; systemctl reboot -f ) &
m() { echo "$(date +%s.%N | cut -c1-14),$(cut -d' ' -f1 /proc/uptime),$1 $(grep -h Count $ST/vlow $ST/vmin 2>/dev/null | tr '\n' ' ')$(grep -h Votes $ST/vlow 2>/dev/null)" >> $LOG; sync; }
step() { sleep 15; m "$1_start"; sleep 40; m "$1_end"; }
: > $LOG
echo "cmdline: $(cat /proc/cmdline)" >> $LOG
m boot
sleep 45
dmesg | grep -i -E "psci|cpuidle|mpm|genpd|cluster" >> $LOG
cat /sys/kernel/debug/pm_genpd/pm_genpd_summary 2>/dev/null | grep -i -E "cluster|cpu|cx|venus" >> $LOG
for s in /sys/devices/system/cpu/cpu0/cpuidle/state*; do echo "$s $(cat $s/name) usage=$(cat $s/usage)" >> $LOG; done
step base
systemctl stop lightdm docker.socket docker containerd arduino-app-cli arduino-router arduino-router-serial ModemManager udisks2 accounts-daemon bluetooth 2>>$LOG
for l in /sys/class/leds/*; do echo none > $l/trigger 2>/dev/null; echo 0 > $l/brightness 2>/dev/null; done
gpioset -c gpiochip1 38=0 &
GP=$!
step services_leds_mcu
ip link set wlan0 down
if [ "$NAME" = G ]; then
	modprobe -r ath10k_snoc ath10k_core ath mac80211 cfg80211 2>>$LOG || true
	echo serial0-0 > /sys/bus/serial/drivers/hci_uart_qca/unbind 2>>$LOG || true
	echo 4a8c000.serial > /sys/bus/platform/drivers/qcom_geni_serial/unbind 2>>$LOG || true
	sleep 2
fi
echo stop > /sys/class/remoteproc/remoteproc1/state 2>>$LOG
echo stop > /sys/class/remoteproc/remoteproc0/state 2>>$LOG
echo 4e00000.usb > /sys/bus/platform/drivers/dwc3/unbind 2>>$LOG
step wifi_dsp_usb
if [ "$NAME" = G ]; then
	echo "=== Stage G1: icc=0 xo=1 mpm_timer=0 ===" >> $LOG
	insmod /home/arduino/rpmsleep.ko xo=1 icc=0 mpm_timer=0 2>>$LOG
	dmesg | grep rpmsleep | tail -25 >> $LOG
	step rpmsleep_g1
	cat /sys/kernel/debug/pm_genpd/pm_genpd_summary 2>/dev/null | grep -i -E "cluster|cpu|cx|venus" >> $LOG
	echo 0 > /sys/class/rtc/rtc0/wakealarm; echo s2idle > /sys/power/mem_sleep; echo +45 > /sys/class/rtc/rtc0/wakealarm
	m s2idle1_cmd; sleep 2; echo mem > /sys/power/state; m s2idle1_back
	echo "cluster_idle_g1: $(cat /sys/kernel/debug/pm_genpd/power-domain-cpu-cluster/idle_states 2>/dev/null | tr '\n' ' ')" >> $LOG
	grep -h -E "Count|Accumulated|Votes" $ST/vlow $ST/vmin >> $LOG
	rmmod rpmsleep 2>>$LOG || true
	dmesg | grep rpmsleep | tail -10 >> $LOG
	sync

	echo "=== Stage G2: icc=1 xo=1 mpm_timer=0 + venus/crypto/uart2 unbind ===" >> $LOG
	echo 4a88000.serial > /sys/bus/platform/drivers/qcom_geni_serial/unbind 2>>$LOG || true
	echo 5a00000.video-codec > /sys/bus/platform/drivers/qcom-venus/unbind 2>>$LOG || true
	echo 1b3a000.crypto > /sys/bus/platform/drivers/qcrypto/unbind 2>>$LOG || true
	insmod /home/arduino/rpmsleep.ko xo=1 icc=1 mpm_timer=0 2>>$LOG
	dmesg | grep rpmsleep | tail -40 >> $LOG
	step rpmsleep_g2
	cat /sys/kernel/debug/pm_genpd/pm_genpd_summary 2>/dev/null | grep -i -E "cluster|cpu|cx|venus" >> $LOG
	echo 0 > /sys/class/rtc/rtc0/wakealarm; echo s2idle > /sys/power/mem_sleep; echo +45 > /sys/class/rtc/rtc0/wakealarm
	m s2idle2_cmd; sleep 2; echo mem > /sys/power/state; m s2idle2_back
	echo "cluster_idle_g2: $(cat /sys/kernel/debug/pm_genpd/power-domain-cpu-cluster/idle_states 2>/dev/null | tr '\n' ' ')" >> $LOG
	grep -h -E "Count|Accumulated|Votes" $ST/vlow $ST/vmin >> $LOG
	rmmod rpmsleep 2>>$LOG || true
	dmesg | grep rpmsleep | tail -10 >> $LOG
	sync
elif [ "$NAME" = F ]; then
	echo "=== Stage F1: Hypothesis 1 (vMPM timer + base rpmsleep, icc=0) ===" >> $LOG
	insmod /home/arduino/rpmsleep.ko xo=1 icc=0 mpm_timer=1 timer_sec=0 2>>$LOG
	dmesg | grep rpmsleep | tail -25 >> $LOG
	step rpmsleep_f1
	cat /sys/kernel/debug/pm_genpd/pm_genpd_summary 2>/dev/null | grep -i -E "cluster|cpu|cx|venus" >> $LOG
	echo 0 > /sys/class/rtc/rtc0/wakealarm; echo s2idle > /sys/power/mem_sleep; echo +45 > /sys/class/rtc/rtc0/wakealarm
	m s2idle1_cmd; sleep 2; echo mem > /sys/power/state; m s2idle1_back
	echo "cluster_idle_f1: $(cat /sys/kernel/debug/pm_genpd/power-domain-cpu-cluster/idle_states 2>/dev/null | tr '\n' ' ')" >> $LOG
	grep -h -E "Count|Accumulated|Votes" $ST/vlow $ST/vmin >> $LOG
	rmmod rpmsleep 2>>$LOG || true
	dmesg | grep rpmsleep | tail -10 >> $LOG
	sync

	echo "=== Stage F2: Hypothesis 1 + Hypothesis 2 (icc=1: 7 icc_clks + rpmpd + bmas/bslv) ===" >> $LOG
	sleep 10
	insmod /home/arduino/rpmsleep.ko xo=1 icc=1 mpm_timer=1 timer_sec=0 2>>$LOG
	dmesg | grep rpmsleep | tail -40 >> $LOG
	echo 0 > /sys/class/rtc/rtc0/wakealarm; echo s2idle > /sys/power/mem_sleep; echo +45 > /sys/class/rtc/rtc0/wakealarm
	m s2idle2_cmd; sleep 2; echo mem > /sys/power/state; m s2idle2_back
	echo "cluster_idle_f2: $(cat /sys/kernel/debug/pm_genpd/power-domain-cpu-cluster/idle_states 2>/dev/null | tr '\n' ' ')" >> $LOG
	grep -h -E "Count|Accumulated|Votes" $ST/vlow $ST/vmin >> $LOG
	rmmod rpmsleep 2>>$LOG || true
	dmesg | grep rpmsleep | tail -10 >> $LOG
	sync

	echo "=== Stage F3: Hypothesis 1 + Hypothesis 2 + BT/Wi-Fi/Venus/Crypto unbind ===" >> $LOG
	modprobe -r ath10k_snoc ath10k_core ath mac80211 cfg80211 2>>$LOG || true
	echo serial0-0 > /sys/bus/serial/drivers/hci_uart_qca/unbind 2>>$LOG || true
	echo 4a8c000.serial > /sys/bus/platform/drivers/qcom_geni_serial/unbind 2>>$LOG || true
	echo 4a88000.serial > /sys/bus/platform/drivers/qcom_geni_serial/unbind 2>>$LOG || true
	echo 5a00000.video-codec > /sys/bus/platform/drivers/qcom-venus/unbind 2>>$LOG || true
	echo 1b3a000.crypto > /sys/bus/platform/drivers/qcrypto/unbind 2>>$LOG || true
	sleep 10
	insmod /home/arduino/rpmsleep.ko xo=1 icc=1 mpm_timer=1 timer_sec=0 2>>$LOG
	echo 0 > /sys/class/rtc/rtc0/wakealarm; echo s2idle > /sys/power/mem_sleep; echo +45 > /sys/class/rtc/rtc0/wakealarm
	m s2idle3_cmd; sleep 2; echo mem > /sys/power/state; m s2idle3_back
	echo "cluster_idle_f3: $(cat /sys/kernel/debug/pm_genpd/power-domain-cpu-cluster/idle_states 2>/dev/null | tr '\n' ' ')" >> $LOG
	grep -h -E "Count|Accumulated|Votes" $ST/vlow $ST/vmin >> $LOG
	rmmod rpmsleep 2>>$LOG || true
	dmesg | grep rpmsleep | tail -10 >> $LOG
	sync
else
	[ -f /home/arduino/rpmsleep.ko ] && insmod /home/arduino/rpmsleep.ko $( [ "$NAME" = D ] && echo xo=1 ) 2>>$LOG; dmesg | grep rpmsleep | tail -3 >> $LOG
	step rpmsleep
	cat /sys/kernel/debug/pm_genpd/pm_genpd_summary 2>/dev/null | grep -i -E "cluster|cpu" >> $LOG
	for s in /sys/devices/system/cpu/cpu0/cpuidle/state*; do echo "$s $(cat $s/name) usage=$(cat $s/usage)" >> $LOG; done
	echo 0 > /sys/class/rtc/rtc0/wakealarm; echo s2idle > /sys/power/mem_sleep; echo +90 > /sys/class/rtc/rtc0/wakealarm
	m s2idle_cmd; sleep 2; echo mem > /sys/power/state; m s2idle_back
	cat /sys/power/suspend_stats/success /sys/power/suspend_stats/fail | tr '\n' ' ' >> $LOG; echo >> $LOG
	grep -h -E "Count|Accumulated|Votes" $ST/vlow $ST/vmin >> $LOG
fi
kill $GP 2>/dev/null
m done; sync; sleep 2; systemctl reboot
