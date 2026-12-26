Nano Reborn: 40-pin header on Linux 7.2.8

GPIO chips
  The header GPIO lines are on gpiochip1, "tegra-gpio" (base 0, 256 lines); gpiochip0 is the max77620 PMIC.
  The line number of a header pad is port * 8 + bit, with ports A..Z, AA..FF (for example pin 19 SPI1_MOSI PC0 is
  line 16, pin 7 AUD_MCLK PBB0 is line 216).  The full table is /usr/share/jetson-desktop/header-pads.tsv.
  libgpiod: gpioget gpiochip1 <line>, gpioset --mode=wait gpiochip1 <line>=<0 or 1>
  (the pin keeps the level only while gpioset runs; Enter ends it).  Jetson.GPIO and other tools must use gpiochip1, not gpiochip0.

Add-on boards
  Jetson-IO has ready settings for these boards ("Configure for compatible hardware"):
      Adafruit SPH0645LM4H           I2S microphone
      Adafruit UDA1334A              I2S stereo output
      FE-PI Audio V1 and Z V2        SGTL5000 sound card
      MCP251x CAN Controller         MCP2515 on SPI1 (interrupt pin 31) and on SPI2 (interrupt pin 32)
      ReSpeaker 4 Mic Array          AC108, 4 microphones
      ReSpeaker 4 Mic Linear Array   AC108, 4 microphones
  In a terminal, for example:
      sudo /opt/nvidia/jetson-io/config-by-hardware.py -l
      sudo /opt/nvidia/jetson-io/config-by-hardware.py -n "1=FE-PI Audio V1 and Z V2"
  Then reboot. The settings are in the boot entry "JetsonIO"; the entry used before stays in the boot menu.
  The functions of the M.2 Key E slot (I2S3, DMIC1, DMIC2) are under "Jetson M.2 Key E Slot".

  Sound boards are on I2S4 of the sound card APE. Connect I2S4 to a PCM device first:
      amixer -c APE cset name='I2S4 Mux' ADMAIF1        (output)
      amixer -c APE cset name='ADMAIF1 Mux' I2S4        (input)
      aplay -D hw:APE,0 file.wav
      arecord -D hw:APE,0 -f S32_LE -r 48000 -c 2 file.wav
  The SPH0645LM4H microphone needs a high clock: record at 48000 Hz.
  The volume controls of the chip on the board begin with "x ". The ReSpeaker boards record 1, 2 or 4 channels (not 3).
  The microphone gain there is "x ADC1 PGA Capture Volume" to "x ADC4 PGA Capture Volume".

  CAN boards: sudo ip link set can0 up type can bitrate 500000
  The setting is for a 20 MHz crystal on the CAN board. Read the number on the crystal. For 16 MHz, for example:
      sudo fdtput -t i /boot/tegra210-p3450-0000-jnr-mcp251x.dtbo \
          /fragment@0/__overlay__/clock-mcp251x clock-frequency 16000000
  and then run Jetson-IO again. With a wrong value the bus has errors at every bit rate.
  While this setting is on, /dev/spidev0.0 and /dev/spidev1.0 do not exist.

Special functions (SPI, I2S, UART, PWM, ...) and Jetson-IO
  Jetson-IO (/opt/nvidia/jetson-io/jetson-io.py) writes the pinmux function of each header pin into a custom DTB.
  On 7.2.8 that alone is not enough: the pads stay in tegra-gpio GPIO mode as the bootloader left them, so the
  function does not reach the pins (for example SPI1 receives only zeros).  jnr-header-sfio.service runs at every
  boot and switches each header pad that has a special function, and whose GPIO line nobody uses, to SFIO mode
  (one sysfs export + unexport of its line on gpiochip1).  It logs every pin:
      journalctl -b -u jnr-header-sfio.service
  After changing the header configuration with Jetson-IO, reboot; the service applies the new functions.
  A pin that a program holds as GPIO is skipped and stays a GPIO.  To rerun by hand:
      sudo systemctl restart jnr-header-sfio.service
