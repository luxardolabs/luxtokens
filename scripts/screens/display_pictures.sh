#!/bin/bash
# What the docs show of the display beyond its committed screenshots (`make docs-display`), drawn by
# its simulator: the frames of the reel's screens as they enter, the red flip clock's minute
# turning, and TODAY BY's ring in every theme pack. The colours are compiled in, so each pack is a
# build of about a minute.
#
#   display_pictures.sh <out dir>
set -euo pipefail
out=$(realpath -m "${1:?out dir}")
cd "$(dirname "$0")/../../firmware/d1001"
sim() { make --no-print-directory "$@" >/dev/null; }

for screen in 17 21 20 13 19; do
  sim host-frames SCREEN=$screen FRAME_MS=16
  mkdir -p "$out/screen-$screen"
  cp .esphome/frames/*.ppm "$out/screen-$screen/"
  echo "screen $screen: $(find "$out/screen-$screen" -name '*.ppm' | wc -l) frames"
done
sim host-flip FLIP_NIGHT=red_clock FRAME_MS=16
mkdir -p "$out/flip" "$out/themes"
cp .esphome/frames/flip-*.ppm "$out/flip/"
for pack in ember fjord solar velvet forest ocean sakura mono terminal contrast synthwave aurora sunset neon candy; do
  for scheme in dark light; do
    sim host-snapshot HOST_THEME=$pack HOST_SCHEME=$scheme HOST_ARGS="-s host_screen 17" SNAPSHOT=.esphome/docs-ring.png
    cp .esphome/docs-ring.png "$out/themes/$pack-$scheme.png"
    echo "$pack $scheme"
  done
done
