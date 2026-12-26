=======================================================================
                     README-nano-reborn
                       Nano Reborn
       The JetPack-style desktop tools on this system
=======================================================================

This Jetson Nano runs Ubuntu 24.04 LTS with a maintained Linux 7.2.8 kernel
(upstream Tegra drivers plus ported NVIDIA nvgpu/nvmap), the NVIDIA R36.4.4
graphics user space (EGL, OpenGL ES, OpenGL/GLX). The Full edition CUDA
stack (CUDA 11.8, cuDNN 8.6.0, TensorRT 8.5.2, PyTorch 2.7.1)
is installed after first boot with "sudo nano-reborn-sdk install".
A separate Modern edition image has CUDA 12.9, cuDNN 9.10.2 and
PyTorch 2.14.1, without TensorRT.  Known limitations are listed in
/usr/share/doc/nano-reborn/README.  The stock JetPack 4.6
(L4T R32.7.6) desktop items are available as follows.

Power modes
-----------
  sudo nvpmodel -q            show the current mode ("NV Power Mode: MAXN",
                              then its number)
  sudo nvpmodel --verify      check that the settings of the mode are in effect
  sudo nvpmodel -m 1          5W mode: 2 CPU cores, CPU 918 MHz cap, GPU 640 MHz
                              cap (lowered to the next offered rate)
  sudo nvpmodel -m 0          MAXN (10 W): 4 cores, no cap
  sudo jetson_clocks --store  save the current clock settings
  sudo jetson_clocks          pin CPU, GPU and memory clocks at the maximum
                              allowed by the current mode; also turns off the
                              deeper CPU idle states and GPU power saving
  sudo jetson_clocks --restore  go back to the saved settings; run it before
                              you change the power mode
  sudo jetson_clocks --show   current clocks
  tegrastats                  load, clocks, temperatures, power rails

  nvpmodel and jetson_clocks are programs of this project with the names of
  the L4T tools; some options and the output differ; see "man nvpmodel" and
  "man jetson_clocks".
  nvpmodel reads the POWER_MODEL sections of /etc/nvpmodel.conf.  The
  settings are written to the Linux 7.2.8 cpufreq, devfreq (GPU 57000000.gpu)
  and EMC interfaces.  The power-mode menu in the top bar (power-mode icon)
  switches modes without a password for the local user.
  The maximum memory clock is 1600 MHz in both modes (as in L4T).
  Fan profiles: "sudo nvpmodel -d quiet" is the curve of the stock Nano, first
  fan speed at 51 C; "sudo nvpmodel -d cool" starts each speed 15 C earlier.
  jetson_clocks --fan runs a connected fan at full speed.  We have not tested
  the fan profiles or jetson_clocks --fan with a fan.
  "sudo nvpmodel --import FILE" takes over the mode that a stock installation
  saved in /var/lib/nvpmodel/status.  FILE is a copy of that file.

  The power mode icon in the top bar also starts tegrastats.  It turns red and
  shows a message when the board runs slower because of heat, or when the heat
  sink can be 60 C or hotter.  It also warns about a low input voltage or too
  much current when the kernel reports such an alarm.

Desktop icons
-------------
  Jetson Zoo, NVIDIA Jetson Community Projects, Jetson Developer Zone and
  Jetson Support Forums open in the default browser: Chromium as on L4T,
  then Firefox.  Chromium Web Browser, Terminal, NVIDIA
  Graphics Demos, Jetson-IO, NVIDIA Video Player, NVIDIA Camera and
  Tegrastats are also on the desktop.
  The README icon opens the folder of this file.

