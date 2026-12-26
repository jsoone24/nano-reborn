#!/bin/sh
# build_host.sh SRC_DIR OUT: the plugin with the dummy libargus, native (CXX=) or with a cross compiler and sysroot
set -eu
H=$(cd "$(dirname "$0")" && pwd); S=$1; O=$2; mkdir -p "$O/plugins"
MM=${MM:-$H/../../../artifacts/nano-reborn-sdk/src/extract/mmapi-r32-argus/tree/usr/src/jetson_multimedia_api/argus}
E=${E:-$H/../../camera_exif}; SAN=${SAN:-}
CXX=${CXX:-g++}; CC=${CC:-gcc}
DEF="-DNVARGUS_SOCKET_PATH=\"$O/argus_socket\" -DNVARGUS_START_LOCK=\"$O/start.lock\" ${EXTRA:-}"
python3 -I "$E/test/argus_stubs.py" "$MM/include" > "$O/argus_stubs.h"
python3 -I "$H/gen_inc.py" "$MM/include/Argus/Settings.h" IAutoControlSettings > "$O/mock_auto.inc"
python3 -I "$H/gen_inc.py" "$MM/include/Argus/Settings.h" ISourceSettings > "$O/mock_source.inc"
PK=${PK:-$(pkg-config --cflags --libs gstreamer-1.0 gstreamer-base-1.0 gstreamer-video-1.0 gstreamer-allocators-1.0)}
F="$SAN -std=gnu++17 -I$E -O2 -g -fPIC -pthread -I$S -I$MM/include -I$MM/samples/utils -I$O"
$CXX -shared $F $DEF "$H/mock_argus.cpp" -o "$O/libmockargus.so" $PK
$CXX -shared $F $DEF ${PLUGIN_DEF:-} -Wall -Wno-unused-parameter "$S"/*.cpp -o "$O/plugins/libgstnvarguscamerasrc.so" -L"$O" -lmockargus -Wl,-rpath,"$O" -Wl,--no-undefined $PK
$CC $SAN -I$E -O2 "$H/run_pipeline.c" -o "$O/run_pipeline" $PK
