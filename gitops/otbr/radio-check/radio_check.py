"""Reset the Thread radio if it has stopped answering, before the border router starts.

The ZBT-2 is two chips: the radio, and a USB bridge that passes its serial traffic on. The radio
(or the bridge's serial side) sometimes hangs. otbr-agent then exits on every start, and that went
on until someone unplugged the stick. The bridge can also reset the radio itself: setting the
serial port to 150, 300 and 1200 baud in turn opens its command mode (NabuCasa/zwave-esp-bridge,
branch puddly/zbt2-final), where RZ resets the radio and RE restarts the bridge.

A radio that answers is left alone. The script never stops the container from starting: if nothing
helps, otbr-agent fails as before and KubePodCrashLooping reports it.
"""

import fcntl
import os
import select
import struct
import sys
import termios
import time

DEVICE = os.environ["DEVICE"]
RADIO_BAUD = termios.B460800
COMMAND_MODE_BAUDS = (termios.B150, termios.B300, termios.B1200)

# Spinel "get hardware address" and the start of its answer, as universal-silabs-flasher sends it.
GET_HWADDR = bytes.fromhex("7e830208bc9a7e")
HWADDR_IS = bytes.fromhex("830608")

PORT_ERRORS = (OSError, termios.error)


def log(text):
    print(f"radio-check: {text}", flush=True)


def set_lines(fd, on=0, off=0):
    """Set DTR/RTS, both in one request."""
    for request, lines in ((termios.TIOCMBIS, on), (termios.TIOCMBIC, off)):
        if lines:
            fcntl.ioctl(fd, request, struct.pack("I", lines))


def set_baud(fd, baud):
    control = termios.CS8 | termios.CREAD | termios.CLOCAL
    chars = termios.tcgetattr(fd)[6]
    termios.tcsetattr(fd, termios.TCSANOW, [0, 0, control, 0, baud, baud, chars])


def open_port(baud):
    fd = os.open(DEVICE, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    set_lines(fd, off=termios.TIOCM_DTR | termios.TIOCM_RTS)
    set_baud(fd, baud)
    termios.tcflush(fd, termios.TCIOFLUSH)
    return fd


def read_for(fd, seconds, wanted):
    """Read until `wanted` shows up or the time is over."""
    data = b""
    end = time.monotonic() + seconds
    while wanted not in data and (left := end - time.monotonic()) > 0:
        if select.select([fd], [], [], left)[0]:
            chunk = os.read(fd, 4096)
            if not chunk:
                raise OSError("the port closed")
            data += chunk
    return wanted in data


def radio_answers(tries):
    fd = open_port(RADIO_BAUD)
    try:
        for _ in range(tries):
            os.write(fd, GET_HWADDR)
            if read_for(fd, 1, HWADDR_IS):
                return True
        return False
    finally:
        os.close(fd)


def bridge_command(command):
    # 57600 first and last: the bridge only sees changes of speed, and it can lose its serial
    # clock when it goes from a very low speed straight to a high one.
    fd = open_port(termios.B57600)
    try:
        # One batch of sticks has no command mode and resets the radio while only RTS is on.
        set_lines(fd, on=termios.TIOCM_RTS)
        time.sleep(0.1)
        set_lines(fd, off=termios.TIOCM_RTS)
        for baud in COMMAND_MODE_BAUDS:
            set_baud(fd, baud)
            time.sleep(0.1)
        prompt = read_for(fd, 0.5, b"cmd>")
        log(f"sending {command.decode()} to the USB bridge (its prompt: {'yes' if prompt else 'no'})")
        os.write(fd, command)
        time.sleep(0.5)
        set_baud(fd, termios.B57600)
        time.sleep(0.1)
    finally:
        os.close(fd)


def reset_radio():
    bridge_command(b"RZ")


def restart_bridge():
    try:
        bridge_command(b"RE")
    except PORT_ERRORS as error:
        log(f"the port closed, as it should when the bridge restarts ({error})")
    # The stick leaves the USB bus and comes back.
    end = time.monotonic() + 20
    while True:
        time.sleep(2)
        try:
            reset_radio()
            return
        except PORT_ERRORS:
            if time.monotonic() > end:
                raise


def main():
    if radio_answers(tries=3):
        log("the radio answers")
        return
    for name, action in (("resetting it", reset_radio), ("restarting the USB bridge", restart_bridge)):
        log(f"the radio does not answer, {name}")
        action()
        if radio_answers(tries=5):
            log(f"the radio answers again after {name}")
            return
    log("the radio still does not answer; unplug the stick and plug it back in")


if __name__ == "__main__":
    try:
        main()
    except PORT_ERRORS as error:
        log(f"gave up: {error}")
        sys.exit(1)
