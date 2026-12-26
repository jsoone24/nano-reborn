=======================================================================
                     README-remote-desktop
                       Nano Reborn
      Use the desktop of the Nano from another computer
=======================================================================

The stock system uses the VNC server Vino. Ubuntu 24.04 does not have
Vino. It has GNOME Remote Desktop, which uses RDP. Windows has a program
for RDP, and there are others for Linux, macOS, Android and iOS.

For a terminal only, you need no desktop: ssh <user name>@<address>

-----------------------------------------------------------------------
Find the address of the Nano
-----------------------------------------------------------------------

  hostname -I

Over the USB cable it is 192.168.55.1. In a home network,
<host name>.local often works too.

-----------------------------------------------------------------------
Share the desktop that is on the display (RDP)
-----------------------------------------------------------------------

You must be logged in on the display of the Nano.

  1. Open Settings > System > Remote Desktop > Desktop Sharing.
  2. Turn on "Desktop Sharing" and "Remote Control".
  3. Under "Login Details", set a user name and a password. They are only
     for this connection. Do not use your login password.

The same in a terminal of the desktop:

  mkdir -p ~/.local/share/gnome-remote-desktop
  cd ~/.local/share/gnome-remote-desktop
  openssl req -x509 -newkey rsa:4096 -nodes -days 3650 -subj /CN=nano \
    -keyout rdp-tls.key -out rdp-tls.crt
  grdctl rdp set-tls-key "$PWD/rdp-tls.key"
  grdctl rdp set-tls-cert "$PWD/rdp-tls.crt"
  grdctl rdp set-credentials <user name> <password>
  grdctl rdp disable-view-only
  grdctl rdp enable
  systemctl --user enable --now gnome-remote-desktop.service
  grdctl status

Connect from the other computer
  Windows   Remote Desktop Connection (mstsc), address of the Nano
  Linux     Remmina, protocol RDP; it is also on this system
  macOS     Windows App from Microsoft
  The certificate is your own, so the program warns you the first time.

-----------------------------------------------------------------------
Good to know
-----------------------------------------------------------------------

  - The login screen and the desktop start only when a display is
    connected. Without a display, use VNC as below, or an HDMI dummy plug.
  - For a login at start without a password, set in /etc/gdm3/custom.conf
    below [daemon]:
      AutomaticLoginEnable=true
      AutomaticLogin=<user name>
    Anyone at the Nano can then use your account. After such a login the
    password for remote desktop can stay locked until you open the keyring
    on the display.
  - Set the size of the desktop in Settings > Displays.
  - Do not open the ports 3389 (RDP) and 5900 to 5999 (VNC) to the
    Internet. From outside, use ssh or a VPN.
  - To turn it off: grdctl rdp disable

-----------------------------------------------------------------------
A desktop of its own over VNC
-----------------------------------------------------------------------

TigerVNC makes a second desktop that is not on the display. It works
without a display. It has no GPU graphics, so a small desktop such as
Xfce fits best. This is not part of the image. We tested these commands on a
PC with Ubuntu 24.04, not on a Nano.

On the Nano:
  sudo apt install tigervnc-standalone-server tigervnc-tools \
    xfce4-session xfwm4 xfce4-panel xfdesktop4 xfce4-terminal dbus-x11
  tigervncpasswd
  tigervncserver -localhost yes -geometry 1280x720 \
    -xstartup /usr/bin/startxfce4 :1

On the other computer, open a tunnel and leave it open:
  ssh -L 5901:localhost:5901 <user name>@<address>
Then connect a VNC program to localhost:5901.

On the Nano, to end it:
  tigervncserver -kill :1
