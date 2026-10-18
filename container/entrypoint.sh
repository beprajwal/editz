#!/bin/sh
# Set up software OpenGL for MediaSDK, then run the given command.
#   EDITZ_GL=xvfb : GLX on a virtual X server (Mesa llvmpipe via glvnd vendor "mesa")
#   EDITZ_GL=egl  : surfaceless EGL (Mesa llvmpipe), no X server
set -e

export LIBGL_ALWAYS_SOFTWARE=1
export GALLIUM_DRIVER=llvmpipe

case "${EDITZ_GL:-xvfb}" in
  xvfb)
    export __GLX_VENDOR_LIBRARY_NAME=mesa
    export DISPLAY=:99
    Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp >/tmp/xvfb.log 2>&1 &
    i=0
    while [ ! -S /tmp/.X11-unix/X99 ] && [ $i -lt 200 ]; do sleep 0.1; i=$((i + 1)); done
    [ -S /tmp/.X11-unix/X99 ] || { echo "Xvfb failed to start:" >&2; cat /tmp/xvfb.log >&2; exit 90; }
    ;;
  egl)
    export EGL_PLATFORM=surfaceless
    export __EGL_VENDOR_LIBRARY_FILENAMES=/usr/share/glvnd/egl_vendor.d/50_mesa.json
    ;;
  *)
    echo "unknown EDITZ_GL=$EDITZ_GL (want xvfb|egl)" >&2; exit 91 ;;
esac

exec "$@"
