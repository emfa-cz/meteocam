# Bundled overlay fonts

These are the exact TTF files used to burn text overlays into captures and
timelapse frames.

## Why they are bundled

`backend/services/text_overlay.py` searches this directory *first*, so local
development (Windows/macOS) renders with the same glyphs as the Docker image
instead of silently falling back to a different system font. In the container
this directory still matches the fonts installed via `fonts-dejavu-core` and
`fonts-liberation` (Dockerfile), so both paths agree.

The WYSIWYG overlay editor does not re-implement the text layout in CSS: it
asks the backend (`POST /api/videos/text-overlay-element-preview`) for a
PIL-rendered PNG of each text element and just positions/scales it. These files
are also declared as `@font-face` in `frontend/static/css/style.css` so the
family names resolve to the same fonts anywhere in the UI.

## Contents

DejaVu fonts, version 2.37 (`fonts-dejavu-core` in Debian):

| File | Family |
| --- | --- |
| `DejaVuSans.ttf` / `DejaVuSans-Bold.ttf` | DejaVu Sans |
| `DejaVuSansMono.ttf` / `DejaVuSansMono-Bold.ttf` | DejaVu Sans Mono |
| `DejaVuSerif.ttf` / `DejaVuSerif-Bold.ttf` | DejaVu Serif |

Liberation fonts, version 2.1.5 (`fonts-liberation` in Debian):

| File | Family |
| --- | --- |
| `LiberationSans-Regular.ttf` / `LiberationSans-Bold.ttf` | Liberation Sans |
| `LiberationMono-Regular.ttf` / `LiberationMono-Bold.ttf` | Liberation Mono |
| `LiberationSerif-Regular.ttf` / `LiberationSerif-Bold.ttf` | Liberation Serif |

## Licenses

- DejaVu fonts are released under the Bitstream Vera Fonts Copyright (permissive,
  includes a modified DejaVu license). See https://dejavu-fonts.github.io/License.html
- Liberation fonts are released under the SIL Open Font License 1.1.
  See https://github.com/liberationfonts/liberation-fonts/blob/main/LICENSE

Both licenses permit redistribution.
