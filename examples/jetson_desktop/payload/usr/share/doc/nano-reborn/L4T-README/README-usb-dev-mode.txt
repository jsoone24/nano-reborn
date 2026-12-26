=======================================================================
                     README-usb-dev-mode
                       Nano Reborn
        Connect the Nano to a computer with a USB cable
=======================================================================

Connect the micro-USB port (J28) of the Nano to a USB port of a computer.
Use a cable that carries data. The computer then gets three things:

  - a network connection to the Nano
  - a serial port with a login prompt
  - a small read-only drive with these README files

Give the Nano its power from a supply on the barrel connector (J25), with a
jumper on the pins J48. Without the jumper, the Nano takes its power from
the USB cable, and many computers do not give enough current for it.

-----------------------------------------------------------------------
Network
-----------------------------------------------------------------------

  Address of the Nano:       192.168.55.1   and fe80::1 (IPv6)
  Address of the computer:   192.168.55.100 (it gets this by itself)

Log in with the account that you made at the first start:

  ssh <user name>@192.168.55.1

Linux, macOS and Windows 10 or 11 have the program ssh. On an older
Windows, use PuTTY.

With IPv6, the name of the network adapter of the computer belongs to the
address:

  ssh <user name>@fe80::1%<adapter>

Linux
  The computer gets two adapters (RNDIS and NCM). Their names begin with
  usb or enx. "ip address" shows which one has 192.168.55.100.

Windows
  Device Manager shows "Remote NDIS Compatible Device" or "UsbNcm Host
  Device" under "Network adapters". Windows brings the driver.

macOS
  The adapter appears in System Settings > Network.

The Nano does not use the computer for its own Internet access. If you
need that, on a Linux computer:

  1. On the computer. Replace <internet adapter>, for example with eth0:
       sudo sysctl net.ipv4.ip_forward=1
       sudo iptables -t nat -A POSTROUTING -s 192.168.55.0/24 \
         -o <internet adapter> -j MASQUERADE
       sudo iptables -I FORWARD -s 192.168.55.0/24 -j ACCEPT
       sudo iptables -I FORWARD -d 192.168.55.0/24 -j ACCEPT
  2. On the Nano:
       sudo ip route add default via 192.168.55.100 metric 1000
       sudo resolvectl dns l4tbr0 9.9.9.9
  These settings last until the next start. We have not tested them on
  every Linux system.

Change the addresses
  1. sudo cp /etc/systemd/network/40-jnr-l4tbr0.network \
       /etc/systemd/network/30-l4tbr0.network
  2. Change the addresses in the new file: Address= is the Nano,
     PoolOffset= in [DHCPServer] is the last number of the computer.
  3. sudo systemctl restart systemd-networkd
  Do this over another connection, because the USB connection breaks.

-----------------------------------------------------------------------
Serial port
-----------------------------------------------------------------------

The speed setting does not matter. Press Enter to see the login prompt.
On the first start without a display, the system setup is here.

Linux
  The port is /dev/ttyACM0 (or a higher number: "ls /dev/ttyACM*").
    sudo screen /dev/ttyACM0          end with Ctrl+A, then K
    sudo picocom /dev/ttyACM0         end with Ctrl+A, then Ctrl+X

Windows
  Device Manager shows "USB Serial Device (COM<n>)" under "Ports". Windows
  10 and 11 bring the driver. Open the port with PuTTY or Tera Term.
  The stock system has a driver file for older versions of Windows,
  l4t-serial.inf. It is among the original texts; see INDEX.txt.

macOS
  The port is /dev/cu.usbmodem<number> ("ls /dev/cu.usbmodem*").
    screen /dev/cu.usbmodem<number>

This port works only when Linux on the Nano runs. To see the messages of
the bootloader and the kernel you need a serial adapter (3.3 V, 115200
baud) on the header J50 of a B01 board or J44 of an A02 board.

-----------------------------------------------------------------------
README drive
-----------------------------------------------------------------------

The drive has the name NR-README. It has these texts in short file names.
You cannot write to it and you can remove the cable at any time.

-----------------------------------------------------------------------
Turn USB device mode off and on
-----------------------------------------------------------------------

Until the next start:
  sudo systemctl stop jnr-usb-device-mode.service

For good:
  sudo systemctl mask --now jnr-usb-device-mode.service

On again:
  sudo systemctl unmask jnr-usb-device-mode.service
  sudo systemctl start jnr-usb-device-mode.service

More: man usb-device-mode
