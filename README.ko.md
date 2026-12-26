# Nano Reborn

[빌드](docs/BUILD.md) · [에디션 비교](#에디션) · [알려진 제한](#알려진-제한) · [English](README.md)

Nano Reborn은 초기형 Jetson Nano 개발자 키트(T210, 4 GB)에서 Ubuntu 24.04를 실행할 수 있도록 만든 이미지입니다.
NVIDIA가 이 보드용으로 마지막으로 배포한 Jetson Linux R32는 Linux 4.9와 Ubuntu 18.04를 사용했습니다.
Nano Reborn에서는 GPU, 비디오, 카메라와 보드 드라이버를 Linux 7.2.8로 이식했습니다.

이 버전의 Full과 Modern 이미지를 각각 microSD 카드에 쓰고 Jetson Nano B01에서 테스트했습니다.
자세한 내용은 [테스트 범위](#테스트-범위)를 참고하세요.

![Modern 에디션에서 PyTorch가 Nano의 GPU로 계산하는 화면](docs/images/desktop.png)

> Nano Reborn은 독립 커뮤니티 프로젝트입니다. NVIDIA나 Canonical과 제휴하거나 두 회사의 보증 또는 후원을 받지 않습니다.
> NVIDIA, Jetson, JetPack, CUDA, Tegra, TensorRT, Ubuntu는 각 소유자의 상표이며 호환 대상을 설명하기 위해 사용했습니다.
> 이미지는 수정한 시스템이며 Canonical이 배포하는 Ubuntu가 아닙니다.

## 에디션

TensorRT가 필요하면 **Full**을, CUDA 12.9와 PyTorch 2.14.1을 사용하려면 **Modern**을 선택하세요.
두 에디션 모두 microSD 카드로 부팅하며, 첫 부팅 후 NVIDIA SDK를 별도로 설치합니다.

| | Full | Modern |
|---|---|---|
| SDK 별도 다운로드 | 3.8 GB | 3.4 GB |
| CUDA | 11.8 | 12.9 |
| cuDNN | 8.6.0 | 9.10.2 |
| TensorRT | 8.5.2 | 미포함 |
| PyTorch | 2.7.1 | 2.14.1 |
| 이미지 크기(`.img`) | 18.1 GB | 17.6 GB |

두 에디션은 R36.4.4 사용자 공간 GPU 드라이버와 이식한 `nvgpu` 커널 드라이버를 함께 사용합니다.
GNOME 데스크톱, 하드웨어 영상 디코딩, R32 인코더, Argus를 통한 CSI 카메라, VPI, OpenCV,
컨테이너 런타임과 전원 모드를 지원합니다. 보드 인터페이스로는 HDMI, DisplayPort, USB 3,
이더넷, 블루투스, USB Wi-Fi와 40핀 헤더를 사용할 수 있습니다.

## 카드에 쓰기

**32 GB 이상**의 microSD 카드, 5 V 4 A 배럴 잭 전원 어댑터와 방열판이 필요합니다.
냉각 팬도 권장합니다. 이미지는 보드의 QSPI 부트로더를 변경하지 않습니다.

[릴리스](https://github.com/jsoone24/nano-reborn/releases)에서 이미지를 내려받거나 [직접 빌드](#이미지-빌드)하세요. 이미지는 두 조각으로 나뉘어 있습니다.
두 조각과 `SHA256SUMS`를 모두 내려받아 확인한 다음 합치세요. Linux에서 Full을 합치는 명령입니다.

```sh
sha256sum -c SHA256SUMS --ignore-missing
cat nano-reborn-full-*.img.xz.part* > nano-reborn-full.img.xz
```

Windows에서는 명령 프롬프트에서 합칩니다.

```bat
copy /b nano-reborn-full-6fd8d732318d.img.xz.part00+nano-reborn-full-6fd8d732318d.img.xz.part01 nano-reborn-full.img.xz
```

Modern은 파일 이름만 Modern 것으로 바꾸세요. **이미지를 쓰면 카드에 있던 데이터가 모두 지워집니다.**
시작하기 전에 대상 드라이브를 확인하세요.

balenaEtcher나 Raspberry Pi Imager로 `.img.xz` 또는 `.img` 파일을 카드에 쓰세요.
카드를 Nano에 넣고 모니터, 키보드와 네트워크를 연결한 다음 화면 안내에 따라 초기 설정을 마치세요.

## NVIDIA 소프트웨어 설치

SDK를 설치하기 전에도 데스크톱, 비디오와 카메라 기능을 사용할 수 있습니다.
이미지에는 Jetson Linux 패키지의 [드라이버와 펌웨어 일부](manifests/public-edition/vendor-allowlist.json)가
원본 그대로 NVIDIA 라이선스와 함께 들어 있습니다. `torch` 등 GPU용 Python 모듈은 SDK 설치 전까지
설치 방법을 안내합니다.

첫 부팅 후 네트워크에 연결하고 시스템 시각이 동기화될 때까지 기다리세요.
SDK를 설치하면 디스크 공간을 약 7.2 GB 사용하며, 설치하는 동안에는 여유 공간이 약 8.2 GB 필요합니다.
Nano에서 다음 명령으로 필요한 공간을 확인하고 설치를 시작하세요.

```sh
nano-reborn-sdk status
sudo nano-reborn-sdk install
```

설치 프로그램은 NVIDIA 라이선스를 하나씩 표시하고 동의 여부를 묻습니다.
계약 당사자는 사용자와 NVIDIA입니다. Nano Reborn은 사용자를 대신해 약관에 동의하거나 SDK 패키지를 재배포하지 않습니다.
NVIDIA가 TensorRT 8.5.2 계약서를 더는 게시하지 않으므로, TensorRT는 내려받은 뒤 설치하기 전에 패키지 안의 고지문을 보여 줍니다.

설치 프로그램은 여유 공간을 확인한 뒤 NVIDIA에서 파일을 내려받아 크기와 SHA-256 값을 검증합니다.
라이브러리는 대부분 `/opt/nano-reborn/sdk/`에 설치합니다. NVIDIA 라이브러리와 프로그램은 그대로 두고
[목록에 있는 예제와 빌드 파일](manifests/public-edition/kit211-installer-edits.json)의 텍스트만 일부 수정합니다.

- 설치한 파일을 확인하려면 `nano-reborn-sdk verify`를 실행하세요.
- 오프라인 설치는 `sudo nano-reborn-sdk install --from DIR`로 실행합니다. `DIR`에 미리 받은 파일이 있는 폴더 경로를 넣으세요.
- 이 도구로 설치한 파일을 제거하려면 `sudo nano-reborn-sdk remove`를 실행하세요.

## 알려진 제한

### 영상과 디스플레이

- 하드웨어 인코딩에는 R32 인코더를 사용합니다. R36 인코더는 Nano에서 테스트에 실패해 이미지에 넣지 않았습니다.
  `nvv4l2h264enc`와 `nvv4l2h265enc` 요소는 R32 인코더를 실행합니다. 프레임을 매번 복사하므로 NVIDIA 원래 요소보다 CPU를 더 씁니다.
- `jnr-hwenc`는 표준 입력으로 원본 프레임을 받아 표준 출력으로 H.264 또는 H.265 영상을 내보냅니다.
  이미지에 포함된 `/opt/nano-reborn/sdk-kit/ffmpeg/bin/ffmpeg`에서는
  `-c:v h264_jnrhwenc` 또는 `-c:v hevc_jnrhwenc`를 사용하세요.
- 인코더는 아주 작은 프레임을 처리하지 못합니다. H.264는 32x32에서, H.265는 80x80 이하에서 실패했습니다.
  320x240보다 작고 무작위 잡음만 있는 프레임에서는 H.264 인코딩이 멈출 수도 있습니다.
- HDMI로 4K 60 Hz를 지원합니다. 이 모드에서 화면을 켜 두면 메모리 클럭이 1600 MHz로 유지돼 전력 소모가 약 0.6 W 늘어납니다.
- 보호된 영상(VPR)은 지원하지 않습니다.

### 카메라

CSI 카메라는 한 번에 한 프로세스만 열 수 있습니다. 부팅 메뉴의 두 번째 항목인
예비 커널(`v97`)은 복구용입니다. CSI 카메라는 켜지지만 기본 커널의 오류 복구 기능이 일부 없고, JPEG 엔진은 꺼져 있습니다.

### GPU와 보드 도구

- `import vpi`는 CPU와 CUDA를 지원하는 VPI 2.4.8을 불러옵니다. 여기에 필요한 NVIDIA cuPVA 2.3.0의 라이선스는
  시험과 개발만 허용하고 실제 운용 시스템에는 허용하지 않습니다. VPI 1.2.3은 C와 C++ 프로그램용이며 `jsdk-vpi1-run`으로 실행합니다.
  VPI 3는 들어 있지 않습니다.
- NVIDIA 예제는 SDK와 함께 설치되며 `jnr-samples list`로 볼 수 있습니다. VisionWorks 1.6에는 SFM과 Tracking 모듈이 없습니다.
  `simpleVulkan`, `matrixMul_nvrtc`, VisionWorks 예제 `nvx_sample_opencv_npp_interop` 등 일부 NVIDIA 예제는
  이 보드에서 실행되지 않습니다.
- Modern의 NVIDIA cuFFT 11은 이 GPU에서 일부 크기를 계산하지 못하고 `CUFFT_INTERNAL_ERROR`를 냅니다. PyTorch와 CuPy에서도 같습니다.
  테스트에서 2차원 변환은 1024x1024가 됐고 1080x1920과 2048x2048은 실패했습니다.
- CUPTI 추적과 Nsight 도구는 사용할 수 없습니다. `torch.profiler`에서 CUDA 활동 추적을 켜면 실행에 실패합니다.
- 이미지의 `nvpmodel`, `jetson_clocks`, `tegrastats`는 Nano Reborn에서 만든 프로그램입니다. 일부 옵션과 출력이 NVIDIA 도구와 다르며
  `-h`로 옵션을 볼 수 있습니다. `jetson-io`는 NVIDIA의 MIT 라이선스 도구를 수정한 것입니다. 모두 NVIDIA 제품이 아닙니다.

### 네트워크와 첫 로그인

- 내장 이더넷 컨트롤러(RTL8168h)가 가끔 데이터 수신을 멈춥니다. 원인은 아직 확인되지 않았습니다.
  이때 감시 서비스가 한 시간에 최대 세 번까지 연결을 재설정합니다.
- 보드에 시계용 배터리가 없어 네트워크에 연결하기 전에는 시스템 시각이 틀릴 수 있습니다.
- 첫 로그인 후 약 3분간 패키지 목록을 갱신합니다. 소프트웨어 업데이트 창이 열릴 수 있습니다.
  OpenSSH를 업데이트하는 동안에는 몇 분간 새 SSH 연결에 실패할 수 있습니다.
- Thunderbird는 메일 아이콘을 처음 클릭할 때 Launchpad의 Mozilla Team PPA에서 설치합니다.

### 테스트 범위

| 구분 | 항목 |
|---|---|
| 이 버전에서 확인한 항목(B01, 두 에디션) | 첫 부팅 설정, SDK 설치(제거는 Modern에서만 확인), GPU 라이브러리, CSI 카메라, 하드웨어 영상 처리, NVIDIA 예제, VisionWorks, HDMI 데스크톱, 이더넷, 재부팅 |
| 이전 빌드에서만 확인한 항목 | 전원 모드, PC와의 USB 연결, 예비 커널, 절전, 장시간 부하, 저장 장치, DisplayPort, 블루투스 페어링 |
| 미검증 | A02 보드, 팬 제어 |

## 이미지 빌드

이 저장소에는 커널 패치와 설정, 이미지 빌드 스크립트, SDK 설치 프로그램, 보드 도구와 테스트가 있습니다.
이미지와 NVIDIA 바이너리는 들어 있지 않습니다.

x86-64 Linux 호스트와 16 GB 이상의 RAM이 필요합니다. 두 에디션을 모두 빌드하려면 디스크 여유 공간이 약 175 GB 있어야 합니다.
WSL 2의 Ubuntu 24.04와 RAM 24 GB에서 테스트했습니다.

```sh
python3 scripts/build-all.py both      # 또는 full, modern
```

소스와 패키지를 각 배포처에서 내려받아 검증하고 이미지를 만듭니다. NVIDIA 파일을 처음 받기 전에 NVIDIA 라이선스 목록을
보여 주고 동의 여부를 묻습니다.

빈 폴더에서 시작해 두 에디션을 중단 없이 한 번에 빌드했습니다. 프로세서 스레드가 12개인 PC에서 7시간 36분 걸렸습니다.
컴파일러가 일부 파일을 매번 똑같이 만들지는 않으므로, 직접 빌드한 이미지의 SHA-256은 공개된 이미지와 다를 수 있습니다.
[빌드 안내서](docs/BUILD.md)에 단계별 설명과 [빠진 항목](docs/BUILD.md#what-is-missing)이 있습니다.

이미지를 다른 사람에게 배포하려면 소스 아카이브도 옆에 함께 올려야 합니다. 프로젝트가 빌드한 것은 `nano-reborn-sources-*`,
고치지 않은 Ubuntu 패키지와 Chromium은 `nano-reborn-ubuntu-sources-*`입니다. 만드는 방법은
[빌드 안내서](docs/BUILD.md#7-checks-and-release-files)에 있습니다.

[빌드 환경을 준비한 뒤](docs/BUILD.md#1-host) 저장소 최상위 디렉터리에서 단위 테스트를 실행할 수 있습니다.

```sh
python3 -m unittest discover -s tests
```

## 비디오 코덱

이미지는 H.264와 H.265를 디코딩하고 인코딩할 수 있습니다. 일부 국가에서는 이 형식에 특허가 적용될 수 있습니다.
이미지에 특허 사용권은 포함되지 않습니다. 상업적으로 사용한다면 필요한 사용권을 확인하세요.

## 라이선스

- 프로젝트 코드, 도구, 테스트, 문서: MIT([LICENSE](LICENSE)). 파일의 SPDX 줄에 다른 라이선스가 있으면 그것을 따릅니다.
- `kernel/`의 커널 패치, 커널 설정, 디바이스 트리 변경 사항: [GPL-2.0-only](LICENSES/GPL-2.0-only.txt).
- 다른 프로젝트의 파일에 적용하는 패치는 해당 파일의 라이선스를 따릅니다. [NOTICE](NOTICE)와 [THIRD_PARTY.md](THIRD_PARTY.md)를 참고하세요.

Copyright (c) 2026 Nano Reborn contributors.
