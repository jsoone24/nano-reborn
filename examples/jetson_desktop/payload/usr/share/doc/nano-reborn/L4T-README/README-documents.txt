=======================================================================
                       README-documents
                       Nano Reborn
                    Where to find more
=======================================================================

-----------------------------------------------------------------------
On this system
-----------------------------------------------------------------------

  man nano-reborn            list of the Jetson programs of this system
  man nvpmodel               manual page of one program
  <program> --help           short help of most programs
  Help (icon in the dock)    help for the Ubuntu desktop

  /usr/share/doc/nano-reborn/README        about the image, known limits
  /usr/share/doc/nano-reborn/licenses      licence texts
  /usr/share/doc/nano-reborn/SOURCE        source code of the GPL parts
  /opt/nvidia/jetson-desktop/nvgst/doc     camera and video programs
  /opt/nvidia/graphics_demos/README        graphics demos
  /usr/share/doc/jetson-gpio-common        Python library Jetson.GPIO

-----------------------------------------------------------------------
Original documents from NVIDIA
-----------------------------------------------------------------------

These files are not in the image. nano-reborn-sdk gets them from NVIDIA
after you accept the licence.

  README files of Jetson Linux R32.7.6 (small)
    sudo nano-reborn-sdk install --component jetson-linux-readme

  Release notes of CUDA and an occupancy calculator (small)
    sudo nano-reborn-sdk install --component cuda-release-notes

  CUDA 10.2 documentation of JetPack 4.6 (57 MB, on the card 343 MB)
    sudo nano-reborn-sdk install --component cuda-documentation-10.2
    HTML pages: /opt/nano-reborn/sdk/cuda-documentation-10.2/usr/local/
                cuda-10.2/doc/html/index.html

  TensorRT 8.2 documentation of JetPack 4.6.1 and later 4.6 releases,
  only in the Full edition (5 MB, on the card 16 MB)
    sudo nano-reborn-sdk install --component tensorrt-documentation-8.2
    PDF guides and the C++ reference (cpp/index.html):
                /opt/nano-reborn/sdk/tensorrt-documentation-8.2/usr/share/
                doc/tensorrt-8.2.1.9
    The Full edition has TensorRT 8.5.2, so some details differ. NVIDIA
    has no documentation of 8.5.2 on the web any more.

-----------------------------------------------------------------------
Web pages
-----------------------------------------------------------------------

Icons on the desktop
  Jetson Zoo               https://elinux.org/Jetson_Zoo
  Jetson projects          https://developer.nvidia.com/embedded/community/jetson-projects
  Jetson Developer Zone    https://developer.nvidia.com/embedded-computing
  Jetson forums            https://forums.developer.nvidia.com/c/robotics-edge-computing/jetson-systems/70

Jetson Nano
  Forum for the Nano       https://forums.developer.nvidia.com/c/robotics-edge-computing/jetson-systems/jetson-nano/76
  First steps              https://developer.nvidia.com/embedded/learn/get-started-jetson-nano-devkit
  User guide of the board  https://developer.nvidia.com/embedded/dlc/Jetson_Nano_Developer_Kit_User_Guide
  All downloads            https://developer.nvidia.com/embedded/downloads
  eLinux page              https://elinux.org/Jetson_Nano

Jetson Linux
  R32.7.6 (last for the Nano)   https://developer.nvidia.com/embedded/linux-tegra-r3276
  Developer guide R32.7.6       https://docs.nvidia.com/jetson/archives/l4t-archived/l4t-3276/index.html
  Developer guide R36.4.4       https://docs.nvidia.com/jetson/archives/r36.4.4/DeveloperGuide/index.html
  Multimedia API                https://docs.nvidia.com/jetson/l4t-multimedia/index.html
  Other releases                https://developer.nvidia.com/embedded/jetson-linux-archive

GPU software
  CUDA 11.8 (Full edition)      https://docs.nvidia.com/cuda/archive/11.8.0/
  CUDA 12.9 (Modern edition)    https://docs.nvidia.com/cuda/archive/12.9.1/
  CUDA 10.2                     https://docs.nvidia.com/cuda/archive/10.2/
  cuDNN, all versions           https://docs.nvidia.com/deeplearning/cudnn/archives/index.html
  TensorRT, newest version      https://docs.nvidia.com/deeplearning/tensorrt/latest/index.html
  VPI 1.2                       https://docs.nvidia.com/vpi/1.2/index.html

Examples
  Jetson.GPIO                   https://github.com/NVIDIA/jetson-gpio
  jetson-inference              https://github.com/dusty-nv/jetson-inference
  Jetson AI Lab                 https://www.jetson-ai-lab.com/

Texts for stock JetPack describe Ubuntu 18.04 and Linux 4.9. The commands
for the power mode, the clocks and Jetson-IO are the same here; the steps
to flash the board, build the kernel and install CUDA are different.
