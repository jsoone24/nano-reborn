=======================================================================
                          README-wifi
                          Nano Reborn
                  Connect to a Wi-Fi network
=======================================================================

The Jetson Nano has no Wi-Fi of its own. You need a card in the M.2 Key E
slot or a USB adapter. This command shows whether the system knows it:

  nmcli device

A line with the type "wifi" must be there. If it is missing, look for
messages about the adapter and its firmware:

  sudo dmesg | grep -i -E "wifi|wlan|firmware"

-----------------------------------------------------------------------
On the desktop
-----------------------------------------------------------------------

  1. Click the icons at the right end of the top bar.
  2. Click the arrow next to "Wi-Fi" and choose a network.
  3. Type the password.

The same is in Settings > Wi-Fi. A network without a visible name is
under the menu there: "Connect to Hidden Network".

-----------------------------------------------------------------------
In a terminal
-----------------------------------------------------------------------

NetworkManager is installed. Its command is nmcli.

List the networks:
  nmcli device wifi list

Connect. The command asks for the password:
  sudo nmcli --ask device wifi connect "<network>"

A network without a visible name:
  sudo nmcli --ask device wifi connect "<network>" hidden yes

Show the state and the address:
  nmcli device status
  ip address

The system connects again by itself at the next start. To forget a
network:
  sudo nmcli connection delete "<network>"

Turn Wi-Fi off and on:
  nmcli radio wifi off
  nmcli radio wifi on

"nmtui" does the same with a menu in the terminal.

-----------------------------------------------------------------------
Problems
-----------------------------------------------------------------------

  - A blocked adapter: "rfkill list" shows "Soft blocked: yes".
    Unblock it with "sudo rfkill unblock wifi".
  - Channels that are missing: set your country, for example
    "sudo iw reg set KR".
  - Messages of NetworkManager: journalctl -b -u NetworkManager
