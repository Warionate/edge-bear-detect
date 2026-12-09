#!/usr/bin/env python3
"""
Kakip のシリアルコンソール（/dev/ttyUSB0、115200）にログインしてコマンドを打つ
パスワードは環境変数 KAKIP_PW で渡す。root 権限で動かす（/dev/ttyUSB0 が dialout のため）。
例: sudo KAKIP_PW=... python3 serial_cmd.py "ip -br link" "dmesg | tail"
"""
import os
import sys
import termios
import time

DEV = "/dev/ttyUSB0"


def open_tty():
    fd = os.open(DEV, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    a = termios.tcgetattr(fd)
    a[0] = a[1] = a[3] = 0
    a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
    a[4] = a[5] = termios.B115200
    termios.tcsetattr(fd, termios.TCSANOW, a)
    return fd


def read_for(fd, sec):
    out = b""
    t = time.time()
    while time.time() - t < sec:
        try:
            out += os.read(fd, 4096)
        except BlockingIOError:
            time.sleep(0.05)
    return out.decode(errors="replace")


def send(fd, s, wait=1.0):
    os.write(fd, s.encode() + b"\r")
    return read_for(fd, wait)


def wait_for(fd, words, sec):
    out = ""
    t = time.time()
    while time.time() - t < sec:
        out += read_for(fd, 0.3)
        if any(w in out for w in words):
            return out
    return out


def login(fd):
    # 途中の入力待ちを空にしてから、login: → ユーザー名 → パスワード の順に送る
    for _ in range(4):
        os.write(fd, b"\r")
        out = wait_for(fd, ["login:", "$ ", "# "], 6)
        if out.rstrip().endswith(("$", "#")):
            return True
        if "login:" in out:
            os.write(fd, b"ubuntu\r")
            if any(w in wait_for(fd, ["Password:", "パスワード:"], 5) for w in ["Password:", "パスワード:"]):
                os.write(fd, os.environ["KAKIP_PW"].encode() + b"\r")
                out = wait_for(fd, ["$ ", "login:", "違います", "incorrect"], 10)
                if "$ " in out:
                    return True
    return False


def main():
    fd = open_tty()
    if not login(fd):
        sys.exit("ログインできませんでした")
    send(fd, "export TERM=dumb; stty -echo", 1)
    for cmd in sys.argv[1:]:
        print(f"$ {cmd}")
        print(send(fd, cmd, 4).replace("\r", ""))


if __name__ == "__main__":
    main()