Applications
------------
  The applications of the stock JetPack (Ubuntu 18.04) desktop are installed
  as Ubuntu 24.04 debs: LibreOffice, Rhythmbox, Shotwell, Cheese,
  Remmina, Transmission, Totem, Simple Scan, Deja Dup, Calendar,
  To Do (Endeavour), gedit, the games (Solitaire, Mahjongg, Mines, Sudoku)
  and the GNOME utilities.  Ubuntu 24.04 ships Firefox, Thunderbird and
  Chromium only as snaps; here they are debs from Mozilla's APT repository,
  the Mozilla Team PPA and the xtradeb PPA (see
  /etc/apt/sources.list.d/jetson-desktop-thirdparty.sources and the pins in
  /etc/apt/preferences.d/50-jetson-desktop-thirdparty.pref).  The dock holds
  the stock favourites: Firefox, Mail (installs Thunderbird on first use),
  Files, Rhythmbox, Writer, Software and Help.

Jetson-IO (40-pin header)
-------------------------
  sudo /opt/nvidia/jetson-io/jetson-io.py
  Configures the 40-pin expansion header pin functions (SPI, I2S, PWM,
  UART flow control, ...).  It writes a new DTB to /boot and adds a boot
  entry "JetsonIO", which becomes the default; reboot to apply.  The
  previous boot entries stay in extlinux.conf (a copy of the original file
  is kept as extlinux.conf.jetson-io-backup).  The menu also has ready
  settings for add-on boards (Adafruit, FE-PI, ReSpeaker, MCP251x); see
  README-40pin-header.txt in this folder and "man jetson-io".

Over-current alarm 1
--------------------
  Later Nano modules have over-current alarm 1: the processor slows down
  when the power supply is too weak.  A service reads the part number of the
  module at each start.  When the module has the alarm, it changes the
  device tree (FDT line) of the default entry in /boot/extlinux/extlinux.conf
  for the next start.  The file before is extlinux.conf.oc1-select-backup.
  It does this once for a module; what you change later stays.
    journalctl -b -u nano-reborn-oc1-select     what it did
    sudo /usr/lib/nano-reborn/oc1-select --dry-run     what it would do
    sudo mkdir -p /etc/nano-reborn
    sudo touch /etc/nano-reborn/oc1-select.off     switches it off
  Switching it off does not change the start menu back: for that, also take
  "-oc1" out of the FDT line.
  If the board does not start after the change: put the card into a PC and
  take "-oc1" out of the FDT line in /boot/extlinux/extlinux.conf on its
  Linux partition.  With a serial cable you can choose the fallback entry in
  the start menu instead; the service then puts the old line back.  The
  start menu does not show on a display.
  After a Jetson-IO change the default entry is
  the one of Jetson-IO, with the device tree it had at that time.

Graphics demos
--------------
  /opt/nvidia/graphics_demos/{wayland,x11}/{gears,gearscube,bubble,ctree,
  eglstreamcube} - the L4T graphics samples rebuilt for Ubuntu 24.04
  (Wayland windows use xdg-shell for GNOME).  Example:
    /opt/nvidia/graphics_demos/wayland/gears 30

Multimedia
----------
  nvgstplayer-1.0 -i <file>   plays video with NVDEC hardware decoding
                              (R36 nvv4l2decoder) and GL display.
  nvgstcapture-1.0            needs a camera.  CSI capture works with
                              IMX219 cameras on CAM0 and CAM1 through the
                              Argus camera stack (nvargus-daemon,
                              nvarguscamerasrc); camera limitations are in
                              /usr/share/doc/nano-reborn/README.
                              USB cameras: --camsrc=0.  Video
                              recording: --mode=2 (H.264, or H.265
                              with -v 2), for both kinds of camera.
  nvv4l2h264enc, nvv4l2h265enc
                              GStreamer elements for hardware encode.
                              They start jnr-hwenc, the R32 encoder
                              in its own process; jnr-hwenc also works
                              alone.  The R36 encoder failed in our
                              test on the Nano and is not installed.

USB device mode, Wi-Fi, remote desktop
--------------------------------------
  See README-usb-dev-mode.txt, README-wifi.txt and
  README-remote-desktop.txt in this folder.

More documents
--------------
  "man nano-reborn" lists the manual pages of the Jetson programs on this
  system.  README-documents.txt in this folder has the web pages and tells
  how to get the original texts from NVIDIA.
