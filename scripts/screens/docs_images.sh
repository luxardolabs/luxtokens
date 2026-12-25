#!/bin/bash
# The docs' pictures (docs/images/) from what the simulators drew: the web pages' PNGs of
# `make docs-pictures`, the display's committed screenshots, and the display's frames and themes of
# `make docs-display`. Runs on the host, with ImageMagick and ffmpeg.
#
#   docs_images.sh web <pictures dir> <out dir>
#   docs_images.sh display <frames and themes dir> <out dir>
set -euo pipefail
half=${1:?web or display}
# In full: ffmpeg reads the reel's list from the folder the list is in.
from=$(realpath "${2:?where the raw pictures are}")
out=${3:?docs/images/<half>}
packs="ember fjord solar velvet forest ocean sakura mono terminal contrast synthwave aurora sunset neon candy"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p "$out"

# Every pack on one sheet, five a row: <in dir> <prefix> <tile width> <crop> <out file>
sheet() {
  local tiles=() pack scheme
  for scheme in dark light; do
    for pack in $packs; do
      magick "$1/$2$pack-$scheme.png" -crop "$4" +repage -resize "$3x" "$work/$pack-$scheme.png"
      tiles+=("$work/$pack-$scheme.png")
    done
  done
  montage "${tiles[@]}" -tile 5x6 -geometry +6+6 -background none "$work/sheet.png"
  magick "$work/sheet.png" -quality 88 "$5"
}

if [ "$half" = web ]; then
  for page in today trends trends-tokens breakdowns report insights today-phone; do
    magick "$from/$page.png" -quality 88 "$out/$page.webp"
  done
  # The top half of Today: enough to tell the packs apart at a tile's size.
  sheet "$from" theme- 310 1600x1720+0+0 "$out/themes.webp"
  exit 0
fi

shots=$(dirname "$0")/../../firmware/d1001/screenshots
while read -r shot name; do
  magick "$shots/d1001-$shot.png" -define webp:lossless=true "$out/$name.webp"
done <<'NAMES'
header overview
sessions sessions
breakdown breakdown
trends trends
when when
hosts hosts
insights insights
spark spark
now now
month month
clock-flip clock
clock-flip-red clock-red
NAMES
sheet "$from/themes" "" 310 1280x800+0+0 "$out/themes.webp"

# The reel: each screen's entry as the display draws it, held long enough to read, then the red
# clock's minute turning. Every frame lasts the 16 ms it was recorded at: read at 1000 a second,
# so its time is kept to the millisecond (ffmpeg's 25 for a picture rounds it to 40 ms).
list=$work/reel.txt
echo "ffconcat version 1.0" > "$list"
part() { # <hold in seconds> <frame>...
  local hold=$1 last
  shift
  last=${*: -1}
  printf "file '%s'\noption framerate 1000\nduration 0.016\n" "$@" >> "$list"
  printf "file '%s'\noption framerate 1000\nduration %s\n" "$last" "$hold" >> "$list"
}
for screen in 17 21 20 13 19; do
  part 2 "$from/screen-$screen"/*.ppm
done
printf "file '%s'\noption framerate 1000\nduration 1\n" "$from/flip/flip-5-0000.ppm" >> "$list"
part 2 "$from/flip"/flip-5-*.ppm
ffmpeg -hide_banner -loglevel error -y -f concat -safe 0 -i "$list" -vf scale=960:-1:flags=lanczos \
  -fps_mode vfr -c:v libwebp_anim -quality 80 -compression_level 5 -loop 0 "$out/reel.webp"
